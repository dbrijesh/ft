"""Payment lifecycle state machine (spec 8.5).

draft -> pending_approval -> approved -> scheduled -> queued -> sent -> acknowledged -> completed
side exits: rejected, cancelled, held (outside hours, review), failed, returned, unsuccessful
Every transition writes a payment_event and an audit row.
"""
from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import Conflict
from app.modules.payments.models import Payment, PaymentEvent
from app.platform import audit

# from -> {to: who may trigger}
TRANSITIONS: dict[str, dict[str, set[str]]] = {
    "draft": {"pending_approval": {"maker"}, "approved": {"system"}, "cancelled": {"maker"}},
    "pending_approval": {"approved": {"system"}, "rejected": {"system"}, "draft": {"system"}, "cancelled": {"maker"}},
    "approved": {"scheduled": {"system"}, "queued": {"system"}, "held": {"system"}, "cancelled": {"maker"}, "failed": {"system"}},
    "scheduled": {"queued": {"system"}, "held": {"system"}, "cancelled": {"maker"}, "failed": {"system"}},
    "held": {"queued": {"system"}, "cancelled": {"maker"}, "failed": {"system"}},
    "queued": {"sent": {"system"}, "failed": {"system"}, "held": {"system"}, "cancelled": {"maker"}},
    "sent": {"acknowledged": {"system"}, "completed": {"system"}, "failed": {"system"}, "returned": {"system"}, "unsuccessful": {"system"}},
    "acknowledged": {"completed": {"system"}, "returned": {"system"}, "failed": {"system"}, "unsuccessful": {"system"}},
    "completed": {"returned": {"system"}},
    "rejected": {"draft": {"maker"}},
    "failed": {},
    "cancelled": {},
    "returned": {},
    "unsuccessful": {},
}
TERMINAL = {"completed", "rejected", "cancelled", "failed", "returned", "unsuccessful"}
CANCELLABLE = {"draft", "pending_approval", "approved", "scheduled", "held", "queued"}
IN_FLIGHT = {"queued", "sent", "acknowledged"}
STATUS_TONE = {"draft": "neutral", "pending_approval": "warn", "approved": "ok", "scheduled": "info", "queued": "info", "held": "warn",
               "sent": "info", "acknowledged": "ok", "completed": "ok", "rejected": "bad", "cancelled": "neutral", "failed": "bad",
               "returned": "bad", "unsuccessful": "bad"}


def can(frm: str, to: str, who: str) -> bool:
    return who in TRANSITIONS.get(frm, {}).get(to, set())


async def transition(session: AsyncSession, p: Payment, to: str, *, who: str, actor_id: str | None, reason: str = "",
                     source: str | None = None) -> None:
    frm = p.status
    if frm == to:
        return
    if not can(frm, to, who):
        raise Conflict(f"A payment that is {frm.replace('_', ' ')} cannot move to {to.replace('_', ' ')}.", code="bad_transition")
    p.status = to
    src = source or ("user" if who == "maker" else "system")
    session.add(PaymentEvent(payment_id=p.id, from_status=frm, to_status=to, actor_id=actor_id, reason=reason, source=src))
    await audit.record(session, f"payment.{to}", entity_type="payment", entity_id=p.id, company_id=p.company_id,
                       before={"status": frm}, after={"status": to}, reason=reason or None,
                       summary=f"Payment {p.reference} {frm.replace('_', ' ')} → {to.replace('_', ' ')}", link=f"/payments/{p.id}")
