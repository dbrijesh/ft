"""Payments and transfers endpoints (spec 8)."""
from __future__ import annotations

from datetime import date

from fastapi import APIRouter, Depends, File, Form, Header, Request, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.errors import Conflict, Forbidden, NotFound, ValidationFailed
from app.core.pagination import ListParams, apply_sort, csv_response, list_params, paginate
from app.core.security import decrypt, encrypt, mask
from app.formats.iso20022 import bic_valid, iban_valid
from app.modules.payments import service as svc
from app.modules.payments import state
from app.modules.payments.models import (AchBatch, AchEntry, Beneficiary, CompanyMap, Payment, PaymentEvent, PaymentFile,
                                         PaymentTemplate)
from app.platform import approvals, audit, catalog, storage
from app.platform.deps import current_principal, require, require_any
from app.platform.entitlements import Principal
from app.platform.models import Account, ApprovalDecision, ApprovalRequest, StoredFile, User

router = APIRouter(prefix="/api/payments", tags=["payments"])
ANY_VIEW = [f"{s}.payment.view" for s in ("ach", "wire", "instant", "book", "check", "card")]
ANY_CREATE = [f"{s}.payment.create" for s in ("ach", "wire", "instant", "book", "check", "card")]


async def _get(session: AsyncSession, principal: Principal, pid: str) -> Payment:
    p = await session.get(Payment, pid)
    if p is None or p.company_id != principal.company_id or p.type not in svc.visible_types(principal):
        raise NotFound("Payment not found.")
    return p


@router.get("/meta")
async def meta(principal: Principal = Depends(require_any(*ANY_VIEW)), session: AsyncSession = Depends(get_session)):
    from app.platform.calendar import holiday_set, local_today, next_business_day, is_after_cutoff
    hol = await holiday_set(session)
    today = local_today()
    types = []
    for t in svc.TYPES:
        s = svc.svc_of(t)
        if f"{s}.payment.create" in principal.permissions or f"{s}.payment.view" in principal.permissions:
            after = await is_after_cutoff(session, s)
            types.append({"type": t, "label": catalog.PAYMENT_TYPE_LABELS[t], "can_create": f"{s}.payment.create" in principal.permissions,
                          "after_cutoff": after, "earliest_date": (next_business_day(today, hol) if after or t == "ach" else
                                                                   next_business_day(today, hol, include_today=True)).isoformat()})
    accts = (await session.execute(select(Account).where(Account.company_id == principal.company_id, Account.status == "active"))).scalars().all()
    return {"types": types, "statuses": list(state.TRANSITIONS.keys()), "status_tone": state.STATUS_TONE,
            "accounts": [{"id": a.id, "label": f"{a.nickname} {a.account_mask}", "currency": a.currency,
                          "available": await svc.available_balance(session, a.id)} for a in accts],
            "holidays": sorted(d.isoformat() for d in hol), "today": today.isoformat(), "card_programs": ["standard", "purchasing", "fleet"]}


@router.get("")
async def list_payments(type: str | None = None, status: str | None = None, date_from: date | None = None, date_to: date | None = None,
                        amount_min: float | None = None, amount_max: float | None = None, account_id: str | None = None,
                        beneficiary: str | None = None, created_by: str | None = None, q: str | None = None, payment_file_id: str | None = None,
                        params: ListParams = Depends(list_params), principal: Principal = Depends(require_any(*ANY_VIEW)),
                        session: AsyncSession = Depends(get_session)):
    types = svc.visible_types(principal)
    stmt = select(Payment).where(Payment.company_id == principal.company_id, Payment.type.in_(types))
    if type:
        stmt = stmt.where(Payment.type == type)
    if status:
        stmt = stmt.where(Payment.status.in_(status.split(",")))
    if date_from:
        stmt = stmt.where(Payment.value_date >= date_from)
    if date_to:
        stmt = stmt.where(Payment.value_date <= date_to)
    if amount_min is not None:
        stmt = stmt.where(Payment.amount >= int(amount_min * 100))
    if amount_max is not None:
        stmt = stmt.where(Payment.amount <= int(amount_max * 100))
    if account_id:
        stmt = stmt.where(Payment.from_account_id == account_id)
    if created_by:
        stmt = stmt.where(Payment.created_by == created_by)
    if payment_file_id:
        stmt = stmt.where(Payment.payment_file_id == payment_file_id)
    if beneficiary:
        stmt = stmt.where(func.json_extract(Payment.beneficiary_json, "$.name").ilike(f"%{beneficiary}%"))
    if q:
        stmt = stmt.where(or_(Payment.reference.ilike(f"%{q}%"), func.json_extract(Payment.beneficiary_json, "$.name").ilike(f"%{q}%")))
    stmt = apply_sort(stmt, Payment, params.sort, ["value_date", "amount", "status", "created_at", "reference", "type"], "-created_at")
    accts = {a.id: a for a in (await session.execute(select(Account).where(Account.company_id == principal.company_id))).scalars()}

    def ser(p: Payment) -> dict:
        d = svc.payment_public(p)
        a = accts.get(p.from_account_id)
        d["from_account"] = f"{a.nickname} {a.account_mask}" if a else ""
        return d
    if params.export == "csv":
        rows = [ser(p) for p in (await session.execute(stmt.limit(50_000))).scalars()]
        await audit.record(session, "export.csv", company_id=principal.company_id, summary=f"Exported {len(rows)} payments")
        for r in rows:
            r["amount"] = f"{r['amount_minor'] / 100:.2f}"
            r["beneficiary_name"] = r["beneficiary"].get("name")
        return csv_response(rows, "payments.csv", ["reference", "type_label", "status", "value_date", "amount", "currency", "from_account",
                                                    "beneficiary_name", "created_at"])
    return await paginate(session, stmt, params, ser)


@router.get("/summary")
async def summary(principal: Principal = Depends(require_any(*ANY_VIEW)), session: AsyncSession = Depends(get_session)):
    from app.platform.calendar import local_today
    today = local_today()
    rows = (await session.execute(select(Payment.status, func.count(), func.sum(Payment.amount)).where(
        Payment.company_id == principal.company_id, Payment.type.in_(svc.visible_types(principal)), Payment.value_date == today)
        .group_by(Payment.status))).all()
    return {"date": today, "by_status": [{"status": s, "count": c, "amount_minor": a or 0} for s, c, a in rows]}


@router.get("/{pid}")
async def get_payment(pid: str, principal: Principal = Depends(require_any(*ANY_VIEW)), session: AsyncSession = Depends(get_session)):
    p = await _get(session, principal, pid)
    d = svc.payment_public(p)
    acct = await session.get(Account, p.from_account_id)
    d["from_account"] = f"{acct.nickname} {acct.account_mask}"
    if p.to_account_id:
        to = await session.get(Account, p.to_account_id)
        d["to_account"] = f"{to.nickname} {to.account_mask}"
    events = (await session.execute(select(PaymentEvent).where(PaymentEvent.payment_id == p.id).order_by(PaymentEvent.at))).scalars().all()
    uids = {e.actor_id for e in events if e.actor_id} | {p.created_by} if p.created_by else {e.actor_id for e in events if e.actor_id}
    users = {u.id: u for u in (await session.execute(select(User).where(User.id.in_([u for u in uids if u])))).scalars()}
    nm = lambda uid: f"{users[uid].first_name} {users[uid].last_name}" if uid in users else ("System" if not uid else uid)  # noqa: E731
    d["events"] = [{"from": e.from_status, "to": e.to_status, "actor": nm(e.actor_id), "reason": e.reason, "at": e.at} for e in events]
    d["created_by_name"] = nm(p.created_by)
    reqs = (await session.execute(select(ApprovalRequest).where(ApprovalRequest.entity_id.in_([p.id, p.payment_file_id or "-"]))
                                  .order_by(ApprovalRequest.created_at))).scalars().all()
    trail = []
    for r in reqs:
        decs = (await session.execute(select(ApprovalDecision).where(ApprovalDecision.request_id == r.id))).scalars().all()
        dusers = {u.id: u for u in (await session.execute(select(User).where(User.id.in_([x.approver_id for x in decs])))).scalars()}
        trail.append({"id": r.id, "status": r.status, "required": r.required_count, "approved": r.approved_count, "created_at": r.created_at,
                      "decisions": [{"by": f"{dusers[x.approver_id].first_name} {dusers[x.approver_id].last_name}" if x.approver_id in dusers else x.approver_id,
                                     "decision": x.decision, "comment": x.comment, "at": x.decided_at} for x in decs]})
    d["approvals"] = trail
    if p.batch_id:
        entries = (await session.execute(select(AchEntry).where(AchEntry.batch_id == p.batch_id).order_by(AchEntry.created_at))).scalars().all()
        d["entries"] = [{"id": e.id, "name": e.receiver_name, "account_mask": e.receiver_account_mask, "routing": e.receiver_routing,
                         "amount_minor": e.amount, "transaction_code": e.transaction_code, "trace": e.trace_number, "status": e.status,
                         "return_code": e.return_code, "noc_code": e.noc_code, "addenda": e.addenda} for e in entries]
    if p.output_file_id:
        f = await session.get(StoredFile, p.output_file_id)
        d["output_file"] = {"id": f.id, "name": f.original_name} if f else None
    await _v2_detail(session, p, d)
    d["can_cancel"] = p.status in state.CANCELLABLE and f"{svc.svc_of(p.type)}.payment.create" in principal.permissions
    d["can_recall"] = p.type in ("wire_domestic", "wire_intl") and p.status in ("sent", "acknowledged", "completed") and \
        not p.recall_status and "wire.payment.recall" in principal.permissions
    d["can_edit"] = p.status in ("draft", "rejected") and f"{svc.svc_of(p.type)}.payment.create" in principal.permissions
    return d


async def _v2_detail(session: AsyncSession, p: Payment, d: dict) -> None:
    """Processor, outbound file, acknowledgements, wire messages and any return (spec 8.11)."""
    from app.modules.acks.models import AckItem, AckRecord
    from app.modules.payables.models import OutboundFile, WireMessage
    d["processor_code"] = p.processor_code
    d["processor_ref"] = p.processor_ref
    d["fed_ref"] = p.fed_ref
    d["mode"] = p.mode
    d["status_detail"] = p.status_detail
    d["hold_reason"] = p.hold_reason
    d["end_to_end_id"] = p.end_to_end_id
    d["remittance"] = p.remittance_json or {}
    d["return_reason"] = p.return_reason
    d["recall_status"] = p.recall_status
    if p.outbound_file_id:
        of = await session.get(OutboundFile, p.outbound_file_id)
        if of:
            d["outbound_file"] = {"id": of.id, "filename": of.filename, "format": of.format, "status": of.status, "sent_at": of.sent_at,
                                  "ack_status": of.ack_status, "processor": of.processor_code, "transport": of.transport_code}
    items = (await session.execute(select(AckItem).where(AckItem.payment_id == p.id).order_by(AckItem.created_at))).scalars().all()
    recs = {r.id: r for r in (await session.execute(select(AckRecord).where(AckRecord.id.in_([i.ack_record_id for i in items])))).scalars()} if items else {}
    d["acknowledgements"] = [{"result": i.result, "codes": i.codes_json, "message": i.message, "format": recs[i.ack_record_id].format if i.ack_record_id in recs else "",
                              "file": recs[i.ack_record_id].filename if i.ack_record_id in recs else "", "at": i.created_at} for i in items]
    if p.type.startswith("wire"):
        msgs = (await session.execute(select(WireMessage).where(WireMessage.payment_id == p.id).order_by(WireMessage.at))).scalars().all()
        d["wire_messages"] = [{"direction": m.direction, "type": m.msg_type, "queue": m.queue, "at": m.at,
                               "summary": m.payload.splitlines()[0][:160]} for m in msgs]
    if p.payment_file_id:
        pf = await session.get(PaymentFile, p.payment_file_id)
        d["payment_file"] = {"id": pf.id, "name": pf.file_name} if pf else None


class PaymentIn(BaseModel):
    type: str | None = None
    from_account_id: str | None = None
    to_account_id: str | None = None
    amount_minor: int | None = None
    currency: str | None = None
    value_date: str | None = None
    beneficiary_id: str | None = None
    beneficiary: dict | None = None
    entries: list[dict] | None = None
    sec_code: str | None = None
    company_entry_description: str | None = None
    ach_direction: str | None = None
    addenda: str | None = None
    individual_id: str | None = None
    purpose: str | None = None
    obi: str | None = None
    charges: str | None = None
    fx_option: str | None = None
    check_number: str | None = None
    memo: str | None = None
    card_program: str | None = None
    template_id: str | None = None
    recurrence: dict | None = None
    acknowledge_duplicate: bool = False
    submit: bool = False
    expected_version: int | None = None


@router.post("/validate")
async def validate(body: PaymentIn, principal: Principal = Depends(require_any(*ANY_CREATE)), session: AsyncSession = Depends(get_session)):
    """Live validation for the wizard: returns field errors and warnings without saving."""
    tpl = await session.get(PaymentTemplate, body.template_id) if body.template_id else None
    try:
        clean, fe = await svc.validate_payment(session, principal, body.model_dump(), template=tpl)
    except ValidationFailed as e:
        return {"ok": False, "field_errors": e.field_errors, "message": e.message, "warnings": [], **e.extra}
    return {"ok": True, "field_errors": [], "warnings": fe.warnings, "amount_minor": clean["amount"], "beneficiary": clean["beneficiary_json"],
            "limit_remaining": clean["limit_remaining"]}


@router.post("")
async def create(body: PaymentIn, idempotency_key: str | None = Header(None), principal: Principal = Depends(require_any(*ANY_CREATE)),
                 session: AsyncSession = Depends(get_session)):
    p, fe = await svc.create_payment(session, principal, body.model_dump(), idempotency_key=idempotency_key)
    result = "draft"
    if body.submit:
        result = await svc.submit_payment(session, principal, p)
    msg = {"draft": f"Payment {p.reference} saved as a draft.",
           "pending_approval": f"Payment {p.reference} sent for approval. Another person must approve it before it is released.",
           "approved": f"Payment {p.reference} approved. It will be released on {p.value_date:%d %b %Y}."}[result]
    return {"id": p.id, "reference": p.reference, "status": p.status, "warnings": fe.warnings, "message": msg}


@router.put("/{pid}")
async def update(pid: str, body: PaymentIn, principal: Principal = Depends(require_any(*ANY_CREATE)), session: AsyncSession = Depends(get_session)):
    p = await _get(session, principal, pid)
    fe = await svc.update_payment(session, principal, p, body.model_dump())
    result = p.status
    if body.submit:
        result = await svc.submit_payment(session, principal, p)
    return {"id": p.id, "reference": p.reference, "status": result, "warnings": fe.warnings,
            "message": f"Payment {p.reference} saved." + (" Sent for approval." if result == "pending_approval" else "")}


@router.post("/{pid}/submit")
async def submit(pid: str, principal: Principal = Depends(require_any(*ANY_CREATE)), session: AsyncSession = Depends(get_session)):
    p = await _get(session, principal, pid)
    result = await svc.submit_payment(session, principal, p)
    return {"status": result, "reference": p.reference,
            "message": f"Payment {p.reference} sent for approval." if result == "pending_approval" else f"Payment {p.reference} approved."}


class ReasonIn(BaseModel):
    reason: str = ""


@router.post("/{pid}/cancel")
async def cancel(pid: str, body: ReasonIn, principal: Principal = Depends(require_any(*ANY_CREATE)), session: AsyncSession = Depends(get_session)):
    p = await _get(session, principal, pid)
    await svc.cancel_payment(session, principal, p, body.reason)
    return {"status": p.status, "message": f"Payment {p.reference} cancelled. Nothing will be sent."}


@router.post("/{pid}/recall")
async def recall(pid: str, body: ReasonIn, principal: Principal = Depends(require("wire.payment.recall")), session: AsyncSession = Depends(get_session)):
    p = await _get(session, principal, pid)
    out = await svc.recall_wire(session, principal, p, body.reason)
    return {**out, "reference": out["case_reference"]}


@router.post("/{pid}/reveal")
async def reveal(pid: str, principal: Principal = Depends(require("account.number.reveal")), session: AsyncSession = Depends(get_session)):
    p = await _get(session, principal, pid)
    det = p.details_json or {}
    full = decrypt(det["iban_enc"]) if det.get("iban_enc") else (decrypt(det["account_enc"]) if det.get("account_enc") else None)
    await audit.record(session, "account.reveal", entity_type="payment", entity_id=p.id, company_id=p.company_id,
                       summary=f"Revealed the beneficiary account on {p.reference}")
    return {"value": full, "expires_in": 30}


# ---------------------------------------------------------------- templates
class TemplateIn(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    type: str
    fields: dict
    locked_fields: list[str] = []
    expires_on: date | None = None


def tpl_dict(t: PaymentTemplate) -> dict:
    return {"id": t.id, "name": t.name, "type": t.type, "type_label": catalog.PAYMENT_TYPE_LABELS.get(t.type), "fields": t.fields_json,
            "locked_fields": t.locked_fields, "status": t.status, "expires_on": t.expires_on, "version": t.version, "updated_at": t.updated_at}


@router.get("/templates/list")
async def templates(principal: Principal = Depends(require("payments.template.view")), session: AsyncSession = Depends(get_session)):
    rows = (await session.execute(select(PaymentTemplate).where(PaymentTemplate.company_id == principal.company_id,
                                                                PaymentTemplate.type.in_(svc.visible_types(principal)))
                                  .order_by(PaymentTemplate.name))).scalars().all()
    return [tpl_dict(t) for t in rows]


def _tpl_perm(principal: Principal, ptype: str) -> None:
    perm = "ach.template.manage" if ptype == "ach" else "wire.template.manage" if ptype.startswith("wire") else f"{svc.svc_of(ptype)}.payment.create"
    if perm not in principal.permissions:
        raise Forbidden("You do not have access to manage these templates.")


@router.post("/templates")
async def create_template(body: TemplateIn, principal: Principal = Depends(require("payments.template.view")), session: AsyncSession = Depends(get_session)):
    if body.type not in svc.TYPES:
        raise ValidationFailed("Unknown payment type.")
    _tpl_perm(principal, body.type)
    t = PaymentTemplate(company_id=principal.company_id, type=body.type, name=body.name, fields_json=body.fields, locked_fields=body.locked_fields,
                        status="draft", expires_on=body.expires_on)
    session.add(t)
    await session.flush()
    await audit.record(session, "template.create", entity_type="payment_template", entity_id=t.id, company_id=t.company_id,
                       after=tpl_dict(t), summary=f"Template {t.name} created")
    status = await svc.template_submit(session, principal, t, f"New template {t.name}")
    return {"id": t.id, "status": status, "message": "Template sent for approval." if status == "pending_approval" else "Template ready to use."}


@router.put("/templates/{tid}")
async def update_template(tid: str, body: TemplateIn, principal: Principal = Depends(require("payments.template.view")),
                          session: AsyncSession = Depends(get_session)):
    t = await session.get(PaymentTemplate, tid)
    if t is None or t.company_id != principal.company_id:
        raise NotFound("Template not found.")
    _tpl_perm(principal, t.type)
    if t.status == "pending_approval":
        raise Conflict("This template is waiting for approval and cannot be changed now.")
    before = tpl_dict(t)
    t.name, t.fields_json, t.locked_fields, t.expires_on = body.name, body.fields, body.locked_fields, body.expires_on
    t.status = "draft"
    await audit.record(session, "template.update", entity_type="payment_template", entity_id=t.id, company_id=t.company_id, before=before,
                       after=tpl_dict(t), summary=f"Template {t.name} changed")
    status = await svc.template_submit(session, principal, t, f"Changed template {t.name}")
    return {"id": t.id, "status": status, "message": "Change sent for approval." if status == "pending_approval" else "Template saved."}


# ---------------------------------------------------------------- beneficiaries
class BeneficiaryIn(BaseModel):
    name: str = Field(min_length=1, max_length=140)
    account: str | None = None
    iban: str | None = None
    routing: str | None = None
    bic: str | None = None
    bank_name: str = ""
    address: dict = {}
    country: str = "US"


def ben_dict(b: Beneficiary) -> dict:
    return {"id": b.id, "name": b.name, "account_mask": b.account_mask, "routing_or_bic": b.routing_or_bic, "bank_name": b.bank_name,
            "address": b.address_json, "country": b.country, "verified_status": b.verified_status, "first_paid_at": b.first_paid_at,
            "has_iban": bool(b.iban_enc)}


@router.get("/beneficiaries/list")
async def beneficiaries(q: str | None = None, principal: Principal = Depends(require("payments.beneficiary.view")),
                        session: AsyncSession = Depends(get_session)):
    stmt = select(Beneficiary).where(Beneficiary.company_id == principal.company_id)
    if q:
        stmt = stmt.where(Beneficiary.name.ilike(f"%{q}%"))
    return [ben_dict(b) for b in (await session.execute(stmt.order_by(Beneficiary.name).limit(500))).scalars()]


@router.post("/beneficiaries")
async def create_beneficiary(body: BeneficiaryIn, principal: Principal = Depends(require("payments.beneficiary.manage")),
                             session: AsyncSession = Depends(get_session)):
    fe = svc.FieldErrors()
    if body.routing:
        await svc.validate_routing(session, body.routing, "ach", fe, "routing")
        fe.errors = [e for e in fe.errors if "cannot receive" not in e["message"]]
    if body.bic and not bic_valid(body.bic.upper()):
        fe.err("bic", "That BIC is not valid.")
    if body.iban and not iban_valid(body.iban):
        fe.err("iban", "The IBAN check digits are wrong.")
    if not (body.routing or body.bic):
        fe.err("routing", "Enter a routing number or a BIC.")
    if not (body.account or body.iban):
        fe.err("account", "Enter an account number or IBAN.")
    if fe.errors:
        raise ValidationFailed("Some fields need attention.", field_errors=fe.errors)
    acct = body.iban or body.account
    info = await svc.routing_info(session, body.routing) if body.routing else None
    b = Beneficiary(company_id=principal.company_id, name=body.name, account_enc=encrypt(body.account or body.iban), account_mask=mask(acct),
                    routing_or_bic=body.routing or body.bic.upper(), iban_enc=encrypt(body.iban.replace(" ", "").upper()) if body.iban else None,
                    bank_name=body.bank_name or (info.bank_name if info else ""), address_json=body.address, country=body.country)
    session.add(b)
    await session.flush()
    await audit.record(session, "beneficiary.create", entity_type="beneficiary", entity_id=b.id, company_id=b.company_id, after=ben_dict(b),
                       summary=f"Beneficiary {b.name} added")
    return {"id": b.id, "message": f"Beneficiary {b.name} saved."}


@router.post("/beneficiaries/{bid}/verify")
async def verify_beneficiary(bid: str, principal: Principal = Depends(require("payments.beneficiary.manage")), session: AsyncSession = Depends(get_session)):
    b = await session.get(Beneficiary, bid)
    if b is None or b.company_id != principal.company_id:
        raise NotFound("Beneficiary not found.")
    b.verified_status = "verified"
    await audit.record(session, "beneficiary.verify", entity_type="beneficiary", entity_id=b.id, company_id=b.company_id, summary=f"Verified {b.name}")
    return {"ok": True, "message": f"{b.name} marked as verified (call-back completed)."}


# ---------------------------------------------------------------- company maps
class CompanyMapIn(BaseModel):
    external_company_id: str = Field(min_length=1, max_length=60)
    beneficiary_id: str
    description: str = ""


@router.get("/company-maps/list")
async def company_maps(q: str | None = None, principal: Principal = Depends(require_any("payments.companymap.manage", *ANY_CREATE)),
                       session: AsyncSession = Depends(get_session)):
    stmt = select(CompanyMap, Beneficiary).join(Beneficiary, Beneficiary.id == CompanyMap.internal_company_id).where(CompanyMap.company_id == principal.company_id)
    if q:
        stmt = stmt.where(or_(CompanyMap.external_company_id.ilike(f"%{q}%"), Beneficiary.name.ilike(f"%{q}%")))
    rows = (await session.execute(stmt.order_by(CompanyMap.external_company_id).limit(200))).all()
    return [{"id": m.id, "external_company_id": m.external_company_id, "description": m.description, "beneficiary": ben_dict(b)} for m, b in rows]


@router.post("/company-maps")
async def create_company_map(body: CompanyMapIn, principal: Principal = Depends(require("payments.companymap.manage")),
                             session: AsyncSession = Depends(get_session)):
    b = await session.get(Beneficiary, body.beneficiary_id)
    if b is None or b.company_id != principal.company_id:
        raise ValidationFailed("Choose one of your beneficiaries.", field_errors=[{"field": "beneficiary_id", "message": "Required."}])
    exists = (await session.execute(select(CompanyMap).where(CompanyMap.company_id == principal.company_id,
                                                             func.upper(CompanyMap.external_company_id) == body.external_company_id.upper()))).scalars().first()
    if exists:
        raise Conflict("That external ID is already mapped.", field_errors=[{"field": "external_company_id", "message": "Already mapped."}])
    m = CompanyMap(company_id=principal.company_id, external_company_id=body.external_company_id.strip(), internal_company_id=b.id, description=body.description)
    session.add(m)
    await session.flush()
    await audit.record(session, "companymap.create", entity_type="company_map", entity_id=m.id, company_id=principal.company_id,
                       after={"external": m.external_company_id, "beneficiary": b.name}, summary=f"Mapped {m.external_company_id} to {b.name}")
    return {"id": m.id, "message": f"{m.external_company_id} now maps to {b.name}."}


@router.delete("/company-maps/{mid}")
async def delete_company_map(mid: str, principal: Principal = Depends(require("payments.companymap.manage")), session: AsyncSession = Depends(get_session)):
    m = await session.get(CompanyMap, mid)
    if m is None or m.company_id != principal.company_id:
        raise NotFound("Map not found.")
    await session.delete(m)
    await audit.record(session, "companymap.delete", entity_type="company_map", entity_id=mid, company_id=principal.company_id,
                       summary=f"Removed map {m.external_company_id}")
    return {"ok": True}


# ---------------------------------------------------------------- imports
@router.get("/imports/list")
async def imports(principal: Principal = Depends(require("ip.file.upload")), session: AsyncSession = Depends(get_session)):
    rows = (await session.execute(select(PaymentFile).where(PaymentFile.company_id == principal.company_id)
                                  .order_by(PaymentFile.created_at.desc()).limit(100))).scalars().all()
    return [imp_dict(i) for i in rows]


def imp_dict(i: PaymentFile) -> dict:
    return {"id": i.id, "file_name": i.file_name, "status": i.status, "mapping_run_id": i.mapping_run_id, "total_count": i.total_count,
            "total_amount": i.total_amount, "accepted_count": i.accepted_count, "rejected_count": i.rejected_count, "created_at": i.created_at,
            "from_account_id": i.from_account_id}


@router.post("/imports")
async def create_import(file: UploadFile = File(...), profile_id: str | None = Form(None), from_account_id: str | None = Form(None),
                        confirm_duplicate: bool = Form(False), control_count: str | None = Form(None), control_amount: str | None = Form(None),
                        principal: Principal = Depends(require("ip.file.upload")), session: AsyncSession = Depends(get_session)):
    from app.modules.mapping import engine
    data = await file.read()
    up = await storage.safe_upload(session, data, file.filename or "upload", owner_scope=f"company:{principal.company_id}",
                                   company_id=principal.company_id, allowed_types=["csv", "txt", "xlsx", "json", "xml"], max_size_mb=100,
                                   confirm_duplicate=confirm_duplicate)
    if up.outcome == "blocked" or up.file is None:
        await session.commit()
        return {"outcome": up.outcome, "checks": up.checks, "duplicate_of": up.duplicate_of, "message": up.message}
    ctrl = {}
    if control_count:
        ctrl["count"] = int(control_count)
    if control_amount:
        ctrl["amount_minor"] = int(round(float(control_amount.replace(",", "")) * 100))
    run = await engine.create_run(session, company_id=principal.company_id, file=up.file, profile_id=profile_id, purpose="payment_import",
                                  triggered_by=principal.id, control_input=ctrl)
    from app.core.context import get_ctx
    imp = PaymentFile(company_id=principal.company_id, stored_file_id=up.file.id, mapping_run_id=run.id, file_name=up.file.original_name,
                      status="mapping", from_account_id=from_account_id, channel="api" if get_ctx().channel == "api" else "web")
    session.add(imp)
    await session.commit()
    await engine.spawn(_import_pipeline(run.id, imp.id, from_account_id))
    return {"outcome": up.outcome, "checks": up.checks, "payment_file_id": imp.id, "run_id": run.id, "message": "File received. Mapping has started."}


async def _import_pipeline(run_id: str, imp_id: str, from_account_id: str | None) -> None:
    from app.core.db import sessionmaker
    from app.modules.mapping import engine
    from app.modules.mapping.models import MappingRun
    await engine.execute(run_id, default_account_id=from_account_id)
    async with sessionmaker()() as s:
        run = await s.get(MappingRun, run_id)
        imp = await s.get(PaymentFile, imp_id)
        st = run.stats_json or {}
        imp.status = "review" if run.status == "review" else ("failed" if run.status == "failed" else "mapping")
        imp.total_count = st.get("records_out", 0)
        imp.accepted_count = st.get("accepted", 0)
        imp.rejected_count = st.get("rejected", 0)
        imp.total_amount = st.get("accepted_amount_minor", 0)
        await s.commit()


@router.get("/imports/{iid}")
async def get_import(iid: str, principal: Principal = Depends(require("ip.file.upload")), session: AsyncSession = Depends(get_session)):
    from app.modules.mapping.models import MappingRun
    imp = await session.get(PaymentFile, iid)
    if imp is None or imp.company_id != principal.company_id:
        raise NotFound("Import not found.")
    run = await session.get(MappingRun, imp.mapping_run_id) if imp.mapping_run_id else None
    if run and imp.status == "mapping" and run.status in ("review", "failed"):
        st = run.stats_json or {}
        imp.status = "review" if run.status == "review" else "failed"
        imp.total_count, imp.accepted_count, imp.rejected_count = st.get("records_out", 0), st.get("accepted", 0), st.get("rejected", 0)
        imp.total_amount = st.get("accepted_amount_minor", 0)
    elif run and imp.status == "review":
        st = run.stats_json or {}
        imp.accepted_count, imp.rejected_count, imp.total_amount = st.get("accepted", 0), st.get("rejected", 0), st.get("accepted_amount_minor", 0)
    return {**imp_dict(imp), "run_status": run.status if run else None}


@router.post("/imports/{iid}/submit")
async def submit_import(iid: str, principal: Principal = Depends(require("ip.file.upload")), session: AsyncSession = Depends(get_session)):
    imp = await session.get(PaymentFile, iid)
    if imp is None or imp.company_id != principal.company_id:
        raise NotFound("Import not found.")
    if imp.status == "mapping":
        await get_import(iid, principal, session)
    res = await svc.submit_import(session, principal, imp)
    msg = (f"{res['count']} payments ({res['total_minor'] / 100:,.2f}) sent for approval as one import. Another person must approve it."
           if res["status"] == "pending_approval" else f"{res['count']} payments approved.")
    return {**res, "message": msg}


@router.post("/imports/{iid}/cancel")
async def cancel_import(iid: str, principal: Principal = Depends(require("ip.file.upload")), session: AsyncSession = Depends(get_session)):
    from app.modules.mapping.models import MappingRun
    imp = await session.get(PaymentFile, iid)
    if imp is None or imp.company_id != principal.company_id:
        raise NotFound("Import not found.")
    if imp.status not in ("mapping", "review", "failed"):
        raise Conflict("This import was already submitted.")
    imp.status = "cancelled"
    run = await session.get(MappingRun, imp.mapping_run_id)
    if run:
        run.status = "cancelled"
    await audit.record(session, "payment.import.cancel", entity_type="payment_import", entity_id=imp.id, company_id=imp.company_id,
                       summary=f"Import {imp.file_name} cancelled. Nothing was created.")
    return {"ok": True, "message": "Import cancelled. No payments were created."}
