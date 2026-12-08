"""Company onboarding (bank) and user administration (client) - spec 12.2."""
from __future__ import annotations

from datetime import date

from sqlalchemy import delete, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import utcnow
from app.core.errors import Conflict, Forbidden, NotFound, ValidationFailed
from app.core.security import encrypt, mask
from app.modules.admin_company.models import UserChangeRequest
from app.platform import approvals, audit, catalog
from app.platform.entitlements import Principal, role_permissions_for
from app.platform.models import (Account, ApprovalPolicy, Company, CompanyAccountService, CompanyService, LimitRule, MfaDevice, Role,
                                 RolePermission, User, UserPermissionOverride, UserRole, UserSession)


# ---------------------------------------------------------------- serializers
def company_dict(c: Company) -> dict:
    return {"id": c.id, "legal_name": c.legal_name, "display_name": c.display_name, "company_code": c.company_code,
            "status": c.status, "market_segment_id": c.market_segment_id, "onboarding_date": c.onboarding_date,
            "relationship_manager_id": c.relationship_manager_id, "contacts": c.contacts_json, "settings": c.settings_json,
            "service_package_id": c.service_package_id, "ach_company_id": c.ach_company_id, "tax_id_mask": c.tax_id_mask,
            "version": c.version}


def account_dict(a: Account) -> dict:
    return {"id": a.id, "mask": a.account_mask, "routing_number": a.routing_number, "type": a.account_type_code, "currency": a.currency,
            "nickname": a.nickname, "status": a.status, "label": f"{a.nickname} {a.account_mask}"}


async def user_dict(session: AsyncSession, u: User, with_roles: bool = True) -> dict:
    out = {"id": u.id, "login_id": u.login_id, "first_name": u.first_name, "last_name": u.last_name, "email": u.email, "phone": u.phone,
           "phone_ext": u.phone_ext, "sms_opt_in": u.sms_opt_in, "status": u.status, "realm": u.realm, "company_id": u.company_id,
           "locked": bool(u.locked_until and u.locked_until > utcnow()), "locked_until": u.locked_until, "last_login_at": u.last_login_at,
           "created_at": u.created_at, "version": u.version}
    if with_roles:
        roles = (await session.execute(select(Role).join(UserRole, UserRole.role_id == Role.id).where(UserRole.user_id == u.id))).scalars().all()
        out["roles"] = [{"id": r.id, "code": r.code, "name": r.name} for r in roles]
        ov = (await session.execute(select(UserPermissionOverride).where(UserPermissionOverride.user_id == u.id))).scalars().all()
        out["overrides"] = [{"permission": o.permission, "effect": o.effect} for o in ov]
        lim = (await session.execute(select(LimitRule).where(LimitRule.scope == "user", LimitRule.scope_id == u.id))).scalars().all()
        out["limits"] = [limit_dict(x) for x in lim]
    return out


def limit_dict(x: LimitRule) -> dict:
    return {"id": x.id, "scope": x.scope, "scope_id": x.scope_id, "service": x.service, "per_txn": x.per_txn, "per_day": x.per_day,
            "per_batch": x.per_batch, "currency": x.currency}


# ---------------------------------------------------------------- onboarding (bank side)
async def onboard(session: AsyncSession, principal: Principal, body: dict) -> Company:
    prof = body["profile"]
    if (await session.execute(select(Company).where(Company.company_code == prof["company_code"].upper()))).scalars().first():
        raise Conflict("That company code is already used.", field_errors=[{"field": "profile.company_code", "message": "Already used."}])
    c = Company(legal_name=prof["legal_name"], display_name=prof.get("display_name") or prof["legal_name"],
                company_code=prof["company_code"].upper(), market_segment_id=prof.get("market_segment_id"), status="draft",
                relationship_manager_id=prof.get("relationship_manager_id") or principal.id, ach_company_id=prof.get("ach_company_id"),
                contacts_json=prof.get("contacts") or {}, service_package_id=body.get("service_package"),
                settings_json={"dual_control": body.get("dual_control", {}), "pp_default_decision": "return",
                               "recurring_auto_submit": False, "same_day_ach": bool(body.get("same_day_ach"))})
    session.add(c)
    await session.flush()
    from app.modules.bank_config.service import current_rows
    pkg_services = []
    if body.get("service_package"):
        pkg = next((p for p in await current_rows(session, "packages") if p.config_key == body["service_package"]), None)
        if pkg is None:
            raise ValidationFailed("Choose a service package that exists.")
        pkg_services = pkg.service_codes or []
    services = body.get("services") or {}
    for code in set(pkg_services) | set(services.keys()):
        if code not in catalog.SERVICES:
            continue
        cfg = services.get(code, {})
        if cfg.get("enabled") is False:
            continue
        session.add(CompanyService(company_id=c.id, service_code=code, enabled=True, settings_json=cfg.get("settings", {}),
                                   effective_from=date.today()))
    for a in body.get("accounts", []):
        num = str(a["account_number"]).strip()
        if not num.isdigit() or not 4 <= len(num) <= 17:
            raise ValidationFailed("Account numbers must be 4 to 17 digits.")
        acc = Account(company_id=c.id, account_number_enc=encrypt(num), account_mask=mask(num), routing_number=a.get("routing_number") or "",
                      account_type_code=a.get("type", "DDA"), currency=a.get("currency", "USD"), nickname=a.get("nickname") or "Operating",
                      status="active")
        session.add(acc)
        await session.flush()
        for code in a.get("services", list(set(pkg_services) | set(services.keys()))):
            if code in catalog.SERVICES:
                session.add(CompanyAccountService(company_id=c.id, account_id=acc.id, service_code=code,
                                                  flags_json=a.get("flags", {}).get(code, {"credit": True, "debit": True})))
    for p in body.get("approval_policies", []):
        session.add(ApprovalPolicy(company_id=c.id, action_type=p["action_type"], condition_json=p.get("condition", {}),
                                   approvals_required=int(p.get("approvals_required", 1)), approver_roles=p.get("approver_roles", [])))
    for lim in body.get("limits", []):
        session.add(LimitRule(scope="company", scope_id=c.id, service=lim["service"], per_txn=lim.get("per_txn"), per_day=lim.get("per_day"),
                              per_batch=lim.get("per_batch")))
    if body.get("payables"):
        await _setup_payables(session, c, body["payables"])
    adm = body["admin"]
    if (await session.execute(select(User).where(User.login_id == adm["login_id"]))).scalars().first():
        raise Conflict("That user ID is already taken.", field_errors=[{"field": "admin.login_id", "message": "Already taken."}])
    admin = User(realm="client", company_id=c.id, login_id=adm["login_id"], first_name=adm["first_name"], last_name=adm["last_name"],
                 email=adm["email"], phone=adm.get("phone"), status="pending_approval")
    session.add(admin)
    await session.flush()
    role = (await session.execute(select(Role).where(Role.code == "client_admin", Role.company_id.is_(None)))).scalars().first()
    session.add(UserRole(user_id=admin.id, role_id=role.id))
    c.settings_json = {**c.settings_json, "initial_admin_id": admin.id}
    await session.flush()
    await audit.record(session, "company.onboard", entity_type="company", entity_id=c.id, company_id=c.id,
                       after={"company": company_dict(c), "admin": adm["login_id"], "accounts": len(body.get("accounts", []))},
                       summary=f"Onboarding submitted for {c.display_name}", link=f"/companies/{c.id}")
    await approvals.submit(session, principal=principal, maker_id=principal.id, action_type="company.onboard", entity=c,
                           entity_type="company", payload={"company": c.display_name, "code": c.company_code,
                                                           "accounts": len(body.get("accounts", [])), "admin": adm["login_id"],
                                                           "services": sorted(set(pkg_services) | set(services.keys()))},
                           summary=f"Onboard {c.display_name} ({c.company_code})", link=f"/companies/{c.id}", company_id=None,
                           force_dual=True)
    return c


async def _setup_payables(session: AsyncSession, c: Company, ip: dict) -> None:
    """Ack preferences per processor, channel endpoints, card programs from the bank's templates, check stock. Lodged card accounts
    and customer keys are added later (company configuration and My Settings), so no card number is ever typed into onboarding."""
    import secrets

    from app.modules.bank_config.service import current_rows
    from app.modules.channels.models import KINDS, ChannelEndpoint
    from app.modules.payables.models import AckPreference, CardProgram, CheckStock
    from app.modules.payables.router import PREF_DELIVERY
    errs = []
    if ip.get("ack_delivery", "in_app") not in PREF_DELIVERY:
        errs.append({"field": "payables.ack_delivery", "message": "Choose in the app, SFTP mailbox, webhook or email."})
    bad = [k for k in ip.get("channels", []) if k not in KINDS]
    if bad:
        errs.append({"field": "payables.channels", "message": f"Unknown channel: {', '.join(bad)}."})
    templates = {t.config_key: t for t in await current_rows(session, "card_programs")}
    missing = [t for t in ip.get("card_templates", []) if t not in templates]
    if missing:
        errs.append({"field": "payables.card_templates", "message": f"No card program template {', '.join(missing)}."})
    if errs:
        raise ValidationFailed("Some fields need attention.", field_errors=errs)
    for pr in await current_rows(session, "processors"):
        session.add(AckPreference(company_id=c.id, processor_code=pr.config_key, delivery=ip.get("ack_delivery", "in_app"), format="csv"))
    names = {"web": "Web upload", "api": "REST API and SDK", "sftp": "Compatible SFTP", "ftps": "FTPS", "ftp_pgp": "FTP with PGP",
             "connect_direct": "Connect:Direct from the customer", "desktop_agent": "Desktop agent"}
    for kind in dict.fromkeys(ip.get("channels") or ["web", "api"]):
        cfg = {"username": c.company_code.lower()} if kind in ("sftp", "ftps") else {}
        session.add(ChannelEndpoint(company_id=c.id, kind=kind, name=names.get(kind, kind.replace("_", " ").title()), require_pgp=kind == "ftp_pgp",
                                    config_json=cfg))
    for code in ip.get("card_templates", []):
        t = templates[code]
        session.add(CardProgram(company_id=c.id, template_code=code, network=t.network, buyer_id=f"{t.network[0].upper()}B{secrets.randbelow(9_000_000) + 1_000_000}",
                                record_indicator_values=list(t.record_indicator_values or []), vendor_profile_code=f"{t.network.upper()}_DEFAULT",
                                requires_alias_account=bool(t.requires_alias_account), supplier_ids={}))
    if ip.get("check_stock", True):
        session.add(CheckStock(company_id=c.id, layout_id="check_print", logo_ref=f"logo_{c.company_code.lower()}", signature_ref=f"sig_{c.company_code.lower()}"))


async def _onboard_approved(session, req, c: Company):
    from app.platform.auth import create_enrollment
    c.status = "active"
    c.onboarding_date = date.today()
    admin = await session.get(User, (c.settings_json or {}).get("initial_admin_id"))
    if admin:
        admin.status = "invited"
        await create_enrollment(session, admin)
        await audit.record(session, "user.invite", entity_type="user", entity_id=admin.id, company_id=c.id,
                           summary=f"Enrollment invitation sent to {admin.login_id}")


async def _onboard_rejected(session, req, c: Company):
    c.status = "rejected"


async def _onboard_void(session, req, c: Company):
    c.status = "draft"


approvals.register("company.onboard", approvals.ActionHandler(entity_model=Company, on_approved=_onboard_approved,
                                                             on_rejected=_onboard_rejected, on_void=_onboard_void))


# ---------------------------------------------------------------- client user administration
async def _role_ids(session: AsyncSession, company_id: str, codes: list[str]) -> list[Role]:
    roles = (await session.execute(select(Role).where(Role.code.in_(codes), Role.realm == "client",
                                                      or_(Role.company_id.is_(None), Role.company_id == company_id)))).scalars().all()
    found = {r.code for r in roles}
    missing = [c for c in codes if c not in found]
    if missing:
        raise ValidationFailed(f"Unknown role(s): {', '.join(missing)}.")
    return roles


async def check_user_limits_within_company(session: AsyncSession, company_id: str, limits: list[dict]) -> None:
    comp = {x.service: x for x in (await session.execute(select(LimitRule).where(LimitRule.scope == "company", LimitRule.scope_id == company_id))).scalars()}
    errs = []
    for lim in limits:
        c = comp.get(lim["service"])
        if c is None:
            continue
        for k in ("per_txn", "per_day", "per_batch"):
            if lim.get(k) is not None and getattr(c, k) is not None and int(lim[k]) > getattr(c, k):
                errs.append({"field": f"limits.{lim['service']}.{k}",
                             "message": f"{catalog.SERVICES.get(lim['service'], lim['service'])} {k.replace('_', ' ')} cannot be above the company limit of {getattr(c, k) / 100:,.2f}."})
    if errs:
        raise ValidationFailed("User limits must be within company limits.", field_errors=errs)


async def create_user(session: AsyncSession, principal: Principal, body: dict) -> User:
    if (await session.execute(select(User).where(User.login_id == body["login_id"]))).scalars().first():
        raise Conflict("That user ID is already taken.", field_errors=[{"field": "login_id", "message": "Already taken."}])
    roles = await _role_ids(session, principal.company_id, body.get("role_codes", []))
    await check_user_limits_within_company(session, principal.company_id, body.get("limits", []))
    u = User(realm="client", company_id=principal.company_id, login_id=body["login_id"], first_name=body["first_name"],
             last_name=body["last_name"], email=body["email"], phone=body.get("phone"), phone_ext=body.get("phone_ext"),
             status="pending_approval")
    session.add(u)
    await session.flush()
    for r in roles:
        session.add(UserRole(user_id=u.id, role_id=r.id))
    for o in body.get("overrides", []):
        session.add(UserPermissionOverride(user_id=u.id, permission=o["permission"], effect=o["effect"]))
    for lim in body.get("limits", []):
        session.add(LimitRule(scope="user", scope_id=u.id, service=lim["service"], per_txn=lim.get("per_txn"), per_day=lim.get("per_day"),
                              per_batch=lim.get("per_batch")))
    await session.flush()
    await audit.record(session, "user.create", entity_type="user", entity_id=u.id, company_id=u.company_id,
                       after={"login_id": u.login_id, "roles": [r.code for r in roles], "limits": body.get("limits", [])},
                       summary=f"Created user {u.login_id}", link=f"/admin/users/{u.id}")
    req = await approvals.submit(session, principal=principal, maker_id=principal.id, action_type="user.create", entity=u, entity_type="user",
                                 payload={"login_id": u.login_id, "name": f"{u.first_name} {u.last_name}", "email": u.email,
                                          "roles": [r.name for r in roles], "overrides": body.get("overrides", []), "limits": body.get("limits", [])},
                                 summary=f"New user {u.login_id} ({u.first_name} {u.last_name})", link="/admin/user-approvals",
                                 company_id=principal.company_id)
    if req is None:
        await _user_create_approved(session, None, u)
    return u


async def _user_create_approved(session, req, u: User):
    from app.platform.auth import create_enrollment
    u.status = "invited"
    await create_enrollment(session, u)
    await audit.record(session, "user.invite", entity_type="user", entity_id=u.id, company_id=u.company_id,
                       summary=f"Enrollment invitation sent to {u.login_id}")


async def _user_create_rejected(session, req, u: User):
    u.status = "rejected"


approvals.register("user.create", approvals.ActionHandler(entity_model=User, on_approved=_user_create_approved,
                                                         on_rejected=_user_create_rejected))


async def snapshot_user(session: AsyncSession, u: User) -> dict:
    d = await user_dict(session, u)
    return {"roles": sorted(r["code"] for r in d["roles"]), "overrides": d["overrides"],
            "limits": [{k: v for k, v in x.items() if k in ("service", "per_txn", "per_day", "per_batch")} for x in d["limits"]],
            "first_name": u.first_name, "last_name": u.last_name, "email": u.email, "phone": u.phone, "phone_ext": u.phone_ext}


async def propose_user_change(session: AsyncSession, principal: Principal, user_id: str, changes: dict, note: str = "") -> UserChangeRequest:
    u = await session.get(User, user_id)
    if u is None or u.company_id != principal.company_id:
        raise NotFound("User not found.")
    if "role_codes" in changes:
        await _role_ids(session, principal.company_id, changes["role_codes"])
    if "limits" in changes:
        await check_user_limits_within_company(session, principal.company_id, changes["limits"])
    pending = (await session.execute(select(UserChangeRequest).where(UserChangeRequest.user_id == u.id,
                                                                     UserChangeRequest.status == "pending_approval"))).scalars().first()
    if pending:
        raise Conflict("A change to this user is already waiting for approval.", code="change_pending")
    before = await snapshot_user(session, u)
    cr = UserChangeRequest(company_id=u.company_id, user_id=u.id, changes_json=changes, before_json=before, note=note, status="draft")
    session.add(cr)
    await session.flush()
    await audit.record(session, "user.change.propose", entity_type="user", entity_id=u.id, company_id=u.company_id, before=before,
                       after=changes, summary=f"Proposed change to {u.login_id}", link=f"/admin/users/{u.id}")
    req = await approvals.submit(session, principal=principal, maker_id=principal.id, action_type="user.change", entity=cr,
                                 entity_type="user_change_request", payload={"login_id": u.login_id, "before": before, "after": changes},
                                 summary=f"Change to user {u.login_id}", link="/admin/user-approvals", company_id=principal.company_id)
    if req is None:
        await apply_user_change(session, cr)
    return cr


async def apply_user_change(session: AsyncSession, cr: UserChangeRequest) -> None:
    u = await session.get(User, cr.user_id)
    before_perms = await role_permissions_for(session, u)
    ch = cr.changes_json
    if "role_codes" in ch:
        roles = await _role_ids(session, u.company_id, ch["role_codes"])
        await session.execute(delete(UserRole).where(UserRole.user_id == u.id))
        for r in roles:
            session.add(UserRole(user_id=u.id, role_id=r.id))
    if "overrides" in ch:
        await session.execute(delete(UserPermissionOverride).where(UserPermissionOverride.user_id == u.id))
        for o in ch["overrides"]:
            session.add(UserPermissionOverride(user_id=u.id, permission=o["permission"], effect=o["effect"]))
    if "limits" in ch:
        await session.execute(delete(LimitRule).where(LimitRule.scope == "user", LimitRule.scope_id == u.id))
        for lim in ch["limits"]:
            session.add(LimitRule(scope="user", scope_id=u.id, service=lim["service"], per_txn=lim.get("per_txn"), per_day=lim.get("per_day"),
                                  per_batch=lim.get("per_batch")))
    for k in ("first_name", "last_name", "email", "phone", "phone_ext"):
        if k in ch:
            setattr(u, k, ch[k])
    await session.flush()
    after_perms = await role_permissions_for(session, u)
    cr.status = "applied"
    removed = before_perms - after_perms
    if removed:
        await end_sessions(session, u.id, "Your access changed. Sign in again to continue.")
    u.entitlement_epoch = (u.entitlement_epoch or 0) + 1
    await audit.record(session, "user.change.apply", entity_type="user", entity_id=u.id, company_id=u.company_id, before=cr.before_json,
                       after=ch, summary=f"Applied change to {u.login_id}" + (f"; {len(removed)} permission(s) removed, sessions ended" if removed else ""),
                       link=f"/admin/users/{u.id}")


async def end_sessions(session: AsyncSession, user_id: str, reason: str) -> int:
    rows = (await session.execute(select(UserSession).where(UserSession.user_id == user_id, UserSession.revoked_at.is_(None)))).scalars().all()
    for s in rows:
        s.revoked_at = utcnow()
        s.revoke_reason = reason
    return len(rows)


async def _uc_approved(session, req, cr):
    await apply_user_change(session, cr)


async def _uc_rejected(session, req, cr):
    cr.status = "rejected"


async def _uc_void(session, req, cr):
    cr.status = "void"


approvals.register("user.change", approvals.ActionHandler(entity_model=UserChangeRequest, on_approved=_uc_approved,
                                                         on_rejected=_uc_rejected, on_void=_uc_void))


async def set_user_status(session: AsyncSession, principal: Principal, user_id: str, action: str, reason: str = "") -> User:
    u = await session.get(User, user_id)
    if u is None:
        raise NotFound("User not found.")
    if principal.realm == "client" and u.company_id != principal.company_id:
        raise NotFound("User not found.")
    if u.id == principal.id and action in ("disable",):
        raise Forbidden("You cannot disable yourself.")
    before = {"status": u.status, "locked_until": u.locked_until}
    if action == "disable":
        u.status = "disabled"
        await end_sessions(session, u.id, "Your user was disabled.")
    elif action == "enable":
        if u.status != "disabled":
            raise Conflict("Only disabled users can be enabled.")
        u.status = "active"
    elif action == "unlock":
        u.locked_until = None
        u.failed_attempts = 0
    elif action == "lock":
        from datetime import timedelta
        u.locked_until = utcnow() + timedelta(days=3650)
        await end_sessions(session, u.id, "Your user was locked by the bank.")
    elif action == "reset_mfa":
        u.totp_secret_enc = None
        for d in (await session.execute(select(MfaDevice).where(MfaDevice.user_id == u.id, MfaDevice.type == "totp"))).scalars():
            d.status = "reset"
        await end_sessions(session, u.id, "Your authenticator was reset. Use the new invitation to set it up again.")
        from app.platform.auth import create_enrollment
        await create_enrollment(session, u)
    else:
        raise ValidationFailed("Unknown action.")
    await audit.record(session, f"user.{action}", entity_type="user", entity_id=u.id, company_id=u.company_id, before=before,
                       after={"status": u.status, "locked_until": u.locked_until}, reason=reason or None,
                       summary=f"{action.replace('_', ' ').capitalize()}: {u.login_id}", link=f"/admin/users/{u.id}")
    return u


async def company_counts(session: AsyncSession, company_id: str) -> dict:
    users = (await session.execute(select(func.count()).select_from(User).where(User.company_id == company_id))).scalar_one()
    accts = (await session.execute(select(func.count()).select_from(Account).where(Account.company_id == company_id))).scalar_one()
    return {"users": users, "accounts": accts}
