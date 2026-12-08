"""Bank-side company screens and client-side My Company administration."""
from __future__ import annotations

from fastapi import APIRouter, Depends
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.errors import Conflict, NotFound, ValidationFailed
from app.core.pagination import ListParams, apply_sort, csv_response, list_params, paginate, all_rows
from app.modules.admin_company import service as svc
from app.modules.admin_company.models import UserChangeRequest
from app.platform import audit, catalog
from app.platform.deps import require, require_any
from app.platform.entitlements import Principal
from app.platform.models import (Account, ApprovalPolicy, ApprovalRequest, AuditEvent, Company, CompanyService, LimitRule, Role,
                                 RolePermission, User)
from app.platform.notifications import notify_many

bank = APIRouter(prefix="/api/bank", tags=["bank-admin"])
client = APIRouter(prefix="/api/admin", tags=["client-admin"])


# ================================================================ bank side
@bank.get("/companies")
async def search_companies(q: str | None = None, segment: str | None = None, status: str | None = None, rm: str | None = None,
                           params: ListParams = Depends(list_params), principal: Principal = Depends(require("bank.company.view")),
                           session: AsyncSession = Depends(get_session)):
    stmt = select(Company)
    if q:
        like = f"%{q}%"
        stmt = stmt.where(or_(Company.display_name.ilike(like), Company.legal_name.ilike(like), Company.company_code.ilike(like)))
    if segment:
        stmt = stmt.where(Company.market_segment_id == segment)
    if status:
        stmt = stmt.where(Company.status == status)
    if rm:
        stmt = stmt.where(Company.relationship_manager_id == rm)
    stmt = apply_sort(stmt, Company, params.sort, ["display_name", "company_code", "status", "onboarding_date", "created_at"], "display_name")
    if params.export == "csv":
        rows = await all_rows(session, stmt, svc.company_dict)
        await audit.record(session, "export.csv", summary=f"Exported {len(rows)} companies")
        return csv_response(rows, "companies.csv", ["company_code", "display_name", "legal_name", "status", "onboarding_date"])
    return await paginate(session, stmt, params, svc.company_dict)


@bank.get("/companies/{cid}")
async def company_detail(cid: str, principal: Principal = Depends(require("bank.company.view")), session: AsyncSession = Depends(get_session)):
    c = await session.get(Company, cid)
    if c is None:
        raise NotFound("Company not found.")
    accts = (await session.execute(select(Account).where(Account.company_id == cid))).scalars().all()
    svcs = (await session.execute(select(CompanyService).where(CompanyService.company_id == cid))).scalars().all()
    users = (await session.execute(select(User).where(User.company_id == cid).order_by(User.login_id))).scalars().all()
    limits = (await session.execute(select(LimitRule).where(LimitRule.scope == "company", LimitRule.scope_id == cid))).scalars().all()
    pols = (await session.execute(select(ApprovalPolicy).where(ApprovalPolicy.company_id == cid))).scalars().all()
    activity = (await session.execute(select(AuditEvent).where(AuditEvent.company_id == cid).order_by(AuditEvent.seq.desc()).limit(50))).scalars().all()
    rm = await session.get(User, c.relationship_manager_id) if c.relationship_manager_id else None
    return {**svc.company_dict(c), "rm_name": f"{rm.first_name} {rm.last_name}" if rm else None,
            "accounts": [svc.account_dict(a) for a in accts],
            "services": [{"code": s.service_code, "name": catalog.SERVICES.get(s.service_code, s.service_code), "enabled": s.enabled,
                          "settings": s.settings_json} for s in svcs],
            "users": [await svc.user_dict(session, u) for u in users],
            "limits": [svc.limit_dict(x) for x in limits],
            "policies": [{"id": p.id, "action_type": p.action_type, "label": catalog.ACTION_LABELS.get(p.action_type, p.action_type),
                          "condition": p.condition_json, "approvals_required": p.approvals_required} for p in pols],
            "activity": [{"seq": e.seq, "at": e.occurred_at, "action": e.action, "summary": e.summary, "actor_id": e.actor_id} for e in activity]}


class AccountIn(BaseModel):
    account_number: str
    routing_number: str = ""
    type: str = "DDA"
    currency: str = "USD"
    nickname: str = "Operating"
    services: list[str] | None = None


class AdminIn(BaseModel):
    login_id: str = Field(min_length=3, max_length=80, pattern=r"^[A-Za-z0-9._-]+$")
    first_name: str = Field(min_length=1)
    last_name: str = Field(min_length=1)
    email: EmailStr
    phone: str | None = None


class ProfileIn(BaseModel):
    legal_name: str = Field(min_length=2)
    display_name: str | None = None
    company_code: str = Field(min_length=3, max_length=20, pattern=r"^[A-Za-z0-9]+$")
    market_segment_id: str | None = None
    relationship_manager_id: str | None = None
    ach_company_id: str | None = Field(None, max_length=10)
    contacts: dict = {}


class PayablesSetupIn(BaseModel):
    """Integrated payables settings chosen at onboarding (spec 13): how acknowledgements arrive, file channels, card programs, check stock."""
    ack_delivery: str = "in_app"
    channels: list[str] = ["web", "api"]
    card_templates: list[str] = []
    check_stock: bool = True


class OnboardIn(BaseModel):
    profile: ProfileIn
    payables: PayablesSetupIn | None = None
    accounts: list[AccountIn] = Field(min_length=1)
    service_package: str | None = None
    services: dict = {}
    approval_policies: list[dict] = []
    limits: list[dict] = []
    admin: AdminIn
    same_day_ach: bool = False


@bank.post("/companies/onboard")
async def onboard(body: OnboardIn, principal: Principal = Depends(require("bank.company.onboard")), session: AsyncSession = Depends(get_session)):
    data = body.model_dump()
    data["accounts"] = [a for a in data["accounts"]]
    for a in data["accounts"]:
        if a.get("services") is None:
            a.pop("services")
    c = await svc.onboard(session, principal, data)
    return {"id": c.id, "status": c.status, "reference": c.company_code,
            "message": f"{c.display_name} sent for approval. A second bank user must approve the onboarding; then the administrator gets an invitation."}


class AnnouncementIn(BaseModel):
    title: str = Field(min_length=3, max_length=200)
    body: str = Field(min_length=3)
    company_ids: list[str] = []  # empty = everyone


@bank.post("/announcements")
async def announce(body: AnnouncementIn, principal: Principal = Depends(require("bank.message.send")), session: AsyncSession = Depends(get_session)):
    stmt = select(User.id).where(User.realm == "client", User.status == "active")
    if body.company_ids:
        stmt = stmt.where(User.company_id.in_(body.company_ids))
    ids = (await session.execute(stmt)).scalars().all()
    await notify_many(session, ids, "message", f"Announcement: {body.title}", body.body)
    await audit.record(session, "bank.announcement", summary=f"Announcement sent to {len(ids)} user(s): {body.title}",
                       after={"title": body.title, "companies": body.company_ids or "all"})
    return {"sent": len(ids), "message": f"Announcement sent to {len(ids)} user(s)."}


@bank.get("/users")
async def bank_user_lookup(q: str | None = None, params: ListParams = Depends(list_params),
                           principal: Principal = Depends(require("bank.user.view")), session: AsyncSession = Depends(get_session)):
    stmt = select(User)
    if q:
        like = f"%{q}%"
        stmt = stmt.where(or_(User.login_id.ilike(like), User.first_name.ilike(like), User.last_name.ilike(like), User.email.ilike(like)))
    stmt = apply_sort(stmt, User, params.sort, ["login_id", "last_name", "status", "last_login_at"], "login_id")
    res = await paginate(session, stmt, params, lambda u: u)
    comps = {c.id: c for c in (await session.execute(select(Company))).scalars()}
    res["items"] = [{**(await svc.user_dict(session, u, with_roles=False)),
                     "company": comps[u.company_id].display_name if u.company_id in comps else "Bank staff"} for u in res["items"]]
    return res


class ReasonIn(BaseModel):
    reason: str = Field(min_length=3)


@bank.post("/users/{uid}/{action}")
async def bank_user_action(uid: str, action: str, body: ReasonIn, principal: Principal = Depends(require("bank.user.manage")),
                           session: AsyncSession = Depends(get_session)):
    if action not in ("lock", "unlock", "reset_mfa", "disable", "enable"):
        raise ValidationFailed("Unknown action.")
    u = await svc.set_user_status(session, principal, uid, action, body.reason)
    return {"ok": True, "message": f"{action.replace('_', ' ').capitalize()} done for {u.login_id}."}


@bank.get("/rms")
async def relationship_managers(principal: Principal = Depends(require("bank.company.view")), session: AsyncSession = Depends(get_session)):
    rows = (await session.execute(select(User).where(User.realm == "bank", User.status == "active"))).scalars().all()
    return [{"id": u.id, "name": f"{u.first_name} {u.last_name}"} for u in rows]


# ================================================================ client side
@client.get("/company")
async def my_company(principal: Principal = Depends(require("admin.company.view")), session: AsyncSession = Depends(get_session)):
    c = await session.get(Company, principal.company_id)
    accts = (await session.execute(select(Account).where(Account.company_id == c.id))).scalars().all()
    svcs = (await session.execute(select(CompanyService).where(CompanyService.company_id == c.id, CompanyService.enabled.is_(True)))).scalars().all()
    rm = await session.get(User, c.relationship_manager_id) if c.relationship_manager_id else None
    return {**svc.company_dict(c), "rm": {"name": f"{rm.first_name} {rm.last_name}", "email": rm.email} if rm else None,
            "accounts": [svc.account_dict(a) for a in accts],
            "services": [{"code": s.service_code, "name": catalog.SERVICES.get(s.service_code)} for s in svcs]}


class ContactsIn(BaseModel):
    contacts: dict
    expected_version: int | None = None


@client.patch("/company/contacts")
async def edit_contacts(body: ContactsIn, principal: Principal = Depends(require("admin.company.edit")), session: AsyncSession = Depends(get_session)):
    c = await session.get(Company, principal.company_id)
    if body.expected_version is not None and body.expected_version != c.version:
        raise Conflict("Someone else changed the company profile. Reload and try again.", code="version_conflict")
    before = c.contacts_json
    c.contacts_json = body.contacts
    await audit.record(session, "company.contacts.update", entity_type="company", entity_id=c.id, company_id=c.id, before=before,
                       after=body.contacts, summary="Company contacts updated")
    return {"ok": True, "message": "Contacts saved."}


@client.get("/accounts")
async def my_accounts(principal: Principal = Depends(require_any("admin.company.view", "reporting.balance.view", "ach.payment.view",
                                                                 "wire.payment.view", "book.payment.view", "positivepay.issue.manage",
                                                                 "sft.file.send", "ip.file.upload")),
                      session: AsyncSession = Depends(get_session)):
    rows = (await session.execute(select(Account).where(Account.company_id == principal.company_id).order_by(Account.nickname))).scalars().all()
    return [svc.account_dict(a) for a in rows]


@client.get("/users")
async def list_users(q: str | None = None, status: str | None = None, params: ListParams = Depends(list_params),
                     principal: Principal = Depends(require("admin.user.view")), session: AsyncSession = Depends(get_session)):
    stmt = select(User).where(User.company_id == principal.company_id)
    if q:
        like = f"%{q}%"
        stmt = stmt.where(or_(User.login_id.ilike(like), User.first_name.ilike(like), User.last_name.ilike(like), User.email.ilike(like)))
    if status:
        stmt = stmt.where(User.status == status)
    stmt = apply_sort(stmt, User, params.sort, ["login_id", "last_name", "status", "last_login_at", "created_at"], "login_id")
    if params.export == "csv":
        rows = [await svc.user_dict(session, u, False) for u in (await session.execute(stmt)).scalars()]
        await audit.record(session, "export.csv", company_id=principal.company_id, summary=f"Exported {len(rows)} users")
        return csv_response(rows, "users.csv", ["login_id", "first_name", "last_name", "email", "status", "last_login_at"])
    res = await paginate(session, stmt, params, lambda u: u)
    res["items"] = [await svc.user_dict(session, u) for u in res["items"]]
    return res


@client.get("/users/{uid}")
async def get_user(uid: str, principal: Principal = Depends(require("admin.user.view")), session: AsyncSession = Depends(get_session)):
    u = await session.get(User, uid)
    if u is None or u.company_id != principal.company_id:
        raise NotFound("User not found.")
    out = await svc.user_dict(session, u)
    pend = (await session.execute(select(UserChangeRequest).where(UserChangeRequest.user_id == uid,
                                                                  UserChangeRequest.status == "pending_approval"))).scalars().first()
    out["pending_change"] = {"id": pend.id, "changes": pend.changes_json} if pend else None
    return out


class LimitIn(BaseModel):
    service: str
    per_txn: int | None = None
    per_day: int | None = None
    per_batch: int | None = None


class UserCreateIn(BaseModel):
    login_id: str = Field(min_length=3, max_length=80, pattern=r"^[A-Za-z0-9._-]+$")
    first_name: str = Field(min_length=1, max_length=80)
    last_name: str = Field(min_length=1, max_length=80)
    email: EmailStr
    phone: str | None = None
    phone_ext: str | None = None
    role_codes: list[str] = Field(min_length=1)
    overrides: list[dict] = []
    limits: list[LimitIn] = []


@client.post("/users")
async def create_user(body: UserCreateIn, principal: Principal = Depends(require("admin.user.create")), session: AsyncSession = Depends(get_session)):
    u = await svc.create_user(session, principal, body.model_dump())
    pending = u.status == "pending_approval"
    return {"id": u.id, "status": u.status, "reference": u.login_id,
            "message": (f"User {u.login_id} created and sent for approval. Another administrator must approve it before the invitation goes out."
                        if pending else f"User {u.login_id} created. An invitation was emailed.")}


class UserChangeIn(BaseModel):
    role_codes: list[str] | None = None
    overrides: list[dict] | None = None
    limits: list[LimitIn] | None = None
    first_name: str | None = None
    last_name: str | None = None
    email: EmailStr | None = None
    phone: str | None = None
    phone_ext: str | None = None
    note: str = ""


@client.patch("/users/{uid}")
async def change_user(uid: str, body: UserChangeIn, principal: Principal = Depends(require("admin.user.edit")),
                      session: AsyncSession = Depends(get_session)):
    changes = {k: v for k, v in body.model_dump(exclude={"note"}).items() if v is not None}
    if not changes:
        raise ValidationFailed("Nothing to change.")
    cr = await svc.propose_user_change(session, principal, uid, changes, body.note)
    applied = cr.status == "applied"
    return {"id": cr.id, "status": cr.status, "message": "Change saved." if applied else "Change sent for approval. Another administrator must approve it."}


@client.post("/users/{uid}/{action}")
async def user_action(uid: str, action: str, principal: Principal = Depends(require("admin.user.edit")), session: AsyncSession = Depends(get_session)):
    if action not in ("disable", "enable", "unlock", "reset_mfa"):
        raise ValidationFailed("Unknown action.")
    u = await svc.set_user_status(session, principal, uid, action)
    msgs = {"disable": "User disabled and signed out.", "enable": "User enabled.", "unlock": "User unlocked.",
            "reset_mfa": "Authenticator reset. A new invitation was emailed."}
    return {"ok": True, "message": msgs[action], "status": u.status}


@client.get("/roles")
async def roles(principal: Principal = Depends(require_any("admin.role.manage", "admin.user.view")), session: AsyncSession = Depends(get_session)):
    rows = (await session.execute(select(Role).where(Role.realm == "client", or_(Role.company_id.is_(None), Role.company_id == principal.company_id))
                                  .order_by(Role.company_id.is_not(None), Role.name))).scalars().all()
    out = []
    for r in rows:
        perms = (await session.execute(select(RolePermission.permission).where(RolePermission.role_id == r.id))).scalars().all()
        expanded = sorted(catalog.expand(perms))
        out.append({"id": r.id, "code": r.code, "name": r.name, "description": r.description, "bank_supplied": r.company_id is None,
                    "permissions": expanded})
    return {"roles": out, "catalog": [{"permission": k, "label": v} for k, v in catalog.PERMISSIONS.items()
                                      if not catalog.is_bank_permission(k) and (catalog.service_of(k) is None or catalog.service_of(k) in principal.services)]}


class RoleCloneIn(BaseModel):
    source_role_id: str
    name: str = Field(min_length=3, max_length=120)
    permissions: list[str]


@client.post("/roles")
async def clone_role(body: RoleCloneIn, principal: Principal = Depends(require("admin.role.manage")), session: AsyncSession = Depends(get_session)):
    src = await session.get(Role, body.source_role_id)
    if src is None:
        raise NotFound("Role not found.")
    bad = [p for p in body.permissions if p not in catalog.PERMISSIONS or catalog.is_bank_permission(p)]
    if bad:
        raise ValidationFailed(f"Unknown permission(s): {', '.join(bad)}")
    code = "co_" + "".join(ch for ch in body.name.lower().replace(" ", "_") if ch.isalnum() or ch == "_")[:40]
    r = Role(realm="client", company_id=principal.company_id, code=code, name=body.name, description=f"Cloned from {src.name}", cloned_from=src.id)
    session.add(r)
    await session.flush()
    for p in body.permissions:
        session.add(RolePermission(role_id=r.id, permission=p))
    await audit.record(session, "role.create", entity_type="role", entity_id=r.id, company_id=principal.company_id,
                       after={"name": r.name, "permissions": body.permissions}, summary=f"Role {r.name} created from {src.name}")
    return {"id": r.id, "code": r.code, "message": f"Role {r.name} created."}


class RolePermsIn(BaseModel):
    permissions: list[str]


@client.put("/roles/{rid}")
async def edit_role(rid: str, body: RolePermsIn, principal: Principal = Depends(require("admin.role.manage")), session: AsyncSession = Depends(get_session)):
    r = await session.get(Role, rid)
    if r is None or r.company_id != principal.company_id:
        raise NotFound("Only your company's own roles can be edited. Clone a bank role to change it.")
    from sqlalchemy import delete
    before = (await session.execute(select(RolePermission.permission).where(RolePermission.role_id == rid))).scalars().all()
    await session.execute(delete(RolePermission).where(RolePermission.role_id == rid))
    for p in body.permissions:
        session.add(RolePermission(role_id=rid, permission=p))
    removed = set(before) - set(body.permissions)
    if removed:
        from app.platform.models import UserRole
        for uid in (await session.execute(select(UserRole.user_id).where(UserRole.role_id == rid))).scalars():
            await svc.end_sessions(session, uid, "Your access changed. Sign in again to continue.")
    await audit.record(session, "role.update", entity_type="role", entity_id=rid, company_id=principal.company_id, before={"permissions": before},
                       after={"permissions": body.permissions}, summary=f"Role {r.name} permissions changed")
    return {"ok": True, "message": "Role saved. Users with this role get the change on their next request."}


@client.get("/limits")
async def limits(principal: Principal = Depends(require("admin.limit.manage")), session: AsyncSession = Depends(get_session)):
    comp = (await session.execute(select(LimitRule).where(LimitRule.scope == "company", LimitRule.scope_id == principal.company_id))).scalars().all()
    users = (await session.execute(select(User).where(User.company_id == principal.company_id, User.status == "active"))).scalars().all()
    ulims = (await session.execute(select(LimitRule).where(LimitRule.scope == "user", LimitRule.scope_id.in_([u.id for u in users])))).scalars().all()
    accts = (await session.execute(select(Account).where(Account.company_id == principal.company_id))).scalars().all()
    alims = (await session.execute(select(LimitRule).where(LimitRule.scope == "account", LimitRule.scope_id.in_([a.id for a in accts])))).scalars().all()
    names = {u.id: f"{u.first_name} {u.last_name} ({u.login_id})" for u in users}
    anames = {a.id: f"{a.nickname} {a.account_mask}" for a in accts}
    return {"company": [svc.limit_dict(x) for x in comp],
            "users": [{**svc.limit_dict(x), "name": names.get(x.scope_id)} for x in ulims],
            "accounts": [{**svc.limit_dict(x), "name": anames.get(x.scope_id)} for x in alims],
            "services": {k: v for k, v in catalog.SERVICES.items() if k in principal.services}}


@client.get("/user-approvals")
async def user_approvals(principal: Principal = Depends(require("admin.user.approve")), session: AsyncSession = Depends(get_session)):
    from app.platform.approvals import can_decide, serialize_request
    rows = (await session.execute(select(ApprovalRequest).where(ApprovalRequest.company_id == principal.company_id,
                                                                ApprovalRequest.action_type.in_(("user.create", "user.change")),
                                                                ApprovalRequest.status == "pending")
                                  .order_by(ApprovalRequest.created_at.desc()))).scalars().all()
    makers = {u.id: u for u in (await session.execute(select(User).where(User.id.in_([r.maker_id for r in rows])))).scalars()}
    out = []
    for r in rows:
        d = serialize_request(r, makers)
        ok, why = await can_decide(session, principal, r)
        d["can_decide"] = ok
        d["cannot_decide_reason"] = None if ok else why
        out.append(d)
    return out
