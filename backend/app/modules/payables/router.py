"""Payables hub API.

Client (/api/payables): payment files with their journey graph, acknowledgements and how they are delivered.
Operations (/api/ops): outbound files, message monitor, transport monitor, wire end-of-day board, unmatched acknowledgements.
Configuration (/api/payables/routing): the routing diagram drawn from the processor, transport and window tables.
Every state change takes a reason (operations) and is audit-logged.
"""
from __future__ import annotations

from datetime import date

from fastapi import APIRouter, Depends
from fastapi.responses import Response
from pydantic import BaseModel
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.errors import Conflict, NotFound, ValidationFailed
from app.core.pagination import ListParams, apply_sort, list_params, paginate
from app.modules.acks import service as acks
from app.modules.acks.models import AckItem, AckRecord, CustomerAckDelivery
from app.modules.bank_config.service import current_rows
from app.modules.payables import service as pay
from app.modules.payables.models import AckPreference, OutboundFile, OutboundFileItem, WireMessage
from app.modules.payments.models import Payment, PaymentFile
from app.platform import audit, storage
from app.platform.deps import require, require_any
from app.platform.entitlements import Principal
from app.platform.models import Company, StoredFile

router = APIRouter(prefix="/api/payables", tags=["payables"])
ops = APIRouter(prefix="/api/ops", tags=["operations"])


def _reason(r: str | None) -> str:
    if not r or len(r.strip()) < 3:
        raise ValidationFailed("Give a reason for this action.", field_errors=[{"field": "reason", "message": "A reason is required."}])
    return r.strip()


class ReasonIn(BaseModel):
    reason: str = ""


def outbound_public(of: OutboundFile, companies: dict[str, str] | None = None) -> dict:
    return {"id": of.id, "filename": of.filename, "processor_code": of.processor_code, "vendor_profile_code": of.vendor_profile_code,
            "company_id": of.company_id, "company": (companies or {}).get(of.company_id, ""), "format": of.format, "item_count": of.item_count,
            "total_amount_minor": of.total_amount, "window_code": of.window_code, "window_date": of.window_date, "status": of.status,
            "transport_code": of.transport_code, "sent_at": of.sent_at, "ack_status": of.ack_status, "ack_at": of.ack_at,
            "is_null_file": of.is_null_file, "payment_file_id": of.payment_file_id, "attempts": of.attempts, "next_attempt_at": of.next_attempt_at,
            "last_error": of.last_error, "pgp_encrypted": of.pgp_encrypted, "created_at": of.created_at, "stored_file_id": of.stored_file_id}


def ack_public(r: AckRecord, companies: dict[str, str] | None = None) -> dict:
    return {"id": r.id, "processor_code": r.source_processor_code, "format": r.format, "filename": r.filename, "received_at": r.received_at,
            "parse_status": r.parse_status, "parse_error": r.parse_error, "match_status": r.match_status, "match_note": r.match_note,
            "company_id": r.company_id, "company": (companies or {}).get(r.company_id or "", ""), "outbound_file_id": r.outbound_file_id,
            "summary": (r.summary_json or {}).get("summary", ""), "file_result": (r.summary_json or {}).get("file_result")}


async def _company_names(session: AsyncSession) -> dict[str, str]:
    return {c.id: c.display_name for c in (await session.execute(select(Company))).scalars()}


# ====================================================================== client: payment files and journey
@router.get("/files")
async def list_files(params: ListParams = Depends(list_params), principal: Principal = Depends(require("ip.file.view")),
                     session: AsyncSession = Depends(get_session)):
    stmt = select(PaymentFile).where(PaymentFile.company_id == principal.company_id, PaymentFile.shadow.is_(False))
    if st := params.filters.get("status"):
        stmt = stmt.where(PaymentFile.status == st)
    if q := params.filters.get("q"):
        stmt = stmt.where(PaymentFile.file_name.ilike(f"%{q}%"))
    stmt = apply_sort(stmt, PaymentFile, params.sort, ["created_at", "file_name", "status", "total_amount"], "-created_at")

    def ser(f: PaymentFile) -> dict:
        return {"id": f.id, "file_name": f.file_name, "status": f.status, "channel": f.channel, "total_count": f.total_count,
                "total_amount_minor": f.total_amount, "accepted_count": f.accepted_count, "rejected_count": f.rejected_count,
                "by_type": f.by_type_json or {}, "received_at": f.received_at, "created_at": f.created_at}
    return await paginate(session, stmt, params, ser)


async def _journey_for(session: AsyncSession, pf: PaymentFile | None, payments: list[Payment]) -> dict:
    of_ids = {p.outbound_file_id for p in payments if p.outbound_file_id}
    outbound = list((await session.execute(select(OutboundFile).where(OutboundFile.id.in_(of_ids)))).scalars().all()) if of_ids else []
    acks_ = list((await session.execute(select(AckRecord).where(AckRecord.outbound_file_id.in_(of_ids))))
                 .scalars().all()) if of_ids else []
    prs = {p.code: p for p in await current_rows(session, "processors")}
    trs = {t.code: t for t in await current_rows(session, "transports")}
    return pay.journey(pf, payments, outbound, acks_, prs, trs)


@router.get("/files/{fid}")
async def get_file(fid: str, principal: Principal = Depends(require("ip.file.view")), session: AsyncSession = Depends(get_session)):
    pf = await session.get(PaymentFile, fid)
    if pf is None or pf.company_id != principal.company_id:
        raise NotFound("That payment file does not exist.")
    payments = list((await session.execute(select(Payment).where(Payment.payment_file_id == pf.id).order_by(Payment.created_at))).scalars().all())
    by_status: dict[str, int] = {}
    for p in payments:
        by_status[p.status] = by_status.get(p.status, 0) + 1
    return {"id": pf.id, "file_name": pf.file_name, "status": pf.status, "channel": pf.channel, "received_at": pf.received_at,
            "total_count": pf.total_count, "total_amount_minor": pf.total_amount, "by_type": pf.by_type_json or {}, "by_status": by_status,
            "payments": [{"id": p.id, "reference": p.reference, "type": p.type, "status": p.status, "amount_minor": p.amount, "currency": p.currency,
                          "beneficiary": (p.beneficiary_json or {}).get("name"), "processor_code": p.processor_code, "status_detail": p.status_detail,
                          "outbound_file_id": p.outbound_file_id} for p in payments],
            "journey": await _journey_for(session, pf, payments)}


@router.get("/payments/{pid}/journey")
async def payment_journey(pid: str, principal: Principal = Depends(require_any("ip.file.view", "ach.payment.view", "wire.payment.view",
                                                                              "check.payment.view", "card.payment.view")),
                          session: AsyncSession = Depends(get_session)):
    p = await session.get(Payment, pid)
    if p is None or p.company_id != principal.company_id:
        raise NotFound("That payment does not exist.")
    pf = await session.get(PaymentFile, p.payment_file_id) if p.payment_file_id else None
    return await _journey_for(session, pf, [p])


# ====================================================================== client: acknowledgements
@router.get("/acks")
async def list_acks(params: ListParams = Depends(list_params), principal: Principal = Depends(require("ip.ack.view")),
                    session: AsyncSession = Depends(get_session)):
    stmt = select(CustomerAckDelivery).where(CustomerAckDelivery.company_id == principal.company_id)
    if pr := params.filters.get("processor"):
        stmt = stmt.where(CustomerAckDelivery.processor_code == pr)
    stmt = apply_sort(stmt, CustomerAckDelivery, params.sort, ["created_at", "filename", "processor_code", "status"], "-created_at")
    recs: dict[str, AckRecord] = {}

    async def load(items):
        ids = [d.ack_record_id for d in items]
        for r in (await session.execute(select(AckRecord).where(AckRecord.id.in_(ids)))).scalars():
            recs[r.id] = r
    page = await paginate(session, stmt, params, lambda d: d)
    await load(page["items"])
    page["items"] = [{"id": d.id, "filename": d.filename, "processor_code": d.processor_code, "format": d.format, "channel": d.channel,
                      "status": d.status, "delivered_at": d.delivered_at, "downloaded_at": d.downloaded_at, "error": d.error, "created_at": d.created_at,
                      "stored_file_id": d.stored_file_id,
                      "summary": (recs[d.ack_record_id].summary_json or {}).get("summary", "") if d.ack_record_id in recs else "",
                      "source_format": recs[d.ack_record_id].format if d.ack_record_id in recs else ""} for d in page["items"]]
    return page


@router.get("/acks/{did}/download")
async def download_ack(did: str, principal: Principal = Depends(require("ip.ack.view")), session: AsyncSession = Depends(get_session)):
    d = await session.get(CustomerAckDelivery, did)
    if d is None or d.company_id != principal.company_id or not d.stored_file_id:
        raise NotFound("That acknowledgement does not exist.")
    f = await session.get(StoredFile, d.stored_file_id)
    if d.downloaded_at is None:
        from app.core.db import utcnow
        d.downloaded_at = utcnow()
    await audit.record(session, "ip.ack.download", entity_type="customer_ack_delivery", entity_id=d.id, company_id=d.company_id,
                       summary=f"Acknowledgement {d.filename} downloaded")
    return Response(storage.read_file(f), media_type="application/octet-stream", headers={"Content-Disposition": f'attachment; filename="{d.filename}"'})


PREF_DELIVERY = ("in_app", "mailbox", "webhook", "email")
PREF_FORMAT = ("csv", "x12_passthrough", "custom")


@router.get("/ack-preferences")
async def get_prefs(principal: Principal = Depends(require_any("ip.ack.view", "ip.ack.manage")), session: AsyncSession = Depends(get_session)):
    prs = [p for p in await current_rows(session, "processors") if p.enabled]
    rows = {r.processor_code: r for r in (await session.execute(select(AckPreference).where(AckPreference.company_id == principal.company_id))).scalars()}
    return {"items": [{"processor_code": p.code, "processor": p.name, "delivery": rows[p.code].delivery if p.code in rows else "in_app",
                       "format": rows[p.code].format if p.code in rows else "csv", "webhook_url": rows[p.code].webhook_url if p.code in rows else "",
                       "email": rows[p.code].email if p.code in rows else "", "mapping_profile_id": rows[p.code].mapping_profile_id if p.code in rows else None,
                       "x12_available": "x12" in (p.inbound_format or "")} for p in prs],
            "delivery_options": PREF_DELIVERY, "format_options": PREF_FORMAT}


class PrefIn(BaseModel):
    delivery: str
    format: str = "csv"
    webhook_url: str = ""
    email: str = ""
    mapping_profile_id: str | None = None


@router.put("/ack-preferences/{processor_code}")
async def put_pref(processor_code: str, body: PrefIn, principal: Principal = Depends(require("ip.ack.manage")),
                   session: AsyncSession = Depends(get_session)):
    errs = []
    if body.delivery not in PREF_DELIVERY:
        errs.append({"field": "delivery", "message": "Choose in-app, mailbox, webhook or email."})
    if body.format not in PREF_FORMAT:
        errs.append({"field": "format", "message": "Choose CSV, X12 passed through, or a custom layout."})
    if body.delivery == "webhook" and not body.webhook_url.startswith(("https://", "mock://")):
        errs.append({"field": "webhook_url", "message": "Enter an https address for the webhook."})
    if body.delivery == "email" and "@" not in body.email:
        errs.append({"field": "email", "message": "Enter the email address."})
    if body.format == "custom" and not body.mapping_profile_id:
        errs.append({"field": "mapping_profile_id", "message": "Choose the mapping profile that defines the layout."})
    if errs:
        raise ValidationFailed("Some fields need attention.", field_errors=errs)
    row = (await session.execute(select(AckPreference).where(AckPreference.company_id == principal.company_id,
                                                             AckPreference.processor_code == processor_code))).scalars().first()
    before = None
    if row is None:
        row = AckPreference(company_id=principal.company_id, processor_code=processor_code)
        session.add(row)
    else:
        before = {"delivery": row.delivery, "format": row.format}
    row.delivery, row.format, row.webhook_url, row.email, row.mapping_profile_id = (body.delivery, body.format, body.webhook_url, body.email,
                                                                                    body.mapping_profile_id)
    await audit.record(session, "ip.ack.preference", entity_type="ack_preference", entity_id=processor_code, company_id=principal.company_id,
                       before=before, after={"delivery": body.delivery, "format": body.format},
                       summary=f"Acknowledgements from {processor_code} now delivered by {body.delivery} ({body.format})")
    return {"message": "Saved."}


# ====================================================================== configuration: routing diagram
@router.get("/routing")
async def routing(principal: Principal = Depends(require("config.view")), session: AsyncSession = Depends(get_session)):
    prs = await current_rows(session, "processors")
    trs = {t.code: t for t in await current_rows(session, "transports")}
    wins = await current_rows(session, "windows")
    vps = await current_rows(session, "vendor_profiles")
    nodes, edges = [], []
    types = sorted({t for p in prs for t in (p.payment_types or [])})
    from app.platform.catalog import PAYMENT_TYPE_LABELS
    labels = {**PAYMENT_TYPE_LABELS, "card_visa": "Card (VISA)", "card_bora": "Card (BORA)", "settlement": "Card settlement"}
    for t in types:
        nodes.append({"id": f"type:{t}", "type": "paytype", "label": labels.get(t, t)})
    for p in prs:
        ws = [w for w in wins if w.processor_code == p.code]
        nodes.append({"id": f"proc:{p.code}", "type": "processor", "label": p.name, "status": "live" if p.enabled else "disabled",
                      "detail": {"mode": p.mode, "format": p.inbound_format, "acks": p.ack_formats, "windows": [w.cutoff_local_time for w in ws],
                                 "profiles": len([v for v in vps if v.processor_code == p.code])}})
        for t in p.payment_types or []:
            edges.append({"id": f"e:{t}:{p.code}", "source": f"type:{t}", "target": f"proc:{p.code}"})
        tr = trs.get(p.transport_code)
        if tr:
            if not any(n["id"] == f"tr:{tr.code}" for n in nodes):
                nodes.append({"id": f"tr:{tr.code}", "type": "transport", "label": tr.name, "status": "live" if tr.enabled else "disabled",
                              "detail": {"kind": tr.kind, "pgp": bool(tr.pgp_key_code), "sign": tr.sign}})
            edges.append({"id": f"e:{p.code}:{tr.code}", "source": f"proc:{p.code}", "target": f"tr:{tr.code}"})
    return {"nodes": nodes, "edges": edges}


# ====================================================================== operations: outbound files
@ops.get("/outbound")
async def list_outbound(params: ListParams = Depends(list_params), principal: Principal = Depends(require("ops.fileload.view")),
                        session: AsyncSession = Depends(get_session)):
    stmt = select(OutboundFile).where(OutboundFile.shadow.is_(False))
    f = params.filters
    if f.get("status"):
        stmt = stmt.where(OutboundFile.status == f["status"])
    if f.get("processor"):
        stmt = stmt.where(OutboundFile.processor_code == f["processor"])
    if f.get("company_id"):
        stmt = stmt.where(OutboundFile.company_id == f["company_id"])
    if f.get("q"):
        stmt = stmt.where(OutboundFile.filename.ilike(f"%{f['q']}%"))
    stmt = apply_sort(stmt, OutboundFile, params.sort, ["created_at", "filename", "status", "processor_code", "sent_at"], "-created_at")
    names = await _company_names(session)
    return await paginate(session, stmt, params, lambda o: outbound_public(o, names))


@ops.get("/outbound/{oid}")
async def get_outbound(oid: str, principal: Principal = Depends(require("ops.fileload.view")), session: AsyncSession = Depends(get_session)):
    of = await session.get(OutboundFile, oid)
    if of is None:
        raise NotFound("That outbound file does not exist.")
    items = (await session.execute(select(OutboundFileItem).where(OutboundFileItem.outbound_file_id == of.id))).scalars().all()
    pids = [i.payment_id for i in items]
    ps = {p.id: p for p in (await session.execute(select(Payment).where(Payment.id.in_(pids)))).scalars()} if pids else {}
    recs = (await session.execute(select(AckRecord).where(AckRecord.outbound_file_id == of.id).order_by(AckRecord.received_at))).scalars().all()
    names = await _company_names(session)
    return {**outbound_public(of, names), "control": of.control_json,
            "items": [{"item_ref": i.item_ref, "payment_id": i.payment_id, "reference": ps[i.payment_id].reference if i.payment_id in ps else "",
                       "status": ps[i.payment_id].status if i.payment_id in ps else "", "amount_minor": ps[i.payment_id].amount if i.payment_id in ps else 0}
                      for i in items],
            "acknowledgements": [ack_public(r, names) for r in recs]}


@ops.get("/outbound/{oid}/download")
async def download_outbound(oid: str, principal: Principal = Depends(require("ops.fileload.view")), session: AsyncSession = Depends(get_session)):
    of = await session.get(OutboundFile, oid)
    if of is None or not of.stored_file_id:
        raise NotFound("That outbound file does not exist.")
    f = await session.get(StoredFile, of.stored_file_id)
    await audit.record(session, "ops.outbound.download", entity_type="outbound_file", entity_id=of.id, company_id=of.company_id,
                       summary=f"Outbound file {of.filename} downloaded (before encryption)")
    return Response(storage.read_file(f), media_type="application/octet-stream", headers={"Content-Disposition": f'attachment; filename="{of.filename}"'})


@ops.post("/outbound/{oid}/reprocess")
async def reprocess(oid: str, body: ReasonIn, principal: Principal = Depends(require("ops.outbound.reprocess")),
                    session: AsyncSession = Depends(get_session)):
    reason = _reason(body.reason)
    of = await session.get(OutboundFile, oid)
    if of is None:
        raise NotFound("That outbound file does not exist.")
    ok = await pay.reprocess_outbound(session, of, reason)
    return {"message": f"{of.filename} was sent again." if ok else f"{of.filename} could not be sent: {of.last_error}", "ok": ok}


# ====================================================================== operations: message monitor
@ops.get("/messages/triage")
async def messages_triage(queue: str | None = None, principal: Principal = Depends(require("ops.message.view")),
                          session: AsyncSession = Depends(get_session)):
    """Why messages are in backout and the likely fix (AI when enabled, top issues by count otherwise)."""
    from app.modules.ai.service import message_triage
    from app.platform.messaging import MqMessage
    stmt = select(MqMessage).where(MqMessage.status == "backout")
    if queue:
        stmt = stmt.where(MqMessage.queue == queue)
    rows = (await session.execute(stmt.order_by(MqMessage.put_at.desc()).limit(500))).scalars().all()
    return await message_triage([{"id": m.id, "queue": m.origin_queue or m.queue, "msg_type": m.msg_type, "last_error": m.last_error} for m in rows])


@ops.get("/messages")
async def messages(params: ListParams = Depends(list_params), principal: Principal = Depends(require("ops.message.view")),
                   session: AsyncSession = Depends(get_session)):
    from app.platform.messaging import MqMessage, queue_stats, serialize
    stmt = select(MqMessage)
    f = params.filters
    if f.get("queue"):
        stmt = stmt.where(MqMessage.queue == f["queue"])
    if f.get("status"):
        stmt = stmt.where(MqMessage.status == f["status"])
    if f.get("q"):
        stmt = stmt.where(or_(MqMessage.correlation_id == f["q"], MqMessage.payload.ilike(f"%{f['q']}%")))
    stmt = apply_sort(stmt, MqMessage, params.sort, ["put_at", "queue", "status"], "-put_at")
    page = await paginate(session, stmt, params, serialize)
    page["queues"] = await queue_stats(session)
    return page


@ops.get("/messages/{mid}")
async def message(mid: str, principal: Principal = Depends(require("ops.message.view")), session: AsyncSession = Depends(get_session)):
    from app.platform.messaging import MqMessage, serialize
    m = await session.get(MqMessage, mid)
    if m is None:
        raise NotFound("That message does not exist.")
    related = (await session.execute(select(MqMessage).where(MqMessage.correlation_id == m.correlation_id, MqMessage.id != m.id)
                                     .order_by(MqMessage.put_at))).scalars().all() if m.correlation_id else []
    return {**serialize(m, with_payload=True), "related": [serialize(r) for r in related]}


@ops.post("/messages/{mid}/replay")
async def replay(mid: str, body: ReasonIn, principal: Principal = Depends(require("ops.message.replay")),
                 session: AsyncSession = Depends(get_session)):
    from app.platform.messaging import transport as mq
    reason = _reason(body.reason)
    m = await mq.replay(session, mid)
    await audit.record(session, "ops.message.replay", entity_type="mq_message", entity_id=mid, reason=reason,
                       summary=f"Backed-out message replayed to {m.queue}")
    return {"message": f"Replayed to {m.queue}.", "id": m.id}


# ====================================================================== operations: transport monitor
@ops.get("/transports")
async def transports_monitor(principal: Principal = Depends(require("ops.transport.view")), session: AsyncSession = Depends(get_session)):
    out = []
    since = date.today()
    for t in await current_rows(session, "transports"):
        rows = (await session.execute(select(OutboundFile.status, func.count()).where(OutboundFile.transport_code == t.code,
                                                                                      OutboundFile.shadow.is_(False))
                                      .group_by(OutboundFile.status))).all()
        counts = {s: c for s, c in rows}
        last = (await session.execute(select(OutboundFile).where(OutboundFile.transport_code == t.code).order_by(OutboundFile.created_at.desc())
                                      .limit(1))).scalars().first()
        failing = counts.get("failed", 0) + counts.get("sending", 0)
        out.append({"code": t.code, "name": t.name, "kind": t.kind, "enabled": t.enabled, "pgp_key_code": t.pgp_key_code, "sign": t.sign,
                    "config": {k: v for k, v in (t.config_json or {}).items() if "password" not in k and "secret" not in k},
                    "counts": counts, "health": "disabled" if not t.enabled else ("failing" if failing else "live"),
                    "last_file": last.filename if last else None, "last_at": last.created_at if last else None})
    return {"items": out, "as_of": since}


@ops.post("/transports/{code}/test")
async def transport_test(code: str, principal: Principal = Depends(require("ops.transport.test")), session: AsyncSession = Depends(get_session)):
    from mocks.runner import send_test
    t = await pay.transport_row(session, code)
    res = await send_test(session, t)
    await audit.record(session, "ops.transport.test", entity_type="transport", entity_id=code, outcome="success" if res["ok"] else "failure",
                       summary=f"Transport test on {code}: {res['detail']}")
    return res


# ====================================================================== operations: wire end-of-day board
def _wire_row(p: Payment, names: dict[str, str]) -> dict:
    return {"id": p.id, "reference": p.reference, "company": names.get(p.company_id, ""), "company_id": p.company_id, "amount_minor": p.amount,
            "currency": p.currency, "status": p.status, "status_detail": p.status_detail, "beneficiary": (p.beneficiary_json or {}).get("name"),
            "processor_ref": p.processor_ref, "updated_at": p.updated_at}


@ops.get("/wire-eod")
async def wire_eod(day: date | None = None, principal: Principal = Depends(require("ops.wire.eod")), session: AsyncSession = Depends(get_session)):
    from app.modules.payables.models import BusinessDayClose
    from app.platform.calendar import local_today
    day = day or local_today()
    items = await pay.wire_eod_items(session, day)
    names = await _company_names(session)
    closed = (await session.execute(select(BusinessDayClose).where(BusinessDayClose.day == day))).scalars().first()
    return {"day": day, "items": [_wire_row(p, names) for p in items], "closed": bool(closed),
            "closed_at": closed.created_at if closed else None, "hours": dict(zip(("open", "close"), await pay.wire_hours(session)))}


@ops.get("/wire-eod/{pid}/messages")
async def wire_messages(pid: str, principal: Principal = Depends(require("ops.wire.eod")), session: AsyncSession = Depends(get_session)):
    msgs = (await session.execute(select(WireMessage).where(WireMessage.payment_id == pid).order_by(WireMessage.at))).scalars().all()
    return {"items": [{"direction": m.direction, "type": m.msg_type, "queue": m.queue, "at": m.at, "payload": m.payload, "status": m.status}
                      for m in msgs]}


@ops.post("/wire-eod/{pid}/query")
async def wire_query(pid: str, principal: Principal = Depends(require("ops.wire.eod")), session: AsyncSession = Depends(get_session)):
    p = await session.get(Payment, pid)
    if p is None:
        raise NotFound("That wire does not exist.")
    return {"message": await pay.query_wire_status(session, p)}


@ops.post("/wire-eod/{pid}/unsuccessful")
async def wire_unsuccessful(pid: str, body: ReasonIn, principal: Principal = Depends(require("ops.wire.eod")),
                            session: AsyncSession = Depends(get_session)):
    reason = _reason(body.reason)
    p = await session.get(Payment, pid)
    if p is None:
        raise NotFound("That wire does not exist.")
    await pay.mark_wire_unsuccessful(session, principal, p, reason)
    return {"message": f"{p.reference} marked unsuccessful. The approvers were told."}


class CloseIn(BaseModel):
    day: date
    reason: str = ""


@ops.post("/wire-eod/close")
async def wire_close(body: CloseIn, principal: Principal = Depends(require("ops.wire.eod")), session: AsyncSession = Depends(get_session)):
    reason = _reason(body.reason)
    await pay.close_day(session, principal, body.day, reason)
    return {"message": f"Wire business day {body.day:%d %b %Y} closed."}


# ====================================================================== operations: unmatched acknowledgements
@ops.get("/unmatched-acks")
async def unmatched(params: ListParams = Depends(list_params), principal: Principal = Depends(require("ops.ack.manage")),
                    session: AsyncSession = Depends(get_session)):
    st = params.filters.get("status") or "unmatched"
    stmt = select(AckRecord).where(AckRecord.match_status == st) if st != "all" else select(AckRecord)
    stmt = apply_sort(stmt, AckRecord, params.sort, ["received_at", "filename", "source_processor_code"], "-received_at")
    names = await _company_names(session)
    return await paginate(session, stmt, params, lambda r: ack_public(r, names))


@ops.get("/unmatched-acks/{aid}")
async def unmatched_detail(aid: str, principal: Principal = Depends(require("ops.ack.manage")), session: AsyncSession = Depends(get_session)):
    r = await session.get(AckRecord, aid)
    if r is None:
        raise NotFound("That acknowledgement does not exist.")
    items = (await session.execute(select(AckItem).where(AckItem.ack_record_id == r.id))).scalars().all()
    hints = (r.summary_json or {}).get("hints") or {}
    # candidates: recent outbound files to the same processor
    cands = (await session.execute(select(OutboundFile).where(OutboundFile.processor_code == r.source_processor_code, OutboundFile.shadow.is_(False))
                                   .order_by(OutboundFile.created_at.desc()).limit(10))).scalars().all()
    names = await _company_names(session)
    content = ""
    if r.stored_file_id:
        f = await session.get(StoredFile, r.stored_file_id)
        content = storage.read_file(f)[:4000].decode("utf-8", "replace") if f else ""
    return {**ack_public(r, names), "hints": hints, "content": content,
            "items": [{"level": i.level, "result": i.result, "codes": i.codes_json, "message": i.message, "ref": i.ref, "payment_id": i.payment_id}
                      for i in items],
            "candidates": [outbound_public(o, names) for o in cands]}


class LinkIn(BaseModel):
    outbound_file_id: str
    reason: str = ""


@ops.post("/unmatched-acks/{aid}/link")
async def link(aid: str, body: LinkIn, principal: Principal = Depends(require("ops.ack.manage")), session: AsyncSession = Depends(get_session)):
    reason = _reason(body.reason)
    r = await session.get(AckRecord, aid)
    if r is None:
        raise NotFound("That acknowledgement does not exist.")
    await acks.link_unmatched(session, principal, r, body.outbound_file_id, reason)
    if r.match_status == "unmatched":
        raise Conflict(r.match_note or "The acknowledgement still does not match one customer.")
    return {"message": "Linked. The customer has been sent the acknowledgement."}


@ops.post("/unmatched-acks/{aid}/dismiss")
async def dismiss(aid: str, body: ReasonIn, principal: Principal = Depends(require("ops.ack.manage")), session: AsyncSession = Depends(get_session)):
    reason = _reason(body.reason)
    r = await session.get(AckRecord, aid)
    if r is None:
        raise NotFound("That acknowledgement does not exist.")
    await acks.dismiss_unmatched(session, principal, r, reason)
    return {"message": "Dismissed."}
