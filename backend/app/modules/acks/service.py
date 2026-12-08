"""Acknowledgements and status return (spec 9).

Ingest: every reply a processor drops on its transport (data/cd/<node>/from_node, settlement folders) is decrypted
when needed, parsed by the processor's connector, and matched back to the outbound file by filename pattern,
interchange control numbers, buyer and payment references, or ACH trace. Unmatched acknowledgements land on an
operations queue.

Route: each company chooses per processor how it receives acknowledgements (in-app, mailbox file, webhook, email)
and in which format (TreasuryHub CSV, X12 passed through, or a custom mapping). A customer only ever receives
acknowledgements for its own files.
"""
from __future__ import annotations

import json
import logging
import shutil
from datetime import datetime
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import processors, transports
from app.core.context import get_ctx
from app.core.db import utcnow
from app.formats import csv_vendor
from app.modules.acks.models import AckItem, AckRecord, CustomerAckDelivery
from app.modules.bank_config import models as C
from app.modules.bank_config.service import current_rows
from app.modules.payables.filenames import render, unique_name
from app.modules.payables.models import AckPreference, OutboundFile, OutboundFileItem
from app.modules.payments import state
from app.modules.payments.models import AchEntry, Payment
from app.platform import audit, storage
from app.platform.calendar import current_filter

log = logging.getLogger("treasuryhub.acks")


async def reply_sources(session: AsyncSession) -> list[tuple[C.Processor, Path]]:
    """Folders where each processor's replies arrive."""
    out = []
    trs = {t.code: t for t in await current_rows(session, "transports")}
    for pr in await current_rows(session, "processors"):
        t = trs.get(pr.transport_code)
        if t is None or t.kind == "mq":
            continue
        cfg = t.config_json or {}
        if t.kind == "connect_direct":
            out.append((pr, transports.cd_dir(cfg.get("node") or t.code, "from_node")))
        elif t.kind == "folder":
            out.append((pr, transports.data_path(*(cfg.get("reply_path") or f"drop/{t.code}/replies").split("/"))))
        elif t.kind == "sftp":
            out.append((pr, transports.data_path("sftp_remote", cfg.get("host", t.code), "out")))
    return out


async def owner_of_reply(session: AsyncSession, candidates: list[C.Processor], raw: bytes, meta: dict) -> C.Processor:
    """Several processors can share one transport (VISA and BORA on the card gateway). The reply belongs to the processor
    that received the original file; failing that, to the one whose acknowledgement formats fit the content."""
    if len(candidates) == 1:
        return candidates[0]
    orig = meta.get("original_filename")
    if orig:
        of = (await session.execute(select(OutboundFile).where(OutboundFile.filename == orig))).scalars().first()
        if of is not None:
            for pr in candidates:
                if pr.code == of.processor_code:
                    return pr
    try:
        head = (await _decrypt_if_needed(session, raw)).lstrip()[:3]
    except Exception:  # noqa: BLE001
        head = b""
    want = "x12" if head == b"ISA" else "csv"
    for pr in candidates:
        if any(want in f for f in (pr.ack_formats or [])) or (want == "x12" and "x12" in (pr.inbound_format or "")):
            return pr
    return candidates[0]


async def ingest_all(session: AsyncSession) -> str:
    n = 0
    folders: dict[Path, list[C.Processor]] = {}
    for pr, folder in await reply_sources(session):
        folders.setdefault(folder, []).append(pr)
    for folder, candidates in folders.items():
        for path in sorted(p for p in folder.iterdir() if p.is_file() and not p.name.endswith((".meta.json", ".part"))):
            meta_path = path.with_name(path.name + ".meta.json")
            meta = json.loads(meta_path.read_text()) if meta_path.exists() else {}
            meta["filename"] = meta.get("filename") or path.name
            if meta.get("test"):
                path.unlink()
                meta_path.unlink(missing_ok=True)
                continue
            pr = await owner_of_reply(session, candidates, path.read_bytes(), meta)
            try:
                await ingest_bytes(session, pr, path.read_bytes(), path.name, meta)
            except Exception as e:  # noqa: BLE001
                log.exception("ack ingest failed for %s", path)
                session.add(AckRecord(source_processor_code=pr.code, format="unknown", filename=path.name, parse_status="failed",
                                      parse_error=str(e)[:1000], match_status="unmatched", correlation_id=get_ctx().correlation_id))
                from app.platform.notifications import notify_ops
                await notify_ops(session, "Acknowledgement could not be read", f"{path.name} from {pr.name}: {e}", "/ops/unmatched-acks")
            done = folder / "processed"
            done.mkdir(exist_ok=True)
            shutil.move(str(path), done / path.name)
            if meta_path.exists():
                shutil.move(str(meta_path), done / meta_path.name)
            n += 1
            await session.commit()
    return f"{n} acknowledgement file(s) ingested."


async def _decrypt_if_needed(session: AsyncSession, data: bytes) -> bytes:
    from app.platform import pgp
    if not pgp.is_pgp(data):
        return data
    ref = await transports.bank_signing_ref(session)
    if not ref:
        raise RuntimeError("The acknowledgement is PGP encrypted but the bank has no private key.")
    return pgp.decrypt(data, ref).data


async def ingest_bytes(session: AsyncSession, pr: C.Processor, raw: bytes, filename: str, meta: dict) -> AckRecord:
    data = await _decrypt_if_needed(session, raw)
    conn = processors.connector_for(pr)
    parsed = conn.parse_ack(data, meta)
    sf = await storage.store_bytes(session, data, filename, owner_scope="bank", company_id=None, kind="output")
    rec = AckRecord(source_processor_code=pr.code, format=parsed.format, stored_file_id=sf.id, filename=filename, parse_status="parsed",
                    summary_json={"summary": parsed.summary, "file_result": parsed.file_result, "hints": _jsonable(parsed.match_hints)},
                    correlation_id=get_ctx().correlation_id)
    session.add(rec)
    await session.flush()
    of = await match_outbound(session, pr, parsed, meta)
    await apply(session, rec, pr, parsed, of, data)
    return rec


def _jsonable(d: dict) -> dict:
    return json.loads(json.dumps(d, default=str))


async def match_outbound(session: AsyncSession, pr: C.Processor, parsed: processors.ParsedAck, meta: dict) -> OutboundFile | None:
    h = parsed.match_hints or {}
    base = select(OutboundFile).where(OutboundFile.processor_code == pr.code, OutboundFile.shadow.is_(False))
    # 1. original filename carried by the reply (mocks write it in the meta, real processors echo it)
    orig = meta.get("original_filename") or h.get("reference")
    if orig:
        of = (await session.execute(base.where(OutboundFile.filename == orig))).scalars().first()
        if of:
            return of
    # 2. X12 group / interchange control numbers
    if h.get("group_control"):
        for of in (await session.execute(base.order_by(OutboundFile.created_at.desc()).limit(500))).scalars():
            if (of.control_json or {}).get("group_control") == h["group_control"]:
                return of
    # 3. payment references (end-to-end ids) -> the outbound file their items went out in
    refs = [r for r in (h.get("payment_refs") or []) if r]
    if refs:
        p = (await session.execute(select(Payment).where(Payment.end_to_end_id.in_(refs), Payment.processor_code == pr.code))).scalars().first()
        if p is None:
            p = (await session.execute(select(Payment).where(Payment.reference.in_(refs), Payment.processor_code == pr.code))).scalars().first()
        if p and p.outbound_file_id:
            return await session.get(OutboundFile, p.outbound_file_id)
    return None


async def _payment_for_item(session: AsyncSession, pr: C.Processor, item: dict, of: OutboundFile | None, parsed: processors.ParsedAck) -> Payment | None:
    ref = item.get("ref") or ""
    if parsed.format == "nacha_return":
        trace = (item.get("extra") or {}).get("orig_trace") or ref
        e = (await session.execute(select(AchEntry).where(AchEntry.trace_number == trace))).scalars().first()
        if e:
            from app.modules.payments.models import AchBatch
            b = await session.get(AchBatch, e.batch_id)
            if b and b.payment_id:
                return await session.get(Payment, b.payment_id)
        it = (await session.execute(select(OutboundFileItem).where(OutboundFileItem.item_ref == trace))).scalars().first()
        return await session.get(Payment, it.payment_id) if it else None
    if (item.get("extra") or {}).get("by") == "st_control" and of is not None:
        it = (await session.execute(select(OutboundFileItem).where(OutboundFileItem.outbound_file_id == of.id,
                                                                   OutboundFileItem.item_ref == ref))).scalars().first()
        return await session.get(Payment, it.payment_id) if it else None
    p = (await session.execute(select(Payment).where(Payment.end_to_end_id == ref))).scalars().first()
    if p is None:
        p = (await session.execute(select(Payment).where(Payment.reference == ref))).scalars().first()
    if p is None and of is not None:
        it = (await session.execute(select(OutboundFileItem).where(OutboundFileItem.outbound_file_id == of.id,
                                                                   OutboundFileItem.item_ref == ref))).scalars().first()
        p = await session.get(Payment, it.payment_id) if it else None
    if p is not None and p.processor_code not in (None, pr.code) and "settlement" not in (pr.payment_types or []):
        return None  # settlement (Payer Direct Hub) reports on payments sent through the card processors
    return p


async def apply(session: AsyncSession, rec: AckRecord, pr: C.Processor, parsed: processors.ParsedAck, of: OutboundFile | None, raw: bytes) -> None:
    from app.platform.notifications import notify_ops
    company_ids: set[str] = set()
    if of is not None:
        rec.outbound_file_id = of.id
        rec.company_id = of.company_id
        company_ids.add(of.company_id)
        rec.vendor_profile_code = of.vendor_profile_code
        if parsed.file_result:
            of.ack_status = parsed.file_result
            of.ack_at = utcnow()
            of.status = "rejected" if parsed.file_result == "rejected" else "acknowledged"
            session.add(AckItem(ack_record_id=rec.id, outbound_file_id=of.id, level="file", result=parsed.file_result, message=parsed.summary))
            if parsed.file_result == "rejected" and not parsed.items:
                ids = (await session.execute(select(OutboundFileItem.payment_id).where(OutboundFileItem.outbound_file_id == of.id))).scalars().all()
                for p in (await session.execute(select(Payment).where(Payment.id.in_(ids)))).scalars():
                    await _apply_item(session, p, {"result": "rejected", "codes": [], "message": parsed.summary})
            elif parsed.file_result in ("accepted", "accepted_with_errors") and parsed.format in ("x12_997", "processing_report"):
                ids = (await session.execute(select(OutboundFileItem.payment_id).where(OutboundFileItem.outbound_file_id == of.id))).scalars().all()
                for p in (await session.execute(select(Payment).where(Payment.id.in_(ids)))).scalars():
                    if p.status == "sent" and parsed.format == "processing_report":
                        await state.transition(session, p, "acknowledged", who="system", actor_id=None, reason="Accepted by the ACH processor",
                                               source="processor")
    matched_items = 0
    for item in parsed.items:
        p = await _payment_for_item(session, pr, item, of, parsed)
        session.add(AckItem(ack_record_id=rec.id, outbound_file_id=of.id if of else (p.outbound_file_id if p else None), payment_id=p.id if p else None,
                            level="item", result=item["result"], codes_json=item.get("codes") or [], message=item.get("message") or "", ref=item.get("ref") or ""))
        if p is None:
            continue
        matched_items += 1
        company_ids.add(p.company_id)
        if rec.company_id is None:
            rec.company_id = p.company_id
        if rec.outbound_file_id is None and p.outbound_file_id:
            rec.outbound_file_id = p.outbound_file_id
        await _apply_item(session, p, item)
    if len(company_ids) > 1:
        # never route one acknowledgement to more than one customer: hold it for operations
        rec.match_status = "unmatched"
        rec.match_note = "The acknowledgement refers to more than one customer."
        await notify_ops(session, "Acknowledgement spans customers", f"{rec.filename} from {pr.name} refers to more than one customer.", "/ops/unmatched-acks")
        return
    if rec.company_id is None:
        rec.match_status = "unmatched"
        rec.match_note = "No outbound file or payment matched this acknowledgement."
        await notify_ops(session, "Unmatched acknowledgement", f"{rec.filename} from {pr.name} matched no outbound file.", "/ops/unmatched-acks")
        await audit.record(session, "acks.unmatched", entity_type="ack_record", entity_id=rec.id, outcome="failure",
                           summary=f"Unmatched acknowledgement {rec.filename} from {pr.code}", link="/ops/unmatched-acks")
        return
    rec.match_status = "matched"
    await audit.record(session, "acks.ingest", entity_type="ack_record", entity_id=rec.id, company_id=rec.company_id,
                       summary=f"{parsed.format} from {pr.code}: {parsed.summary}", link=f"/ops/file-loads?outbound={rec.outbound_file_id or ''}")
    await route_to_customer(session, rec, pr, raw)


async def _apply_item(session: AsyncSession, p: Payment, item: dict) -> None:
    from app.platform.notifications import fire_alert, notify
    res = item["result"]
    codes = item.get("codes") or []
    msg = item.get("message") or ""

    async def go(to: str, reason: str) -> None:
        if state.can(p.status, to, "system"):
            await state.transition(session, p, to, who="system", actor_id=None, reason=reason, source="processor")

    if res in ("accepted", "accepted_with_errors"):
        p.ack_status = res
        await go("acknowledged", "Accepted by the processor" + (f" with errors: {msg}" if res == "accepted_with_errors" and msg else ""))
        if p.type == "check":
            pass
    elif res == "rejected":
        p.ack_status = "rejected"
        p.status_detail = f"Rejected by the processor: {msg or ', '.join(codes)}"
        await go("failed", p.status_detail)
        if p.created_by:
            await notify(session, p.created_by, "alert", "Payment rejected", f"{p.reference}: {msg or ', '.join(codes)}", f"/payments/{p.id}")
    elif res == "returned":
        from app.modules.payments.service import RETURN_REASONS
        code = codes[0] if codes else "R01"
        p.return_reason = f"{code} {RETURN_REASONS.get(code, 'Returned')}"
        if p.status == "sent":
            await go("acknowledged", "Accepted by the ACH processor")
        await go("returned", f"ACH return {p.return_reason}")
        e = (await session.execute(select(AchEntry).where(AchEntry.trace_number == (item.get("extra") or {}).get("orig_trace")))).scalars().first()
        if e:
            e.status, e.return_code = "returned", code
        if p.created_by:
            await notify(session, p.created_by, "alert", "ACH payment returned", f"{p.reference} was returned: {p.return_reason}.", f"/payments/{p.id}")
            await fire_alert(session, "payment_returned", user_ids=[p.created_by], context={"reference": p.reference, "reason": p.return_reason},
                             link=f"/payments/{p.id}")
    elif res == "noc":
        code = codes[0] if codes else "C01"
        e = (await session.execute(select(AchEntry).where(AchEntry.trace_number == (item.get("extra") or {}).get("orig_trace")))).scalars().first()
        if e:
            e.noc_code = code
        p.status_detail = f"Notification of change {code}: {msg}"
        if p.created_by:
            await notify(session, p.created_by, "alert", "ACH notification of change", f"{p.reference}: {code} {msg}".strip(), f"/payments/{p.id}")
    elif res == "printed":
        p.status_detail = "Check printed"
        await go("acknowledged", "Check printed")
    elif res == "mailed":
        p.status_detail = "Check mailed"
        if p.status == "sent":
            await go("acknowledged", "Check printed")
        await go("completed", "Check mailed")
    elif res == "voided":
        p.status_detail = "Check voided by the check processor"
        await go("unsuccessful", p.status_detail)
    elif res == "settled":
        p.status_detail = "Settled through Payer Direct Hub"
        if p.status == "sent":
            await go("acknowledged", "Accepted by the network")
        await go("completed", "Settled")
    elif res == "settlement_break":
        p.status_detail = f"Settlement break: {msg}"
        from app.platform.notifications import notify_ops
        await notify_ops(session, "Card settlement break", f"{p.reference}: {msg}", f"/payments/{p.id}")
    elif res in ("completed", "unsuccessful", "in_process"):
        from app.modules.payables.service import apply_wire_reply
        ex = item.get("extra") or {}
        await apply_wire_reply(session, p, ex)


# ------------------------------------------------------------------ customer routing (spec 9.2)
async def preference(session: AsyncSession, company_id: str, processor_code: str) -> AckPreference:
    pref = (await session.execute(select(AckPreference).where(AckPreference.company_id == company_id,
                                                              AckPreference.processor_code == processor_code))).scalars().first()
    return pref or AckPreference(company_id=company_id, processor_code=processor_code, delivery="in_app", format="csv")


async def customer_rows(session: AsyncSession, rec: AckRecord, pr: C.Processor) -> list[dict]:
    rows = []
    of = await session.get(OutboundFile, rec.outbound_file_id) if rec.outbound_file_id else None
    items = (await session.execute(select(AckItem).where(AckItem.ack_record_id == rec.id))).scalars().all()
    for it in items:
        p = await session.get(Payment, it.payment_id) if it.payment_id else None
        if p is not None and p.company_id != rec.company_id:
            continue  # a customer only ever receives its own items
        rows.append({"file_name": of.filename if of else rec.filename, "processor": pr.name, "level": it.level, "reference": it.ref,
                     "result": it.result, "codes": " ".join(it.codes_json or []), "message": it.message,
                     "amount": csv_vendor.amount_str(p.amount) if p else "", "payment_reference": p.reference if p else "",
                     "end_to_end_id": p.end_to_end_id or "" if p else "", "acknowledged_at": rec.received_at.isoformat(timespec="seconds")})
    return rows


async def route_to_customer(session: AsyncSession, rec: AckRecord, pr: C.Processor, raw: bytes) -> CustomerAckDelivery:
    from app.platform.notifications import fire_alert, notify_many, send_email, users_with_permission
    pref = await preference(session, rec.company_id, pr.code)
    vp = None
    if rec.vendor_profile_code:
        vp = (await session.execute(select(C.VendorProfile).where(current_filter(C.VendorProfile), C.VendorProfile.code == rec.vendor_profile_code))).scalars().first()
    if vp is None:
        from app.modules.payables.service import vendor_profile_for
        vp = await vendor_profile_for(session, pr.code, rec.company_id)
    pattern = vp.filename_ack_pattern if vp else "{profile_name}_ack.{yyyyMMdd}_{HHmmssSSS}"
    profile_name = vp.profile_name if vp else "customer"
    rows = await customer_rows(session, rec, pr)
    if pref.format == "x12_passthrough" and raw.lstrip().startswith(b"ISA"):
        data, ext, fmt = raw, ".x12", "x12_passthrough"
    elif pref.format == "custom" and pref.mapping_profile_id:
        data, ext, fmt = await _custom_layout(session, pref.mapping_profile_id, rows), ".csv", "custom"
    else:
        data, ext, fmt = csv_vendor.write(rows, csv_vendor.CUSTOMER_ACK_COLUMNS), ".csv", "csv"
    name, _ = await unique_name(session, render(pattern, profile_name, datetime.now()) + ext)
    sf = await storage.store_bytes(session, data, name, owner_scope=f"company:{rec.company_id}", company_id=rec.company_id, kind="output")
    d = CustomerAckDelivery(ack_record_id=rec.id, company_id=rec.company_id, processor_code=pr.code, format=fmt, channel=pref.delivery,
                            filename=name, stored_file_id=sf.id, status="pending")
    session.add(d)
    await session.flush()
    rejected = sum(1 for r in rows if r["result"] in ("rejected", "returned", "unsuccessful"))
    summary = f"{pr.name}: {(rec.summary_json or {}).get('summary', '')}"
    try:
        if pref.delivery in ("in_app", "mailbox"):
            from app.modules.sft.service import deliver_to_client
            await deliver_to_client(session, rec.company_id, sf, "Acknowledgements", note=summary)
            from app.modules.channels.service import write_back_ack
            await write_back_ack(session, rec.company_id, name, data)  # mirrored SFTP outbound folder, legacy naming
        elif pref.delivery == "webhook":
            from app.adapters import rest_webhook
            res = rest_webhook({"url": pref.webhook_url}, name, data, {"company_id": rec.company_id, "processor": pr.code})
            if not res.ok:
                raise RuntimeError(res.detail)
        elif pref.delivery == "email":
            password = await _report_password(session, rec.company_id)
            pdf = acknowledgement_pdf(rows, summary, password)
            att = await storage.store_bytes(session, pdf, name.rsplit(".", 1)[0] + ".pdf", owner_scope=f"company:{rec.company_id}",
                                            company_id=rec.company_id, kind="output")
            if not pref.email:
                raise RuntimeError("No email address is set for acknowledgements.")
            await send_email(session, pref.email, f"Acknowledgement {name}",
                             f"{summary}\n{len(rows)} line(s), {rejected} not accepted.\nAttachment: {att.original_name} (PDF"
                             f"{', protected with your report password' if password else ''}).")
        d.status = "delivered"
        d.delivered_at = utcnow()
    except Exception as e:  # noqa: BLE001
        d.status = "failed"
        d.error = str(e)[:500]
    viewers = await users_with_permission(session, rec.company_id, "ip.file.view")
    await notify_many(session, [u.id for u in viewers], "alert" if rejected else "message",
                      "Acknowledgement received" + (f": {rejected} not accepted" if rejected else ""), f"{summary} ({name})", "/payables/acks")
    await fire_alert(session, "ack_received", company_id=rec.company_id, context={"file": name, "processor": pr.name, "summary": summary},
                     link="/payables/acks")
    await audit.record(session, "acks.route", entity_type="customer_ack_delivery", entity_id=d.id, company_id=rec.company_id,
                       summary=f"Acknowledgement {name} routed to the customer by {pref.delivery} ({fmt})", link="/payables/acks")
    return d


async def _custom_layout(session: AsyncSession, profile_id: str, rows: list[dict]) -> bytes:
    """A customer-defined acknowledgement layout: a mapping profile whose source is the canonical acknowledgement."""
    from app.modules.mapping import engine
    from app.modules.mapping.models import MappingProfile, MappingProfileVersion
    from app.modules.mapping.schemas import ProfileDefinition
    prof = await session.get(MappingProfile, profile_id)
    ver = await session.get(MappingProfileVersion, prof.current_version_id) if prof and prof.current_version_id else None
    if ver is None:
        return csv_vendor.write(rows, csv_vendor.CUSTOMER_ACK_COLUMNS)
    src = csv_vendor.write(rows, csv_vendor.CUSTOMER_ACK_COLUMNS)
    defn = ProfileDefinition.model_validate(ver.definition_json)
    ref = await engine.load_refdata(session, prof.company_id)
    ectx = await engine.load_enrich_context(session, prof.company_id, "ack", None)
    res = engine.process(src, defn, ref, ectx)
    out = [r.record for r in res.records if r.status != "rejected"]
    cols = list(out[0].keys()) if out else csv_vendor.CUSTOMER_ACK_COLUMNS
    return csv_vendor.write([{k: (json.dumps(v) if isinstance(v, (dict, list)) else v) for k, v in r.items()} for r in out], cols)


async def _report_password(session: AsyncSession, company_id: str) -> str | None:
    """The company administrator's report password, when one is set (spec 17: encrypted report password)."""
    from app.core.security import decrypt
    from app.platform.models import User
    u = (await session.execute(select(User).where(User.company_id == company_id, User.report_password_enc.is_not(None)))).scalars().first()
    return decrypt(u.report_password_enc) if u else None


def acknowledgement_pdf(rows: list[dict], title: str, password: str | None = None) -> bytes:
    import io
    from reportlab.lib.pagesizes import letter
    from reportlab.pdfgen import canvas
    buf = io.BytesIO()
    enc = None
    if password:
        from reportlab.lib import pdfencrypt
        enc = pdfencrypt.StandardEncryption(password, canPrint=1, canModify=0, canCopy=1)
    c = canvas.Canvas(buf, pagesize=letter, encrypt=enc)
    y = 750
    c.setFont("Helvetica-Bold", 12)
    c.drawString(40, y, title[:90])
    c.setFont("Helvetica", 9)
    for r in rows[:60]:
        y -= 14
        c.drawString(40, y, f"{r['reference'][:20]:20}  {r['result'][:22]:22}  {r['amount']:>12}  {r['message'][:60]}")
    c.showPage()
    c.save()
    return buf.getvalue()


async def link_unmatched(session: AsyncSession, principal, rec: AckRecord, outbound_file_id: str, reason: str) -> None:
    from app.core.errors import Conflict
    if rec.match_status != "unmatched":
        raise Conflict("Only unmatched acknowledgements can be linked.")
    of = await session.get(OutboundFile, outbound_file_id)
    if of is None:
        raise Conflict("That outbound file does not exist.")
    pr = (await session.execute(select(C.Processor).where(current_filter(C.Processor), C.Processor.code == rec.source_processor_code))).scalars().first()
    from app.platform.models import StoredFile
    raw = storage.read_file(await session.get(StoredFile, rec.stored_file_id)) if rec.stored_file_id else b""
    parsed = processors.connector_for(pr).parse_ack(raw, {"filename": rec.filename}) if raw else None
    rec.match_status = "linked"
    rec.match_note = f"Linked by {principal.user.login_id}: {reason}"
    await audit.record(session, "ops.ack.link", entity_type="ack_record", entity_id=rec.id, company_id=of.company_id, reason=reason,
                       summary=f"Unmatched acknowledgement {rec.filename} linked to {of.filename}")
    if parsed is not None:
        await session.execute(AckItem.__table__.delete().where(AckItem.ack_record_id == rec.id))
        rec.company_id = None
        await apply(session, rec, pr, parsed, of, raw)
        rec.match_status = "linked"


async def dismiss_unmatched(session: AsyncSession, principal, rec: AckRecord, reason: str) -> None:
    rec.match_status = "dismissed"
    rec.match_note = f"Dismissed by {principal.user.login_id}: {reason}"
    await audit.record(session, "ops.ack.dismiss", entity_type="ack_record", entity_id=rec.id, reason=reason,
                       summary=f"Unmatched acknowledgement {rec.filename} dismissed")
