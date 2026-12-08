"""Synthetic data generator (spec 0, 12). Nothing here is real: routing numbers start with 5 (unassigned range)
with valid check digits, BICs use a ZZ bank prefix, IBANs are synthetic with valid checksums, names are invented.

Modes: "small" (tests, fast) and "full" (20 companies, 200 users, 1,000 accounts, 50k transactions, 5k payments).
Every persona logs in with password "Password1!" and a deterministic TOTP secret (GET /api/dev/totp/{login_id} in dev).
"""
from __future__ import annotations

import base64
import hashlib
import random
import uuid
from datetime import date, datetime, timedelta

from sqlalchemy import func, select

from app.core.config import get_settings
from app.core.context import job_context
from app.core.db import sessionmaker, utcnow
from app.core.security import encrypt, hash_password, mask
from app.formats.iso20022 import iban_checksum
from app.formats.nacha import aba_check_digit
from app.modules.bank_config import models as BC
from app.modules.mapping.models import DeliveryRoute, MappingLookupTable, SftMailbox
from app.modules.payments.models import Beneficiary, Payment
from app.modules.reporting.models import BalanceSnapshot, Transaction, TransactionGroup
from app.platform import audit, catalog
from app.platform.models import (Account, AlertDefinition, ApprovalPolicy, Bank, Company, CompanyAccountService, CompanyService, LimitRule,
                                 MfaDevice, Role, RolePermission, User, UserRole)

PASSWORD = "Password1!"
EPOCH = datetime(2020, 1, 1)
BANK_NAME = "Evergreen Commercial Bank"


def totp_secret(login_id: str) -> str:
    return base64.b32encode(hashlib.sha256(("th-totp:" + login_id).encode()).digest()[:20]).decode()


def aba(first8: str) -> str:
    return first8 + aba_check_digit(first8)


def synthetic_aba(rnd: random.Random) -> str:
    return aba("5" + "".join(str(rnd.randint(0, 9)) for _ in range(7)))


def synthetic_iban(country: str, rnd: random.Random) -> str:
    bban = "ZZBK" + "".join(str(rnd.randint(0, 9)) for _ in range(14))
    return f"{country}{iban_checksum(country, bban)}{bban}"


def acct_number(rnd: random.Random) -> str:
    return "9" + "".join(str(rnd.randint(0, 9)) for _ in range(9))


def _row(**kw) -> dict:
    now = utcnow()
    return {"id": str(uuid.uuid4()), "created_at": now, "updated_at": now, "version": 1, "created_by": None, "updated_by": None, **kw}


def V(model, config_key: str, **kw):
    return model(config_key=config_key, effective_from=EPOCH, change_note="Initial load", **kw)


US_HOLIDAYS = {
    2026: [("2026-01-01", "New Year's Day"), ("2026-01-19", "Martin Luther King Jr. Day"), ("2026-02-16", "Washington's Birthday"),
           ("2026-05-25", "Memorial Day"), ("2026-06-19", "Juneteenth"), ("2026-07-03", "Independence Day (observed)"),
           ("2026-09-07", "Labor Day"), ("2026-10-12", "Columbus Day"), ("2026-11-11", "Veterans Day"), ("2026-11-26", "Thanksgiving Day"),
           ("2026-12-25", "Christmas Day")],
    2027: [("2027-01-01", "New Year's Day"), ("2027-01-18", "Martin Luther King Jr. Day"), ("2027-02-15", "Washington's Birthday"),
           ("2027-05-31", "Memorial Day"), ("2027-06-18", "Juneteenth (observed)"), ("2027-07-05", "Independence Day (observed)"),
           ("2027-09-06", "Labor Day"), ("2027-10-11", "Columbus Day"), ("2027-11-11", "Veterans Day"), ("2027-11-25", "Thanksgiving Day"),
           ("2027-12-24", "Christmas Day (observed)")],
}
BAI_CODES = [("010", "Opening ledger", "status", "summary"), ("015", "Closing ledger", "status", "summary"),
             ("045", "Closing available", "status", "summary"), ("060", "Current available", "status", "summary"),
             ("901", "Collected balance (bank-defined)", "status", "summary"),
             ("165", "Preauthorized ACH credit", "credit", "detail"), ("175", "Check deposit", "credit", "detail"),
             ("195", "Incoming wire transfer", "credit", "detail"), ("275", "Book transfer credit", "credit", "detail"),
             ("301", "Commercial deposit", "credit", "detail"), ("399", "Miscellaneous credit", "credit", "detail"),
             ("455", "Preauthorized ACH debit", "debit", "detail"), ("475", "Check paid", "debit", "detail"),
             ("495", "Outgoing wire transfer", "debit", "detail"), ("555", "Deposited item returned", "debit", "detail"),
             ("699", "Miscellaneous debit", "debit", "detail")]
ALERTS = [
    ("balance_below", "Balance below threshold", "balance", "Available balance on {account} is {balance}, below {threshold}.", ["in_app", "email", "sms"], True),
    ("balance_above", "Balance above threshold", "balance", "Available balance on {account} is {balance}, above {threshold}.", ["in_app", "email", "sms"], True),
    ("payment_failed", "Payment failed", "payment", "Payment {reference} failed: {reason}", ["in_app", "email", "sms"], False),
    ("payment_returned", "Payment returned", "payment", "Payment {reference} was returned: {reason}", ["in_app", "email", "sms"], False),
    ("file_failed", "File failed", "file", "File {file} needs attention: {reason}", ["in_app", "email"], False),
    ("file_received", "New file from the bank", "file", "{file} is waiting in {mailbox}.", ["in_app", "email"], False),
    ("pp_exception", "Positive pay exception", "positivepay", "Check {check}: {reason}. Decide before the deadline.", ["in_app", "email", "sms"], False),
    ("report_failed", "Scheduled report failed", "report", "Scheduled report {report} failed: {reason}", ["in_app", "email"], False),
]
COMPANY_NAMES = ["Acme Manufacturing", "Northwind Traders", "Contoso Logistics", "Fabrikam Foods", "Tailspin Aerospace", "Litware Systems",
                 "Proseware Health", "Wingtip Toys", "Adventure Outfitters", "Blue Yonder Freight", "Coho Vineyard", "Alpine Ski House",
                 "Lucerne Publishing", "Margie's Travel", "Trey Research", "Woodgrove Retail", "Humongous Insurance Agency", "Fourth Coffee",
                 "Graphic Design Studio", "Southridge Video"]
FIRST = ["Alex", "Jordan", "Sam", "Taylor", "Morgan", "Casey", "Riley", "Jamie", "Avery", "Quinn", "Drew", "Reese", "Rowan", "Kai", "Skyler",
         "Harper", "Emerson", "Finley", "Hayden", "Parker"]
LAST = ["Rivera", "Chen", "Okafor", "Novak", "Haddad", "Larsen", "Moreau", "Patel", "Silva", "Kowalski", "Tanaka", "Brennan", "Duarte",
        "Fischer", "Ibarra", "Jansen", "Kaur", "Lindqvist", "Mensah", "Ortiz"]
VENDORS = ["Northwind Supply", "Contoso Parts", "Fabrikam Packaging", "Tailspin Freight", "Litware Office", "Proseware Labs", "Wingtip Media",
           "Blue Yonder Shipping", "Coho Materials", "Alpine Services", "Trey Consulting", "Woodgrove Utilities"]


async def seed_if_empty(mode: str | None = None) -> bool:
    async with sessionmaker()() as s:
        if (await s.execute(select(func.count()).select_from(Bank))).scalar_one():
            return False
    await seed(mode or ("small" if get_settings().env == "test" else "full"))
    return True


async def seed(mode: str = "small", seed_value: int = 42) -> dict:
    rnd = random.Random(seed_value)
    pw = hash_password(get_settings().seed_password or PASSWORD)
    counts: dict = {}
    with job_context("seed"):
        async with sessionmaker()() as s:
            # ---------------------------------------------------- bank + configuration
            bank_aba = aba("50000000")
            bank = Bank(name=BANK_NAME, short_name="Evergreen", routing_number=bank_aba, immediate_origin=" " + bank_aba,
                        immediate_destination=aba("50999999"), bic="ZZEVUS33XXX")
            s.add(bank)
            routing_rows = [("50000000", "Evergreen Commercial Bank", "Portland", "OR", True, True, True, True)]
            names = ["Synthetic Savings Bank", "Placeholder Trust Co", "Example National Bank", "Sample Community Bank", "Fictional Federal Credit Union",
                     "Mock Mutual Bank", "Imaginary State Bank", "Demo Valley Bank", "Testing Bancorp", "Model City Bank"]
            for i, nm in enumerate(names):
                routing_rows.append((f"5{i + 1:02d}00000", nm, rnd.choice(["Austin", "Denver", "Boston", "Omaha", "Tampa"]),
                                     rnd.choice(["TX", "CO", "MA", "NE", "FL"]), i != 3, True, i % 2 == 0, i % 3 == 0))
            routing_rows.append(("59900000", "No Wire Savings Bank", "Reno", "NV", False, True, False, False))
            for first8, nm, city, st, fw, ach, rtp, fednow in routing_rows:
                a = aba(first8)
                s.add(V(BC.RoutingDirectory, a, aba=a, bank_name=nm, city=city, state=st, fedwire_enabled=fw, ach_enabled=ach, rtp_enabled=rtp,
                        fednow_enabled=fednow))
            counts["routing"] = len(routing_rows)
            for bic, nm, ctry in [("ZZDEDEFFXXX", "Synthetische Bank AG", "DE"), ("ZZGBGB2LXXX", "Example Bank plc", "GB"), ("ZZFRFRPPXXX", "Banque Fictive SA", "FR"),
                                  ("ZZNLNL2AXXX", "Voorbeeld Bank NV", "NL"), ("ZZESESMMXXX", "Banco Ejemplo SA", "ES"), ("ZZCHCHZZXXX", "Musterbank AG", "CH"),
                                  ("ZZJPJPJTXXX", "Sample Bank KK", "JP"), ("ZZEVUS33XXX", BANK_NAME, "US")]:
                s.add(V(BC.BicDirectory, bic, bic=bic, bank_name=nm, country=ctry))
            segs = [("corporate", "Corporate banking"), ("commercial", "Commercial banking"), ("business", "Business banking"), ("public", "Public sector")]
            for code, nm in segs:
                s.add(V(BC.MarketSegment, code, code=code, name=nm))
            for code, nm in catalog.SERVICES.items():
                s.add(V(BC.Service, code, code=code, name=nm, description=nm))
            packages = {"essentials": ("Essentials", ["reporting", "ach", "book", "sft", "ip"]),
                        "complete": ("Complete treasury", list(catalog.SERVICES.keys())),
                        "reporting_only": ("Reporting only", ["reporting", "sft"])}
            for code, (nm, svcs) in packages.items():
                s.add(V(BC.ServicePackage, code, code=code, name=nm, service_codes=svcs))
            for code, nm, flags in [("DDA", "Demand deposit (checking)", {"ach_credit": True, "ach_debit": True, "wires": True, "transfer_credit": True, "transfer_debit": True}),
                                    ("SAV", "Savings", {"ach_credit": True, "ach_debit": False, "wires": False, "transfer_credit": True, "transfer_debit": True}),
                                    ("MMA", "Money market", {"ach_credit": True, "ach_debit": False, "wires": True, "transfer_credit": True, "transfer_debit": True}),
                                    ("ZBA", "Zero balance account", {"ach_credit": True, "ach_debit": True, "wires": True, "transfer_credit": True, "transfer_debit": True})]:
                s.add(V(BC.AccountType, code, code=code, name=nm, permission_flags_json=flags))
            for code, desc, cat, lvl in BAI_CODES:
                s.add(V(BC.BaiTypeCode, code, code=code, description=desc, category=cat, level=lvl))
            for yr in US_HOLIDAYS.values():
                for d, nm in yr:
                    s.add(V(BC.HolidayCalendar, d, date=date.fromisoformat(d), name=nm, applies_to="fed"))
            for svc, t in [("ach", "16:30"), ("wire", "17:00"), ("instant", "23:59"), ("book", "20:00"), ("check", "15:00"), ("card", "18:00"),
                           ("positivepay", "15:00")]:
                s.add(V(BC.CutoffTime, svc, service=svc, time=t, timezone="America/New_York"))
            for code, nm in [("in_app", "In-app"), ("email", "Email"), ("sms", "SMS"), ("file_vault", "File vault"), ("sft", "Secure file transfer"),
                             ("webhook", "Webhook")]:
                s.add(V(BC.DeliveryChannel, code, code=code, name=nm, enabled=True))
            settings = {"instant_network_limit_minor": 50_000_000, "new_payee_wire_threshold_minor": 1_000_000, "positive_pay_stale_days": 180,
                        "payee_match_threshold": 85, "approval_expiry_business_days": 5, "session_idle_minutes": 15,
                        "positive_pay_layout": None, "check_print_layout": None}
            for k, v in settings.items():
                if v is not None:
                    s.add(V(BC.BankSetting, k, key=k, value_json={"value": v}, description=k.replace("_", " ").capitalize()))
            from app.seed import payables as seed_payables
            seed_payables.seed_config(s, V)
            for kind, days in [("upload", 90), ("report", 30), ("output", 365), ("statement", 400), ("bai", 400)]:
                s.add(V(BC.FileVaultSetting, kind, file_kind=kind, retention_days=days, quota_mb=500))
            for code, nm, et, tpl, ch, thr in ALERTS:
                s.add(AlertDefinition(code=code, name=nm, event_type=et, template=tpl, allowed_channels=ch, supports_threshold=thr, realm="client"))
            # ---------------------------------------------------- roles
            roles: dict[str, Role] = {}
            for realm, defs in (("client", catalog.CLIENT_ROLES), ("bank", catalog.BANK_ROLES)):
                for code, d in defs.items():
                    r = Role(realm=realm, company_id=None, code=code, name=d["name"], description=d["name"])
                    s.add(r)
                    await s.flush()
                    roles[code] = r
                    for p in d["perms"]:
                        s.add(RolePermission(role_id=r.id, permission=p))
            # bank default approval policies
            s.add(ApprovalPolicy(company_id=None, action_type="company.onboard", approvals_required=1))
            s.add(ApprovalPolicy(company_id=None, action_type="bank.config.change", approvals_required=1))
            s.add(ApprovalPolicy(company_id=None, action_type="mapping.publish.bank", approvals_required=1))
            # delivery routes
            for name, target, path in [("ACH operator (folder)", "nacha", "outbound/ach"), ("Wire system (folder)", "iso20022.pacs008", "outbound/wires"),
                                       ("pain.001 gateway (folder)", "iso20022.pain001", "outbound/pain001"),
                                       ("Positive pay (folder)", "positivepay.issue", "outbound/positivepay"),
                                       ("Check printer (folder)", "checkprint", "outbound/checkprint"),
                                       ("Payment hub (folder)", "canonical_payment", "outbound/canonical"),
                                       ("Documents (folder)", "canonical_document", "outbound/documents"), ("BAI2 (folder)", "bai2", "outbound/bai2")]:
                s.add(DeliveryRoute(name=name, target_format=target, adapter="folder_drop", config_json={"path": path}))
            s.add(MappingLookupTable(company_id=None, name="method_codes", rows_json=[
                {"key": "ACH", "value": "ach"}, {"key": "CHK", "value": "check"}, {"key": "CHECK", "value": "check"}, {"key": "WIRE", "value": "wire_domestic"},
                {"key": "IWIRE", "value": "wire_intl"}, {"key": "RTP", "value": "instant"}, {"key": "BOOK", "value": "book"}, {"key": "01", "value": "ach"},
                {"key": "02", "value": "check"}, {"key": "03", "value": "wire_domestic"}, {"key": "VISA", "value": "card"}, {"key": "BORA", "value": "card"}], history_json=[]))
            # hardware tokens pool
            for i in range(10):
                s.add(MfaDevice(type="hardware", serial=f"HT{100200 + i}", status="unassigned"))
            await s.flush()

            # ---------------------------------------------------- bank users
            def mk_user(realm, login, first, last, company_id=None, role_codes=(), status="active", phone=None):
                u = User(realm=realm, company_id=company_id, login_id=login, password_hash=pw, totp_secret_enc=encrypt(totp_secret(login)),
                         first_name=first, last_name=last, email=f"{login}@example.com", phone=phone, status=status,
                         preferences_json={}, field_meta_json={})
                s.add(u)
                return u, list(role_codes)

            pending_roles: list[tuple[User, list[str]]] = []
            for login, first, last, rc in [("rm1", "Robin", "Marsh", ["relationship_manager"]), ("rm2", "Dana", "Whitfield", ["relationship_manager"]),
                                           ("ops1", "Olive", "Park", ["ops_analyst"]), ("ops2", "Omar", "Prince", ["ops_analyst"]),
                                           ("bankadmin1", "Bailey", "Adams", ["bank_admin"]), ("bankadmin2", "Blair", "Ashford", ["bank_admin"]),
                                           ("secofficer1", "Sasha", "Ortega", ["security_officer"]), ("auditor1", "Aubrey", "Ito", ["auditor"]),
                                           ("impl1", "Indra", "Lowe", ["implementation_specialist"]), ("impl2", "Ira", "Lambert", ["implementation_specialist"])]:
                pending_roles.append(mk_user("bank", login, first, last, role_codes=rc))
            await s.flush()
            rm1 = pending_roles[0][0]

            # ---------------------------------------------------- companies
            n_comp = 20 if mode == "full" else 3
            accts_per = 50 if mode == "full" else 4
            users_per = 9 if mode == "full" else 0
            all_accounts: list[tuple[Account, str]] = []
            companies = []
            for ci in range(n_comp):
                name = COMPANY_NAMES[ci]
                code = "ACME" if ci == 0 else ("".join(w[0] for w in name.split())[:3].upper() + f"{ci:02d}")
                comp = Company(legal_name=name + (" Inc." if ci % 2 == 0 else " LLC"), display_name=name, company_code=code,
                               tax_id_mask=f"••-•••{rnd.randint(1000, 9999)}", ach_company_id=f"1{rnd.randint(100000000, 999999999)}",
                               market_segment_id=segs[ci % len(segs)][0], status="active", onboarding_date=date(2024, 1, 1) + timedelta(days=ci * 17),
                               relationship_manager_id=rm1.id if ci % 2 == 0 else pending_roles[1][0].id,
                               contacts_json={"primary": {"name": f"{FIRST[ci]} {LAST[ci]}", "email": f"treasury@{code.lower()}.example.com",
                                                          "phone": f"+1555010{ci:04d}"}},
                               settings_json={"pp_default_decision": "return", "same_day_ach": ci == 0, "recurring_auto_submit": False},
                               service_package_id="complete" if ci % 3 != 2 else "essentials")
                s.add(comp)
                await s.flush()
                companies.append(comp)
                await seed_payables.seed_company(s, comp, ci, rnd, VENDORS)
                svcs = packages[comp.service_package_id][1]
                for sc in svcs:
                    s.add(CompanyService(company_id=comp.id, service_code=sc, enabled=True, settings_json={}, effective_from=date(2024, 1, 1)))
                nick = ["Operating", "Payroll", "Collections", "Reserve", "Disbursement", "Tax", "Escrow", "Sweep"]
                for ai in range(accts_per):
                    num = acct_number(rnd)
                    typ = "DDA" if ai % 4 != 3 else rnd.choice(["SAV", "MMA"])
                    cur = "USD" if (ai % 10 != 9) else "EUR"
                    acc = Account(company_id=comp.id, account_number_enc=encrypt(num), account_mask=mask(num), routing_number=bank_aba,
                                  account_type_code=typ, currency=cur, nickname=nick[ai % len(nick)] + (f" {ai // len(nick) + 1}" if ai >= len(nick) else ""),
                                  status="active")
                    s.add(acc)
                    await s.flush()
                    all_accounts.append((acc, num))
                    for sc in svcs:
                        flags = {"credit": True, "debit": typ == "DDA"}
                        s.add(CompanyAccountService(company_id=comp.id, account_id=acc.id, service_code=sc, flags_json=flags))
                # policies: every payment needs one approver; wires over $1M need two; imports, templates, users, publishing need one
                for t in catalog.PAYMENT_TYPES:
                    if t != "book":
                        s.add(ApprovalPolicy(company_id=comp.id, action_type=f"payment.{t}", approvals_required=1))
                s.add(ApprovalPolicy(company_id=comp.id, action_type="payment.book", condition_json={"min_amount": 25_000_000}, approvals_required=1))
                s.add(ApprovalPolicy(company_id=comp.id, action_type="payment.wire_domestic", condition_json={"min_amount": 100_000_000}, approvals_required=2))
                s.add(ApprovalPolicy(company_id=comp.id, action_type="payment.wire_intl", condition_json={"min_amount": 100_000_000}, approvals_required=2))
                for a in ("payment.import", "template.change", "user.create", "user.change", "mapping.publish"):
                    s.add(ApprovalPolicy(company_id=comp.id, action_type=a, approvals_required=1))
                for svc, per_txn, per_day in [("ach", 500_000_000, 2_000_000_000), ("wire", 1_000_000_000, 5_000_000_000), ("instant", 50_000_000, 200_000_000),
                                              ("book", 2_000_000_000, None), ("check", 100_000_000, None), ("card", 10_000_000, 50_000_000)]:
                    s.add(LimitRule(scope="company", scope_id=comp.id, service=svc, per_txn=per_txn, per_day=per_day))
                for mb in [("inbound", "ACH Origination", ["txt", "ach", "csv", "xlsx", "json"], 50, "ach"),
                           ("inbound", "Payments", ["csv", "xlsx", "json", "xml", "txt"], 100, "payments"),
                           ("inbound", "Positive Pay Issues", ["csv", "txt", "xlsx"], 20, "positivepay"),
                           ("inbound", "General Documents", ["pdf", "csv", "txt", "xlsx", "docx", "xml", "json"], 50, "general"),
                           ("outbound", "Statements", [], 50, "general"), ("outbound", "Reports", [], 50, "general"),
                           ("outbound", "ACH Returns", [], 50, "general")]:
                    s.add(SftMailbox(company_id=comp.id, direction=mb[0], name=mb[1], allowed_file_types=mb[2], max_size_mb=mb[3], purpose=mb[4]))
                comp_accts = [a for a, _ in all_accounts if a.company_id == comp.id]
                s.add(TransactionGroup(company_id=comp.id, name="All operating (USD)", kind="bank_group", account_ids=[],
                                       rule_json={"account_type": "DDA", "currency": "USD"}))
                s.add(TransactionGroup(company_id=comp.id, name="Treasury core", kind="company_group", account_ids=[a.id for a in comp_accts[:3]]))
                # client users
                if ci == 0:
                    for login, first, last, rc in [("acme.admin", "Avery", "Stone", ["client_admin"]), ("acme.admin2", "Jordan", "Blake", ["client_admin"]),
                                                   ("acme.maker", "Morgan", "Reyes", ["payment_maker"]), ("acme.maker2", "Casey", "Nguyen", ["payment_maker"]),
                                                   ("acme.approver", "Pat", "Lowe", ["payment_approver"]), ("acme.approver2", "Quinn", "Hart", ["payment_approver"]),
                                                   ("acme.reporter", "Riley", "Shaw", ["reporting_user"]),
                                                   ("acme.files", "Frankie", "Cole", ["file_transfer_user"]),
                                                   ("acme.it", "Ellis", "Hart", ["client_it_integrator"])]:
                        pending_roles.append(mk_user("client", login, first, last, comp.id, rc, phone="+15550100" + str(len(pending_roles)).zfill(3)))
                else:
                    plan = ["client_admin", "payment_maker", "payment_approver", "payment_approver", "reporting_user", "file_transfer_user",
                            "payment_maker", "reporting_user", "reporting_user", "reporting_user"]
                    for ui in range(users_per + 1):
                        first, last = FIRST[(ci + ui) % len(FIRST)], LAST[(ci * 3 + ui) % len(LAST)]
                        pending_roles.append(mk_user("client", f"{code.lower()}.{first.lower()}{ui}", first, last, comp.id, [plan[ui % len(plan)]]))
                await s.flush()
            for u, rc in pending_roles:
                for code in rc:
                    s.add(UserRole(user_id=u.id, role_id=roles[code].id))
            await s.flush()
            users = {u.login_id: u for u, _ in pending_roles}
            acme = companies[0]
            s.add(LimitRule(scope="user", scope_id=users["acme.maker"].id, service="wire", per_txn=250_000_000, per_day=1_000_000_000))
            counts.update(companies=len(companies), users=len(pending_roles), accounts=len(all_accounts))

            # beneficiaries for every company
            ben_rows = []
            for comp in companies:
                for vi, v in enumerate(VENDORS[: (12 if mode == "full" or comp.id == acme.id else 4)]):
                    r = routing_rows[1 + vi % (len(routing_rows) - 2)]
                    acct = "".join(str(rnd.randint(0, 9)) for _ in range(10))
                    ben_rows.append(_row(company_id=comp.id, name=v, account_enc=encrypt(acct), account_mask=mask(acct), routing_or_bic=aba(r[0]),
                                         iban_enc=None, bank_name=r[1], address_json={"line1": f"{100 + vi} Market Street", "city": r[2], "state": r[3],
                                                                                    "postal": f"{rnd.randint(10000, 99999)}", "country": "US"},
                                         country="US", verified_status="verified", first_paid_at=utcnow() - timedelta(days=90)))
                iban = synthetic_iban("DE", rnd)
                ben_rows.append(_row(company_id=comp.id, name="Synthetische Lieferant GmbH", account_enc=encrypt(iban), account_mask=mask(iban),
                                     routing_or_bic="ZZDEDEFFXXX", iban_enc=encrypt(iban), bank_name="Synthetische Bank AG",
                                     address_json={"line1": "Musterstrasse 1", "city": "Frankfurt", "postal": "60311", "country": "DE"},
                                     country="DE", verified_status="verified", first_paid_at=utcnow() - timedelta(days=60)))
            await s.execute(Beneficiary.__table__.insert(), ben_rows)
            counts["beneficiaries"] = len(ben_rows)

            # ---------------------------------------------------- balances and transactions (history)
            from app.platform.calendar import holiday_set, local_today, prev_business_day
            await s.flush()
            hol = {date.fromisoformat(d) for yr in US_HOLIDAYS.values() for d, _ in yr}
            days = []
            d = prev_business_day(local_today(), hol)
            n_days = 30 if mode == "full" else 10
            while len(days) < n_days:
                days.append(d)
                d = prev_business_day(d, hol)
            days.reverse()
            target_tx = 50_000 if mode == "full" else 400
            per_acct_day = max(1, target_tx // max(1, len(all_accounts) * len(days)))
            bal_rows, tx_rows = [], []
            for acc, _num in all_accounts:
                ledger = rnd.randint(100_000_00, 8_000_000_00)
                for day in days:
                    opening = ledger
                    k = per_acct_day + (1 if rnd.random() < 0.7 else 0)
                    for t in range(k):
                        credit = rnd.random() < 0.55
                        code = rnd.choice(["165", "175", "195", "301"]) if credit else rnd.choice(["455", "475", "495"])
                        amt = rnd.randint(50_00, 120_000_00)
                        ledger += amt if credit else -amt
                        desc = {"165": "ACH CREDIT", "175": "CHECK DEPOSIT", "195": "INCOMING WIRE", "301": "DEPOSIT", "455": "ACH DEBIT",
                                "475": "CHECK PAID", "495": "OUTGOING WIRE"}[code]
                        tx_rows.append(_row(account_id=acc.id, posting_date=day, value_date=day, bai_type_code=code, amount=amt,
                                            direction="credit" if credit else "debit", bank_ref=f"B{day:%y%m%d}{rnd.randint(100000, 999999)}",
                                            customer_ref=str(rnd.randint(1000, 99999)) if code == "475" else "",
                                            description=f"{desc} {rnd.choice(VENDORS).upper()}", intraday=False, source_file_id=None))
                    flt = rnd.randint(0, 50_000_00)
                    for typ, amt in (("opening", opening), ("closing", ledger), ("ledger", ledger), ("available", ledger - flt), ("collected", ledger - flt // 2)):
                        bal_rows.append(_row(account_id=acc.id, as_of_date=day, type=typ, amount=amt, intraday=False, source_file_id=None))
                if len(tx_rows) > 20_000:
                    await s.execute(Transaction.__table__.insert(), tx_rows)
                    counts["transactions"] = counts.get("transactions", 0) + len(tx_rows)
                    tx_rows = []
                if len(bal_rows) > 20_000:
                    await s.execute(BalanceSnapshot.__table__.insert(), bal_rows)
                    bal_rows = []
            if tx_rows:
                await s.execute(Transaction.__table__.insert(), tx_rows)
                counts["transactions"] = counts.get("transactions", 0) + len(tx_rows)
            if bal_rows:
                await s.execute(BalanceSnapshot.__table__.insert(), bal_rows)

            # ---------------------------------------------------- historical payments (completed)
            n_pay = 5_000 if mode == "full" else 60
            makers = {c.id: [u for u, rc in pending_roles if u.company_id == c.id and "payment_maker" in rc] for c in companies}
            accts_by_comp: dict[str, list[Account]] = {}
            for a, _ in all_accounts:
                if a.currency == "USD" and a.account_type_code == "DDA":
                    accts_by_comp.setdefault(a.company_id, []).append(a)
            pay_rows = []
            for i in range(n_pay):
                comp = companies[i % len(companies)]
                if not accts_by_comp.get(comp.id):
                    continue
                t = rnd.choice(["ach", "ach", "ach", "wire_domestic", "book", "check", "wire_intl"])
                vd = days[rnd.randrange(len(days))]
                v = rnd.choice(VENDORS)
                maker = (makers.get(comp.id) or [None])[0]
                det = {"sec_code": "CCD", "company_entry_description": "PAYMENT"} if t == "ach" else ({"charges": "SHA"} if t.startswith("wire") else {})
                if t == "check":
                    det = {"check_number": str(10000 + i)}
                pay_rows.append(_row(company_id=comp.id, reference=f"H{vd:%y%m%d}{i:06d}", type=t, status="completed",
                                     from_account_id=accts_by_comp[comp.id][0].id, to_account_id=accts_by_comp[comp.id][-1].id if t == "book" else None,
                                     amount=rnd.randint(100_00, 250_000_00), currency="USD", value_date=vd, beneficiary_id=None,
                                     beneficiary_json={"name": v if t != "wire_intl" else "Synthetische Lieferant GmbH", "account_mask": "••••" + str(rnd.randint(1000, 9999)),
                                                       "routing": aba(routing_rows[1][0]) if t in ("ach", "wire_domestic") else None,
                                                       "bic": "ZZDEDEFFXXX" if t == "wire_intl" else None},
                                     details_json=det, purpose="", ack_status="accepted", anomaly_flags=[], submitted_by=maker.id if maker else None,
                                     created_by=maker.id if maker else None, duplicate_acknowledged=False))
            for k in range(0, len(pay_rows), 2000):
                await s.execute(Payment.__table__.insert(), pay_rows[k:k + 2000])
            counts["payments"] = len(pay_rows)
            from app.seed.samples import load_profiles
            counts["profiles"] = len(await load_profiles(s))
            if mode == "full":
                from app.seed.superusers import ensure_superusers
                counts["superusers"] = len(await ensure_superusers(s))
            await audit.record(s, "seed.load", summary=f"Synthetic data loaded ({mode})", after=counts)
            await s.commit()
    return counts


if __name__ == "__main__":
    import asyncio
    import sys

    from app.core.db import create_all

    async def main():
        await create_all()
        mode = sys.argv[1] if len(sys.argv) > 1 else "full"
        if not await seed_if_empty(mode):
            print("Database already has data; run reset first.")
        else:
            print(f"Seeded ({mode}).")
    asyncio.run(main())
