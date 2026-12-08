"""Home (spec 6): My History and the dashboard widgets. All counts come from real queries."""
from __future__ import annotations

from datetime import date, datetime, timedelta

from fastapi import APIRouter, Depends
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session, utcnow
from app.core.pagination import ListParams, list_params, paginate
from app.platform import approvals, catalog
from app.platform.calendar import local_today
from app.platform.deps import current_principal
from app.platform.entitlements import Principal, navigation
from app.platform.models import AuditEvent, Notification

router = APIRouter(prefix="/api/home", tags=["home"])

HISTORY_TYPES = {"payments": "payment.%", "files": "sft.%", "reports": "report.%", "settings": "settings.%", "approvals": "approval.%",
                 "users": "user.%", "mapping": "mapping.%", "auth": "auth.%", "config": "config.%"}
WIDGETS = ["navigation", "messages", "actions", "balances", "payments", "payables", "acks", "files"]


@router.get("/history")
async def history(type: str | None = None, date_from: date | None = None, date_to: date | None = None, params: ListParams = Depends(list_params),
                  principal: Principal = Depends(current_principal), session: AsyncSession = Depends(get_session)):
    stmt = select(AuditEvent).where(AuditEvent.actor_id == principal.id)
    if type in HISTORY_TYPES:
        stmt = stmt.where(AuditEvent.action.like(HISTORY_TYPES[type]))
    if date_from:
        stmt = stmt.where(AuditEvent.occurred_at >= datetime.combine(date_from, datetime.min.time()))
    if date_to:
        stmt = stmt.where(AuditEvent.occurred_at < datetime.combine(date_to + timedelta(days=1), datetime.min.time()))
    stmt = stmt.order_by(AuditEvent.seq.desc())
    res = await paginate(session, stmt, params, lambda e: {"id": e.id, "at": e.occurred_at, "action": e.action, "summary": e.summary, "link": e.link,
                                                           "outcome": e.outcome, "channel": e.channel})
    res["types"] = list(HISTORY_TYPES.keys())
    return res


def _has_widget(principal: Principal, w: str) -> bool:
    p = principal.permissions
    if w == "balances":
        return "reporting.balance.view" in p and principal.realm == "client"
    if w == "payments":
        return any(x.endswith(".payment.view") for x in p) and principal.realm == "client"
    if w in ("payables", "acks"):
        return "ip.file.view" in p and principal.realm == "client"
    if w == "files":
        return bool({"sft.file.send", "sft.file.receive", "sft.file.view", "ops.fileload.view"} & p)
    return True


@router.get("/dashboard")
async def dashboard(principal: Principal = Depends(current_principal), session: AsyncSession = Depends(get_session)):
    prefs = principal.user.preferences_json or {}
    allowed = [w for w in WIDGETS if _has_widget(principal, w)]
    layout = [w for w in prefs.get("dashboard_layout", WIDGETS) if w in allowed] + [w for w in allowed if w not in prefs.get("dashboard_layout", WIDGETS)]
    hidden = [w for w in prefs.get("hidden_widgets", []) if w in allowed]
    out: dict = {"layout": layout, "hidden": hidden, "widgets": {}}
    visible = [w for w in layout if w not in hidden]
    today = local_today()
    start = datetime.combine(today, datetime.min.time())

    if "navigation" in visible:
        rows = (await session.execute(select(AuditEvent.link, func.count()).where(AuditEvent.actor_id == principal.id, AuditEvent.link.is_not(None),
                                                                                  AuditEvent.occurred_at >= utcnow() - timedelta(days=30))
                                      .group_by(AuditEvent.link).order_by(func.count().desc()).limit(30))).all()
        nav_items = {i["path"]: i["label"] for g in navigation(principal) for i in g["items"]}
        freq: dict = {}
        for link, n in rows:
            base = "/" + "/".join(str(link).strip("/").split("/")[:2])
            for path in (base, "/" + str(link).strip("/").split("/")[0]):
                if path in nav_items:
                    freq[path] = freq.get(path, 0) + n
                    break
        most = sorted(freq.items(), key=lambda x: -x[1])[:6]
        favs = [f for f in prefs.get("favourites", []) if f in nav_items]
        out["widgets"]["navigation"] = {"most_used": [{"path": p, "label": nav_items[p], "count": n} for p, n in most],
                                        "favourites": [{"path": p, "label": nav_items[p]} for p in favs]}
    if "messages" in visible:
        unread = (await session.execute(select(Notification).where(Notification.user_id == principal.id, Notification.read_at.is_(None))
                                        .order_by(Notification.created_at.desc()).limit(8))).scalars().all()
        n_unread = (await session.execute(select(func.count()).where(Notification.user_id == principal.id, Notification.read_at.is_(None)))).scalar_one()
        from app.modules.bank_config.service import maintenance_banners
        ann = [{"id": n.id, "title": n.title, "body": n.body, "at": n.created_at} for n in (await session.execute(
            select(Notification).where(Notification.user_id == principal.id, Notification.kind == "message",
                                       Notification.title.like("Announcement%")).order_by(Notification.created_at.desc()).limit(3))).scalars()]
        out["widgets"]["messages"] = {"unread": n_unread, "items": [{"id": n.id, "kind": n.kind, "title": n.title, "body": n.body, "link": n.link,
                                                                      "at": n.created_at} for n in unread],
                                      "announcements": ann, "banners": await maintenance_banners(session)}
    if "actions" in visible:
        acts = []
        reqs = await approvals.decidable_requests(session, principal)
        acts.append({"key": "approvals", "label": "Approvals waiting for you", "count": len(reqs), "link": "/approvals"})
        if principal.realm == "client":
            from app.modules.positivepay.models import PpException
            if "positivepay.exception.decide" in principal.permissions:
                n = (await session.execute(select(func.count()).where(PpException.company_id == principal.company_id, PpException.decision == "pending"))).scalar_one()
                acts.append({"key": "pp", "label": "Positive pay decisions due", "count": n, "link": "/positive-pay/exceptions"})
            from app.modules.mapping.models import MappingRun
            if {"sft.file.send", "mapping.profile.run", "ip.file.upload"} & principal.permissions:
                n = (await session.execute(select(func.count()).where(MappingRun.company_id == principal.company_id, MappingRun.test_run.is_(False),
                                                                      MappingRun.status.in_(("failed", "needs_profile", "ambiguous", "review")),
                                                                      MappingRun.created_at >= utcnow() - timedelta(days=7)))).scalar_one()
                acts.append({"key": "files", "label": "Files that need attention", "count": n, "link": "/sft/transfers"})
            if "payments.template.view" in principal.permissions:
                from app.modules.payments.models import PaymentTemplate
                n = (await session.execute(select(func.count()).where(PaymentTemplate.company_id == principal.company_id, PaymentTemplate.status == "active",
                                                                      PaymentTemplate.expires_on.is_not(None),
                                                                      PaymentTemplate.expires_on <= today + timedelta(days=30)))).scalar_one()
                acts.append({"key": "templates", "label": "Templates expiring within 30 days", "count": n, "link": "/payments/templates"})
        else:
            from app.modules.mapping.models import MappingRun
            if "ops.fileload.view" in principal.permissions:
                n = (await session.execute(select(func.count()).where(MappingRun.status == "failed", MappingRun.test_run.is_(False),
                                                                      MappingRun.created_at >= utcnow() - timedelta(days=7)))).scalar_one()
                acts.append({"key": "failed_runs", "label": "Failed file runs (7 days)", "count": n, "link": "/ops/file-loads?status=failed"})
        out["widgets"]["actions"] = {"items": acts}
    if "balances" in visible:
        from app.modules.reporting import service as rsvc
        accts = await rsvc.entitled_accounts(session, principal)
        ids = [a.id for a in accts]
        prior = await rsvc.latest_date(session, ids) if ids else None
        current = await rsvc.latest_date(session, ids, intraday=True) if ids else None
        pd = {r["account_id"]: r for r in await rsvc.balances(session, accts, prior)} if prior else {}
        cd = {r["account_id"]: r for r in await rsvc.balances(session, accts, current, intraday=True)} if current else {}
        rows, totals = [], {}
        for a in accts:
            p_av = pd.get(a.id, {}).get("available")
            c_av = cd.get(a.id, {}).get("available")
            rows.append({"account_id": a.id, "account": rsvc.acct_label(a), "currency": a.currency, "prior_available": p_av, "current_available": c_av})
            t = totals.setdefault(a.currency, {"prior_available": 0, "current_available": 0})
            t["prior_available"] += p_av or 0
            t["current_available"] += c_av or 0
        out["widgets"]["balances"] = {"prior_date": prior, "current_date": current, "rows": rows, "totals": totals}
    if "payments" in visible:
        from app.modules.payments.models import Payment
        from app.modules.payments.service import visible_types
        rows = (await session.execute(select(Payment.status, func.count(), func.coalesce(func.sum(Payment.amount), 0)).where(
            Payment.company_id == principal.company_id, Payment.type.in_(visible_types(principal)),
            or_(Payment.value_date == today, Payment.created_at >= start)).group_by(Payment.status))).all()
        out["widgets"]["payments"] = {"date": today, "by_status": [{"status": s, "count": c, "amount_minor": a} for s, c, a in rows]}
    if "payables" in visible:
        out["widgets"]["payables"] = await _payables_today(session, principal.company_id, start)
    if "acks" in visible:
        from app.modules.payables.models import OutboundFile
        rows = (await session.execute(select(OutboundFile.status, OutboundFile.ack_status, func.count()).where(
            OutboundFile.company_id == principal.company_id, OutboundFile.created_at >= start - timedelta(days=6))
            .group_by(OutboundFile.status, OutboundFile.ack_status))).all()
        acc = sum(n for st, a, n in rows if a in ("accepted", "accepted_with_errors"))
        rej = sum(n for st, a, n in rows if a == "rejected")
        out["widgets"]["acks"] = {"accepted": acc, "rejected": rej, "with_errors": sum(n for st, a, n in rows if a == "accepted_with_errors"),
                                  "pending": sum(n for st, a, n in rows if not a and st not in ("failed", "cancelled")), "days": 7}
    if "files" in visible:
        from app.modules.mapping.models import SftTransfer
        stmt = select(SftTransfer.direction, SftTransfer.status, func.count()).where(SftTransfer.created_at >= start)
        if principal.realm == "client":
            stmt = stmt.where(SftTransfer.company_id == principal.company_id)
        rows = (await session.execute(stmt.group_by(SftTransfer.direction, SftTransfer.status))).all()
        sent = sum(n for d, s, n in rows if d == "inbound")
        received = sum(n for d, s, n in rows if d == "outbound")
        failed = sum(n for d, s, n in rows if s == "failed")
        fstmt = select(SftTransfer).where(SftTransfer.created_at >= start, SftTransfer.status == "failed")
        if principal.realm == "client":
            fstmt = fstmt.where(SftTransfer.company_id == principal.company_id)
        fails = (await session.execute(fstmt.limit(5))).scalars().all()
        out["widgets"]["files"] = {"sent": sent, "received": received, "failed": failed,
                                   "failures": [{"id": t.id, "file_name": t.file_name, "reason": t.status_reason, "link": f"/sft/transfers/{t.id}"} for t in fails]}
    out["available_widgets"] = allowed
    out["labels"] = {"navigation": "Navigation center", "messages": "Message center", "actions": "Action center", "balances": "Balances",
                     "payments": "Payments today", "payables": "Payables today",
                     "acks": "Acknowledgements", "files": "File activity"}
    return out


async def _payables_today(session: AsyncSession, company_id: str, start: datetime) -> dict:
    """Today's payment files splitting into ACH, check, wire and card lanes (spec 6), as a small read-only graph."""
    from app.modules.payables.service import lane_status
    from app.modules.payments.models import Payment, PaymentFile
    from app.platform.catalog import PAYMENT_TYPE_LABELS
    files = (await session.execute(select(PaymentFile).where(PaymentFile.company_id == company_id, PaymentFile.created_at >= start,
                                                             PaymentFile.shadow.is_(False)))).scalars().all()
    ids = [f.id for f in files]
    pays = (await session.execute(select(Payment).where(Payment.payment_file_id.in_(ids)))).scalars().all() if ids else []
    nodes = [{"id": "files", "type": "source", "label": f"{len(files)} file(s) today", "status": "done",
              "data": {"items": len(pays), "total": sum(p.amount for p in pays)}}]
    edges = []
    lanes: dict[str, list] = {}
    for p in pays:
        lanes.setdefault(p.type, []).append(p)
    for t in ("ach", "check", "wire", "card"):
        ps = lanes.pop(t, [])
        if not ps:
            continue
        st = lane_status(ps)
        nodes.append({"id": t, "type": "lane", "label": PAYMENT_TYPE_LABELS.get(t, t.upper()), "status": st,
                      "data": {"count": len(ps), "total": sum(p.amount for p in ps)}})
        edges.append({"source": "files", "target": t, "status": st})
    for t, ps in lanes.items():
        st = lane_status(ps)
        nodes.append({"id": t, "type": "lane", "label": PAYMENT_TYPE_LABELS.get(t, t.replace("_", " ").title()), "status": st,
                      "data": {"count": len(ps), "total": sum(p.amount for p in ps)}})
        edges.append({"source": "files", "target": t, "status": st})
    return {"files": len(files), "nodes": nodes, "edges": edges}


# ---------------------------------------------------------------- guides (docs/guides/*.md, shown in the app)
def _guides_dir():
    import pathlib
    return pathlib.Path(__file__).resolve().parents[4] / "docs" / "guides"


def _read_guide(path) -> dict:
    text = path.read_text(encoding="utf-8")
    meta: dict = {}
    if text.startswith("---"):
        head, _, text = text[3:].partition("\n---")
        for line in head.strip().splitlines():
            k, _, v = line.partition(":")
            meta[k.strip()] = v.strip()
    return {"slug": path.stem, "title": meta.get("title", path.stem), "audience": meta.get("audience", "both"), "summary": meta.get("summary", ""),
            "body": text.lstrip("\n")}


def _guide_ok(g: dict, principal: Principal) -> bool:
    return g["audience"] in ("both", principal.realm)


@router.get("/guides")
async def guides(principal: Principal = Depends(current_principal)):
    d = _guides_dir()
    items = [_read_guide(p) for p in sorted(d.glob("*.md"))] if d.exists() else []
    return [{k: g[k] for k in ("slug", "title", "summary", "audience")} for g in items if _guide_ok(g, principal)]


@router.get("/guides/{slug}")
async def guide(slug: str, principal: Principal = Depends(current_principal)):
    import re as _re
    from app.core.errors import NotFound
    p = _guides_dir() / f"{slug}.md"
    if not _re.fullmatch(r"[a-z0-9-]{1,60}", slug) or not p.exists():
        raise NotFound("Guide not found.")
    g = _read_guide(p)
    if not _guide_ok(g, principal):
        raise NotFound("Guide not found.")
    return g
