"""Approval engine (spec 2.3, 5.3).

submit() finds the matching policy, freezes a payload snapshot and parks the entity in
pending_approval. decide() enforces: approver entitled, not the maker, not already decided,
entity unchanged since submission (else the request is void). Enough approvals call the
module's on_approved handler; one reject ends the request.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Awaitable, Callable

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import utcnow
from app.core.errors import Conflict, Forbidden, NotFound, ValidationFailed
from app.platform import audit, catalog
from app.platform.entitlements import Principal, resolve_principal
from app.platform.models import ApprovalDecision, ApprovalPolicy, ApprovalRequest, Role, User, UserRole

Handler = Callable[[AsyncSession, ApprovalRequest, Any], Awaitable[None]]


@dataclass
class ActionHandler:
    entity_model: Any
    on_approved: Handler
    on_rejected: Handler | None = None
    on_void: Handler | None = None
    pending_status: str | None = "pending_approval"
    status_field: str = "status"


_handlers: dict[str, ActionHandler] = {}


def register(action_type: str, handler: ActionHandler) -> None:
    _handlers[action_type] = handler


def handler_for(action_type: str) -> ActionHandler:
    if action_type in _handlers:
        return _handlers[action_type]
    # "payment.ach" etc. may be registered under a prefix
    prefix = action_type.split(".")[0] + ".*"
    if prefix in _handlers:
        return _handlers[prefix]
    raise KeyError(action_type)


def policy_matches(policy: ApprovalPolicy, amount: int | None, payload: dict | None = None) -> bool:
    cond = policy.condition_json or {}
    if "min_amount" in cond:
        if amount is None or amount < int(cond["min_amount"]):
            return False
    if "max_amount" in cond:
        if amount is None or amount > int(cond["max_amount"]):
            return False
    if "new_beneficiary" in cond and payload is not None:
        if bool(payload.get("new_beneficiary")) != bool(cond["new_beneficiary"]):
            return False
    return True


async def find_policy(session: AsyncSession, action_type: str, company_id: str | None, amount: int | None,
                      payload: dict | None = None) -> ApprovalPolicy | None:
    rows = (await session.execute(select(ApprovalPolicy).where(
        ApprovalPolicy.action_type == action_type,
        or_(ApprovalPolicy.company_id == company_id, ApprovalPolicy.company_id.is_(None))))).scalars().all()
    # company-specific policies beat bank defaults; the strictest matching wins
    company_rows = [r for r in rows if r.company_id == company_id and company_id is not None]
    pool = company_rows if company_rows else [r for r in rows if r.company_id is None]
    matching = [r for r in pool if policy_matches(r, amount, payload)]
    if not matching:
        return None
    return max(matching, key=lambda r: r.approvals_required)


def add_business_days(start: datetime, days: int, holidays: set | None = None) -> datetime:
    d = start
    added = 0
    holidays = holidays or set()
    while added < days:
        d += timedelta(days=1)
        if d.weekday() < 5 and d.date() not in holidays:
            added += 1
    return d


async def submit(session: AsyncSession, *, principal: Principal | None, maker_id: str, action_type: str, entity: Any,
                 entity_type: str, payload: dict, summary: str, link: str, company_id: str | None,
                 amount: int | None = None, currency: str | None = None, expires_at: datetime | None = None,
                 force_dual: bool = False) -> ApprovalRequest | None:
    """Returns the ApprovalRequest, or None when no policy applies (caller should proceed as approved)."""
    if action_type == "bank.config.change":
        force_dual = True  # bank-side configuration changes are always dual-controlled
    policy = await find_policy(session, action_type, company_id, amount, payload)
    if policy is None and not force_dual:
        return None
    required = policy.approvals_required if policy else 1
    if required <= 0:
        return None
    handler = handler_for(action_type)
    if expires_at is None:
        from app.platform.calendar import holiday_set
        expires_at = add_business_days(utcnow(), 5, await holiday_set(session))
    await session.flush()
    req = ApprovalRequest(
        company_id=company_id, realm="bank" if action_type in ("company.onboard", "bank.config.change", "mapping.publish.bank") or action_type.startswith("transition.") else "client",
        action_type=action_type, entity_type=entity_type, entity_id=entity.id,
        entity_version=entity.version, summary=summary[:300], amount_minor=amount, currency=currency,
        payload_snapshot_json=audit._plain(audit.mask_sensitive(payload)), status="pending", maker_id=maker_id,
        required_count=required, approve_permission=catalog.APPROVE_PERMISSION[action_type],
        approver_roles=list(policy.approver_roles or []) if policy else [], expires_at=expires_at, link=link,
    )
    if handler.pending_status:
        setattr(entity, handler.status_field, handler.pending_status)
    session.add(req)
    await session.flush()
    await session.refresh(entity)
    req.entity_version = entity.version
    await audit.record(session, "approval.submit", entity_type=entity_type, entity_id=entity.id,
                       after={"request_id": req.id, "action_type": action_type, "required": required},
                       summary=f"Sent for approval: {summary}", link=link, company_id=company_id)
    from app.platform.notifications import notify_approvers
    await notify_approvers(session, req)
    return req


async def can_decide(session: AsyncSession, principal: Principal, req: ApprovalRequest) -> tuple[bool, str]:
    if req.status != "pending":
        return False, "This request is no longer waiting for a decision."
    if principal.view_as:
        return False, "You are viewing this company read-only."
    if req.realm == "client":
        if principal.realm != "client" or principal.company_id != req.company_id:
            return False, "This request belongs to another company."
    elif principal.realm != "bank":
        return False, "Only bank staff can decide this request."
    if req.approve_permission not in principal.permissions:
        return False, f"You do not have permission to approve {catalog.ACTION_LABELS.get(req.action_type, req.action_type).lower()}s."
    if req.maker_id == principal.id:
        return False, "You cannot approve your own item. Another person must approve it."
    if req.approver_roles:
        codes = (await session.execute(select(Role.code).join(UserRole, UserRole.role_id == Role.id)
                                       .where(UserRole.user_id == principal.id))).scalars().all()
        if not set(codes) & set(req.approver_roles):
            return False, "Your role is not one of the approver roles for this request."
    already = (await session.execute(select(ApprovalDecision).where(ApprovalDecision.request_id == req.id,
                                                                    ApprovalDecision.approver_id == principal.id))).scalars().first()
    if already:
        return False, "You have already decided this request."
    return True, ""


async def decide(session: AsyncSession, principal: Principal, request_id: str, decision: str, comment: str = "") -> ApprovalRequest:
    if decision not in ("approve", "reject"):
        raise ValidationFailed("Decision must be approve or reject.")
    req = await session.get(ApprovalRequest, request_id)
    if req is None:
        raise NotFound("That approval request does not exist.")
    if req.status == "pending" and req.expires_at and req.expires_at < utcnow():
        await expire(session, req)
        return req  # caller commits, then reports approval_expired
    ok, why = await can_decide(session, principal, req)
    if not ok:
        if "own item" in why:
            raise Forbidden(why, code="self_approval")
        raise Forbidden(why, code="cannot_decide")
    if decision == "reject" and not comment.strip():
        raise ValidationFailed("Give a reason for the rejection.", field_errors=[{"field": "comment", "message": "Required when rejecting."}])
    handler = handler_for(req.action_type)
    entity = await session.get(handler.entity_model, req.entity_id)
    if entity is None or entity.version != req.entity_version:
        req.status = "void"
        req.closed_at = utcnow()
        if entity is not None and handler.on_void:
            await handler.on_void(session, req, entity)
        await audit.record(session, "approval.void", entity_type=req.entity_type, entity_id=req.entity_id,
                           summary=f"Approval void: the item changed after it was submitted ({req.summary})",
                           company_id=req.company_id, link=req.link)
        await session.flush()
        return req  # caller commits, then reports approval_void
    session.add(ApprovalDecision(request_id=req.id, approver_id=principal.id, decision=decision, comment=comment))
    before = {"status": req.status, "approved_count": req.approved_count}
    if decision == "reject":
        req.status = "rejected"
        req.closed_at = utcnow()
        if handler.on_rejected:
            await handler.on_rejected(session, req, entity)
    else:
        req.approved_count += 1
        if req.approved_count >= req.required_count:
            req.status = "approved"
            req.closed_at = utcnow()
            await handler.on_approved(session, req, entity)
    await audit.record(session, f"approval.{decision}", entity_type=req.entity_type, entity_id=req.entity_id,
                       before=before, after={"status": req.status, "approved_count": req.approved_count, "comment": comment},
                       summary=f"{'Approved' if decision == 'approve' else 'Rejected'}: {req.summary}",
                       company_id=req.company_id, link=req.link)
    from app.platform.notifications import notify
    if req.status in ("approved", "rejected"):
        word = "approved" if req.status == "approved" else "rejected"
        await notify(session, req.maker_id, "alert", f"{catalog.ACTION_LABELS.get(req.action_type, 'Item')} {word}",
                     f"{req.summary} was {word}." + (f" Reason: {comment}" if comment and word == "rejected" else ""), req.link)
    await session.flush()
    return req


def outcome_error(req: ApprovalRequest) -> Conflict | None:
    if req.status == "void":
        return Conflict("This item changed after it was sent for approval, so the request is void. The maker must submit it again.",
                        code="approval_void")
    if req.status == "expired":
        return Conflict("This request expired before a decision was made. The maker must submit it again.", code="approval_expired")
    return None


async def expire(session: AsyncSession, req: ApprovalRequest) -> None:
    req.status = "expired"
    req.closed_at = utcnow()
    handler = handler_for(req.action_type)
    entity = await session.get(handler.entity_model, req.entity_id)
    if entity is not None and handler.on_void:
        await handler.on_void(session, req, entity)
    await audit.record(session, "approval.expire", entity_type=req.entity_type, entity_id=req.entity_id,
                       summary=f"Approval expired: {req.summary}", company_id=req.company_id, link=req.link)
    from app.platform.notifications import notify
    await notify(session, req.maker_id, "alert", "Approval expired", f"{req.summary} expired before anyone approved it. Submit it again if it is still needed.", req.link)


async def cancel_pending_for(session: AsyncSession, entity_id: str) -> None:
    reqs = (await session.execute(select(ApprovalRequest).where(ApprovalRequest.entity_id == entity_id,
                                                                ApprovalRequest.status == "pending"))).scalars().all()
    for r in reqs:
        r.status = "cancelled"
        r.closed_at = utcnow()


async def expire_due(session: AsyncSession) -> int:
    rows = (await session.execute(select(ApprovalRequest).where(ApprovalRequest.status == "pending",
                                                                ApprovalRequest.expires_at < utcnow()))).scalars().all()
    for r in rows:
        await expire(session, r)
    return len(rows)


async def decidable_requests(session: AsyncSession, principal: Principal, limit: int = 500) -> list[ApprovalRequest]:
    stmt = select(ApprovalRequest).where(ApprovalRequest.status == "pending")
    if principal.realm == "client":
        stmt = stmt.where(ApprovalRequest.company_id == principal.company_id, ApprovalRequest.realm == "client")
    else:
        stmt = stmt.where(ApprovalRequest.realm == "bank")
    rows = (await session.execute(stmt.order_by(ApprovalRequest.created_at.desc()).limit(limit))).scalars().all()
    out = []
    for r in rows:
        ok, _ = await can_decide(session, principal, r)
        if ok:
            out.append(r)
    return out


async def users_who_can_decide(session: AsyncSession, req: ApprovalRequest) -> list[User]:
    stmt = select(User).where(User.status == "active", User.id != req.maker_id)
    if req.realm == "client":
        stmt = stmt.where(User.company_id == req.company_id, User.realm == "client")
    else:
        stmt = stmt.where(User.realm == "bank")
    out = []
    for u in (await session.execute(stmt)).scalars().all():
        p = await resolve_principal(session, u, company_id=u.company_id, session_id=None)
        if req.approve_permission in p.permissions:
            out.append(u)
    return out


def serialize_request(r: ApprovalRequest, users: dict[str, User] | None = None) -> dict:
    users = users or {}
    maker = users.get(r.maker_id)
    return {
        "id": r.id, "action_type": r.action_type, "action_label": catalog.ACTION_LABELS.get(r.action_type, r.action_type),
        "entity_type": r.entity_type, "entity_id": r.entity_id, "summary": r.summary, "status": r.status,
        "amount_minor": r.amount_minor, "currency": r.currency, "maker_id": r.maker_id,
        "maker_name": f"{maker.first_name} {maker.last_name}" if maker else None,
        "required_count": r.required_count, "approved_count": r.approved_count,
        "expires_at": r.expires_at, "created_at": r.created_at, "closed_at": r.closed_at, "link": r.link,
        "payload": r.payload_snapshot_json, "company_id": r.company_id,
    }
