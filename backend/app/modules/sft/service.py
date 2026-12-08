"""Secure file transfer (spec 9)."""
from __future__ import annotations

import random
import string
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.context import get_ctx
from app.core.db import utcnow
from app.core.errors import Conflict, NotFound
from app.modules.mapping.models import MappingRun, SftMailbox, SftTransfer
from app.platform import audit, storage
from app.platform.models import StoredFile

FLOW = ["received", "scanned", "mapped", "validated", "delivered", "acknowledged"]
TONE = {"received": "info", "scanned": "info", "mapped": "warn", "validated": "info", "delivered": "ok", "acknowledged": "ok",
        "failed": "bad", "cancelled": "neutral", "blocked": "bad", "new": "info", "downloaded": "neutral", "expired": "neutral"}


def new_reference() -> str:
    return "FT" + datetime.now().strftime("%y%m%d") + "".join(random.choices(string.ascii_uppercase + string.digits, k=6))


async def mailbox_for(session: AsyncSession, company_id: str, mailbox_id: str, direction: str = "inbound") -> SftMailbox:
    mb = await session.get(SftMailbox, mailbox_id)
    if mb is None or mb.company_id != company_id or mb.direction != direction:
        raise NotFound("Mailbox not found.")
    return mb


async def receive(session: AsyncSession, principal, mb: SftMailbox, f: StoredFile, safety: dict, *, profile_id: str | None,
                  channel: str = "web") -> SftTransfer:
    """Create a transfer for an uploaded (already safety-checked) file and start mapping when a profile applies."""
    from app.modules.mapping import engine
    t = SftTransfer(company_id=mb.company_id, mailbox_id=mb.id, stored_file_id=f.id, reference=new_reference(), file_name=f.original_name,
                    direction="inbound", status="scanned", safety_json=safety, channel=channel, sent_by=principal.id,
                    correlation_id=get_ctx().correlation_id, mapping_profile_id=profile_id or mb.default_profile_id,
                    receipt_json={"reference": None, "file_name": f.original_name, "sha512": f.sha512, "size": f.size,
                                  "received_at": utcnow().isoformat() + "Z"})
    session.add(t)
    await session.flush()
    t.receipt_json = {**t.receipt_json, "reference": t.reference}
    await audit.record(session, "sft.receive", entity_type="sft_transfer", entity_id=t.id, company_id=mb.company_id,
                       summary=f"Received {f.original_name} in {mb.name} ({f.size:,} bytes)", link=f"/sft/transfers/{t.id}",
                       after={"sha512": f.sha512, "mailbox": mb.name})
    purpose = "positivepay" if mb.purpose == "positivepay" else "sft"
    if mb.purpose != "general" or t.mapping_profile_id:
        run = await engine.create_run(session, company_id=mb.company_id, file=f, profile_id=t.mapping_profile_id, purpose=purpose,
                                      triggered_by=principal.id)
        t.mapping_run_id = run.id
    return t


async def confirm(session: AsyncSession, principal, t: SftTransfer) -> str:
    """User confirms send after seeing the mapping result."""
    from app.modules.mapping import engine
    if t.status in ("delivered", "acknowledged", "cancelled", "failed"):
        raise Conflict(f"This transfer is already {t.status}.")
    if t.mapping_run_id:
        run = await session.get(MappingRun, t.mapping_run_id)
        if run.status in ("needs_profile", "ambiguous"):
            raise Conflict("Choose a mapping profile for this file first.", code="needs_profile")
        if run.status == "failed":
            raise Conflict(f"Mapping failed: {run.error}. Fix the file or the profile and send it again.")
        if run.status != "review":
            raise Conflict("Mapping is still running. Try again in a moment.", code="not_ready")
        if (run.stats_json or {}).get("accepted", 0) == 0:
            raise Conflict("No records were accepted. Fix or drop the rejected rows first.")
        await audit.record(session, "sft.confirm", entity_type="sft_transfer", entity_id=t.id, company_id=t.company_id,
                           summary=f"Confirmed send of {t.file_name}", link=f"/sft/transfers/{t.id}")
        await session.commit()
        await engine.spawn(engine.deliver_run(run.id, principal.id))
        return "delivering"
    # pass-through (general documents): deliver the raw file to the documents route
    from app import adapters
    from app.modules.mapping.models import DeliveryRoute
    f = await session.get(StoredFile, t.stored_file_id)
    route = (await session.execute(select(DeliveryRoute).where(DeliveryRoute.target_format == "canonical_document",
                                                               DeliveryRoute.enabled.is_(True)))).scalars().first()
    cfg = route.config_json if route else {"path": "outbound/documents"}
    res = adapters.deliver(route.adapter if route else "folder_drop", cfg, f"{t.reference}_{t.file_name}", storage.read_file(f),
                           {"file_ref": t.reference, "format": "document", "company_id": t.company_id, "name": t.file_name})
    before = t.status
    if res.ok:
        t.status, t.delivered_at = "delivered", utcnow()
    else:
        t.status, t.status_reason = "failed", res.response
    await audit.record(session, "sft.deliver", entity_type="sft_transfer", entity_id=t.id, company_id=t.company_id, outcome="success" if res.ok else "failure",
                       before={"status": before}, after={"status": t.status}, summary=f"{t.file_name}: {before} → {t.status}", link=f"/sft/transfers/{t.id}")
    return t.status


async def cancel(session: AsyncSession, principal, t: SftTransfer) -> None:
    if t.status in ("delivered", "acknowledged"):
        raise Conflict("This file was already delivered and cannot be cancelled.")
    if t.status == "cancelled":
        return
    before = t.status
    t.status = "cancelled"
    if t.mapping_run_id:
        run = await session.get(MappingRun, t.mapping_run_id)
        if run and run.status not in ("completed",):
            run.status = "cancelled"
    await audit.record(session, "sft.cancel", entity_type="sft_transfer", entity_id=t.id, company_id=t.company_id,
                       before={"status": before}, after={"status": "cancelled"}, summary=f"Cancelled {t.file_name}", link=f"/sft/transfers/{t.id}")


async def deliver_to_client(session: AsyncSession, company_id: str, f: StoredFile, mailbox_name: str, note: str = "") -> SftTransfer:
    """Bank to client: drop a file into the company's outbound mailbox (created when missing) and alert subscribers."""
    mb = (await session.execute(select(SftMailbox).where(SftMailbox.company_id == company_id, SftMailbox.direction == "outbound",
                                                         SftMailbox.name == mailbox_name))).scalars().first()
    if mb is None:
        mb = SftMailbox(company_id=company_id, direction="outbound", name=mailbox_name, allowed_file_types=[], purpose="general")
        session.add(mb)
        await session.flush()
    t = SftTransfer(company_id=company_id, mailbox_id=mb.id, stored_file_id=f.id, reference=new_reference(), file_name=f.original_name,
                    direction="outbound", status="new", status_reason=note or None, channel="job", expires_at=utcnow() + timedelta(days=30),
                    receipt_json={"sha512": f.sha512, "size": f.size}, correlation_id=get_ctx().correlation_id)
    session.add(t)
    await session.flush()
    await audit.record(session, "sft.outbound", entity_type="sft_transfer", entity_id=t.id, company_id=company_id,
                       summary=f"Bank sent {f.original_name} to {mailbox_name}", link="/sft/received")
    from app.platform.notifications import fire_alert
    await fire_alert(session, "file_received", company_id=company_id, context={"file": f.original_name, "mailbox": mailbox_name}, link="/sft/received")
    return t


def transfer_dict(t: SftTransfer, mailboxes: dict | None = None, run: MappingRun | None = None) -> dict:
    mb = (mailboxes or {}).get(t.mailbox_id)
    return {"id": t.id, "reference": t.reference, "file_name": t.file_name, "direction": t.direction, "status": t.status,
            "status_reason": t.status_reason, "mailbox_id": t.mailbox_id, "mailbox": mb.name if mb else None, "mapping_run_id": t.mapping_run_id,
            "receipt": t.receipt_json, "safety": t.safety_json, "delivered_at": t.delivered_at, "acknowledged_at": t.acknowledged_at,
            "downloaded_at": t.downloaded_at, "expires_at": t.expires_at, "channel": t.channel, "created_at": t.created_at,
            "stored_file_id": t.stored_file_id, "run_status": run.status if run else None, "flow": FLOW,
            "cancellable": t.direction == "inbound" and t.status not in ("delivered", "acknowledged", "cancelled", "failed")}


async def mark_acknowledged(session: AsyncSession, run_id: str, ok: bool, reason: str = "") -> None:
    t = (await session.execute(select(SftTransfer).where(SftTransfer.mapping_run_id == run_id))).scalars().first()
    if t is None:
        return
    before = t.status
    if ok:
        t.status, t.acknowledged_at = "acknowledged", utcnow()
    else:
        t.status, t.status_reason = "failed", f"Rejected by the bank system: {reason}"
    await audit.record(session, "sft.ack", entity_type="sft_transfer", entity_id=t.id, company_id=t.company_id,
                       before={"status": before}, after={"status": t.status}, summary=f"{t.file_name}: {before} → {t.status}",
                       link=f"/sft/transfers/{t.id}")
