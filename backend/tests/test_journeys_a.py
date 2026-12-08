"""API-level journeys J01 (sign in and orient), J05 (companies, users, approvals), J07 (bank configuration)."""
from __future__ import annotations

import re
from datetime import date, timedelta

from sqlalchemy import func, select, update

from app.core.db import sessionmaker, utcnow


async def _audit_has(action: str, **where) -> bool:
    from app.platform.models import AuditEvent
    async with sessionmaker()() as s:
        stmt = select(func.count()).where(AuditEvent.action == action)
        for k, v in where.items():
            stmt = stmt.where(getattr(AuditEvent, k) == v)
        return (await s.execute(stmt)).scalar_one() > 0


async def _mail_to(api, address: str) -> list[dict]:
    return await api.ok("get", f"/api/dev/mail?to={address}")


# ================================================================ J01
async def test_j01_sign_in_and_orient(app, as_user):
    maker = await as_user("acme.maker")
    me = await maker.ok("get", "/api/me/entitlements")
    groups = {g["group"] for g in me["nav"]}
    assert "Payments & Transfers" in groups and "System" not in groups
    paths = {i["path"] for g in me["nav"] for i in g["items"]}
    assert "/admin/users" not in paths and "/payments/new" in paths
    # unentitled direct API call is refused with the standard envelope
    r = await maker.get("/api/admin/users")
    assert r.status_code == 403 and r.json()["error"]["code"]
    r = await maker.get("/api/ops/audit")
    assert r.status_code == 403
    # history and dashboard
    hist = await maker.ok("get", "/api/home/history")
    assert hist["total"] >= 1 and any(i["action"] == "auth.login" for i in hist["items"])
    dash = await maker.ok("get", "/api/home/dashboard")
    assert "balances" in dash["widgets"] and "actions" in dash["widgets"]
    # counts match the database
    from app.modules.reporting import service as rsvc
    from app.platform.models import Account, User
    async with sessionmaker()() as s:
        u = (await s.execute(select(User).where(User.login_id == "acme.maker"))).scalars().first()
        n_accts = (await s.execute(select(func.count()).select_from(Account).where(Account.company_id == u.company_id, Account.status == "active"))).scalar_one()
    assert len(dash["widgets"]["balances"]["rows"]) == n_accts
    # bank user sees bank menu only
    ops = await as_user("ops1")
    me2 = await ops.ok("get", "/api/me/entitlements")
    assert "System" in {g["group"] for g in me2["nav"]}
    assert "Payments & Transfers" not in {g["group"] for g in me2["nav"]}


async def test_j01_session_expiry_and_lockout(app, as_user):
    from app.platform.models import User, UserSession
    rep = await as_user("acme.reporter")
    async with sessionmaker()() as s:
        await s.execute(update(UserSession).where(UserSession.user_id == (await s.execute(select(User.id).where(User.login_id == "acme.reporter"))).scalar_one())
                        .values(last_seen_at=utcnow() - timedelta(minutes=16)))
        await s.commit()
    r = await rep.get("/api/me/entitlements")
    assert r.status_code == 401 and r.json()["error"]["code"] == "session_expired"
    await rep.login("acme.reporter")  # re-login works
    assert (await rep.get("/api/me/entitlements")).status_code == 200
    # lockout after 5 bad passwords, recovery by reset
    for _ in range(5):
        r = await rep.client.post("/api/auth/login", json={"login_id": "acme.files", "password": "wrong-password1"})
    assert r.status_code == 423
    r = await rep.client.post("/api/auth/login", json={"login_id": "acme.files", "password": "Password1!"})
    assert r.status_code == 423, "still locked even with the right password"
    assert await _audit_has("auth.lockout")
    await rep.client.post("/api/auth/forgot", json={"login_id": "acme.files"})
    mail = await _mail_to(rep, "acme.files@example.com")
    token = re.search(r"token=([\w-]+)", mail[0]["body"]).group(1)
    r = await rep.client.post("/api/auth/reset", json={"token": token, "password": "Password1!"})
    assert r.status_code == 200, r.text
    f = await as_user("acme.files")
    assert f.token


# ================================================================ J05
async def test_j05_onboard_company_users_and_approvals(app, as_user):
    rm = await as_user("rm1")
    meta = await rm.ok("get", "/api/config/packages")
    body = {"profile": {"legal_name": "Globex Holdings Inc.", "company_code": "GLOBEX", "ach_company_id": "1999888777"},
            "accounts": [{"account_number": "9123456780", "nickname": "Operating"}, {"account_number": "9123456781", "nickname": "Payroll"}],
            "service_package": "complete", "admin": {"login_id": "globex.admin", "first_name": "Gale", "last_name": "Brook", "email": "gale@globex.example.com"},
            "approval_policies": [{"action_type": "user.create", "approvals_required": 1}, {"action_type": "payment.wire_domestic", "approvals_required": 1}]}
    res = await rm.ok("post", "/api/bank/companies/onboard", json=body)
    cid = res.get("id") or res.get("company_id")
    assert cid
    # the maker cannot approve their own onboarding
    q = await rm.ok("get", "/api/approvals")
    assert not any(i["entity_id"] == cid for i in q["items"])
    # a second bank user approves (relationship manager rm2)
    rm2 = await as_user("rm2")
    q = await rm2.ok("get", "/api/approvals")
    req = next(i for i in q["items"] if i["entity_id"] == cid)
    await rm2.ok("post", f"/api/approvals/{req['id']}/decide", json={"decision": "approve", "comment": "KYC complete"})
    # admin enrolls from the invitation
    mail = await _mail_to(rm2, "gale@globex.example.com")
    token = re.search(r"token=([\w-]+)", mail[0]["body"]).group(1)
    st = await rm2.ok("post", "/api/auth/enroll/start", json={"token": token})
    import pyotp
    await rm2.ok("post", "/api/auth/enroll/complete", json={"token": token, "password": "Globex-pass-2027", "code": pyotp.TOTP(st["totp_secret"]).now()})
    adm = type(rm)(app)
    r = await adm.client.post("/api/auth/login", json={"login_id": "globex.admin", "password": "Globex-pass-2027"})
    r = await adm.client.post("/api/auth/mfa", json={"mfa_token": r.json()["mfa_token"], "code": pyotp.TOTP(st["totp_secret"]).now()})
    assert r.status_code == 200, r.text
    adm.token = r.json()["access_token"]
    # admin adds a maker and an approver; creation requires approval
    for login, role in (("globex.maker", "payment_maker"), ("globex.approver", "payment_approver")):
        await adm.ok("post", "/api/admin/users", json={"login_id": login, "first_name": login.split(".")[1].title(), "last_name": "Globex",
                                                      "email": f"{login}@globex.example.com", "role_codes": [role]})
    # second admin does not exist yet; maker (admin) cannot self-approve
    q = await adm.ok("get", "/api/approvals")
    assert q["total"] == 0
    r = await adm.get("/api/approvals?mine=true&status=pending")
    assert r.json()["total"] == 2
    pending = r.json()["items"][0]
    r = await adm.post(f"/api/approvals/{pending['id']}/decide", json={"decision": "approve"})
    assert r.status_code in (403, 409)
    assert await _audit_has("company.onboard")


async def test_j05_role_change_next_request_and_session_end(app, as_user):
    admin = await as_user("acme.admin")
    rep = await as_user("acme.reporter")
    assert (await rep.get("/api/reporting/balances")).status_code == 200
    users = await admin.ok("get", "/api/admin/users?q=acme.reporter")
    uid = users["items"][0]["id"]
    # remove reporting access -> needs approval by second admin
    res = await admin.ok("patch", f"/api/admin/users/{uid}", json={"role_codes": ["file_transfer_user"], "note": "Move to file team"}) \
        if hasattr(admin, "patch") else None
    if res is None:
        r = await admin.client.patch(f"/api/admin/users/{uid}", json={"role_codes": ["file_transfer_user"], "note": "Move"}, headers=admin._h())
        assert r.status_code < 300, r.text
    admin2 = await as_user("acme.admin2")
    q = await admin2.ok("get", "/api/approvals")
    req = next(i for i in q["items"] if i["action_type"] == "user.change")
    await admin2.ok("post", f"/api/approvals/{req['id']}/decide", json={"decision": "approve"})
    r = await rep.get("/api/reporting/balances")
    assert r.status_code == 401, "removed access ends open sessions"
    await rep.login("acme.reporter")
    r = await rep.get("/api/reporting/balances")
    assert r.status_code == 403, "the change takes effect on the next request"
    # restore the persona for later journeys
    await admin.ok("patch", f"/api/admin/users/{uid}", json={"role_codes": ["reporting_user"], "note": "Back to reporting"})
    q = await admin2.ok("get", "/api/approvals")
    req = next(i for i in q["items"] if i["action_type"] == "user.change")
    await admin2.ok("post", f"/api/approvals/{req['id']}/decide", json={"decision": "approve"})


# ================================================================ J07
async def test_j07_bank_configuration(app, as_user):
    ba = await as_user("bankadmin1")
    ba2 = await as_user("bankadmin2")
    # add a future-dated holiday on a business day
    d = date.today() + timedelta(days=15)  # within the 33-day future-dating limit
    while d.weekday() >= 5:
        d += timedelta(days=1)
    eff = (date.today() + timedelta(days=1)).isoformat()
    res = await ba.ok("post", "/api/config/holidays/changes", json={"op": "create", "values": {"date": d.isoformat(), "name": "Founders Day", "applies_to": "bank"},
                                                                    "effective_from": eff, "note": "New bank holiday"})
    q = await ba2.ok("get", "/api/approvals")
    req = next(i for i in q["items"] if i["action_type"] == "bank.config.change")
    await ba2.ok("post", f"/api/approvals/{req['id']}/decide", json={"decision": "approve"})
    tbl = await ba.ok("get", "/api/config/holidays")
    assert any(r["values"]["name"] == "Founders Day" for r in tbl["scheduled"]), "future change shows as scheduled"
    # make it effective now and check payment date validation uses it
    from app.modules.bank_config.models import HolidayCalendar
    async with sessionmaker()() as s:
        await s.execute(update(HolidayCalendar).where(HolidayCalendar.name == "Founders Day").values(effective_from=utcnow() - timedelta(minutes=1)))
        await s.commit()
    maker = await as_user("acme.maker")
    meta = await maker.ok("get", "/api/payments/meta")
    op = meta["accounts"][0]["id"]
    v = await maker.ok("post", "/api/payments/validate", json={"type": "book", "from_account_id": op, "to_account_id": meta["accounts"][1]["id"],
                                                             "amount_minor": 1000, "value_date": d.isoformat()})
    assert not v["ok"] and "not a business day" in v["field_errors"][0]["message"]
    # roll back to a prior version (delete)
    hist = await ba.ok("get", f"/api/config/holidays/history/{d.isoformat()}")
    rows = hist if isinstance(hist, list) else hist.get("rows", hist.get("history", []))
    assert rows
    await ba.ok("post", "/api/config/holidays/changes", json={"op": "delete", "key": d.isoformat(), "values": {}, "note": "Roll back"})
    q = await ba2.ok("get", "/api/approvals")
    req = next(i for i in q["items"] if i["action_type"] == "bank.config.change")
    await ba2.ok("post", f"/api/approvals/{req['id']}/decide", json={"decision": "approve"})
    v = await maker.ok("post", "/api/payments/validate", json={"type": "book", "from_account_id": op, "to_account_id": meta["accounts"][1]["id"],
                                                             "amount_minor": 1000, "value_date": d.isoformat()})
    assert v["ok"], v
    # blocked dependency: retiring a service used by active companies
    r = await ba.post("/api/config/services/changes", json={"op": "update", "key": "ach", "values": {"code": "ach", "name": "ACH origination", "status": "retired"},
                                                           "note": "Retire"})
    assert r.status_code in (409, 422), r.text
    assert "depend" in r.text.lower() or r.json()["error"].get("dependents")
