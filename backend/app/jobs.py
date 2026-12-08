"""Scheduled job registrations and definitions (Operations > Scheduled events)."""
from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.platform import approvals, audit, idempotency, storage
from app.platform.scheduler import job


@job("payments.release")
async def release_payments(s: AsyncSession):
    from app.modules.payments.service import release_due
    return await release_due(s)


@job("payments.recurring")
async def recurring(s: AsyncSession):
    from app.modules.payments.service import create_recurring
    return await create_recurring(s)


@job("alerts.deliver")
async def alerts(s: AsyncSession):
    from app.platform.notifications import process_alert_deliveries
    return await process_alert_deliveries(s)


@job("delivery.retry")
async def delivery_retry(s: AsyncSession):
    from app.modules.mapping.engine import retry_due_deliveries
    return await retry_due_deliveries(s)


@job("approvals.expire")
async def approvals_expire(s: AsyncSession):
    n = await approvals.expire_due(s)
    return f"Expired {n} request(s)."


@job("audit.verify")
async def audit_verify(s: AsyncSession):
    res = await audit.verify_chain(s)
    if not res["ok"]:
        from app.platform.notifications import notify_ops
        await notify_ops(s, "Audit chain broken", f"Break at {res.get('broken_at')}: {res.get('problem')}", "/ops/audit")
        raise RuntimeError(f"Audit chain broken at {res.get('broken_at')}: {res.get('problem')}")
    return f"Audit chain verified ({res.get('checked')} events)."


@job("storage.retention")
async def retention(s: AsyncSession):
    n = await storage.purge_expired(s)
    return f"Purged {n} expired file(s)."


@job("idempotency.purge")
async def idem_purge(s: AsyncSession):
    n = await idempotency.purge_old(s)
    return f"Removed {n} old idempotency record(s)."


@job("bai.ingest")
async def bai_ingest(s: AsyncSession):
    from app.modules.reporting.service import scan_inbound_bai
    return await scan_inbound_bai(s)


@job("reports.schedules")
async def report_schedules(s: AsyncSession):
    from app.modules.reporting.service import run_due_schedules
    return await run_due_schedules(s)


@job("positivepay.defaults")
async def pp_defaults(s: AsyncSession):
    from app.modules.positivepay.service import apply_defaults
    return await apply_defaults(s)


@job("mockcore.tick")
async def mock_tick(s: AsyncSession):
    if not get_settings().run_mockcore:
        return "Mock core disabled."
    await s.commit()
    from mockcore.core import tick
    return await tick()


@job("payables.dispatch")
async def payables_dispatch(s: AsyncSession):
    from app.modules.payables.service import dispatch_queued
    return await dispatch_queued(s)


@job("payables.windows")
async def payables_windows(s: AsyncSession):
    from app.modules.payables.service import run_due_windows
    return await run_due_windows(s)


@job("payables.retry")
async def payables_retry(s: AsyncSession):
    from app.modules.payables.service import retry_outbound
    n = await retry_outbound(s)
    return f"Retried {n} outbound file(s)."


@job("wires.listen")
async def wires_listen(s: AsyncSession):
    from app.modules.payables.service import process_wire_replies
    return await process_wire_replies(s)


@job("wires.eod")
async def wires_eod(s: AsyncSession):
    from app.modules.payables.service import wire_eod_items
    items = await wire_eod_items(s)
    if items:
        from app.platform.notifications import notify_ops
        await notify_ops(s, "Wires open at end of day", f"{len(items)} wire(s) sent today are not completed or unsuccessful.", "/ops/wire-eod")
    return f"{len(items)} wire(s) open at end of day."


@job("acks.ingest")
async def acks_ingest(s: AsyncSession):
    from app.modules.acks.service import ingest_all
    return await ingest_all(s)


@job("channels.scan")
async def channels_scan(s: AsyncSession):
    from app.modules.channels.service import scan_inbound
    return await scan_inbound(s)


@job("mocks.tick")
async def mocks_tick(s: AsyncSession):
    if not get_settings().run_mockcore:
        return "Mocks disabled."
    from mocks.runner import tick
    return await tick(s)


@job("audit.monthly_export")
async def audit_monthly(s: AsyncSession):
    from app.modules.operations.service import monthly_audit_export
    return await monthly_audit_export(s)


@job("mockcore.present_checks")
async def mock_present(s: AsyncSession):
    from mockcore.core import present_checks
    out = await present_checks(mismatch_rate=0.2, min_age_days=1)
    return f"Presented {len(out)} check(s)."


DEFINITIONS = [
    {"code": "payments.release", "name": "Release due payments", "description": "Builds NACHA, pacs.008, check print and canonical files for approved payments whose date has come.", "interval_seconds": 30},
    {"code": "payments.recurring", "name": "Create recurring payments", "description": "Creates the next occurrence of recurring payments.", "cron": "0 10 * * *"},
    {"code": "alerts.deliver", "name": "Deliver alerts", "description": "Sends pending email and SMS alerts with retry.", "interval_seconds": 20},
    {"code": "delivery.retry", "name": "Retry file deliveries", "description": "Retries failed deliveries with backoff.", "interval_seconds": 15},
    {"code": "approvals.expire", "name": "Expire approvals", "description": "Expires approval requests past their deadline.", "interval_seconds": 60},
    {"code": "audit.verify", "name": "Verify audit chain", "description": "Nightly check of the audit hash chain.", "cron": "0 6 * * *"},
    {"code": "storage.retention", "name": "Purge expired files", "description": "Removes stored files past their retention date.", "cron": "30 6 * * *"},
    {"code": "idempotency.purge", "name": "Purge idempotency keys", "description": "Removes idempotency records older than 24 hours.", "cron": "0 7 * * *"},
    {"code": "bai.ingest", "name": "Load BAI2 files", "description": "Loads BAI2 files dropped in data/inbound/bai.", "interval_seconds": 30},
    {"code": "reports.schedules", "name": "Run scheduled reports", "description": "Runs and delivers report schedules that are due.", "interval_seconds": 60},
    {"code": "positivepay.defaults", "name": "Positive pay default decisions", "description": "Applies the default decision to exceptions past the deadline.", "interval_seconds": 60},
    {"code": "payables.dispatch", "name": "Send real-time and on-receipt payments", "description": "Sends queued wires to the wire host and card files on receipt; releases scheduled items and held wires.", "interval_seconds": 5},
    {"code": "payables.windows", "name": "Run processing windows", "description": "At each processor cut-off, builds and sends the window's files (NULL files when a profile needs one).", "interval_seconds": 30},
    {"code": "payables.retry", "name": "Retry outbound files", "description": "Retries failed transports at 1, 5 and 30 minutes.", "interval_seconds": 60},
    {"code": "wires.listen", "name": "Wire reply listener", "description": "Reads FTRINF and FTRREP replies from the wire host and updates wires.", "interval_seconds": 5},
    {"code": "wires.eod", "name": "Wire end-of-day check", "description": "Lists wires sent today that are not final on the end-of-day board.", "cron": "30 18 * * 1-5"},
    {"code": "acks.ingest", "name": "Ingest acknowledgements", "description": "Reads processor acknowledgements, returns and settlements, matches them and routes them to customers.", "interval_seconds": 10},
    {"code": "audit.monthly_export", "name": "Monthly audit export", "description": "CSV of user administration changes and user activity, sent over Connect:Direct.", "cron": "0 2 1 * *"},
    {"code": "channels.scan", "name": "Pick up files from SFTP, FTP and Connect:Direct", "description": "Reads inbound folders of every channel endpoint; plain FTP is refused.", "interval_seconds": 10},
    {"code": "mocks.tick", "name": "Mock processors", "description": "ACH, check, card gateway, Payer Direct Hub and wire host mocks (dev only).", "interval_seconds": 5},
    {"code": "mockcore.tick", "name": "Mock core", "description": "Acknowledges outbound files, generates returns and BAI2 files (dev only).", "interval_seconds": 10},
    {"code": "mockcore.present_checks", "name": "Mock core check presentments", "description": "Presents issued checks (dev only).", "cron": "0 14 * * 1-5"},
]
