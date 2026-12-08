"""Integrated payables (spec 8): route approved payments to their processor, build outbound files with
filename isolation, send them over the processor's transport per mode (batch windows, real time, on receipt),
and run wires over MQ with an end-of-day board.

TreasuryHub is not the system of record: the processor's acknowledgements move payments to their final state
(see modules/acks).
"""
from __future__ import annotations

import logging
from collections import defaultdict
from datetime import date, datetime, time, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.context import get_ctx
from app.core.db import utcnow
from app.core.errors import Conflict, NotFound, ValidationFailed
from app.core.security import decrypt
from app.modules.bank_config import models as C
from app.modules.bank_config.service import current_rows, get_setting
from app.modules.payables.filenames import unique_name
from app.modules.payables.models import (BusinessDayClose, CardProgram, CheckStock, LodgedAccount, OutboundFile, OutboundFileItem,
                                         WindowRun, WireMessage)
from app.modules.payments import state
from app.modules.payments.models import AchBatch, AchEntry, Payment, PaymentFile
from app.platform import audit, storage
from app.platform.calendar import current_filter, holiday_set, is_business_day, local_now, local_today, next_business_day
from app.platform.models import Account, Bank, Company
from app import processors, transports

log = logging.getLogger("treasuryhub.payables")

WIRE_REQUEST_QUEUE = "wires.request"
WIRE_REPLY_QUEUE = "wires.reply"


# ------------------------------------------------------------------ routing
def route_key(p: Payment) -> str:
    if p.type == "card":
        return f"card_{(p.details_json or {}).get('network') or 'visa'}"
    return p.type


async def processors_by_route(session: AsyncSession) -> dict[str, C.Processor]:
    out = {}
    for pr in await current_rows(session, "processors"):
        if not pr.enabled:
            continue
        for t in pr.payment_types or []:
            out.setdefault(t, pr)
    return out


async def processor(session: AsyncSession, code: str) -> C.Processor:
    row = (await session.execute(select(C.Processor).where(current_filter(C.Processor), C.Processor.code == code))).scalars().first()
    if row is None:
        raise NotFound(f"Processor {code} is not configured.")
    return row


async def transport_row(session: AsyncSession, code: str) -> C.Transport:
    row = (await session.execute(select(C.Transport).where(current_filter(C.Transport), C.Transport.code == code))).scalars().first()
    if row is None:
        raise NotFound(f"Transport {code} is not configured.")
    return row


async def vendor_profile_for(session: AsyncSession, processor_code: str, company_id: str) -> C.VendorProfile | None:
    rows = (await session.execute(select(C.VendorProfile).where(current_filter(C.VendorProfile), C.VendorProfile.processor_code == processor_code))).scalars().all()
    own = [r for r in rows if r.company_id == company_id]
    if own:
        return own[0]
    return next((r for r in rows if not r.company_id), None)


async def layout(session: AsyncSession, code: str) -> dict | None:
    if not code:
        return None
    row = (await session.execute(select(C.FixedLayout).where(current_filter(C.FixedLayout), C.FixedLayout.code == code))).scalars().first()
    if row is None:
        return None
    return {**(row.record_types_json or {}), "record_length": row.record_length}


async def windows_for(session: AsyncSession, processor_code: str) -> list[C.ProcessingWindow]:
    rows = (await session.execute(select(C.ProcessingWindow).where(current_filter(C.ProcessingWindow),
                                                                  C.ProcessingWindow.processor_code == processor_code))).scalars().all()
    return sorted(rows, key=lambda w: w.cutoff_local_time)


def _at(d: date, hhmm: str) -> datetime:
    h, m = hhmm.split(":")
    return datetime.combine(d, time(int(h), int(m)))


async def next_window(session: AsyncSession, processor_code: str, now: datetime | None = None) -> tuple[C.ProcessingWindow | None, date | None]:
    """The first window whose cut-off is still ahead (business days only); after the last cut-off, roll to the next business day."""
    now = now or local_now()
    wins = await windows_for(session, processor_code)
    if not wins:
        return None, None
    hol = await holiday_set(session)
    d = now.date()
    for _ in range(10):
        if is_business_day(d, hol):
            for w in wins:
                if _at(d, w.cutoff_local_time) > now:
                    return w, d
        d = next_business_day(d, hol)
        now = datetime.combine(d, time(0, 0))
    return wins[0], d


async def wire_hours(session: AsyncSession) -> tuple[str, str]:
    v = await get_setting(session, "wire_hours") or {}
    return v.get("open", "08:00"), v.get("close", "18:00")


async def wires_open(session: AsyncSession, now: datetime | None = None) -> bool:
    now = now or local_now()
    hol = await holiday_set(session)
    if not (await get_setting(session, "wire_hours") or {}).get("all_days") and not is_business_day(now.date(), hol):
        return False
    o, c = await wire_hours(session)
    return _at(now.date(), o) <= now < _at(now.date(), c)


async def next_wire_opening(session: AsyncSession, now: datetime | None = None) -> datetime:
    now = now or local_now()
    o, _ = await wire_hours(session)
    hol = await holiday_set(session)
    d = now.date()
    if is_business_day(d, hol) and now < _at(d, o):
        return _at(d, o)
    return _at(next_business_day(d, hol), o)


# ------------------------------------------------------------------ canonical items
async def canonical_items(session: AsyncSession, p: Payment) -> list[dict]:
    from app.modules.payments.service import payment_to_canonical
    recs = await payment_to_canonical(session, p)
    det = p.details_json or {}
    out = []
    for i, r in enumerate(recs):
        r = dict(r)
        r["payment_id"] = p.id
        r["item_key"] = p.id if len(recs) == 1 else f"{p.id}:{i}"
        r["end_to_end_id"] = p.end_to_end_id or r.get("end_to_end_id") or p.reference
        if len(recs) > 1:
            r["end_to_end_id"] = f"{r['end_to_end_id']}-{i + 1}"
        r["remittance"] = {**(r.get("remittance") or {}), **(p.remittance_json or {})}
        r["check"] = {**(r.get("check") or {}), "deliver_by": det.get("deliver_by") or "mail"}
        r["wire"] = {**(r.get("wire") or {}), "obi": det.get("obi") or ""}
        if p.type == "card":
            r["card"] = {"network": det.get("network") or "visa", "buyer_id": p.buyer_id or det.get("buyer_id"), "supplier_id": det.get("supplier_id"),
                         "alias_account": det.get("alias_account") or ""}
        out.append(r)
    return out


async def send_context(session: AsyncSession, pr: C.Processor, company_id: str, vp: C.VendorProfile | None, *, null_file: bool = False,
                       shadow: bool = False) -> processors.SendContext:
    bank = (await session.execute(select(Bank))).scalars().first()
    comp = await session.get(Company, company_id)
    since = datetime.combine(date.today(), time(0, 0))
    seq = (await session.execute(select(func.count(OutboundFile.id)).where(OutboundFile.company_id == company_id,
                                                                            OutboundFile.processor_code == pr.code,
                                                                            OutboundFile.vendor_profile_code == (vp.code if vp else ""),
                                                                            OutboundFile.created_at >= since, OutboundFile.shadow.is_(False)))).scalar() or 0
    icn = (await session.execute(select(func.count(OutboundFile.id)).where(OutboundFile.processor_code == pr.code))).scalar() or 0
    stock = (await session.execute(select(CheckStock).where(CheckStock.company_id == company_id))).scalars().first()
    return processors.SendContext(
        bank={"name": bank.name, "short_name": bank.short_name, "routing_number": bank.routing_number, "immediate_origin": bank.immediate_origin,
              "immediate_destination": bank.immediate_destination, "bic": bank.bic},
        company={"id": comp.id, "name": comp.display_name, "code": comp.company_code, "ach_company_id": comp.ach_company_id},
        processor=pr, vendor_profile=vp, layout=await layout(session, pr.layout_code),
        print_layout=await layout(session, "check_print") if pr.inbound_format == "check_issue" else None,
        file_seq=seq, interchange_control=icn + 1, when=datetime.now(),
        check_stock={"logo_ref": stock.logo_ref, "signature_ref": stock.signature_ref} if stock else {}, null_file=null_file, shadow=shadow)


# ------------------------------------------------------------------ after approval
async def dispatch_approved(session: AsyncSession, p: Payment) -> None:
    """Called once a payment is approved: schedule it, hold it, or queue it for its processor."""
    if p.type in ("book", "instant"):
        return  # v1 extras keep the v1 release path
    routes = await processors_by_route(session)
    pr = routes.get(route_key(p))
    if pr is None:
        await state.transition(session, p, "held", who="system", actor_id=None, reason=f"No processor is configured for {route_key(p)}")
        p.hold_reason = "No processor configured"
        return
    p.processor_code = pr.code
    p.mode = pr.mode
    if p.value_date > local_today():
        if p.status != "scheduled":
            await state.transition(session, p, "scheduled", who="system", actor_id=None, reason=f"Waiting for value date {p.value_date:%d %b %Y}")
        return
    await queue_payment(session, p, pr)


async def queue_payment(session: AsyncSession, p: Payment, pr: C.Processor) -> None:
    if pr.mode == "realtime":
        if not await wires_open(session):
            opening = await next_wire_opening(session)
            p.hold_reason = f"Received outside wire hours. Releases at opening ({opening:%a %d %b %H:%M})."
            await state.transition(session, p, "held", who="system", actor_id=None, reason=p.hold_reason)
            return
        p.hold_reason = None
        await state.transition(session, p, "queued", who="system", actor_id=None, reason="Queued for the wire host")
        return
    if pr.mode == "batch":
        w, d = await next_window(session, pr.code)
        p.window_code = w.code if w else None
        when = f"window {w.cutoff_local_time} on {d:%a %d %b}" if w else "the next window"
        await state.transition(session, p, "queued", who="system", actor_id=None, reason=f"Queued for {pr.name}, {when}")
        return
    await state.transition(session, p, "queued", who="system", actor_id=None, reason=f"Queued for {pr.name} (sent on receipt)")


async def release_scheduled(session: AsyncSession) -> int:
    """Scheduled payments whose value date has arrived, and held wires once wire hours open."""
    n = 0
    today = local_today()
    for p in (await session.execute(select(Payment).where(Payment.status == "scheduled", Payment.value_date <= today,
                                                          Payment.processor_code.is_not(None)))).scalars().all():
        await queue_payment(session, p, await processor(session, p.processor_code))
        n += 1
    if await wires_open(session):
        for p in (await session.execute(select(Payment).where(Payment.status == "held", Payment.mode == "realtime",
                                                              Payment.processor_code.is_not(None)))).scalars().all():
            p.hold_reason = None
            await state.transition(session, p, "queued", who="system", actor_id=None, reason="Released at wire opening")
            n += 1
    return n


# ------------------------------------------------------------------ building and sending files
async def _store_and_send(session: AsyncSession, pr: C.Processor, vp: C.VendorProfile | None, company_id: str, built: list[processors.Built],
                          payments: dict[str, Payment], *, window: C.ProcessingWindow | None = None, window_date: date | None = None,
                          payment_file_id: str | None = None, shadow: bool = False) -> list[OutboundFile]:
    tr = await transport_row(session, pr.transport_code)
    reserved: set[str] = set()
    out = []
    for b in built:
        name, _ = await unique_name(session, b.filename, reserved)
        sf = await storage.store_bytes(session, b.data, name, owner_scope="bank", company_id=company_id, kind="output")
        of = OutboundFile(processor_code=pr.code, vendor_profile_code=vp.code if vp else "", company_id=company_id, filename=name, format=b.format,
                          stored_file_id=sf.id, item_count=b.item_count, total_amount=b.total_amount, window_code=window.code if window else None,
                          window_date=window_date, status="shadow" if shadow else "built", transport_code=tr.code, is_null_file=b.kind == "null",
                          payment_file_id=payment_file_id, control_json=b.control, correlation_id=get_ctx().correlation_id, shadow=shadow)
        session.add(of)
        await session.flush()
        for key, ref in b.item_refs.items():
            pid = key.split(":")[0]
            session.add(OutboundFileItem(outbound_file_id=of.id, payment_id=pid, item_ref=ref))
        for key, ref in b.item_refs.items():
            pid = key.split(":")[0]
            p = payments.get(pid)
            if p is not None and b.kind != "print":
                p.outbound_file_id = of.id
                if p.type == "ach" and ":" in key:
                    pass
        out.append(of)
        if not shadow:
            await send_outbound(session, of, tr, b.data, payments)
    # ACH trace numbers back onto entries
    for b in built:
        traces = (b.control or {}).get("traces") or {}
        for key, trace in traces.items():
            if ":" in key:
                pid, idx = key.split(":")
                p = payments.get(pid)
                if p and p.batch_id:
                    entries = (await session.execute(select(AchEntry).where(AchEntry.batch_id == p.batch_id).order_by(AchEntry.created_at))).scalars().all()
                    if int(idx) < len(entries):
                        entries[int(idx)].trace_number = trace
            else:
                p = payments.get(key)
                if p and p.batch_id:
                    e = (await session.execute(select(AchEntry).where(AchEntry.batch_id == p.batch_id))).scalars().first()
                    if e:
                        e.trace_number = trace
                if p:
                    p.processor_ref = trace
    return out


async def send_outbound(session: AsyncSession, of: OutboundFile, tr: C.Transport | None = None, data: bytes | None = None,
                        payments: dict[str, Payment] | None = None) -> bool:
    """Send one built outbound file over its transport. Failures retry 3 times with backoff (1, 5, 30 min) and then
    show on File Load Events for reprocess (spec 10.4)."""
    from app.platform.models import StoredFile
    tr = tr or await transport_row(session, of.transport_code)
    if data is None:
        data = storage.read_file(await session.get(StoredFile, of.stored_file_id))
    vp = None
    if of.vendor_profile_code:
        vp = (await session.execute(select(C.VendorProfile).where(current_filter(C.VendorProfile), C.VendorProfile.code == of.vendor_profile_code))).scalars().first()
    of.status = "sending"
    of.attempts += 1
    res = await transports.send(session, tr, of.filename, data, {"file_ref": of.id, "filename": of.filename, "format": of.format,
                                                                   "company_id": of.company_id, "processor": of.processor_code,
                                                                   "profile_name": vp.profile_name if vp else "", "null_file": of.is_null_file,
                                                                   "correlation_id": of.correlation_id},
                                pgp_key_code=(vp.pgp_key_code if vp and vp.pgp_key_code else None))
    if payments is None:
        ids = (await session.execute(select(OutboundFileItem.payment_id).where(OutboundFileItem.outbound_file_id == of.id))).scalars().all()
        payments = {p.id: p for p in (await session.execute(select(Payment).where(Payment.id.in_(ids)))).scalars()} if ids else {}
    if res.ok:
        of.status = "sent"
        of.sent_at = utcnow()
        of.pgp_encrypted = res.pgp_encrypted
        of.last_error = None
        of.next_attempt_at = None
        for p in payments.values():
            if p.status == "queued" and p.outbound_file_id in (of.id, None):
                await state.transition(session, p, "sent", who="system", actor_id=None, reason=f"Sent to {of.processor_code} in {of.filename}")
        await audit.record(session, "payables.outbound.sent", entity_type="outbound_file", entity_id=of.id, company_id=of.company_id,
                           summary=f"Sent {of.filename} to {of.processor_code} over {tr.code}" + (" (PGP)" if res.pgp_encrypted else "")
                                   + (" (NULL file)" if of.is_null_file else ""),
                           after={"filename": of.filename, "items": of.item_count, "total": of.total_amount, "ref": res.ref}, link=f"/ops/file-loads?outbound={of.id}")
        return True
    of.last_error = res.detail
    backoff = [timedelta(minutes=1), timedelta(minutes=5), timedelta(minutes=30)]
    if of.attempts <= 3:
        of.status = "built"
        of.next_attempt_at = utcnow() + backoff[min(of.attempts - 1, 2)]
    else:
        of.status = "failed"
        for p in payments.values():
            if p.status == "queued":
                p.status_detail = f"Transport failed: {res.detail}"
        from app.platform.notifications import notify_ops
        await notify_ops(session, "Outbound file failed", f"{of.filename} to {of.processor_code}: {res.detail}", f"/ops/file-loads?outbound={of.id}")
    await audit.record(session, "payables.outbound.failed", entity_type="outbound_file", entity_id=of.id, company_id=of.company_id, outcome="failure",
                       summary=f"Sending {of.filename} failed (attempt {of.attempts}): {res.detail}", link=f"/ops/file-loads?outbound={of.id}")
    return False


async def retry_outbound(session: AsyncSession) -> int:
    rows = (await session.execute(select(OutboundFile).where(OutboundFile.status == "built", OutboundFile.next_attempt_at.is_not(None),
                                                             OutboundFile.next_attempt_at <= utcnow()))).scalars().all()
    for of in rows:
        await send_outbound(session, of)
    return len(rows)


async def reprocess_outbound(session: AsyncSession, of: OutboundFile, reason: str) -> bool:
    if of.status not in ("failed", "built"):
        raise Conflict("Only failed or unsent files can be reprocessed.")
    of.attempts = 0
    await audit.record(session, "ops.outbound.reprocess", entity_type="outbound_file", entity_id=of.id, company_id=of.company_id, reason=reason,
                       summary=f"Reprocess {of.filename}")
    return await send_outbound(session, of)


def _group_by_company(ps: list[Payment]) -> dict[str, list[Payment]]:
    g: dict[str, list[Payment]] = defaultdict(list)
    for p in ps:
        g[p.company_id].append(p)
    return g


async def build_and_send(session: AsyncSession, pr: C.Processor, ps: list[Payment], *, window: C.ProcessingWindow | None = None,
                         window_date: date | None = None) -> list[OutboundFile]:
    """Split by (company, vendor profile) and never across companies (spec 8.4)."""
    files = []
    conn = processors.connector_for(pr)
    for company_id, cps in _group_by_company(ps).items():
        vp = await vendor_profile_for(session, pr.code, company_id)
        by_file: dict[str | None, list[Payment]] = defaultdict(list)
        for p in cps:
            by_file[p.payment_file_id if pr.mode == "on_receipt" else None].append(p)
        for pf_id, group in by_file.items():
            items = []
            for p in group:
                items += await canonical_items(session, p)
            ctx = await send_context(session, pr, company_id, vp)
            try:
                built = conn.build_outbound(items, ctx)
            except Exception as e:  # noqa: BLE001
                for p in group:
                    p.status_detail = f"Could not build the {pr.inbound_format} file: {e}"
                    await state.transition(session, p, "failed", who="system", actor_id=None, reason=p.status_detail)
                continue
            files += await _store_and_send(session, pr, vp, company_id, built, {p.id: p for p in group}, window=window, window_date=window_date,
                                           payment_file_id=pf_id)
            await _after_build(session, pr, group)
    return files


async def _after_build(session: AsyncSession, pr: C.Processor, ps: list[Payment]) -> None:
    """Checks feed positive pay automatically (spec 8.8)."""
    if pr.inbound_format != "check_issue":
        return
    from app.modules.positivepay.service import add_issue
    for p in ps:
        det = p.details_json or {}
        try:
            await add_issue(session, company_id=p.company_id, account_id=p.from_account_id, check_number=str(det.get("check_number")), amount=p.amount,
                            issue_date=p.value_date, payee=(p.beneficiary_json or {}).get("name", ""), source="payables")
        except Conflict:
            pass


async def settle_ach(session: AsyncSession) -> int:
    """ACH has no positive completion message: an entry the processor accepted settles on its effective date.
    A return that arrives later still moves the payment to returned."""
    n = 0
    for p in (await session.execute(select(Payment).where(Payment.type == "ach", Payment.status == "acknowledged",
                                                          Payment.value_date <= local_today()))).scalars().all():
        await state.transition(session, p, "completed", who="system", actor_id=None, reason="Settled on the effective date", source="processor")
        n += 1
    return n


async def dispatch_queued(session: AsyncSession) -> str:
    """Real-time (wires) and on-receipt (cards) items go out as soon as they are queued."""
    await release_scheduled(session)
    await settle_ach(session)
    sent_w = 0
    ready = (await session.execute(select(Payment).where(Payment.status == "queued", Payment.processor_code.is_not(None),
                                                         Payment.mode.in_(("realtime", "on_receipt"))))).scalars().all()
    by_proc: dict[str, list[Payment]] = defaultdict(list)
    for p in ready:
        by_proc[p.processor_code].append(p)
    files = 0
    for code, ps in by_proc.items():
        pr = await processor(session, code)
        if pr.mode == "realtime":
            for p in ps:
                await send_wire(session, p, pr)
                sent_w += 1
        else:
            files += len(await build_and_send(session, pr, ps))
    return f"{sent_w} wire(s) sent, {files} on-receipt file(s) sent."


# ------------------------------------------------------------------ batch windows
async def run_window(session: AsyncSession, w: C.ProcessingWindow, run_date: date, trigger: str = "schedule") -> WindowRun:
    pr = await processor(session, w.processor_code)
    ps = (await session.execute(select(Payment).where(Payment.status == "queued", Payment.processor_code == pr.code,
                                                      Payment.value_date <= run_date))).scalars().all()
    ps = [p for p in ps if p.window_code in (None, w.code) or trigger == "manual"]
    files = await build_and_send(session, pr, ps, window=w, window_date=run_date) if ps else []
    nulls = 0
    if w.send_null_file_if_empty:
        sent_companies = {p.company_id for p in ps}
        for vp in await current_rows(session, "vendor_profiles"):
            if vp.processor_code != pr.code or not vp.requires_null_file or not vp.company_id or vp.company_id in sent_companies:
                continue
            comp = await session.get(Company, vp.company_id)
            if comp is None or comp.status != "active":
                continue
            ctx = await send_context(session, pr, vp.company_id, vp, null_file=True)
            built = processors.connector_for(pr).build_outbound([], ctx)
            await _store_and_send(session, pr, vp, vp.company_id, built, {}, window=w, window_date=run_date)
            nulls += 1
    wr = WindowRun(window_code=w.code, run_date=run_date, files_sent=len(files), null_files=nulls, items=len(ps), trigger=trigger)
    session.add(wr)
    await audit.record(session, "payables.window.run", entity_type="processing_window", entity_id=w.code,
                       summary=f"Window {w.code} ({w.cutoff_local_time}) for {run_date}: {len(ps)} item(s), {len(files)} file(s), {nulls} NULL file(s)"
                               f"{' (run by hand)' if trigger == 'manual' else ''}")
    return wr


async def run_due_windows(session: AsyncSession, now: datetime | None = None) -> str:
    now = now or local_now()
    hol = await holiday_set(session)
    ran = []
    for w in await current_rows(session, "windows"):
        if w.business_days_only and not is_business_day(now.date(), hol):
            continue
        if _at(now.date(), w.cutoff_local_time) > now:
            continue
        done = (await session.execute(select(WindowRun).where(WindowRun.window_code == w.code, WindowRun.run_date == now.date(),
                                                              WindowRun.trigger == "schedule"))).scalars().first()
        if done:
            continue
        await run_window(session, w, now.date())
        ran.append(w.code)
    return f"Ran {len(ran)} window(s): {', '.join(ran)}" if ran else "No windows due."


# ------------------------------------------------------------------ wires over MQ (spec 8.6)
async def send_wire(session: AsyncSession, p: Payment, pr: C.Processor) -> None:
    from app.platform.messaging import transport as mq
    items = await canonical_items(session, p)
    ctx = await send_context(session, pr, p.company_id, await vendor_profile_for(session, pr.code, p.company_id))
    built = processors.connector_for(pr).build_outbound(items, ctx)[0]
    tr = await transport_row(session, pr.transport_code)
    cfg = tr.config_json or {}
    req_q = cfg.get("request_queue", WIRE_REQUEST_QUEUE)
    reply_q = cfg.get("reply_queue", WIRE_REPLY_QUEUE)
    payload = built.data.decode()
    mid = await mq.put(session, req_q, payload, correlation_id=p.id, reply_to=reply_q, msg_type="FTREQ", headers={"trn": built.control["trn"]})
    session.add(WireMessage(payment_id=p.id, direction="out", msg_type="FTREQ", correlation_id=p.id, payload=payload, queue=req_q))
    sf = await storage.store_bytes(session, built.data, built.filename, owner_scope="bank", company_id=p.company_id, kind="output")
    of = OutboundFile(processor_code=pr.code, company_id=p.company_id, filename=built.filename, format="ftreq", stored_file_id=sf.id, item_count=1,
                      total_amount=p.amount, status="sent", transport_code=tr.code, sent_at=utcnow(), control_json={**built.control, "msg_id": mid},
                      correlation_id=get_ctx().correlation_id, payment_file_id=p.payment_file_id)
    session.add(of)
    await session.flush()
    session.add(OutboundFileItem(outbound_file_id=of.id, payment_id=p.id, item_ref=built.control["trn"]))
    p.outbound_file_id = of.id
    p.processor_ref = built.control["trn"]
    p.status_detail = "FTREQ sent to the wire host"
    await state.transition(session, p, "sent", who="system", actor_id=None, reason=f"FTREQ {built.control['trn']} put on {req_q}")


async def process_wire_replies(session: AsyncSession, limit: int = 200) -> str:
    """Listener: consume the reply queue, match by correlation ID, update the payment and notify maker and approver."""
    from app.platform.messaging import transport as mq
    done = failed = 0
    for _ in range(limit):
        msg = await mq.get(session, WIRE_REPLY_QUEUE)
        if msg is None:
            break
        try:
            r = processors.parse_wire_reply(msg.payload)
            p = await session.get(Payment, r["correlation_id"])
            if p is None:
                raise ValueError(f"No payment with correlation ID {r['correlation_id']}")
            session.add(WireMessage(payment_id=p.id, direction="in", msg_type=r["type"], correlation_id=r["correlation_id"], payload=msg.payload,
                                    queue=WIRE_REPLY_QUEUE))
            await apply_wire_reply(session, p, r)
            await mq.complete(session, msg)
            done += 1
        except Exception as e:  # noqa: BLE001
            await mq.fail(session, msg, f"{type(e).__name__}: {e}")
            failed += 1
    return f"{done} wire repl{'y' if done == 1 else 'ies'} processed, {failed} failed."


async def apply_wire_reply(session: AsyncSession, p: Payment, r: dict) -> None:
    from app.platform.notifications import fire_alert, notify
    if r["type"] == "FTRINF":
        labels = {"RECEIVED": "Received by the wire host", "IN_PROCESS": "In process at the wire host", "SENT_TO_FED": "Sent to the Fed"}
        p.status_detail = labels.get(r["status"], r["status"])
        if p.status == "sent" and r["status"] in ("IN_PROCESS", "SENT_TO_FED"):
            await state.transition(session, p, "acknowledged", who="system", actor_id=None, reason=p.status_detail, source="processor")
        return
    if p.status not in ("sent", "acknowledged"):
        return
    people = [u for u in {p.created_by, p.submitted_by, *(await _approvers(session, p))} if u]
    if r["result"] == "COMPLETED":
        p.fed_ref = r.get("fed_ref") or None
        p.status_detail = f"Completed. Fed reference {p.fed_ref}"
        await state.transition(session, p, "completed", who="system", actor_id=None, reason=p.status_detail, source="processor")
        for u in people:
            await notify(session, u, "message", "Wire completed", f"{p.reference} completed. Fed reference {p.fed_ref}.", f"/payments/{p.id}")
    else:
        p.status_detail = f"Unsuccessful: {r.get('reason') or 'rejected by the wire host'}"
        await state.transition(session, p, "unsuccessful", who="system", actor_id=None, reason=p.status_detail, source="processor")
        for u in people:
            await notify(session, u, "alert", "Wire unsuccessful", f"{p.reference}: {r.get('reason')}", f"/payments/{p.id}")
        await fire_alert(session, "payment_failed", user_ids=[u for u in people], context={"reference": p.reference, "reason": r.get("reason", "")},
                         link=f"/payments/{p.id}")


async def _approvers(session: AsyncSession, p: Payment) -> list[str]:
    from app.platform.models import ApprovalDecision, ApprovalRequest
    reqs = (await session.execute(select(ApprovalRequest.id).where(ApprovalRequest.entity_id.in_([p.id] + ([p.payment_file_id] if p.payment_file_id else []))))).scalars().all()
    if not reqs:
        return []
    return list((await session.execute(select(ApprovalDecision.approver_id).where(ApprovalDecision.request_id.in_(reqs)))).scalars().all())


async def wire_eod_items(session: AsyncSession, day: date | None = None) -> list[Payment]:
    """Wires sent that day that are not yet completed or unsuccessful."""
    day = day or local_today()
    start = datetime.combine(day, time(0, 0)) - timedelta(hours=12)
    ids = (await session.execute(select(WireMessage.payment_id).where(WireMessage.direction == "out", WireMessage.msg_type == "FTREQ",
                                                                      WireMessage.at >= start))).scalars().all()
    if not ids:
        return []
    return list((await session.execute(select(Payment).where(Payment.id.in_(set(ids)), Payment.status.in_(("sent", "acknowledged")))
                                       .order_by(Payment.created_at))).scalars().all())


async def close_day(session: AsyncSession, principal, day: date, note: str) -> BusinessDayClose:
    open_items = await wire_eod_items(session, day)
    if open_items:
        raise Conflict(f"{len(open_items)} wire(s) are still open. Resolve them on the end-of-day board before closing the day.", code="wires_open")
    existing = (await session.execute(select(BusinessDayClose).where(BusinessDayClose.day == day))).scalars().first()
    if existing:
        raise Conflict("This day is already closed.")
    row = BusinessDayClose(day=day, closed_by=principal.id, note=note)
    session.add(row)
    await audit.record(session, "ops.wire_eod.close", entity_type="business_day", entity_id=day.isoformat(), reason=note,
                       summary=f"Wire business day {day:%d %b %Y} closed")
    return row


async def mark_wire_unsuccessful(session: AsyncSession, principal, p: Payment, reason: str) -> None:
    if p.status not in ("sent", "acknowledged") or not p.type.startswith("wire"):
        raise Conflict("Only wires that are still open can be marked unsuccessful.")
    await audit.record(session, "ops.wire_eod.mark_unsuccessful", entity_type="payment", entity_id=p.id, company_id=p.company_id, reason=reason,
                       summary=f"Wire {p.reference} marked unsuccessful by operations")
    await apply_wire_reply(session, p, {"type": "FTRREP", "result": "UNSUCCESSFUL", "reason": f"Marked unsuccessful by operations: {reason}"})


async def query_wire_status(session: AsyncSession, p: Payment) -> str:
    """Ask the wire host for the status of one wire (FTRQRY); the reply arrives on the reply queue."""
    from app.platform.messaging import transport as mq
    await mq.put(session, WIRE_REQUEST_QUEUE, f"FTRQRY|{p.id}|{datetime.now().isoformat(timespec='seconds')}\n", correlation_id=p.id,
                 reply_to=WIRE_REPLY_QUEUE, msg_type="FTRQRY")
    await audit.record(session, "ops.wire_eod.query", entity_type="payment", entity_id=p.id, company_id=p.company_id,
                       summary=f"Status query sent to the wire host for {p.reference}")
    return "Status query sent to the wire host."


# ------------------------------------------------------------------ validation helpers used at intake (spec 8.2)
async def card_program_for(session: AsyncSession, company_id: str, network: str | None = None, indicator: str | None = None) -> CardProgram | None:
    progs = (await session.execute(select(CardProgram).where(CardProgram.company_id == company_id, CardProgram.status == "active"))).scalars().all()
    if indicator:
        # the record indicator decides the program; an indicator no program claims is refused, never guessed
        return next((cp for cp in progs if indicator in (cp.record_indicator_values or [])), None)
    if network:
        return next((cp for cp in progs if cp.network == network), None)
    return progs[0] if progs else None


async def lodged_account(session: AsyncSession, program: CardProgram) -> LodgedAccount | None:
    return (await session.execute(select(LodgedAccount).where(LodgedAccount.card_program_id == program.id, LodgedAccount.status == "active"))).scalars().first()


def lane_status(ps: list[Payment]) -> str:
    """One status for a group of payments, as the canvases show it."""
    sts = {p.status for p in ps}
    if sts & {"failed", "rejected", "returned", "unsuccessful"} and not sts - {"failed", "rejected", "returned", "unsuccessful", "completed"}:
        return "failed" if not sts & {"completed"} else "partial"
    if sts <= {"completed"}:
        return "done"
    if sts & {"sent", "acknowledged", "queued", "held"}:
        return "in_flight"
    return "pending"


def journey(pf: PaymentFile | None, payments: list[Payment], outbound: list[OutboundFile], acks: list, processors_: dict[str, C.Processor],
            transports_: dict[str, C.Transport]) -> dict:
    """The file journey graph (spec 8.11): source -> type lanes -> outbound files -> transport -> processor -> acknowledgement -> customer."""
    from app.platform.catalog import PAYMENT_TYPE_LABELS
    nodes, edges = [], []

    src_id = "source"
    nodes.append({"id": src_id, "type": "source", "label": pf.file_name if pf else "Payments", "status": "done",
                  "data": {"items": len(payments), "total": sum(p.amount for p in payments), "status": pf.status if pf else None}})
    if not payments and pf is not None:
        # Nothing is created until the file is submitted: show the road ahead so the picture is not a lone box.
        steps = [("lane", "next:submit", "Submit and approve", "pending"), ("outbound", "next:build", "Outgoing files are built", "pending"),
                 ("processor", "next:send", "Sent to the processors", "pending"), ("ack", "next:ack", "Bank acknowledgements", "pending")]
        prev = src_id
        for typ, nid, label, st in steps:
            nodes.append({"id": nid, "type": typ, "label": label, "status": st, "data": {"count": 0, "total": 0, "statuses": {}, "preview": True}})
            edges.append({"source": prev, "target": nid, "status": st})
            prev = nid
    lanes: dict[str, list[Payment]] = defaultdict(list)
    for p in payments:
        lanes[route_key(p)].append(p)
    for key, ps in lanes.items():
        lid = f"lane:{key}"
        label = PAYMENT_TYPE_LABELS.get(key, key.replace("card_", "Card ").replace("_", " ").title())
        if key.startswith("card_"):
            label = f"Card ({key[5:].upper()})"
        nodes.append({"id": lid, "type": "lane", "label": label, "status": lane_status(ps),
                      "data": {"count": len(ps), "total": sum(p.amount for p in ps), "statuses": dict(_counts(p.status for p in ps))}})
        edges.append({"source": src_id, "target": lid, "status": lane_status(ps)})
        lane_files = [o for o in outbound if any(p.outbound_file_id == o.id for p in ps) or (o.payment_file_id and pf and o.payment_file_id == pf.id
                      and o.processor_code == (ps[0].processor_code or ""))]
        for o in lane_files:
            oid = f"out:{o.id}"
            if not any(n["id"] == oid for n in nodes):
                st = {"sent": "in_flight", "acknowledged": "done", "failed": "failed", "rejected": "failed", "built": "pending", "sending": "in_flight",
                      "shadow": "pending"}.get(o.status, "pending")
                if o.ack_status == "rejected":
                    st = "failed"
                nodes.append({"id": oid, "type": "outbound", "label": o.filename, "status": st,
                              "data": {"filename": o.filename, "format": o.format, "items": o.item_count, "total": o.total_amount, "sent_at": o.sent_at,
                                       "status": o.status, "ack_status": o.ack_status, "id": o.id}})
                tid = f"transport:{o.transport_code}:{o.processor_code}"
                if not any(n["id"] == tid for n in nodes):
                    t = transports_.get(o.transport_code)
                    nodes.append({"id": tid, "type": "transport", "label": t.name if t else o.transport_code, "status": st,
                                  "data": {"kind": t.kind if t else ""}})
                pid_ = f"processor:{o.processor_code}"
                if not any(n["id"] == pid_ for n in nodes):
                    pr = processors_.get(o.processor_code)
                    nodes.append({"id": pid_, "type": "processor", "label": pr.name if pr else o.processor_code, "status": st, "data": {}})
                edges.append({"source": oid, "target": tid, "status": st})
                edges.append({"source": tid, "target": pid_, "status": st})
            edges.append({"source": lid, "target": oid, "status": lane_status(ps)})
    for a in acks:
        aid = f"ack:{a.id}"
        st = "failed" if (a.summary_json or {}).get("file_result") == "rejected" else "done"
        nodes.append({"id": aid, "type": "ack", "label": a.filename or a.format, "status": st,
                      "data": {"format": a.format, "received_at": a.received_at, "summary": (a.summary_json or {}).get("summary"),
                               "file_result": (a.summary_json or {}).get("file_result"), "id": a.id}})
        edges.append({"source": f"processor:{a.source_processor_code}", "target": aid, "status": st})
        edges.append({"source": aid, "target": "customer", "status": st})
    if acks:
        nodes.append({"id": "customer", "type": "customer", "label": "Customer", "status": "done", "data": {}})
    return {"nodes": nodes, "edges": [dict(e, id=f"e{i}") for i, e in enumerate({(e["source"], e["target"]): e for e in edges}.values())]}


def _counts(it):
    d: dict[str, int] = defaultdict(int)
    for x in it:
        d[x] += 1
    return d


def decrypt_safe(v: str | None) -> str | None:
    try:
        return decrypt(v) if v else None
    except Exception:  # noqa: BLE001
        return None
