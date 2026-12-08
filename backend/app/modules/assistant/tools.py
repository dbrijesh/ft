"""Treasury assistant tools: read-only queries over the user's own data, each gated by an entitlement and scoped to the user's company
(bank users see bank-wide operational data only through ops and transition tools). Every tool returns a widget: a title, a chart kind
and rows, so the same result can be shown in the conversation or pinned to the dashboard and re-run later with fresh data."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any, Awaitable, Callable

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.platform.calendar import local_today
from app.platform.entitlements import Principal

CHARTS = ("kpi", "bar", "line", "table")


@dataclass
class Tool:
    name: str
    title: str
    description: str
    realm: str  # client | bank | both
    needs: tuple[str, ...]  # any one of these permissions
    params: dict[str, str]
    default_chart: str
    run: Callable[[AsyncSession, Principal, dict], Awaitable[dict]]

    def allowed(self, p: Principal) -> bool:
        if self.realm != "both" and p.realm != self.realm:
            return False
        return any(perm in p.permissions or (perm.endswith(".payment.view") and any(x.endswith(".payment.view") for x in p.permissions))
                   for perm in self.needs)


def _period(args: dict, default_days: int = 30) -> tuple[date, date]:
    today = local_today()
    try:
        dt = date.fromisoformat(args["date_to"]) if args.get("date_to") else today
    except ValueError:
        dt = today
    try:
        df = date.fromisoformat(args["date_from"]) if args.get("date_from") else dt - timedelta(days=int(args.get("days") or default_days) - 1)
    except (ValueError, TypeError):
        df = dt - timedelta(days=default_days - 1)
    if df > dt:
        df, dt = dt, df
    if (dt - df).days > 366:
        df = dt - timedelta(days=366)
    return df, dt


def _major(minor: int | None) -> float:
    return round((minor or 0) / 100, 2)


# ---------------------------------------------------------------- client tools
async def _accounts(session, principal):
    from app.modules.reporting import service as rsvc
    return await rsvc.entitled_accounts(session, principal)


async def balances_by_account(session: AsyncSession, principal: Principal, args: dict) -> dict:
    from app.modules.reporting import service as rsvc
    accts = await _accounts(session, principal)
    if not accts:
        return {"rows": [], "columns": [], "note": "No accounts are entitled for reporting."}
    on = await rsvc.latest_date(session, [a.id for a in accts])
    rows = []
    if on:
        bal = {r["account_id"]: r for r in await rsvc.balances(session, accts, on)}
        for a in accts:
            rows.append({"account": rsvc.acct_label(a), "currency": a.currency, "available": _major(bal.get(a.id, {}).get("available")),
                         "ledger": _major(bal.get(a.id, {}).get("ledger"))})
    rows.sort(key=lambda r: -r["available"])
    top = rows[: int(args.get("limit") or 10)]
    return {"rows": top, "x": "account", "series": [{"key": "available", "label": "Available"}], "columns": ["account", "currency", "available", "ledger"],
            "kpi": {"label": f"Total available on {on}" if on else "Total available", "value": round(sum(r["available"] for r in rows), 2), "unit": "USD"},
            "as_of": str(on) if on else None}


async def balance_trend(session: AsyncSession, principal: Principal, args: dict) -> dict:
    from app.modules.reporting.models import BalanceSnapshot
    accts = await _accounts(session, principal)
    ids = [a.id for a in accts]
    df, dt = _period(args, 30)
    if not ids:
        return {"rows": []}
    rows = (await session.execute(select(BalanceSnapshot.as_of_date, func.sum(BalanceSnapshot.amount)).where(
        BalanceSnapshot.account_id.in_(ids), BalanceSnapshot.type == "available", BalanceSnapshot.intraday.is_(False),
        BalanceSnapshot.as_of_date >= df, BalanceSnapshot.as_of_date <= dt).group_by(BalanceSnapshot.as_of_date)
        .order_by(BalanceSnapshot.as_of_date))).all()
    out = [{"date": str(d), "available": _major(v)} for d, v in rows]
    kpi = None
    if len(out) >= 2:
        first, last = out[0]["available"], out[-1]["available"]
        kpi = {"label": f"Change {out[0]['date']} to {out[-1]['date']}", "value": round(last - first, 2), "unit": "USD",
               "pct": round((last - first) / first * 100, 1) if first else None}
    return {"rows": out, "x": "date", "series": [{"key": "available", "label": "Total available"}], "kpi": kpi, "period": [str(df), str(dt)]}


async def transactions_by_day(session: AsyncSession, principal: Principal, args: dict) -> dict:
    from app.modules.reporting.models import Transaction
    accts = await _accounts(session, principal)
    ids = [a.id for a in accts]
    df, dt = _period(args, 30)
    if not ids:
        return {"rows": []}
    stmt = select(Transaction.posting_date, Transaction.direction, func.sum(Transaction.amount), func.count()).where(
        Transaction.account_id.in_(ids), Transaction.posting_date >= df, Transaction.posting_date <= dt, Transaction.intraday.is_(False))
    rows = (await session.execute(stmt.group_by(Transaction.posting_date, Transaction.direction).order_by(Transaction.posting_date))).all()
    by: dict[str, dict] = defaultdict(lambda: {"credits": 0.0, "debits": 0.0, "count": 0})
    for d, direction, amt, n in rows:
        r = by[str(d)]
        r["credits" if direction == "credit" else "debits"] += _major(amt)
        r["count"] += n
    out = [{"date": d, "credits": round(v["credits"], 2), "debits": round(v["debits"], 2), "count": v["count"]} for d, v in sorted(by.items())]
    want = args.get("direction")
    series = [{"key": "credits", "label": "Credits"}, {"key": "debits", "label": "Debits"}]
    if want in ("credit", "debit"):
        series = [s for s in series if s["key"].startswith(want)]
    tot_c, tot_d = sum(r["credits"] for r in out), sum(r["debits"] for r in out)
    return {"rows": out, "x": "date", "series": series, "period": [str(df), str(dt)],
            "kpi": {"label": "Net flow (credits minus debits)", "value": round(tot_c - tot_d, 2), "unit": "USD"},
            "totals": {"credits": round(tot_c, 2), "debits": round(tot_d, 2), "count": sum(r["count"] for r in out)}}


async def top_counterparties(session: AsyncSession, principal: Principal, args: dict) -> dict:
    from app.modules.reporting.models import Transaction
    accts = await _accounts(session, principal)
    ids = [a.id for a in accts]
    df, dt = _period(args, 30)
    direction = args.get("direction") if args.get("direction") in ("credit", "debit") else "debit"
    if not ids:
        return {"rows": []}
    rows = (await session.execute(select(Transaction.description, func.sum(Transaction.amount), func.count()).where(
        Transaction.account_id.in_(ids), Transaction.posting_date >= df, Transaction.posting_date <= dt, Transaction.direction == direction,
        Transaction.intraday.is_(False)).group_by(Transaction.description).order_by(func.sum(Transaction.amount).desc())
        .limit(int(args.get("limit") or 10)))).all()
    out = [{"description": (d or "(no description)")[:60], "amount": _major(a), "count": n} for d, a, n in rows]
    return {"rows": out, "x": "description", "series": [{"key": "amount", "label": "Debits" if direction == "debit" else "Credits"}],
            "columns": ["description", "amount", "count"], "period": [str(df), str(dt)], "direction": direction}


async def payments_summary(session: AsyncSession, principal: Principal, args: dict) -> dict:
    from app.modules.payments.models import Payment
    from app.modules.payments.service import visible_types
    from app.platform.catalog import PAYMENT_TYPE_LABELS
    types = visible_types(principal)
    df, dt = _period(args, 30)
    group = args.get("group_by") if args.get("group_by") in ("status", "type", "day") else "status"
    col = {"status": Payment.status, "type": Payment.type, "day": func.date(Payment.created_at)}[group]
    stmt = select(col, func.count(), func.coalesce(func.sum(Payment.amount), 0)).where(
        Payment.company_id == principal.company_id, Payment.type.in_(types),
        func.date(Payment.created_at) >= df.isoformat(), func.date(Payment.created_at) <= dt.isoformat())
    if args.get("status"):
        stmt = stmt.where(Payment.status == args["status"])
    rows = (await session.execute(stmt.group_by(col).order_by(col))).all()
    label = (lambda k: PAYMENT_TYPE_LABELS.get(k, k)) if group == "type" else (lambda k: str(k).replace("_", " ").capitalize() if group == "status" else str(k))
    out = [{group: label(k), "count": n, "amount": _major(a)} for k, n, a in rows]
    return {"rows": out, "x": group, "series": [{"key": "amount", "label": "Amount"}], "columns": [group, "count", "amount"], "period": [str(df), str(dt)],
            "kpi": {"label": "Payments", "value": sum(r["count"] for r in out), "unit": "", "sub": f"{sum(r['amount'] for r in out):,.2f} USD"}}


async def payment_files_status(session: AsyncSession, principal: Principal, args: dict) -> dict:
    from app.modules.payments.models import Payment, PaymentFile
    df, dt = _period(args, 14)
    files = (await session.execute(select(PaymentFile).where(PaymentFile.company_id == principal.company_id, PaymentFile.shadow.is_(False),
                                                             func.date(PaymentFile.created_at) >= df.isoformat(),
                                                             func.date(PaymentFile.created_at) <= dt.isoformat())
                                   .order_by(PaymentFile.created_at.desc()).limit(20))).scalars().all()
    out = []
    for f in files:
        sts = dict((await session.execute(select(Payment.status, func.count()).where(Payment.payment_file_id == f.id).group_by(Payment.status))).all())
        out.append({"file": f.file_name, "received": f.created_at.strftime("%Y-%m-%d %H:%M"), "status": f.status, "payments": sum(sts.values()),
                    "completed": sts.get("completed", 0), "in_flight": sum(v for k, v in sts.items() if k in ("queued", "sent", "acknowledged", "scheduled", "held")),
                    "problems": sum(v for k, v in sts.items() if k in ("rejected", "failed", "returned", "unsuccessful"))})
    return {"rows": out, "x": "file", "series": [{"key": "completed", "label": "Completed"}, {"key": "in_flight", "label": "In flight"},
                                                 {"key": "problems", "label": "Problems"}],
            "columns": ["file", "received", "status", "payments", "completed", "in_flight", "problems"], "period": [str(df), str(dt)]}


async def acknowledgements(session: AsyncSession, principal: Principal, args: dict) -> dict:
    from app.modules.payables.models import OutboundFile
    df, dt = _period(args, 7)
    stmt = select(OutboundFile.processor_code, OutboundFile.ack_status, func.count()).where(
        func.date(OutboundFile.created_at) >= df.isoformat(), func.date(OutboundFile.created_at) <= dt.isoformat(), OutboundFile.shadow.is_(False))
    if principal.realm == "client":
        stmt = stmt.where(OutboundFile.company_id == principal.company_id)
    rows = (await session.execute(stmt.group_by(OutboundFile.processor_code, OutboundFile.ack_status))).all()
    by: dict[str, dict] = defaultdict(lambda: {"accepted": 0, "rejected": 0, "waiting": 0})
    for proc, ack, n in rows:
        k = "accepted" if ack in ("accepted", "accepted_with_errors") else "rejected" if ack == "rejected" else "waiting"
        by[proc][k] += n
    out = [{"processor": p, **v} for p, v in sorted(by.items())]
    return {"rows": out, "x": "processor", "series": [{"key": "accepted", "label": "Accepted"}, {"key": "waiting", "label": "Waiting"},
                                                      {"key": "rejected", "label": "Rejected"}],
            "columns": ["processor", "accepted", "waiting", "rejected"], "period": [str(df), str(dt)]}


# ---------------------------------------------------------------- bank tools
async def outbound_by_processor(session: AsyncSession, principal: Principal, args: dict) -> dict:
    from app.modules.payables.models import OutboundFile
    df, dt = _period(args, 7)
    rows = (await session.execute(select(OutboundFile.processor_code, OutboundFile.status, func.count(), func.coalesce(func.sum(OutboundFile.total_amount), 0))
                                  .where(func.date(OutboundFile.created_at) >= df.isoformat(), func.date(OutboundFile.created_at) <= dt.isoformat(),
                                         OutboundFile.shadow.is_(False)).group_by(OutboundFile.processor_code, OutboundFile.status))).all()
    by: dict[str, dict] = defaultdict(lambda: {"files": 0, "failed": 0, "amount": 0.0})
    for proc, st, n, amt in rows:
        by[proc]["files"] += n
        by[proc]["amount"] += _major(amt)
        if st in ("failed", "rejected"):
            by[proc]["failed"] += n
    out = [{"processor": p, "files": v["files"], "failed": v["failed"], "amount": round(v["amount"], 2)} for p, v in sorted(by.items())]
    return {"rows": out, "x": "processor", "series": [{"key": "files", "label": "Files"}, {"key": "failed", "label": "Failed"}],
            "columns": ["processor", "files", "failed", "amount"], "period": [str(df), str(dt)],
            "kpi": {"label": "Outbound files", "value": sum(r["files"] for r in out), "unit": "", "sub": f"{sum(r['failed'] for r in out)} failed"}}


async def migration_status(session: AsyncSession, principal: Principal, args: dict) -> dict:
    from app.modules.transition.models import STAGE_LABELS, MigrationCase
    from app.platform.models import Company
    cases = (await session.execute(select(MigrationCase))).scalars().all()
    names = {c.id: c.display_name for c in (await session.execute(select(Company).where(Company.id.in_([x.company_id for x in cases])))).scalars()} if cases else {}
    by_stage: dict[str, int] = defaultdict(int)
    for c in cases:
        by_stage[STAGE_LABELS.get(c.stage, c.stage)] += 1
    rows = [{"stage": k, "cases": v} for k, v in by_stage.items()]
    return {"rows": rows, "x": "stage", "series": [{"key": "cases", "label": "Cases"}], "columns": ["stage", "cases"],
            "detail": [{"company": names.get(c.company_id, ""), "wave": c.wave, "stage": STAGE_LABELS.get(c.stage, c.stage), "route": c.route} for c in cases][:20],
            "kpi": {"label": "Migration cases", "value": len(cases), "unit": ""}}


async def find_transactions(session: AsyncSession, principal: Principal, args: dict) -> dict:
    """Individual transactions, filtered by words in the description, direction and amount; newest first."""
    from app.modules.reporting.models import Transaction
    accts = await _accounts(session, principal)
    ids = [a.id for a in accts]
    df, dt = _period(args, 30)
    if not ids:
        return {"rows": []}
    stmt = select(Transaction).where(Transaction.account_id.in_(ids), Transaction.posting_date >= df, Transaction.posting_date <= dt,
                                     Transaction.intraday.is_(False))
    if args.get("text"):
        stmt = stmt.where(func.lower(Transaction.description).contains(str(args["text"]).lower()[:40]))
    if args.get("direction") in ("credit", "debit"):
        stmt = stmt.where(Transaction.direction == args["direction"])
    try:
        if args.get("min_amount") not in (None, ""):
            stmt = stmt.where(Transaction.amount >= int(float(args["min_amount"]) * 100))
        if args.get("max_amount") not in (None, ""):
            stmt = stmt.where(Transaction.amount <= int(float(args["max_amount"]) * 100))
    except (TypeError, ValueError):
        pass
    limit = max(1, min(int(args.get("limit") or 15), 50))
    rows = (await session.execute(stmt.order_by(Transaction.posting_date.desc(), Transaction.amount.desc()).limit(limit))).scalars().all()
    from app.modules.reporting import service as rsvc
    names = {a.id: rsvc.acct_label(a) for a in accts}
    out = [{"date": str(t.posting_date), "account": names.get(t.account_id, ""), "description": (t.description or "")[:60], "direction": t.direction,
            "amount": _major(t.amount)} for t in rows]
    return {"rows": out, "columns": ["date", "account", "description", "direction", "amount"], "period": [str(df), str(dt)],
            "kpi": {"label": "Transactions shown", "value": len(out), "unit": ""}}


async def list_payments(session: AsyncSession, principal: Principal, args: dict) -> dict:
    """Individual payments: reference, type, beneficiary, amount, value date, status; newest first."""
    from app.modules.payments.models import Payment
    from app.modules.payments.service import visible_types
    from app.platform.catalog import PAYMENT_TYPE_LABELS
    types = visible_types(principal)
    df, dt = _period(args, 30)
    stmt = select(Payment).where(Payment.company_id == principal.company_id, Payment.type.in_(types),
                                 func.date(Payment.created_at) >= df.isoformat(), func.date(Payment.created_at) <= dt.isoformat())
    if args.get("status"):
        stmt = stmt.where(Payment.status == str(args["status"])[:20])
    if args.get("type") in PAYMENT_TYPE_LABELS:
        stmt = stmt.where(Payment.type == args["type"])
    if args.get("beneficiary"):
        stmt = stmt.where(func.lower(func.json_extract(Payment.beneficiary_json, "$.name")).contains(str(args["beneficiary"]).lower()[:40]))
    limit = max(1, min(int(args.get("limit") or 15), 50))
    rows = (await session.execute(stmt.order_by(Payment.created_at.desc()).limit(limit))).scalars().all()
    out = [{"reference": p.reference, "type": PAYMENT_TYPE_LABELS.get(p.type, p.type), "beneficiary": ((p.beneficiary_json or {}).get("name") or "")[:40],
            "amount": _major(p.amount), "value_date": str(p.value_date), "status": p.status.replace("_", " ")} for p in rows]
    return {"rows": out, "columns": ["reference", "type", "beneficiary", "amount", "value_date", "status"], "period": [str(df), str(dt)],
            "kpi": {"label": "Payments shown", "value": len(out), "unit": ""}}


TOOLS: dict[str, Tool] = {t.name: t for t in [
    Tool("balances_by_account", "Available balance by account", "Latest available and ledger balance per account, largest first.", "client",
         ("reporting.balance.view",), {"limit": "how many accounts (default 10)"}, "bar", balances_by_account),
    Tool("balance_trend", "Total available balance over time", "Daily total available balance across accounts.", "client",
         ("reporting.balance.view",), {"days": "look back this many days (default 30)", "date_from": "ISO date", "date_to": "ISO date"}, "line", balance_trend),
    Tool("transactions_by_day", "Credits and debits by day", "Daily totals of credits and debits, and net flow.", "client",
         ("reporting.transaction.view", "reporting.balance.view"), {"days": "look back (default 30)", "direction": "credit or debit",
                                                                   "date_from": "ISO date", "date_to": "ISO date"}, "bar", transactions_by_day),
    Tool("top_counterparties", "Largest counterparties", "Transactions grouped by description, largest total first.", "client",
         ("reporting.transaction.view", "reporting.balance.view"), {"days": "look back (default 30)", "direction": "debit (default) or credit",
                                                                   "limit": "how many (default 10)"}, "table", top_counterparties),
    Tool("payments_summary", "Payments", "Payments the user can see, grouped by status, type or day, with counts and amounts.", "client",
         ("ach.payment.view",), {"days": "look back (default 30)", "group_by": "status, type or day", "status": "only this status"}, "bar", payments_summary),
    Tool("payment_files_status", "Payment files", "Recent payment files and where their payments are now.", "client",
         ("ip.file.view",), {"days": "look back (default 14)"}, "table", payment_files_status),
    Tool("acknowledgements", "Acknowledgements by processor", "Outbound files per processor: accepted, waiting or rejected.", "both",
         ("ip.file.view", "ip.ack.view", "ops.fileload.view", "ops.ack.manage"), {"days": "look back (default 7)"}, "bar", acknowledgements),
    Tool("outbound_by_processor", "Outbound files by processor", "Files built for each processor, failures and amounts.", "bank",
         ("ops.fileload.view",), {"days": "look back (default 7)"}, "bar", outbound_by_processor),
    Tool("find_transactions", "Find transactions", "Individual account transactions filtered by words in the description, direction, and amount range, newest first.",
         "client", ("reporting.transaction.view", "reporting.balance.view"),
         {"days": "look back (default 30)", "text": "words in the description", "direction": "credit or debit", "min_amount": "smallest amount in dollars",
          "max_amount": "largest amount in dollars", "limit": "how many rows (default 15, max 50)"}, "table", find_transactions),
    Tool("list_payments", "List payments", "Individual payments with reference, type, beneficiary, amount, value date and status, newest first.", "client",
         ("ach.payment.view",), {"days": "look back (default 30)", "status": "only this status", "type": "payment type, for example ach, wire or book",
                                 "beneficiary": "words in the beneficiary name", "limit": "how many rows (default 15, max 50)"}, "table", list_payments),
    Tool("migration_status", "Migrations by stage", "Customers moving from the legacy platform, counted by stage.", "bank",
         ("transition.view",), {}, "bar", migration_status),
]}


def allowed_tools(principal: Principal) -> list[Tool]:
    return [t for t in TOOLS.values() if t.allowed(principal)]


def clean_args(tool: Tool, args: Any) -> dict:
    """Only the declared parameters, as short strings or numbers; anything else from a planner is dropped."""
    if not isinstance(args, dict):
        return {}
    out = {}
    for k, v in args.items():
        if k in tool.params and isinstance(v, (str, int, float)) and len(str(v)) <= 40:
            out[k] = v
    return out


async def run_widget(session: AsyncSession, principal: Principal, spec: dict) -> dict:
    """Run one widget spec {tool, args, chart, title}; refuses tools the user may not use."""
    tool = TOOLS.get(spec.get("tool", ""))
    if tool is None or not tool.allowed(principal):
        return {**spec, "error": "You do not have access to this data."}
    args = clean_args(tool, spec.get("args"))
    chart = spec.get("chart") if spec.get("chart") in CHARTS else tool.default_chart
    data = await tool.run(session, principal, args)
    return {"tool": tool.name, "args": args, "chart": chart, "title": (spec.get("title") or tool.title)[:120], "data": data}
