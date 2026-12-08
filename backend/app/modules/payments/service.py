"""Payments service (spec 8): validation, creation, approval, templates, beneficiaries, imports, release, returns."""
from __future__ import annotations

import random
import re
import string
from datetime import date, datetime, timedelta

from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import utcnow
from app.core.errors import Conflict, Forbidden, NotFound, ValidationFailed
from app.core.security import decrypt, encrypt, mask
from app.formats import iso20022, registry
from app.formats.nacha import aba_valid
from app.modules.bank_config.models import RoutingDirectory
from app.modules.bank_config.service import get_setting, service_in_maintenance
from app.modules.payments import state
from app.modules.payments.models import (AchBatch, AchEntry, Beneficiary, CompanyMap, Payment, PaymentEvent, PaymentFile,
                                         PaymentTemplate)
from app.platform import approvals, audit, catalog, entitlements, storage
from app.platform.calendar import (cutoff_datetime_utc, current_filter, holiday_set, is_after_cutoff, is_business_day, local_today,
                                   next_business_day)
from app.platform.entitlements import Principal
from app.platform.models import Account, Bank, Company, CompanyAccountService

TYPES = list(catalog.PAYMENT_TYPES.keys())
V1_RELEASE_TYPES = ("book", "instant")  # kept from v1: released by payments.release, not routed to a processor
NETWORK = {"ach": "ach_enabled", "wire_domestic": "fedwire_enabled", "instant": ("rtp_enabled", "fednow_enabled")}
ACTIVE_STATUSES = ("draft", "pending_approval", "approved", "scheduled", "queued", "sent", "acknowledged", "completed")


def svc_of(ptype: str) -> str:
    return catalog.PAYMENT_TYPES[ptype]


def new_reference() -> str:
    return "P" + datetime.now().strftime("%y%m%d") + "".join(random.choices(string.ascii_uppercase + string.digits, k=6))


class FieldErrors:
    def __init__(self):
        self.errors: list[dict] = []
        self.warnings: list[dict] = []

    def err(self, field: str, msg: str):
        self.errors.append({"field": field, "message": msg})

    def warn(self, code: str, msg: str, **extra):
        self.warnings.append({"code": code, "message": msg, **extra})


# ======================================================================= validation
async def routing_info(session: AsyncSession, aba: str) -> RoutingDirectory | None:
    return (await session.execute(select(RoutingDirectory).where(current_filter(RoutingDirectory), RoutingDirectory.aba == aba))).scalars().first()


IBAN_COUNTRIES = {"AD", "AE", "AT", "BE", "BG", "CH", "CY", "CZ", "DE", "DK", "EE", "ES", "FI", "FR", "GB", "GR", "HR", "HU", "IE", "IL",
                  "IS", "IT", "LI", "LT", "LU", "LV", "MC", "MT", "NL", "NO", "PL", "PT", "RO", "SA", "SE", "SI", "SK", "SM", "TR"}


async def bic_known(session: AsyncSession, bic: str) -> bool:
    from app.modules.bank_config.models import BicDirectory
    b8 = bic[:8]
    rows = (await session.execute(select(BicDirectory.bic).where(current_filter(BicDirectory), BicDirectory.bic.in_([bic, b8, b8 + "XXX"])))).scalars().all()
    return bool(rows)


async def validate_routing(session: AsyncSession, aba: str, ptype: str, fe: FieldErrors, field: str = "beneficiary.routing") -> None:
    if not aba_valid(aba):
        fe.err(field, "That routing number is not valid (the check digit does not match).")
        return
    info = await routing_info(session, aba)
    if info is None:
        fe.err(field, "That routing number is not in the routing directory.")
        return
    need = NETWORK.get(ptype)
    if need:
        flags = need if isinstance(need, tuple) else (need,)
        if not any(getattr(info, f) for f in flags):
            net = {"ach": "ACH", "wire_domestic": "Fedwire", "instant": "RTP or FedNow"}[ptype]
            fe.err(field, f"{info.bank_name} cannot receive {net} payments.")


async def value_date_check(session: AsyncSession, company: Company, ptype: str, d: date, fe: FieldErrors) -> date | None:
    """Returns the suggested date when the requested one is not allowed."""
    hol = await holiday_set(session)
    today = local_today()
    svc = svc_of(ptype)
    if d < today:
        fe.err("value_date", "The date is in the past.")
        return next_business_day(today, hol, include_today=not await is_after_cutoff(session, svc))
    if not is_business_day(d, hol):
        nb = next_business_day(d, hol)
        fe.err("value_date", f"{d:%a %d %b %Y} is not a business day. The next business day is {nb:%a %d %b %Y}.")
        return nb
    limit = int(await get_setting(session, "future_dating_days") or 33)
    if d > today + timedelta(days=limit):
        fe.err("value_date", f"The date is more than {limit} days ahead. Choose a date on or before {today + timedelta(days=limit):%d %b %Y}.")
        return None
    if d == today and await is_after_cutoff(session, svc):
        nb = next_business_day(today, hol)
        fe.err("value_date", f"Today's {catalog.SERVICES[svc]} cut-off has passed. The next business day is {nb:%a %d %b %Y}.")
        return nb
    if ptype == "ach" and not (company.settings_json or {}).get("same_day_ach"):
        earliest = next_business_day(today, hol)
        if d < earliest:
            fe.err("value_date", f"ACH effective dates must be at least one business day out. The earliest is {earliest:%a %d %b %Y}.")
            return earliest
    return None


async def available_balance(session: AsyncSession, account_id: str) -> int | None:
    from app.modules.reporting.models import BalanceSnapshot
    row = (await session.execute(select(BalanceSnapshot).where(BalanceSnapshot.account_id == account_id, BalanceSnapshot.type == "available")
                                 .order_by(BalanceSnapshot.as_of_date.desc(), BalanceSnapshot.intraday.desc()).limit(1))).scalars().first()
    return row.amount if row else None


async def find_duplicate(session: AsyncSession, company_id: str, ben_key: str, amount: int, d: date, exclude_id: str | None) -> Payment | None:
    stmt = select(Payment).where(Payment.company_id == company_id, Payment.amount == amount, Payment.status.in_(ACTIVE_STATUSES),
                                 Payment.value_date >= d - timedelta(days=3), Payment.value_date <= d + timedelta(days=3))
    if exclude_id:
        stmt = stmt.where(Payment.id != exclude_id)
    for p in (await session.execute(stmt)).scalars():
        if ben_key_of(p.beneficiary_json) == ben_key:
            return p
    return None


def ben_key_of(b: dict) -> str:
    return f"{(b.get('name') or '').strip().upper()}|{b.get('account_mask') or ''}|{b.get('routing') or b.get('bic') or ''}"


async def resolve_beneficiary(session: AsyncSession, company_id: str, data: dict, ptype: str, fe: FieldErrors) -> tuple[dict, dict, Beneficiary | None]:
    """Returns (public beneficiary json, secret parts, Beneficiary row) from data['beneficiary_id'] or inline data['beneficiary']."""
    ben = None
    if data.get("beneficiary_id"):
        ben = await session.get(Beneficiary, data["beneficiary_id"])
        if ben is None or ben.company_id != company_id:
            fe.err("beneficiary_id", "Choose one of your saved beneficiaries.")
            return {}, {}, None
        b = {"name": ben.name, "account": decrypt(ben.account_enc), "iban": decrypt(ben.iban_enc) if ben.iban_enc else None,
             "routing": ben.routing_or_bic if ben.routing_or_bic.isdigit() else None,
             "bic": None if ben.routing_or_bic.isdigit() else ben.routing_or_bic, "bank_name": ben.bank_name,
             "address": ben.address_json, "country": ben.country}
    else:
        b = dict(data.get("beneficiary") or {})
    name = (b.get("name") or "").strip()
    if not name:
        fe.err("beneficiary.name", "Enter the payee name.")
    if ptype in ("ach", "wire_domestic", "instant"):
        if not b.get("account"):
            fe.err("beneficiary.account", "Enter the payee account number.")
        await validate_routing(session, str(b.get("routing") or ""), ptype, fe)
    if ptype == "wire_intl":
        bic = str(b.get("bic") or "").upper()
        if not iso20022.bic_valid(bic):
            fe.err("beneficiary.bic", "Enter a valid BIC (8 or 11 characters).")
        if b.get("iban"):
            if not iso20022.iban_valid(b["iban"]):
                fe.err("beneficiary.iban", "The IBAN check digits are wrong.")
        elif not b.get("account"):
            fe.err("beneficiary.iban", "Enter the IBAN or account number.")
        elif not await bic_known(session, bic):
            fe.err("beneficiary.bic", f"{bic} is not in the BIC directory.")
        if b.get("intermediary_bic") and not iso20022.bic_valid(str(b["intermediary_bic"]).upper()):
            fe.err("beneficiary.intermediary_bic", "The intermediary BIC is not valid.")
        country = (b.get("country") or (bic[4:6] if len(bic) >= 6 else "")).upper()
        if country in IBAN_COUNTRIES and not b.get("iban"):
            fe.err("beneficiary.iban", f"Payments to {country} need an IBAN.")
    if ptype == "check":
        addr = b.get("address") or {}
        if not addr.get("line1") or not addr.get("city"):
            fe.err("beneficiary.address", "Enter the payee's mailing address.")
    acct = b.get("iban") or b.get("account") or ""
    public = {"name": name, "account_mask": mask(str(acct)) if acct else "", "routing": b.get("routing"), "bic": (b.get("bic") or "").upper() or None,
              "bank_name": b.get("bank_name") or "", "address": b.get("address") or {}, "country": b.get("country") or "US",
              "intermediary_bic": b.get("intermediary_bic")}
    if public["routing"] and not public["bank_name"]:
        info = await routing_info(session, public["routing"])
        if info:
            public["bank_name"] = info.bank_name
    secret = {"account_enc": encrypt(str(b.get("account"))) if b.get("account") else None,
              "iban_enc": encrypt(str(b["iban"]).replace(" ", "").upper()) if b.get("iban") else None}
    return public, secret, ben


async def validate_payment(session: AsyncSession, principal: Principal, data: dict, *, existing: Payment | None = None,
                           template: PaymentTemplate | None = None) -> tuple[dict, FieldErrors]:
    fe = FieldErrors()
    ptype = data.get("type")
    if ptype not in TYPES:
        fe.err("type", "Choose a payment type.")
        raise ValidationFailed("Choose a payment type.", field_errors=fe.errors)
    svc = svc_of(ptype)
    company = await session.get(Company, principal.company_id)
    msg = await service_in_maintenance(session, svc)
    if msg:
        raise Conflict(msg, code="service_maintenance")
    d = await entitlements.check(session, principal, f"{svc}.payment.create", company_id=principal.company_id)
    if not d:
        raise Forbidden(d.reason, code="not_entitled")
    if template:
        for f in template.locked_fields or []:
            if f in template.fields_json:
                tv = template.fields_json[f]
                if f.startswith("beneficiary.") and isinstance(data.get("beneficiary"), dict):
                    data["beneficiary"][f.split(".", 1)[1]] = tv
                else:
                    data[f] = tv
    acct = await session.get(Account, data.get("from_account_id")) if data.get("from_account_id") else None
    if acct is None or acct.company_id != principal.company_id:
        fe.err("from_account_id", "Choose the account to pay from.")
    try:
        amount = int(data.get("amount_minor") or 0)
    except (TypeError, ValueError):
        amount = 0
    entries = data.get("entries") or []
    if ptype == "ach" and entries:
        amount = sum(int(e.get("amount_minor") or 0) for e in entries)
    if amount <= 0:
        fe.err("amount_minor", "Enter an amount greater than zero.")
    currency = data.get("currency") or (acct.currency if acct else "USD")
    if ptype == "instant":
        limit = await get_setting(session, "instant_network_limit_minor") or 50_000_000
        if amount > int(limit):
            fe.err("amount_minor", f"Instant payments are limited to {int(limit) / 100:,.2f}.")
    try:
        vd = date.fromisoformat(str(data.get("value_date"))[:10]) if data.get("value_date") else None
    except ValueError:
        vd = None
    suggested = None
    if vd is None:
        fe.err("value_date", "Choose the payment date.")
    else:
        suggested = await value_date_check(session, company, ptype, vd, fe)
    public, secret, ben = {}, {}, None
    to_acct = None
    if ptype == "book":
        to_acct = await session.get(Account, data.get("to_account_id")) if data.get("to_account_id") else None
        if to_acct is None or to_acct.company_id != principal.company_id:
            fe.err("to_account_id", "Choose the account to transfer to.")
        elif acct and to_acct.id == acct.id:
            fe.err("to_account_id", "Choose a different account from the one you are paying from.")
        else:
            public = {"name": to_acct.nickname, "account_mask": to_acct.account_mask, "internal_account_id": to_acct.id}
    elif ptype == "card":
        public = {"name": ((data.get("beneficiary") or {}).get("name") or "").strip(), "supplier_id": data.get("supplier_id")}
        if not public["name"]:
            fe.err("beneficiary.name", "Enter the supplier.")
    elif ptype == "ach" and entries:
        for i, e in enumerate(entries):
            if not e.get("name"):
                fe.err(f"entries.{i}.name", "Enter the receiver name.")
            if not e.get("account"):
                fe.err(f"entries.{i}.account", "Enter the receiver account.")
            await validate_routing(session, str(e.get("routing") or ""), "ach", fe, f"entries.{i}.routing")
            if int(e.get("amount_minor") or 0) <= 0:
                fe.err(f"entries.{i}.amount_minor", "Enter an amount.")
        public = {"name": f"{len(entries)} receivers" if len(entries) > 1 else entries[0].get("name", ""),
                  "account_mask": mask(str(entries[0].get("account", ""))) if len(entries) == 1 else "",
                  "routing": entries[0].get("routing") if len(entries) == 1 else None, "entry_count": len(entries)}
    else:
        public, secret, ben = await resolve_beneficiary(session, principal.company_id, data, ptype, fe)
    details: dict = {}
    if ptype == "ach":
        sec = (data.get("sec_code") or "CCD").upper()
        if sec == "IAT":
            fe.err("sec_code", "International ACH (IAT) is not offered. Use PPD, CCD or CTX.")
        elif sec not in ("PPD", "CCD", "CTX"):
            fe.err("sec_code", "SEC code must be PPD, CCD or CTX.")
        elif sec not in company_sec_codes(company):
            fe.err("sec_code", f"Your company is not set up for {sec} entries.")
        desc = (data.get("company_entry_description") or "PAYMENT").upper()[:10]
        direction = data.get("ach_direction") or "credit"
        if acct and direction == "debit":
            row = (await session.execute(select(CompanyAccountService).where(CompanyAccountService.account_id == acct.id,
                                                                             CompanyAccountService.service_code == "ach"))).scalars().first()
            if row and not (row.flags_json or {}).get("debit", False):
                fe.err("ach_direction", "This account is not set up for ACH debits.")
        acct_type = (data.get("receiver_account_type") or (data.get("beneficiary") or {}).get("account_type") or "checking").lower()
        expected = {("credit", "checking"): "22", ("debit", "checking"): "27", ("credit", "savings"): "32", ("debit", "savings"): "37"}
        tc = str(data.get("transaction_code") or expected.get((direction, acct_type), "22"))
        if (direction, acct_type) in expected and tc != expected[(direction, acct_type)]:
            fe.err("transaction_code", f"Transaction code {tc} does not fit a {acct_type} {direction}. Use {expected[(direction, acct_type)]}.")
        addenda = data.get("addenda") or ""
        if len(addenda) > 80:
            fe.err("addenda", f"The addenda is {len(addenda)} characters. The limit is 80.")
        details = {"sec_code": sec, "company_entry_description": desc, "direction": direction, "addenda": addenda,
                   "individual_id": data.get("individual_id") or "", "transaction_code": tc, "receiver_account_type": acct_type}
    elif ptype in ("wire_domestic", "wire_intl"):
        details = {"purpose": data.get("purpose") or "", "obi": data.get("obi") or "", "charges": (data.get("charges") or "SHA").upper(),
                   "fx_option": data.get("fx_option") or "none"}
        if details["charges"] not in ("OUR", "SHA", "BEN"):
            fe.err("charges", "Charges must be OUR, SHA or BEN.")
        if len(details["obi"]) > 140:
            fe.err("obi", f"The originator to beneficiary information is {len(details['obi'])} characters. The limit is 140.")
        if ptype == "wire_intl" and currency != "USD":
            fe.err("currency", "International wires are sent in USD only.")
    elif ptype == "check":
        cn = str(data.get("check_number") or "")
        if not cn.isdigit():
            fe.err("check_number", "Enter the check number (digits).")
        elif acct is not None and await check_number_used(session, acct.id, cn, existing.id if existing else None):
            fe.err("check_number", f"Check number {cn} is already used on this account.")
        from app.modules.payables.models import CheckStock
        stock = (await session.execute(select(CheckStock).where(CheckStock.company_id == principal.company_id))).scalars().first()
        if stock is None:
            fe.err("check_number", "Check stock (logo and signature) is not set up for your company. Ask your relationship manager.")
        invs = ((data.get("remittance") or {}).get("invoices") or [])
        if len(invs) > 30:
            fe.err("remittance", f"A check stub holds up to 30 invoices; this check has {len(invs)}.")
        if any(len(str(i.get("number") or "")) > 20 for i in invs):
            fe.err("remittance", "Invoice numbers on a check stub are limited to 20 characters.")
        details = {"check_number": cn, "memo": data.get("memo") or "", "deliver_by": data.get("deliver_by") or "mail"}
    elif ptype == "card":
        details = await validate_card(session, principal.company_id, data, fe)
    elif ptype == "instant":
        details = {"purpose": data.get("purpose") or ""}
    if fe.errors:
        raise ValidationFailed("Some fields need attention.", field_errors=fe.errors,
                               extra={"suggested_value_date": suggested.isoformat() if suggested else None})
    # layer 2 + 4: account service and limits
    dec = await entitlements.check(session, principal, f"{svc}.payment.create", company_id=principal.company_id, account_id=acct.id,
                                   amount=amount, on=vd, account_flag="debit" if ptype == "ach" and details.get("direction") == "debit" else None)
    if not dec:
        raise ValidationFailed(dec.reason, field_errors=[{"field": "amount_minor" if dec.layer == 4 else "from_account_id", "message": dec.reason}],
                               code="limit_exceeded" if dec.layer == 4 else "not_entitled")
    bal = await available_balance(session, acct.id)
    if bal is not None and bal < amount:
        fe.warn("low_balance", f"The available balance on {acct.nickname} {acct.account_mask} is {bal / 100:,.2f} {acct.currency}, below this amount.")
    dup = await find_duplicate(session, principal.company_id, ben_key_of(public), amount, vd, existing.id if existing else None) if ptype != "book" else None
    if dup:
        fe.warn("duplicate", f"This looks like payment {dup.reference} ({dup.amount / 100:,.2f} {dup.currency} to {dup.beneficiary_json.get('name')} "
                f"on {dup.value_date:%d %b %Y}).", duplicate_id=dup.id, duplicate_reference=dup.reference)
    if ben is not None and ben.verified_status != "verified" and ptype in ("wire_domestic", "wire_intl"):
        thr = await get_setting(session, "new_payee_wire_threshold_minor") or 1_000_000
        if amount >= int(thr):
            fe.warn("new_payee", "This beneficiary is new and not yet verified. The approver will see a new-payee warning.")
    clean = {"type": ptype, "from_account_id": acct.id, "to_account_id": to_acct.id if to_acct else None, "amount": amount, "currency": currency,
             "value_date": vd, "beneficiary_json": public, "secret": secret, "beneficiary_id": ben.id if ben else None, "details": details,
             "purpose": data.get("purpose") or "", "entries": entries, "limit_remaining": dec.limit_remaining,
             "recurrence": data.get("recurrence"), "template_id": template.id if template else None}
    return clean, fe


async def create_payment(session: AsyncSession, principal: Principal, data: dict, *, idempotency_key: str | None = None,
                         payment_file_id: str | None = None) -> tuple[Payment, FieldErrors]:
    template = None
    if data.get("template_id"):
        template = await session.get(PaymentTemplate, data["template_id"])
        if template is None or template.company_id != principal.company_id or template.status != "active":
            raise ValidationFailed("That template is not available.")
    clean, fe = await validate_payment(session, principal, data, template=template)
    if any(w["code"] == "duplicate" for w in fe.warnings) and not data.get("acknowledge_duplicate"):
        raise Conflict("This payment looks like a duplicate. Check it, then confirm to continue.", code="possible_duplicate",
                       extra={"warnings": fe.warnings})
    p = Payment(company_id=principal.company_id, reference=new_reference(), type=clean["type"], status="draft",
                from_account_id=clean["from_account_id"], to_account_id=clean["to_account_id"], amount=clean["amount"], currency=clean["currency"],
                value_date=clean["value_date"], beneficiary_id=clean["beneficiary_id"], beneficiary_json=clean["beneficiary_json"],
                details_json={**clean["details"], **{k: v for k, v in clean["secret"].items() if v}}, purpose=clean["purpose"],
                template_id=clean["template_id"], payment_file_id=payment_file_id, idempotency_key=idempotency_key,
                duplicate_of=next((w["duplicate_id"] for w in fe.warnings if w["code"] == "duplicate"), None),
                duplicate_acknowledged=bool(data.get("acknowledge_duplicate")), recurrence_json=clean["recurrence"],
                remittance_json=data.get("remittance") or {}, record_indicator=clean["details"].get("record_indicator"),
                buyer_id=clean["details"].get("buyer_id"), mode="batch")
    p.end_to_end_id = (data.get("end_to_end_id") or "").strip() or p.reference
    session.add(p)
    await session.flush()
    if clean["type"] == "ach":
        await _ach_batch(session, p, clean)
    session.add(PaymentEvent(payment_id=p.id, from_status=None, to_status="draft", actor_id=principal.id, reason="Created"))
    await audit.record(session, "payment.create", entity_type="payment", entity_id=p.id, company_id=p.company_id,
                       after=payment_public(p), summary=f"Created {catalog.PAYMENT_TYPE_LABELS[p.type]} {p.reference} for {p.amount / 100:,.2f} {p.currency}",
                       link=f"/payments/{p.id}")
    return p, fe


async def _ach_batch(session: AsyncSession, p: Payment, clean: dict) -> None:
    from sqlalchemy import delete
    if p.batch_id:
        await session.execute(delete(AchEntry).where(AchEntry.batch_id == p.batch_id))
        b = await session.get(AchBatch, p.batch_id)
    else:
        b = AchBatch(company_id=p.company_id, sec_code=clean["details"]["sec_code"], company_entry_description=clean["details"]["company_entry_description"],
                     effective_date=p.value_date, from_account_id=p.from_account_id, payment_id=p.id)
        session.add(b)
        await session.flush()
    b.sec_code = clean["details"]["sec_code"]
    b.company_entry_description = clean["details"]["company_entry_description"]
    b.effective_date = p.value_date
    debit = clean["details"].get("direction") == "debit"
    entries = clean["entries"] or [{"name": clean["beneficiary_json"].get("name"), "account": decrypt(clean["secret"]["account_enc"]) if clean["secret"].get("account_enc") else "",
                                    "routing": clean["beneficiary_json"].get("routing"), "amount_minor": p.amount,
                                    "individual_id": clean["details"].get("individual_id"), "addenda": clean["details"].get("addenda"),
                                    "account_type": "checking"}]
    for e in entries:
        savings = (e.get("account_type") or "checking") == "savings"
        code = ("37" if savings else "27") if debit else ("32" if savings else "22")
        session.add(AchEntry(batch_id=b.id, transaction_code=code, receiver_name=str(e.get("name", ""))[:22], receiver_account_enc=encrypt(str(e["account"])),
                             receiver_account_mask=mask(str(e["account"])), receiver_routing=str(e["routing"]), amount=int(e["amount_minor"]),
                             individual_id=str(e.get("individual_id") or "")[:15], addenda=(e.get("addenda") or None)))
    b.entry_count = len(entries)
    b.total_credit = 0 if debit else p.amount
    b.total_debit = p.amount if debit else 0
    p.batch_id = b.id


async def update_payment(session: AsyncSession, principal: Principal, p: Payment, data: dict) -> FieldErrors:
    if p.status not in ("draft", "rejected"):
        raise Conflict("Only draft payments can be edited.", code="not_editable")
    if data.get("expected_version") is not None and int(data["expected_version"]) != p.version:
        raise Conflict("Someone else changed this payment. Reload it and try again.", code="version_conflict")
    template = await session.get(PaymentTemplate, p.template_id) if p.template_id else None
    data = {**data, "type": p.type}
    clean, fe = await validate_payment(session, principal, data, existing=p, template=template)
    before = payment_public(p)
    if p.status == "rejected":
        await state.transition(session, p, "draft", who="maker", actor_id=principal.id, reason="Edited after rejection")
    p.from_account_id, p.to_account_id, p.amount, p.currency, p.value_date = (clean["from_account_id"], clean["to_account_id"], clean["amount"],
                                                                              clean["currency"], clean["value_date"])
    p.beneficiary_id, p.beneficiary_json = clean["beneficiary_id"], clean["beneficiary_json"]
    p.details_json = {**clean["details"], **{k: v for k, v in clean["secret"].items() if v}}
    p.purpose = clean["purpose"]
    p.recurrence_json = clean["recurrence"]
    if any(w["code"] == "duplicate" for w in fe.warnings):
        if not data.get("acknowledge_duplicate"):
            raise Conflict("This payment looks like a duplicate. Check it, then confirm to continue.", code="possible_duplicate",
                           extra={"warnings": fe.warnings})
        p.duplicate_acknowledged = True
    if p.type == "ach":
        await _ach_batch(session, p, clean)
    await audit.record(session, "payment.update", entity_type="payment", entity_id=p.id, company_id=p.company_id, before=before,
                       after=payment_public(p), summary=f"Edited payment {p.reference}", link=f"/payments/{p.id}")
    return fe


async def approval_expiry(session: AsyncSession, p: Payment) -> datetime | None:
    if p.value_date <= local_today():
        return await cutoff_datetime_utc(session, svc_of(p.type), p.value_date)
    return None


def company_sec_codes(company: Company | None) -> set[str]:
    codes = (company.settings_json or {}).get("ach_sec_codes") if company else None
    return set(codes or ["PPD", "CCD", "CTX"])


async def check_number_used(session: AsyncSession, account_id: str, cn: str, exclude_id: str | None) -> bool:
    from app.modules.positivepay.models import CheckIssue
    issued = (await session.execute(select(CheckIssue.id).where(CheckIssue.account_id == account_id, CheckIssue.check_number == cn,
                                                                CheckIssue.status != "void"))).first()
    if issued:
        return True
    stmt = select(Payment).where(Payment.from_account_id == account_id, Payment.type == "check", Payment.status.in_(ACTIVE_STATUSES))
    for p in (await session.execute(stmt)).scalars():
        if p.id != exclude_id and str((p.details_json or {}).get("check_number")) == cn:
            return True
    return False


async def validate_card(session: AsyncSession, company_id: str, data: dict, fe: FieldErrors) -> dict:
    """Card program for the network (from the record indicator when the file has one), buyer ID, supplier mapped,
    no card number anywhere for BORA, lodged account for VISA (spec 8.2)."""
    from app.formats.csv_vendor import find_card_numbers
    from app.modules.payables.service import card_program_for, lodged_account
    indicator = (data.get("record_indicator") or "").strip() or None
    network = (data.get("network") or "").lower() or None
    prog = await card_program_for(session, company_id, network, indicator)
    if prog is None:
        fe.err("network", f"Your company has no active {'card program for record indicator ' + indicator if indicator else (network or 'card').upper() + ' card program'}.")
        return {}
    network = prog.network
    buyer = data.get("buyer_id") or prog.buyer_id
    if not buyer:
        fe.err("buyer_id", "The buyer ID is missing.")
    supplier_key = str(data.get("supplier_id") or (data.get("beneficiary") or {}).get("name") or "")
    supplier = (prog.supplier_ids or {}).get(supplier_key) or data.get("supplier_id")
    if not supplier:
        fe.err("supplier_id", f"Supplier {supplier_key or '(blank)'} is not mapped to the {network.upper()} program.")
    flat = " ".join(str(v) for v in _flatten(data))
    if network == "bora" and find_card_numbers(flat):
        fe.err("card", "This BORA payment contains a card number. Card numbers must never be sent to BORA.")
    if network == "visa" and await lodged_account(session, prog) is None:
        fe.err("network", "The VISA program has no lodged account to post to.")
    if prog.requires_alias_account and not data.get("alias_account"):
        lodged = await lodged_account(session, prog)
        if lodged is None or not lodged.alias_account_number:
            fe.err("alias_account", "This card program needs an alias account number.")
    alias = data.get("alias_account") or ""
    if not alias and prog.requires_alias_account:
        lodged = await lodged_account(session, prog)
        alias = lodged.alias_account_number if lodged else ""
    return {"network": network, "buyer_id": buyer, "supplier_id": supplier, "alias_account": alias, "card_program_id": prog.id,
            "record_indicator": indicator}


def _flatten(v):
    if isinstance(v, dict):
        for x in v.values():
            yield from _flatten(x)
    elif isinstance(v, list):
        for x in v:
            yield from _flatten(x)
    elif v is not None:
        yield v


async def submit_payment(session: AsyncSession, principal: Principal, p: Payment) -> str:
    if p.status != "draft":
        raise Conflict("Only draft payments can be submitted.", code="not_draft")
    svc = svc_of(p.type)
    dec = await entitlements.check(session, principal, f"{svc}.payment.create", company_id=p.company_id, account_id=p.from_account_id, amount=p.amount,
                                   on=p.value_date)
    if not dec:
        raise ValidationFailed(dec.reason, code="limit_exceeded" if dec.layer == 4 else "not_entitled")
    company = await session.get(Company, p.company_id)
    fe = FieldErrors()
    suggested = await value_date_check(session, company, p.type, p.value_date, fe)
    if fe.errors:
        raise ValidationFailed(fe.errors[0]["message"], field_errors=fe.errors,
                               extra={"suggested_value_date": suggested.isoformat() if suggested else None})
    from app.modules.ai.service import payment_anomalies
    p.anomaly_flags = await payment_anomalies(session, p)
    p.submitted_by = principal.id
    new_payee = bool(p.beneficiary_id) and any(f["code"] == "new_beneficiary" for f in p.anomaly_flags)
    payload = {**payment_public(p), "new_beneficiary": new_payee}
    policy = await approvals.find_policy(session, f"payment.{p.type}", p.company_id, p.amount, payload)
    if policy is None:
        await state.transition(session, p, "approved", who="system", actor_id=principal.id, reason="No approval needed")
        await after_approved(session, p)
        return "approved"
    await state.transition(session, p, "pending_approval", who="maker", actor_id=principal.id, reason="Submitted")
    await approvals.submit(session, principal=principal, maker_id=principal.id, action_type=f"payment.{p.type}", entity=p, entity_type="payment",
                           payload=payload, summary=f"{catalog.PAYMENT_TYPE_LABELS[p.type]} {p.reference}: {p.amount / 100:,.2f} {p.currency} to "
                                                    f"{p.beneficiary_json.get('name', '')}", link=f"/payments/{p.id}", company_id=p.company_id,
                           amount=p.amount, currency=p.currency, expires_at=await approval_expiry(session, p))
    return "pending_approval"


async def after_approved(session: AsyncSession, p: Payment) -> None:
    if p.type in V1_RELEASE_TYPES:
        if p.value_date > local_today():
            await state.transition(session, p, "scheduled", who="system", actor_id=None, reason=f"Waiting for value date {p.value_date:%d %b %Y}")
    else:
        from app.modules.payables.service import dispatch_approved
        await dispatch_approved(session, p)
    if p.beneficiary_id:
        ben = await session.get(Beneficiary, p.beneficiary_id)
        if ben and not ben.first_paid_at:
            ben.first_paid_at = utcnow()


async def _pay_approved(session, req, p: Payment):
    await state.transition(session, p, "approved", who="system", actor_id=None, reason="Approved")
    await after_approved(session, p)


async def _pay_rejected(session, req, p: Payment):
    await state.transition(session, p, "rejected", who="system", actor_id=None, reason="Rejected by approver")


async def _pay_void(session, req, p: Payment):
    if p.status == "pending_approval":
        await state.transition(session, p, "draft", who="system", actor_id=None,
                               reason="Approval expired" if req.status == "expired" else "Changed after submission")


approvals.register("payment.*", approvals.ActionHandler(entity_model=Payment, on_approved=_pay_approved, on_rejected=_pay_rejected,
                                                       on_void=_pay_void, pending_status=None))


async def cancel_payment(session: AsyncSession, principal: Principal, p: Payment, reason: str) -> None:
    if p.status not in state.CANCELLABLE:
        raise Conflict("This payment has been released and can no longer be cancelled." + (" You can request a recall." if p.type.startswith("wire") else ""),
                       code="not_cancellable")
    await approvals.cancel_pending_for(session, p.id)
    await state.transition(session, p, "cancelled", who="maker", actor_id=principal.id, reason=reason or "Cancelled")


async def recall_wire(session: AsyncSession, principal: Principal, p: Payment, reason: str) -> dict:
    """Wires that have been sent are recalled through Customer Support: TreasuryHub opens and logs a support case and does
    not send recall messages itself (spec 8.5)."""
    from app.modules.payables.models import SupportCase
    if not p.type.startswith("wire"):
        raise ValidationFailed("Only wires are recalled through Customer Support.")
    if p.status not in ("sent", "acknowledged", "completed"):
        raise Conflict("This wire has not been sent yet. Cancel it instead.")
    if p.recall_status:
        raise Conflict("A recall support case is already open for this wire.")
    case = SupportCase(company_id=p.company_id, payment_id=p.id, kind="wire_recall", reason=reason or "Requested by customer",
                       reference="SC" + new_reference()[-8:])
    session.add(case)
    await session.flush()
    p.recall_status = "support_case"
    session.add(PaymentEvent(payment_id=p.id, from_status=p.status, to_status=p.status, actor_id=principal.id, source="user",
                             reason=f"Recall support case {case.reference} opened: {reason}"))
    await audit.record(session, "payment.recall_case", entity_type="support_case", entity_id=case.id, company_id=p.company_id, reason=reason,
                       summary=f"Customer Support case {case.reference} opened to recall {p.reference}", link=f"/payments/{p.id}")
    from app.platform.notifications import notify_ops
    await notify_ops(session, "Wire recall request", f"{p.reference} ({p.amount / 100:,.2f} {p.currency}): case {case.reference}. {reason}", f"/payments/{p.id}")
    return {"case_reference": case.reference, "message": f"Customer Support case {case.reference} is open. Support will contact the beneficiary bank."}


# ======================================================================= serialization
def payment_public(p: Payment) -> dict:
    det = {k: v for k, v in (p.details_json or {}).items() if not k.endswith("_enc")}
    return {"id": p.id, "reference": p.reference, "type": p.type, "type_label": catalog.PAYMENT_TYPE_LABELS.get(p.type), "status": p.status,
            "from_account_id": p.from_account_id, "to_account_id": p.to_account_id, "amount_minor": p.amount, "currency": p.currency,
            "value_date": p.value_date.isoformat() if p.value_date else None, "beneficiary": p.beneficiary_json, "details": det,
            "purpose": p.purpose, "template_id": p.template_id, "batch_id": p.batch_id, "payment_file_id": p.payment_file_id,
            "duplicate_of": p.duplicate_of, "external_ref": p.external_ref, "output_file_id": p.output_file_id, "ack_status": p.ack_status,
            "return_reason": p.return_reason, "recall_status": p.recall_status, "anomaly_flags": p.anomaly_flags, "version": p.version,
            "created_at": p.created_at.isoformat() if p.created_at else None, "created_by": p.created_by, "recurrence": p.recurrence_json}


def visible_types(principal: Principal) -> list[str]:
    return [t for t in TYPES if f"{svc_of(t)}.payment.view" in principal.permissions]


# ======================================================================= usage provider for daily limits
async def _usage(session: AsyncSession, scope: str, scope_id: str, service: str, day: date) -> int:
    types = [t for t, s in catalog.PAYMENT_TYPES.items() if s == service]
    stmt = select(func.coalesce(func.sum(Payment.amount), 0)).where(Payment.type.in_(types), Payment.value_date == day,
                                                                     Payment.status.in_(("pending_approval", "approved", "scheduled", "queued", "sent",
                                                                                         "acknowledged", "completed")))
    if scope == "company":
        stmt = stmt.where(Payment.company_id == scope_id)
    elif scope == "account":
        stmt = stmt.where(Payment.from_account_id == scope_id)
    else:
        stmt = stmt.where(Payment.submitted_by == scope_id)
    return int((await session.execute(stmt)).scalar_one())


entitlements.register_usage_provider(_usage)


# ======================================================================= templates
async def template_submit(session: AsyncSession, principal: Principal, t: PaymentTemplate, summary: str) -> str:
    req = await approvals.submit(session, principal=principal, maker_id=principal.id, action_type="template.change", entity=t, entity_type="payment_template",
                                 payload={"name": t.name, "type": t.type, "fields": t.fields_json, "locked_fields": t.locked_fields},
                                 summary=summary, link=f"/payments/templates", company_id=t.company_id)
    if req is None:
        t.status = "active"
        return "active"
    return "pending_approval"


async def _tpl_approved(session, req, t):
    t.status = "active"


async def _tpl_rejected(session, req, t):
    t.status = "rejected"


async def _tpl_void(session, req, t):
    t.status = "draft"


approvals.register("template.change", approvals.ActionHandler(entity_model=PaymentTemplate, on_approved=_tpl_approved,
                                                             on_rejected=_tpl_rejected, on_void=_tpl_void))


# ======================================================================= imports
async def submit_import(session: AsyncSession, principal: Principal, imp: PaymentFile) -> dict:
    from app.modules.mapping import engine
    from app.modules.mapping.models import MappingRun
    if imp.status != "review":
        raise Conflict("This import is not waiting for review.")
    run = await session.get(MappingRun, imp.mapping_run_id)
    if run is None or run.status != "review":
        raise Conflict("The mapping run is not ready.")
    stored = engine.load_records(run.id)
    accepted = [r for r in stored["records"] if r["status"] != "rejected"]
    if not accepted:
        raise ValidationFailed("There are no accepted records to submit.")
    created = []
    problems = []
    for r in accepted:
        rec = r["record"]
        data = canonical_to_form(rec, imp.from_account_id)
        try:
            p, fe = await create_payment(session, principal, {**data, "acknowledge_duplicate": True}, payment_file_id=imp.id)
            created.append(p)
        except (ValidationFailed, Conflict, Forbidden) as e:
            problems.append({"rows": r["rows"], "message": e.message, "field_errors": e.field_errors})
    if problems:
        raise ValidationFailed(f"{len(problems)} record(s) cannot be turned into payments. Fix or drop them first.", code="import_problems",
                               extra={"problems": problems[:50]})
    total = sum(p.amount for p in created)
    imp.accepted_count = len(created)
    imp.total_count = len(stored["records"])
    imp.rejected_count = imp.total_count - len(created)
    imp.total_amount = total
    run.status = "completed"
    run.finished_at = utcnow()
    for p in created:
        p.submitted_by = principal.id
        await state.transition(session, p, "pending_approval", who="maker", actor_id=principal.id, reason=f"Submitted with import {imp.id[:8]}")
    imp.status = "submitted"
    await session.flush()
    req = await approvals.submit(session, principal=principal, maker_id=principal.id, action_type="payment.import", entity=imp, entity_type="payment_import",
                                 payload={"file": imp.file_name, "count": len(created), "total_minor": total,
                                          "by_type": _by_type(created)},
                                 summary=f"Payment import {imp.file_name}: {len(created)} payments, {total / 100:,.2f}", link=f"/payments/imports/{imp.id}",
                                 company_id=imp.company_id, amount=total, currency="USD")
    if req is None:
        await _import_approved(session, None, imp)
        return {"status": "approved", "count": len(created), "total_minor": total}
    return {"status": "pending_approval", "count": len(created), "total_minor": total}


def _by_type(ps: list[Payment]) -> dict:
    out: dict = {}
    for p in ps:
        b = out.setdefault(p.type, {"count": 0, "amount_minor": 0})
        b["count"] += 1
        b["amount_minor"] += p.amount
    return out


def canonical_to_form(rec: dict, default_account_id: str | None) -> dict:
    c = rec.get("creditor") or {}
    ptype = rec.get("payment_type") or "ach"
    out = {"type": ptype, "from_account_id": rec.get("debtor_account_id") or default_account_id, "amount_minor": rec.get("amount_minor"),
           "currency": rec.get("currency") or "USD", "value_date": rec.get("requested_date"),
           "beneficiary": {"name": c.get("name"), "account": c.get("account"), "routing": c.get("routing"), "bic": c.get("bic"), "iban": c.get("iban"),
                           "address": c.get("address") or {}, "country": (c.get("address") or {}).get("country") or ("US" if not c.get("bic") else None),
                           "intermediary_bic": (rec.get("wire") or {}).get("intermediary_bic")},
           "purpose": (rec.get("wire") or {}).get("purpose") or "", "charges": (rec.get("wire") or {}).get("charges"),
           "sec_code": (rec.get("ach") or {}).get("sec_code"), "addenda": (rec.get("ach") or {}).get("addenda") or
           ("INV " + ",".join(rec["remittance"]["invoice_numbers"]) if (rec.get("remittance") or {}).get("invoice_numbers") else None),
           "individual_id": (rec.get("ach") or {}).get("individual_id"),
           "check_number": (rec.get("check") or {}).get("check_number"), "memo": (rec.get("check") or {}).get("memo"),
           "obi": (rec.get("wire") or {}).get("obi") or "", "end_to_end_id": rec.get("end_to_end_id"),
           "record_indicator": rec.get("record_indicator") or (rec.get("card") or {}).get("record_indicator")}
    rem = rec.get("remittance") or {}
    invoices = rem.get("invoices") or [{"number": n} for n in (rem.get("invoice_numbers") or []) if n]
    if invoices or rem.get("free_text"):
        out["remittance"] = {"invoices": invoices, "free_text": rem.get("free_text") or ""}
    if ptype == "card":
        card = rec.get("card") or {}
        out["beneficiary"] = {"name": c.get("name")}
        out.update({"network": card.get("network"), "buyer_id": card.get("buyer_id"), "supplier_id": card.get("supplier_id") or c.get("id"),
                    "alias_account": card.get("alias_account")})
    return out


async def _import_approved(session, req, imp: PaymentFile):
    for p in (await session.execute(select(Payment).where(Payment.payment_file_id == imp.id, Payment.status == "pending_approval"))).scalars():
        await state.transition(session, p, "approved", who="system", actor_id=None, reason="Import approved")
        await after_approved(session, p)
    imp.status = "approved"


async def _import_rejected(session, req, imp: PaymentFile):
    for p in (await session.execute(select(Payment).where(Payment.payment_file_id == imp.id, Payment.status == "pending_approval"))).scalars():
        await state.transition(session, p, "rejected", who="system", actor_id=None, reason="Import rejected")
    imp.status = "rejected"


async def _import_void(session, req, imp: PaymentFile):
    for p in (await session.execute(select(Payment).where(Payment.payment_file_id == imp.id, Payment.status == "pending_approval"))).scalars():
        await state.transition(session, p, "draft", who="system", actor_id=None, reason="Import approval expired")
    imp.status = "review"


approvals.register("payment.import", approvals.ActionHandler(entity_model=PaymentFile, on_approved=_import_approved,
                                                            on_rejected=_import_rejected, on_void=_import_void, pending_status=None))


# ======================================================================= release
TARGET_FOR_TYPE = {"ach": "nacha", "wire_domestic": "iso20022.pacs008", "wire_intl": "iso20022.pacs008", "instant": "iso20022.pacs008",
                   "book": "canonical_payment", "card": "canonical_payment", "check": "checkprint"}


async def payment_to_canonical(session: AsyncSession, p: Payment) -> list[dict]:
    acct = await session.get(Account, p.from_account_id)
    debtor = decrypt(acct.account_number_enc)
    b = p.beneficiary_json or {}
    det = p.details_json or {}
    base = {"record_type": "payment", "payment_type": p.type, "debtor_account_ref": debtor, "amount_minor": p.amount, "currency": p.currency,
            "requested_date": p.value_date.isoformat(), "end_to_end_id": p.reference, "payment_id": p.id,
            "creditor": {"name": b.get("name"), "account": decrypt(det["account_enc"]) if det.get("account_enc") else None,
                         "iban": decrypt(det["iban_enc"]) if det.get("iban_enc") else None, "routing": b.get("routing"), "bic": b.get("bic"),
                         "address": b.get("address") or {}},
            "wire": {"charges": det.get("charges"), "purpose": p.purpose or det.get("purpose"), "intermediary_bic": b.get("intermediary_bic")},
            "check": {"check_number": det.get("check_number"), "memo": det.get("memo")},
            "remittance": {"free_text": det.get("obi") or det.get("addenda") or "", **(p.remittance_json or {})}}
    if p.type == "book":
        to = await session.get(Account, p.to_account_id)
        base["creditor"]["account"] = decrypt(to.account_number_enc)
        base["creditor"]["name"] = to.nickname
    if p.type == "ach" and p.batch_id:
        out = []
        entries = (await session.execute(select(AchEntry).where(AchEntry.batch_id == p.batch_id).order_by(AchEntry.created_at))).scalars().all()
        for i, e in enumerate(entries):
            r = {**base, "amount_minor": e.amount, "end_to_end_id": f"{p.reference}-{i + 1}", "entry_id": e.id,
                 "creditor": {"name": e.receiver_name, "account": decrypt(e.receiver_account_enc), "routing": e.receiver_routing},
                 "ach": {"sec_code": det.get("sec_code", "CCD"), "transaction_code": e.transaction_code, "individual_id": e.individual_id or p.reference,
                         "addenda": e.addenda, "entry_description": det.get("company_entry_description", "PAYMENT")}}
            out.append(r)
        return out
    return [base]


async def release_due(session: AsyncSession) -> str:
    from app.modules.mapping import engine
    from app.modules.mapping.models import MappingRun
    today = local_today()
    due = (await session.execute(select(Payment).where(Payment.status.in_(("approved", "scheduled")), Payment.value_date <= today,
                                                       Payment.type.in_(V1_RELEASE_TYPES))
                                 .order_by(Payment.company_id, Payment.type))).scalars().all()
    groups: dict[tuple, list[Payment]] = {}
    for p in due:
        groups.setdefault((p.company_id, TARGET_FOR_TYPE[p.type]), []).append(p)
    run_ids = []
    for (company_id, target), ps in groups.items():
        records = []
        owners = []
        for p in ps:
            await state.transition(session, p, "queued", who="system", actor_id=None, reason="Value date reached")
            for r in await payment_to_canonical(session, p):
                records.append(r)
                owners.append(p)
        stub = await storage.store_bytes(session, f"release of {len(ps)} payments".encode(), f"release_{target}_{datetime.now():%Y%m%d%H%M%S}.txt",
                                         owner_scope="bank", company_id=company_id, kind="output")
        run = MappingRun(company_id=company_id, input_file_id=stub.id, input_name=f"Payment release ({len(ps)} {target})", status="running",
                         purpose="release", stages_json=[{"stage": s, "status": "skipped" if s in ("detect", "parse", "transform") else "pending",
                                                          "ms": None, "note": None} for s in engine.STAGES], started_at=utcnow())
        session.add(run)
        await session.flush()
        wctx = await engine.write_context(session, run, None, [])
        try:
            outs = registry.write_target(target, records, wctx)
            errs = [e for o in outs for e in o.errors]
            if errs:
                raise ValueError("; ".join(errs[:3]))
        except Exception as e:  # noqa: BLE001
            run.status = "failed"
            run.error = f"Could not build the {target} file: {e}"
            for p in ps:
                await state.transition(session, p, "failed", who="system", actor_id=None, reason=run.error)
            continue
        metas = []
        for o in outs:
            sf = await storage.store_bytes(session, o.data, o.name, owner_scope=f"company:{company_id}", company_id=company_id, kind="output")
            metas.append({"file_id": sf.id, "name": o.name, "format": o.format, "file_ref": o.file_ref, "size": len(o.data), "records": len(o.record_refs)})
            for ref_s, idx in o.record_refs:
                rec = records[idx]
                p = owners[idx]
                p.output_file_id = sf.id
                p.output_run_id = run.id
                p.external_ref = o.file_ref
                if rec.get("entry_id") and ref_s.startswith("trace "):
                    e = await session.get(AchEntry, rec["entry_id"])
                    e.trace_number = ref_s[6:]
        run.output_file_ids = [m["file_id"] for m in metas]
        run.stats_json = {"outputs": metas, "target": target, "accepted": len(records), "records_out": len(records), "rejected": 0,
                          "accepted_amount_minor": sum(r["amount_minor"] for r in records), "payment_ids": [p.id for p in ps]}
        run.status = "review"
        engine._stage(run, "write", "done", None, f"{len(outs)} file(s)")
        run_ids.append(run.id)
    await session.commit()
    for rid in run_ids:
        await engine.deliver_run(rid)
    return f"Released {len(due)} payment(s) in {len(run_ids)} file(s)."


async def on_release_delivered(session: AsyncSession, run) -> None:
    for pid in (run.stats_json or {}).get("payment_ids", []):
        p = await session.get(Payment, pid)
        if p and p.status == "queued":
            await state.transition(session, p, "sent", who="system", actor_id=None, reason="Delivered to the payment system")


async def on_release_failed(session: AsyncSession, run) -> None:
    from app.platform.notifications import notify
    for pid in (run.stats_json or {}).get("payment_ids", []):
        p = await session.get(Payment, pid)
        if p and p.status in ("queued",):
            await state.transition(session, p, "failed", who="system", actor_id=None, reason=run.error or "Delivery failed")
            if p.created_by:
                await notify(session, p.created_by, "alert", "Payment failed", f"{p.reference} could not be delivered: {run.error}", f"/payments/{p.id}")


async def on_ack(session: AsyncSession, run, status: str, reason: str = "") -> None:
    from app.platform.notifications import fire_alert, notify
    for pid in (run.stats_json or {}).get("payment_ids", []):
        p = await session.get(Payment, pid)
        if p is None:
            continue
        if status == "accepted" and p.status == "sent":
            p.ack_status = "accepted"
            await state.transition(session, p, "acknowledged", who="system", actor_id=None, reason="Accepted by the payment system")
        elif status == "settled" and p.status in ("sent", "acknowledged"):
            if p.status == "sent":
                await state.transition(session, p, "acknowledged", who="system", actor_id=None, reason="Accepted by the payment system")
            await state.transition(session, p, "completed", who="system", actor_id=None, reason="Settled")
        elif status == "rejected" and p.status in ("sent", "acknowledged"):
            p.ack_status = "rejected"
            await state.transition(session, p, "failed", who="system", actor_id=None, reason=f"Rejected by the payment system: {reason}")
            if p.created_by:
                await notify(session, p.created_by, "alert", "Payment rejected", f"{p.reference} was rejected: {reason}", f"/payments/{p.id}")
                await fire_alert(session, "payment_failed", user_ids=[p.created_by], context={"reference": p.reference, "reason": reason},
                                 link=f"/payments/{p.id}")


RETURN_REASONS = {"R01": "Insufficient funds", "R02": "Account closed", "R03": "No account / unable to locate account",
                  "R04": "Invalid account number", "R10": "Customer advises not authorized", "R16": "Account frozen", "R29": "Corporate customer advises not authorized"}


async def apply_return(session: AsyncSession, trace: str, code: str, kind: str = "return", corrected: str | None = None) -> Payment | None:
    from app.platform.notifications import fire_alert, notify
    e = (await session.execute(select(AchEntry).where(AchEntry.trace_number == trace))).scalars().first()
    if e is None:
        return None
    b = await session.get(AchBatch, e.batch_id)
    p = await session.get(Payment, b.payment_id) if b and b.payment_id else None
    if kind == "noc":
        e.noc_code = code
        await audit.record(session, "payment.noc", entity_type="payment", entity_id=p.id if p else None, company_id=p.company_id if p else None,
                           summary=f"Notification of change {code} for trace {trace}" + (f": {corrected}" if corrected else ""))
        if p and p.created_by:
            await notify(session, p.created_by, "alert", "ACH notification of change", f"{p.reference}: {code} {corrected or ''}".strip(), f"/payments/{p.id}")
        return p
    e.status = "returned"
    e.return_code = code
    if p is None:
        return None
    reason = f"{code} {RETURN_REASONS.get(code, 'Returned')}"
    p.return_reason = reason
    if p.status in ("sent", "acknowledged", "completed"):
        await state.transition(session, p, "returned", who="system", actor_id=None, reason=f"ACH return {reason}")
    maker = p.created_by
    if maker:
        await notify(session, maker, "alert", "ACH payment returned", f"{p.reference} to {p.beneficiary_json.get('name')} was returned: {reason}.",
                     f"/payments/{p.id}")
        await fire_alert(session, "payment_returned", user_ids=[maker], context={"reference": p.reference, "reason": reason}, link=f"/payments/{p.id}")
    return p


# ======================================================================= recurring
async def create_recurring(session: AsyncSession) -> str:
    today = local_today()
    hol = await holiday_set(session)
    parents = (await session.execute(select(Payment).where(Payment.recurrence_json.is_not(None), Payment.recurrence_parent_id.is_(None),
                                                           Payment.status.in_(("approved", "scheduled", "queued", "sent", "acknowledged", "completed"))))).scalars().all()
    made = 0
    for parent in parents:
        rec = parent.recurrence_json or {}
        freq = rec.get("frequency")
        if freq not in ("weekly", "monthly", "end_of_month"):
            continue
        last = (await session.execute(select(func.max(Payment.value_date)).where(or_(Payment.recurrence_parent_id == parent.id, Payment.id == parent.id)))).scalar()
        nxt = _next_occurrence(last, freq)
        end = date.fromisoformat(rec["end_date"]) if rec.get("end_date") else None
        if end and nxt > end:
            continue
        if nxt > today + timedelta(days=5):
            continue
        if not is_business_day(nxt, hol):
            nxt = next_business_day(nxt, hol)
        child = Payment(company_id=parent.company_id, reference=new_reference(), type=parent.type, status="draft", from_account_id=parent.from_account_id,
                        to_account_id=parent.to_account_id, amount=parent.amount, currency=parent.currency, value_date=nxt,
                        beneficiary_id=parent.beneficiary_id, beneficiary_json=parent.beneficiary_json, details_json=parent.details_json,
                        purpose=parent.purpose, recurrence_parent_id=parent.id, batch_id=None)
        session.add(child)
        await session.flush()
        session.add(PaymentEvent(payment_id=child.id, to_status="draft", reason=f"Recurring occurrence of {parent.reference}"))
        if parent.type == "ach" and parent.batch_id:
            pb = await session.get(AchBatch, parent.batch_id)
            nb = AchBatch(company_id=pb.company_id, sec_code=pb.sec_code, company_entry_description=pb.company_entry_description, effective_date=nxt,
                          from_account_id=pb.from_account_id, total_credit=pb.total_credit, total_debit=pb.total_debit, entry_count=pb.entry_count,
                          payment_id=child.id)
            session.add(nb)
            await session.flush()
            for e in (await session.execute(select(AchEntry).where(AchEntry.batch_id == pb.id))).scalars():
                session.add(AchEntry(batch_id=nb.id, transaction_code=e.transaction_code, receiver_name=e.receiver_name,
                                     receiver_account_enc=e.receiver_account_enc, receiver_account_mask=e.receiver_account_mask,
                                     receiver_routing=e.receiver_routing, amount=e.amount, individual_id=e.individual_id, addenda=e.addenda))
            child.batch_id = nb.id
        await audit.record(session, "payment.recurring.create", entity_type="payment", entity_id=child.id, company_id=child.company_id,
                           summary=f"Recurring payment {child.reference} created for {nxt:%d %b %Y}", link=f"/payments/{child.id}")
        company = await session.get(Company, parent.company_id)
        if (company.settings_json or {}).get("recurring_auto_submit") or rec.get("auto_submit"):
            from app.platform.entitlements import resolve_principal
            from app.platform.models import User
            maker = await session.get(User, parent.created_by) if parent.created_by else None
            if maker and maker.status == "active":
                pr = await resolve_principal(session, maker, company_id=maker.company_id, session_id=None, channel="job")
                try:
                    await submit_payment(session, pr, child)
                except Exception:  # noqa: BLE001
                    pass
        made += 1
    return f"Created {made} recurring payment(s)."


def _next_occurrence(last: date, freq: str) -> date:
    import calendar
    if freq == "weekly":
        return last + timedelta(days=7)
    y, m = (last.year + (last.month // 12), last.month % 12 + 1)
    if freq == "end_of_month":
        return date(y, m, calendar.monthrange(y, m)[1])
    return date(y, m, min(last.day, calendar.monthrange(y, m)[1]))
