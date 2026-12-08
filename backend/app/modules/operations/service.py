"""Operations services. Monthly audit export (spec 5.4): a CSV of user-administration changes and user activity for a
month, stored for the bank and sent over the configured internal transport (Connect:Direct simulator by default)."""
from __future__ import annotations

import csv
import io
from datetime import date, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.platform import audit
from app.platform.models import AuditEvent, Company, User

ADMIN_PREFIXES = ("user.", "role.", "limit.", "entitlement.", "bank.user.", "company.onboard", "api.client.", "channel.keys", "approval.policy")
ACTIVITY_PREFIXES = ("auth.",)
COLUMNS = ["kind", "occurred_at", "actor_login", "actor_realm", "company", "action", "entity_type", "entity_id", "summary", "reason", "outcome",
           "ip", "correlation_id"]


def previous_month(today: date | None = None) -> tuple[date, date]:
    first_this = (today or date.today()).replace(day=1)
    last_prev = first_this - timedelta(days=1)
    return last_prev.replace(day=1), last_prev


async def build_audit_export(session: AsyncSession, start: date, end: date) -> tuple[bytes, dict]:
    rows = (await session.execute(select(AuditEvent).where(AuditEvent.occurred_at >= datetime.combine(start, datetime.min.time()),
                                                           AuditEvent.occurred_at < datetime.combine(end + timedelta(days=1), datetime.min.time()))
                                  .order_by(AuditEvent.seq))).scalars().all()
    picked = [(("admin_change" if r.action.startswith(ADMIN_PREFIXES) else "user_activity"), r) for r in rows
              if r.action.startswith(ADMIN_PREFIXES) or r.action.startswith(ACTIVITY_PREFIXES)]
    users = {u.id: u for u in (await session.execute(select(User).where(User.id.in_({r.actor_id for _, r in picked if r.actor_id} or {""})))).scalars()}
    comps = {c.id: c for c in (await session.execute(select(Company).where(Company.id.in_({r.company_id for _, r in picked if r.company_id} or {""})))).scalars()}
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n")
    w.writerow(COLUMNS)
    for kind, r in picked:
        u = users.get(r.actor_id)
        w.writerow([kind, r.occurred_at.isoformat(timespec="seconds"), u.login_id if u else (r.actor_id or "system"), r.actor_realm or "",
                    comps[r.company_id].display_name if r.company_id in comps else "", r.action, r.entity_type or "", r.entity_id or "",
                    r.summary, r.reason or "", r.outcome, r.ip or "", r.correlation_id])
    # per-user activity summary appended as its own section
    summary: dict[str, dict] = {}
    for kind, r in picked:
        if not r.actor_id:
            continue
        s = summary.setdefault(r.actor_id, {"logins": 0, "failed_logins": 0, "admin_changes": 0})
        if r.action == "auth.login":
            s["logins"] += 1
        elif r.action in ("auth.login_failed", "auth.lockout"):
            s["failed_logins"] += 1
        elif kind == "admin_change":
            s["admin_changes"] += 1
    w.writerow([])
    w.writerow(["summary", "actor_login", "logins", "failed_logins", "admin_changes"])
    for uid, s in sorted(summary.items(), key=lambda kv: users[kv[0]].login_id if kv[0] in users else kv[0]):
        w.writerow(["summary", users[uid].login_id if uid in users else uid, s["logins"], s["failed_logins"], s["admin_changes"]])
    stats = {"events": len(picked), "admin_changes": sum(1 for k, _ in picked if k == "admin_change"),
             "activity": sum(1 for k, _ in picked if k == "user_activity"), "users": len(summary)}
    return buf.getvalue().encode(), stats


async def monthly_audit_export(session: AsyncSession, month_start: date | None = None, transport_code: str = "CD_AUDIT") -> str:
    from app.modules.bank_config.models import Transport
    from app.platform.calendar import current_filter
    from app.platform.storage import store_bytes
    from app.transports import send
    start, end = previous_month() if month_start is None else (month_start, (month_start.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1))
    data, stats = await build_audit_export(session, start, end)
    name = f"AUDIT_{start:%Y%m}.csv"
    f = await store_bytes(session, data, name, owner_scope="bank", company_id=None, kind="report")
    tr = (await session.execute(select(Transport).where(current_filter(Transport), Transport.code == transport_code))).scalars().first()
    sent = "not sent: no transport configured"
    if tr is not None:
        res = await send(session, tr, name, data, {"kind": "audit_export", "month": f"{start:%Y-%m}"})
        sent = f"sent over {tr.code} ({res.ref})" if res.ok else f"send failed: {res.detail}"
    await audit.record(session, "audit.monthly_export", entity_type="stored_file", entity_id=f.id, after={**stats, "file": name},
                       outcome="success" if sent.startswith("sent") else "failure",
                       summary=f"Monthly audit export {name}: {stats['events']} events, {sent}")
    return f"{name}: {stats['events']} events ({stats['admin_changes']} admin changes, {stats['activity']} activity), {sent}"
