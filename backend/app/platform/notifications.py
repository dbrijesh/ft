"""Notifications (Messages / Actions / Alerts), simulated email+SMS outbox, alert delivery with retries (spec 5.5)."""
from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import utcnow
from app.platform import audit
from app.platform.models import (AlertDefinition, AlertDelivery, AlertSubscription, ApprovalRequest, Notification,
                                 OutboxMessage, UndeliverableAddress, User)

RETRY_SCHEDULE = [timedelta(minutes=1), timedelta(minutes=5), timedelta(minutes=30)]


async def notify(session: AsyncSession, user_id: str, kind: str, title: str, body: str = "", link: str | None = None) -> Notification:
    n = Notification(user_id=user_id, kind=kind, title=title[:200], body=body, link=link)
    session.add(n)
    return n


async def notify_many(session: AsyncSession, user_ids, kind: str, title: str, body: str = "", link: str | None = None) -> None:
    for uid in set(user_ids):
        await notify(session, uid, kind, title, body, link)


async def send_email(session: AsyncSession, to: str, subject: str, body: str, user_id: str | None = None) -> OutboxMessage:
    m = OutboxMessage(channel="email", to_address=to, subject=subject, body=body, user_id=user_id)
    session.add(m)
    return m


async def send_sms(session: AsyncSession, to: str, body: str, user_id: str | None = None) -> OutboxMessage:
    m = OutboxMessage(channel="sms", to_address=to, subject="", body=body, user_id=user_id)
    session.add(m)
    return m


async def notify_approvers(session: AsyncSession, req: ApprovalRequest) -> None:
    from app.platform.approvals import users_who_can_decide
    from app.platform.catalog import ACTION_LABELS
    for u in await users_who_can_decide(session, req):
        await notify(session, u.id, "action", f"Approval needed: {ACTION_LABELS.get(req.action_type, req.action_type)}",
                     req.summary, "/approvals")


async def users_with_permission(session: AsyncSession, company_id: str | None, permission: str, realm: str = "client") -> list[User]:
    from app.platform.entitlements import resolve_principal
    stmt = select(User).where(User.status == "active", User.realm == realm)
    if realm == "client":
        stmt = stmt.where(User.company_id == company_id)
    out = []
    for u in (await session.execute(stmt)).scalars().all():
        p = await resolve_principal(session, u, company_id=u.company_id, session_id=None)
        if permission in p.permissions:
            out.append(u)
    return out


async def notify_ops(session: AsyncSession, title: str, body: str, link: str | None = None) -> None:
    for u in await users_with_permission(session, None, "ops.fileload.view", realm="bank"):
        await notify(session, u.id, "alert", title, body, link)


def render(template: str, ctx: dict) -> str:
    out = template
    for k, v in ctx.items():
        out = out.replace("{" + k + "}", str(v))
    return out


async def fire_alert(session: AsyncSession, alert_code: str, *, user_ids: list[str] | None = None,
                     company_id: str | None = None, account_id: str | None = None, context: dict | None = None,
                     link: str | None = None, amount_minor: int | None = None) -> int:
    """Deliver an alert to subscribers. Returns deliveries created.

    user_ids narrows the audience (e.g. the maker); company_id restricts to that company's users;
    account_id / amount_minor are matched against subscription filters and thresholds.
    """
    definition = (await session.execute(select(AlertDefinition).where(AlertDefinition.code == alert_code))).scalars().first()
    if definition is None or not definition.enabled:
        return 0
    stmt = select(AlertSubscription, User).join(User, User.id == AlertSubscription.user_id).where(
        AlertSubscription.alert_code == alert_code, User.status == "active")
    if user_ids is not None:
        stmt = stmt.where(User.id.in_(user_ids))
    if company_id is not None:
        stmt = stmt.where(User.company_id == company_id)
    count = 0
    ctx = context or {}
    for sub, user in (await session.execute(stmt)).all():
        if sub.account_id and account_id and sub.account_id != account_id:
            continue
        if sub.account_id and not account_id:
            continue
        if definition.supports_threshold and sub.threshold_minor is not None and amount_minor is not None:
            if alert_code.startswith("balance_below") and not amount_minor < sub.threshold_minor:
                continue
            if alert_code.startswith("balance_above") and not amount_minor > sub.threshold_minor:
                continue
        text = render(definition.template, {**ctx, "threshold": f"{(sub.threshold_minor or 0) / 100:,.2f}"})
        await notify(session, user.id, "alert", definition.name, text, link)
        for ch in sub.channels or []:
            if ch not in definition.allowed_channels or ch == "in_app":
                continue
            address = user.email if ch == "email" else (user.phone or "")
            if ch == "sms" and not user.sms_opt_in:
                continue
            d = AlertDelivery(subscription_id=sub.id, user_id=user.id, channel=ch, address=address,
                              subject=definition.name, body=text, status="pending", next_attempt_at=utcnow())
            session.add(d)
            count += 1
        count += 1
    return count


def _would_bounce(address: str) -> str | None:
    """Simulated provider: addresses we can tell are bad fail permanently."""
    if not address:
        return "No address on file."
    a = address.lower()
    if a.endswith(".invalid") or "bounce" in a:
        return "Mailbox does not exist (simulated hard bounce)."
    if a.startswith("+1555000"):
        return "Number cannot receive SMS (simulated)."
    return None


async def process_alert_deliveries(session: AsyncSession) -> dict:
    now = utcnow()
    rows = (await session.execute(select(AlertDelivery).where(AlertDelivery.status.in_(("pending", "retrying")),
                                                              AlertDelivery.next_attempt_at <= now))).scalars().all()
    sent = failed = 0
    for d in rows:
        sup = (await session.execute(select(UndeliverableAddress).where(UndeliverableAddress.address == d.address,
                                                                        UndeliverableAddress.suppressed.is_(True)))).scalars().first()
        if sup:
            d.status = "suppressed"
            d.last_error = "Address is on the undeliverable list."
            continue
        d.attempts += 1
        err = _would_bounce(d.address)
        if err is None:
            if d.channel == "email":
                await send_email(session, d.address, d.subject, d.body, d.user_id)
            else:
                await send_sms(session, d.address, d.body, d.user_id)
            d.status = "sent"
            sent += 1
            continue
        d.last_error = err
        if d.attempts >= 3:
            d.status = "failed"
            failed += 1
            existing = (await session.execute(select(UndeliverableAddress).where(UndeliverableAddress.address == d.address))).scalars().first()
            if existing:
                existing.last_seen = now
                existing.suppressed = True
                existing.reason = err
            else:
                session.add(UndeliverableAddress(address=d.address, channel=d.channel, reason=err, user_id=d.user_id))
            await audit.record(session, "alert.undeliverable", entity_type="alert_delivery", entity_id=d.id,
                               summary=f"Address marked undeliverable after 3 failures ({d.channel})")
        else:
            d.status = "retrying"
            d.next_attempt_at = now + RETRY_SCHEDULE[min(d.attempts, len(RETRY_SCHEDULE)) - 1]
    return {"sent": sent, "failed": failed, "checked": len(rows)}


def serialize_notification(n: Notification) -> dict:
    return {"id": n.id, "kind": n.kind, "title": n.title, "body": n.body, "link": n.link,
            "read_at": n.read_at, "created_at": n.created_at}
