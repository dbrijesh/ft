"""Platform endpoints: notifications, approvals (Action Center), files."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from fastapi.responses import Response
from pydantic import BaseModel
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session, utcnow
from app.core.errors import AppError, Forbidden, NotFound
from app.platform import approvals, audit, storage
from app.platform.catalog import ACTION_LABELS
from app.platform.deps import current_principal
from app.platform.entitlements import Principal
from app.platform.models import ApprovalDecision, ApprovalRequest, Notification, StoredFile, User
from app.platform.notifications import serialize_notification

router = APIRouter(prefix="/api", tags=["platform"])


@router.get("/notifications")
async def list_notifications(kind: str | None = None, unread: bool = False, limit: int = 30,
                             principal: Principal = Depends(current_principal), session: AsyncSession = Depends(get_session)):
    stmt = select(Notification).where(Notification.user_id == principal.id)
    if kind:
        stmt = stmt.where(Notification.kind == kind)
    if unread:
        stmt = stmt.where(Notification.read_at.is_(None))
    rows = (await session.execute(stmt.order_by(Notification.created_at.desc()).limit(min(limit, 100)))).scalars().all()
    counts = dict((await session.execute(select(Notification.kind, func.count()).where(
        Notification.user_id == principal.id, Notification.read_at.is_(None)).group_by(Notification.kind))).all())
    return {"items": [serialize_notification(n) for n in rows],
            "unread": {"message": counts.get("message", 0), "action": counts.get("action", 0), "alert": counts.get("alert", 0)}}


@router.post("/notifications/{nid}/read")
async def read_notification(nid: str, principal: Principal = Depends(current_principal), session: AsyncSession = Depends(get_session)):
    n = await session.get(Notification, nid)
    if n is None or n.user_id != principal.id:
        raise NotFound("Notification not found.")
    n.read_at = n.read_at or utcnow()
    return {"ok": True}


@router.post("/notifications/read-all")
async def read_all(kind: str | None = None, principal: Principal = Depends(current_principal), session: AsyncSession = Depends(get_session)):
    stmt = update(Notification).where(Notification.user_id == principal.id, Notification.read_at.is_(None)).values(read_at=utcnow())
    if kind:
        stmt = stmt.where(Notification.kind == kind)
    await session.execute(stmt)
    return {"ok": True}


# ------------------------------------------------------------ approvals
async def _users(session, ids) -> dict[str, User]:
    ids = [i for i in set(ids) if i]
    if not ids:
        return {}
    return {u.id: u for u in (await session.execute(select(User).where(User.id.in_(ids)))).scalars()}


@router.get("/approvals")
async def approval_queue(status: str = "pending", mine: bool = False, page: int = 1, page_size: int = 20,
                         principal: Principal = Depends(current_principal), session: AsyncSession = Depends(get_session)):
    if status == "pending" and not mine:
        rows = await approvals.decidable_requests(session, principal)
        total = len(rows)
        rows = rows[(page - 1) * page_size: page * page_size]
    else:
        stmt = select(ApprovalRequest)
        if principal.realm == "client":
            stmt = stmt.where(ApprovalRequest.company_id == principal.company_id, ApprovalRequest.realm == "client")
        else:
            stmt = stmt.where(ApprovalRequest.realm == "bank")
        if mine:
            stmt = stmt.where(ApprovalRequest.maker_id == principal.id)
        if status != "all":
            stmt = stmt.where(ApprovalRequest.status == status)
        total = (await session.execute(select(func.count()).select_from(stmt.subquery()))).scalar_one()
        rows = (await session.execute(stmt.order_by(ApprovalRequest.created_at.desc()).limit(page_size).offset((page - 1) * page_size))).scalars().all()
    users = await _users(session, [r.maker_id for r in rows])
    items = [approvals.serialize_request(r, users) for r in rows]
    # anomaly flags for payment approvals (spec 12.6)
    from app.modules.ai.service import anomaly_flags_for_requests
    await anomaly_flags_for_requests(session, items)
    return {"items": items, "total": total, "page": page, "page_size": page_size}


@router.get("/approvals/{rid}")
async def approval_detail(rid: str, principal: Principal = Depends(current_principal), session: AsyncSession = Depends(get_session)):
    r = await session.get(ApprovalRequest, rid)
    if r is None:
        raise NotFound("Approval request not found.")
    if principal.realm == "client" and r.company_id != principal.company_id:
        raise Forbidden("This request belongs to another company.")
    if principal.realm == "bank" and r.realm != "bank" and not principal.has("ops.audit.view"):
        raise Forbidden("This request belongs to a client company.")
    decisions = (await session.execute(select(ApprovalDecision).where(ApprovalDecision.request_id == r.id).order_by(ApprovalDecision.decided_at))).scalars().all()
    users = await _users(session, [r.maker_id, *[d.approver_id for d in decisions]])
    can, why = await approvals.can_decide(session, principal, r)
    out = approvals.serialize_request(r, users)
    out["decisions"] = [{"approver": f"{users[d.approver_id].first_name} {users[d.approver_id].last_name}" if d.approver_id in users else d.approver_id,
                         "decision": d.decision, "comment": d.comment, "decided_at": d.decided_at} for d in decisions]
    out["can_decide"] = can
    out["cannot_decide_reason"] = None if can else why
    from app.modules.ai.service import anomaly_flags_for_requests
    await anomaly_flags_for_requests(session, [out])
    return out


class DecisionIn(BaseModel):
    decision: str
    comment: str = ""


@router.post("/approvals/{rid}/decide")
async def decide(rid: str, body: DecisionIn, principal: Principal = Depends(current_principal), session: AsyncSession = Depends(get_session)):
    r = await approvals.decide(session, principal, rid, body.decision, body.comment)
    err = approvals.outcome_error(r)
    if err:
        await session.commit()
        raise err
    more = r.required_count - r.approved_count
    if r.status == "approved":
        msg = f"Approved. {ACTION_LABELS.get(r.action_type, 'The item')} can now go ahead."
    elif r.status == "rejected":
        msg = "Rejected. The maker has been told."
    else:
        msg = f"Approval recorded. It needs {more} more approval{'s' if more != 1 else ''}."
    return {"status": r.status, "approved_count": r.approved_count, "required_count": r.required_count, "message": msg,
            "reference": r.id[:8].upper()}


class BulkDecisionIn(BaseModel):
    ids: list[str]
    decision: str
    comment: str = ""


@router.post("/approvals/bulk")
async def bulk_decide(body: BulkDecisionIn, principal: Principal = Depends(current_principal), session: AsyncSession = Depends(get_session)):
    done, failed, total = [], [], 0
    for rid in body.ids:
        try:
            r = await approvals.decide(session, principal, rid, body.decision, body.comment)
        except AppError as e:  # raised before anything is written
            failed.append({"id": rid, "reason": e.message})
            continue
        err = approvals.outcome_error(r)
        if err:
            failed.append({"id": rid, "reason": err.message})
            continue
        done.append(rid)
        total += r.amount_minor or 0
    return {"done": len(done), "failed": failed, "total_minor": total}


# ------------------------------------------------------------ files
@router.get("/files/{fid}/download")
async def download(fid: str, principal: Principal = Depends(current_principal), session: AsyncSession = Depends(get_session)):
    f = await session.get(StoredFile, fid)
    if f is None:
        raise NotFound("File not found.")
    if principal.realm == "client":
        allowed = f.company_id == principal.company_id or f.vault_user_id == principal.id
        if not allowed:
            raise Forbidden("You do not have access to this file.")
    elif not principal.has_any(["ops.fileload.view", "mapping.profile.view", "ops.audit.view"]) and f.vault_user_id != principal.id:
        raise Forbidden("You do not have access to this file.")
    data = storage.read_file(f)
    await audit.record(session, "file.download", entity_type="stored_file", entity_id=f.id, company_id=f.company_id,
                       summary=f"Downloaded {f.original_name}")
    return Response(data, media_type=f.mime or "application/octet-stream",
                    headers={"Content-Disposition": f'attachment; filename="{f.original_name}"'})


@router.get("/files/{fid}/preview")
async def preview(fid: str, max_bytes: int = Query(20000, le=200000), principal: Principal = Depends(current_principal),
                  session: AsyncSession = Depends(get_session)):
    f = await session.get(StoredFile, fid)
    if f is None:
        raise NotFound("File not found.")
    if principal.realm == "client" and f.company_id != principal.company_id and f.vault_user_id != principal.id:
        raise Forbidden("You do not have access to this file.")
    data = storage.read_file(f)
    return {"name": f.original_name, "size": f.size, "truncated": len(data) > max_bytes,
            "text": data[:max_bytes].decode("utf-8", errors="replace")}
