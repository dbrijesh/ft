"""Demo activity so every screen has something to show for the super users (acme.super, bank.super) and the regular personas.

Everything a user would do goes through the real API, signed in as the right person, so entitlements, approvals and the audit log
apply exactly as in the app. Only feeds that come from outside TreasuryHub (checks presented by the core system) and limits the bank
sets at onboarding are written through the same service code those feeds use.

    python -m app.seed.demo            # idempotent enough to run once per fresh database; skips steps already done

All data is synthetic.
"""
from __future__ import annotations

import asyncio
import io
from datetime import date, timedelta

import httpx
import pyotp
from sqlalchemy import select

from app.core.config import get_settings
from app.core.db import sessionmaker
from app.seed.generator import PASSWORD, totp_secret

MARK = "demo-v1"


class Api:
    def __init__(self, app, login: str):
        self.login = login
        self.c = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://demo", timeout=120)

    async def sign_in(self) -> "Api":
        pw = get_settings().seed_password or PASSWORD
        r = await self.c.post("/api/auth/login", json={"login_id": self.login, "password": pw})
        r.raise_for_status()
        body = r.json()
        if not body.get("access_token"):
            r = await self.c.post("/api/auth/mfa", json={"mfa_token": body["mfa_token"], "code": pyotp.TOTP(totp_secret(self.login)).now()})
            r.raise_for_status()
            body = r.json()
        self.c.headers.update({"Authorization": "Bearer " + body["access_token"], "X-CSRF-Token": body.get("csrf_token", "")})
        return self

    async def call(self, method: str, url: str, ok_codes=(200, 201), **kw):
        r = await self.c.request(method, url, **kw)
        if r.status_code not in ok_codes:
            raise RuntimeError(f"{self.login} {method} {url} -> {r.status_code}: {r.text[:400]}")
        return r.json() if r.headers.get("content-type", "").startswith("application/json") else r

    async def close(self):
        await self.c.aclose()


async def _done(step: str) -> bool:
    from app.platform.models import AuditEvent
    async with sessionmaker()() as s:
        return bool((await s.execute(select(AuditEvent.id).where(AuditEvent.action == "seed.demo", AuditEvent.summary == f"{MARK}:{step}"))).first())


async def _mark(step: str) -> None:
    from app.platform import audit
    async with sessionmaker()() as s:
        await audit.record(s, "seed.demo", summary=f"{MARK}:{step}")
        await s.commit()


async def _routing() -> str:
    from app.modules.bank_config.models import RoutingDirectory
    async with sessionmaker()() as s:
        return (await s.execute(select(RoutingDirectory).where(RoutingDirectory.fedwire_enabled.is_(True)))).scalars().first().aba


async def _approve_pending(approver: Api, entity_id: str) -> None:
    q = await approver.call("GET", "/api/approvals", params={"page_size": 100})
    for i in q["items"]:
        if i.get("entity_id") == entity_id and i.get("status") == "pending":
            await approver.call("POST", f"/api/approvals/{i['id']}/decide", json={"decision": "approve", "comment": "Checked"})


async def run(app) -> list[str]:
    log: list[str] = []
    users: dict[str, Api] = {}

    async def u(login: str) -> Api:
        if login not in users:
            users[login] = await Api(app, login).sign_in()
        return users[login]

    async def step(name: str, fn):
        if await _done(name):
            log.append(f"{name}: already done")
            return
        try:
            await fn()
            await _mark(name)
            log.append(f"{name}: done")
        except Exception as e:  # noqa: BLE001
            log.append(f"{name}: skipped ({str(e)[:200]})")

    rt = await _routing()

    # ------------------------------------------------------------ client: a mixed payables file, approved, released over the day
    async def payables_file():
        import re
        from app.core.config import REPO_DIR
        from app.core.db import sessionmaker as _sm
        from app.platform.calendar import holiday_set, local_today, next_business_day
        async with _sm()() as hs:
            value_date = next_business_day(local_today(), await holiday_set(hs))
        maker, appr = await u("acme.maker"), await u("acme.approver")
        profiles = (await maker.call("GET", "/api/mapping/profiles", params={"page_size": 50}))["items"]
        pid = next(p["id"] for p in profiles if p["name"] == "Integrated payables (CSV)")
        src = (REPO_DIR / "samples" / "ap_mixed_payables.csv").read_text()
        src = re.sub(r"\d{2}/\d{2}/20\d{2}", value_date.strftime("%m/%d/%Y"), src)
        res = await maker.call("POST", "/api/payments/imports", files={"file": ("ap_mixed_payables.csv", src.encode(), "text/csv")}, data={"profile_id": pid})
        pfid = res["payment_file_id"]
        for _ in range(60):
            pf = await maker.call("GET", f"/api/payments/imports/{pfid}")
            if pf["status"] != "mapping":
                break
            await asyncio.sleep(1)
        await maker.call("POST", f"/api/payments/imports/{pfid}/submit")
        await _approve_pending(appr, pfid)
    await step("payables_file", payables_file)

    # ------------------------------------------------------------ bank and customer: Acme's move from the legacy platform
    async def migration():
        from app.core.config import REPO_DIR
        from app.seed.legacy import shadow_files
        impl, it = await u("impl1"), await u("acme.it")
        comp = (await impl.call("GET", "/api/bank/companies", params={"q": "ACME", "page_size": 10}))["items"][0]
        case = await impl.call("POST", "/api/transition/cases", json={"company_id": comp["id"], "legacy_customer_ref": "LGCY-ACME-01", "wave": "Wave 1",
                                                                     "target_cutover_date": (date.today() + timedelta(days=14)).isoformat()})
        cid = case["id"]
        lp = REPO_DIR / "samples" / "legacy_pairs"
        await impl.call("POST", f"/api/transition/cases/{cid}/import-profile",
                        files={"file": ("legacy_profile_export.csv", (lp / "legacy_profile_export.csv").read_bytes())})
        for p in sorted(lp.glob("AP_*.csv")):
            out = p.with_name(p.stem + ".legacy.ach")
            await impl.call("POST", f"/api/transition/cases/{cid}/pairs", files={"input_file": (p.name, p.read_bytes()), "output_file": (out.name, out.read_bytes())})
        await impl.call("POST", f"/api/transition/cases/{cid}/infer", json={"save": True})
        await it.call("POST", "/api/sdk/heartbeat", json={"sdk_kind": "agent", "version": "1.0.0", "host_label": "ACME-ERP-01", "mode": "dual_send",
                                                          "remote_config_allowed": True, "folders": {"watch": "C:/erp/out"}})
        for name, inp, legacy in shadow_files(10):
            await it.call("POST", "/api/sdk/shadow", files={"file": (f"{name}.csv", inp)}, data={"source": "agent"})
            await impl.call("POST", f"/api/transition/cases/{cid}/artifacts", data={"kind": "legacy_output"}, files={"file": (f"{name}.legacy.ach", legacy)})
    await step("migration", migration)

    # ------------------------------------------------------------ client: templates (one approved, one waiting)
    async def templates():
        maker, appr = await u("acme.maker"), await u("acme.approver")
        meta = await maker.call("GET", "/api/payments/meta")
        op = meta["accounts"][0]["id"]
        t1 = await maker.call("POST", "/api/payments/templates", json={
            "name": "Monthly rent, Harbor Properties", "type": "ach", "locked_fields": ["beneficiary"],
            "fields": {"from_account_id": op, "amount_minor": 450_000, "sec_code": "CCD",
                       "beneficiary": {"name": "Harbor Properties", "account": "7712340001", "routing": rt}}})
        await _approve_pending(appr, t1.get("id"))
        await maker.call("POST", "/api/payments/templates", json={
            "name": "Freight settlement, Tailspin", "type": "wire_domestic", "locked_fields": ["beneficiary"],
            "fields": {"from_account_id": op, "amount_minor": 2_500_000,
                       "beneficiary": {"name": "Tailspin Freight", "account": "4401002004", "routing": rt}}})
    await step("templates", templates)

    # ------------------------------------------------------------ client: payments waiting for approval
    async def payments():
        maker = await u("acme.maker2")
        meta = await maker.call("GET", "/api/payments/meta")
        accts = meta["accounts"]
        types = {t["type"]: t for t in meta["types"]}
        bodies = [
            {"type": "ach", "from_account_id": accts[0]["id"], "amount_minor": 1_284_050, "value_date": types["ach"]["earliest_date"],
             "beneficiary": {"name": "Northwind Supply", "account": "3301004411", "routing": rt}, "purpose": "Invoice NW-2291", "sec_code": "CCD"},
            {"type": "wire_domestic", "from_account_id": accts[0]["id"], "amount_minor": 4_750_000, "value_date": types["wire_domestic"]["earliest_date"],
             "beneficiary": {"name": "Contoso Steel", "account": "5502003300", "routing": rt}, "purpose": "Steel coil deposit"},
            {"type": "book", "from_account_id": accts[0]["id"], "to_account_id": accts[1]["id"], "amount_minor": 25_000_000,
             "value_date": types["book"]["earliest_date"], "purpose": "Fund payroll account"},
        ]
        for i, b in enumerate(bodies):
            await maker.call("POST", "/api/payments", json={**b, "submit": True}, headers={"Idempotency-Key": f"{MARK}-pay-{i}"})
    await step("payments", payments)

    # ------------------------------------------------------------ client: a new user waiting for a second administrator
    async def new_user():
        adm = await u("acme.admin")
        await adm.call("POST", "/api/admin/users", json={"login_id": "acme.analyst", "first_name": "Taylor", "last_name": "Kim",
                                                        "email": "acme.analyst@example.com", "role_codes": ["reporting_user"]})
    await step("new_user", new_user)

    # ------------------------------------------------------------ client: positive pay issues, then checks presented by the core
    async def positive_pay():
        maker, ops = await u("acme.maker"), await u("ops1")
        meta = await maker.call("GET", "/api/payments/meta")
        acct = meta["accounts"][0]["id"]
        today = date.today()
        issues = [("100201", 125_000, "Harbor Properties"), ("100202", 48_250, "City Utilities"), ("100203", 960_000, "Fabrikam Tooling"),
                  ("100204", 12_499, "Office Depot Supplies"), ("100205", 310_000, "Litware Consulting"), ("100206", 75_000, "Blue Yonder Freight")]
        for no, amt, payee in issues:
            await maker.call("POST", "/api/positive-pay/issues", json={"account_id": acct, "check_number": no, "amount_minor": amt,
                                                                      "issue_date": (today - timedelta(days=3)).isoformat(), "payee": payee})
        from app.core.security import decrypt
        from app.platform.models import Account
        async with sessionmaker()() as s:
            number = decrypt((await s.get(Account, acct)).account_number_enc)
        rows = ["account,check,amount,payee", f"{number},100201,1250.00,Harbor Properties", f"{number},100202,482.50,City Utilities",
                f"{number},100203,9800.00,Fabrikam Tooling", f"{number},100299,2200.00,Unknown Payee LLC", f"{number},100205,3100.00,Litware Consulting"]
        await ops.call("POST", "/api/ops/upload", files={"file": ("presentments_demo.csv", io.BytesIO("\n".join(rows).encode()), "text/csv")},
                       data={"kind": "presentment", "reason": "Daily presentment file from the core system"})
    await step("positive_pay", positive_pay)

    # ------------------------------------------------------------ the super user's own work: reports, vault, alerts, files, charts
    async def super_client():
        su = await u("acme.super")
        d1 = await su.call("POST", "/api/reporting/definitions", json={"name": "Prior day balances, all accounts", "report_type": "prior_day_balance", "criteria": {}})
        d2 = await su.call("POST", "/api/reporting/definitions", json={"name": "Debits over 10,000, last 7 days", "report_type": "prior_day_detail",
                                                                     "criteria": {"direction": "debit", "amount_min": 10000,
                                                                                  "date_from": (date.today() - timedelta(days=7)).isoformat(),
                                                                                  "date_to": date.today().isoformat()}})
        for d, fmt in ((d1, "csv"), (d2, "xlsx"), (d1, "pdf")):
            await su.call("POST", f"/api/reporting/definitions/{d['id']}/run", json={"format": fmt})
        meta = await su.call("GET", "/api/payments/meta")
        acct = meta["accounts"][0]["id"]
        await su.call("POST", "/api/settings/subscriptions", json={"alert_code": "balance_below", "channels": ["in_app", "email"], "account_id": acct,
                                                                 "threshold_minor": 500_000_00})
        mbs = await su.call("GET", "/api/sft/mailboxes")
        gen = next(m for m in mbs["mailboxes"] if m["name"] == "General Documents")
        for name, text in (("board_minutes_q4.txt", "Synthetic board minutes for the demo.\n"), ("vendor_list.csv", "vendor,terms\nNorthwind Supply,NET30\n")):
            await su.call("POST", "/api/sft/send", files=[("files", (name, io.BytesIO(text.encode()), "application/octet-stream"))],
                          data={"mailbox_id": gen["id"]})
        for w in ({"tool": "balances_by_account", "args": {"limit": 8}, "chart": "bar", "title": "Available balance, top 8 accounts"},
                  {"tool": "balance_trend", "args": {"days": 30}, "chart": "line", "title": "Total available, last 30 days"},
                  {"tool": "transactions_by_day", "args": {"days": 14}, "chart": "bar", "title": "Credits and debits, last 2 weeks"},
                  {"tool": "payments_summary", "args": {"group_by": "status", "days": 30}, "chart": "table", "title": "Payments by status"},
                  {"tool": "payment_files_status", "args": {"days": 14}, "chart": "table", "title": "Payment files"},
                  {"tool": "acknowledgements", "args": {"days": 7}, "chart": "bar", "title": "Acknowledgements by processor"}):
            await su.call("POST", "/api/assistant/dashboard", json=w)
    await step("super_client", super_client)

    async def api_client():
        it = await u("acme.it")
        await it.call("POST", "/api/settings/api-clients", json={"name": "ERP agent (ACME-ERP-01)", "scopes": [
            "ip.file.upload", "ip.file.view", "ip.ack.view", "mapping.profile.view", "settings.sdk.manage"]})
    await step("api_client", api_client)

    async def super_api_client():
        su = await u("acme.super")
        await su.call("POST", "/api/settings/api-clients", json={"name": "Treasury reporting feed", "scopes": [
            "ip.file.view", "ip.ack.view", "mapping.profile.view"]})
    await step("super_api_client", super_api_client)

    # ------------------------------------------------------------ bank: change requests and an onboarding waiting for approval
    async def bank_side():
        ba, rm, bs = await u("bankadmin1"), await u("rm1"), await u("bank.super")
        d = date(date.today().year + 1, 3, 17)
        await ba.call("POST", "/api/config/holidays/changes", json={"op": "create", "values": {"date": d.isoformat(), "name": "Founders Day",
                                                                                            "applies_to": "bank"}, "note": "Bank holiday agreed by the board"})
        await rm.call("POST", "/api/bank/companies/onboard", json={
            "profile": {"legal_name": "Tailwind Traders Ltd.", "company_code": "TAILWIND", "ach_company_id": "1987654321"},
            "accounts": [{"account_number": "9200000001", "nickname": "Operating"}, {"account_number": "9200000002", "nickname": "Payroll"}],
            "service_package": "complete", "admin": {"login_id": "tailwind.admin", "first_name": "Rowan", "last_name": "Ellis",
                                                     "email": "tailwind.admin@example.com"},
            "approval_policies": [{"action_type": "payment.wire_domestic", "approvals_required": 1}]})
        for w in ({"tool": "outbound_by_processor", "args": {"days": 7}, "chart": "bar", "title": "Outbound files by processor"},
                  {"tool": "acknowledgements", "args": {"days": 7}, "chart": "bar", "title": "Acknowledgements by processor"},
                  {"tool": "migration_status", "args": {}, "chart": "bar", "title": "Migrations by stage"}):
            await bs.call("POST", "/api/assistant/dashboard", json=w)
    await step("bank_side", bank_side)

    # ------------------------------------------------------------ limits the bank sets per account at onboarding
    async def account_limits():
        from app.platform import audit
        from app.platform.models import Account, Company, LimitRule
        async with sessionmaker()() as s:
            acme = (await s.execute(select(Company).where(Company.company_code == "ACME"))).scalars().one()
            accts = (await s.execute(select(Account).where(Account.company_id == acme.id).order_by(Account.nickname).limit(3))).scalars().all()
            for a, (svc, txn, day) in zip(accts, (("wire", 500_000_00, 2_000_000_00), ("ach", 250_000_00, 1_000_000_00), ("wire", 100_000_00, 300_000_00))):
                s.add(LimitRule(scope="account", scope_id=a.id, service=svc, per_txn=txn, per_day=day))
                await audit.record(s, "limit.set", entity_type="account", entity_id=a.id, company_id=acme.id,
                                   summary=f"Account limit for {svc} on {a.nickname} {a.account_mask}")
            await s.commit()
    await step("account_limits", account_limits)

    for a in users.values():
        await a.close()
    return log


async def _main() -> None:
    from app.main import create_app
    from app.seed.superusers import ensure_superusers
    async with sessionmaker()() as s:
        await ensure_superusers(s)
        await s.commit()
    for line in await run(create_app()):
        print(line)


if __name__ == "__main__":
    asyncio.run(_main())
