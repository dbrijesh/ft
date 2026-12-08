"""Reporting: BAI2 ingest, standard reports, report builder, exports and delivery (spec 7)."""
from __future__ import annotations

import io
import shutil
from datetime import date, datetime, timedelta
from pathlib import Path

from sqlalchemy import and_, delete, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.db import utcnow
from app.core.errors import NotFound, ValidationFailed
from app.core.security import decrypt
from app.formats import bai2
from app.modules.reporting.models import (BaiIngest, BalanceSnapshot, ReportDefinition, ReportRun, ReportSchedule, Transaction,
                                          TransactionGroup)
from app.platform import audit, storage
from app.platform.calendar import holiday_set, prev_business_day
from app.platform.entitlements import Principal
from app.platform.models import Account, Company, CompanyAccountService, StoredFile, User

BALANCE_TYPES = ["opening", "closing", "ledger", "available", "collected"]
CODE_TO_BAL = {"010": "opening", "015": "ledger", "045": "available", "901": "collected", "060": "available"}

REPORT_TYPES = {
    "prior_day_balance": "Previous day balance",
    "prior_day_detail": "Previous day detail",
    "intraday": "Current day (intraday)",
    "sunrise": "Early-day summary (Sunrise)",
    "ach_activity": "ACH activity (NACHA)",
    "ip_activity": "Integrated payables activity",
    "report_plus": "Report Plus (custom)",
}
FORMATS = ["screen", "csv", "pdf", "bai2", "xlsx"]

TXN_COLUMNS = {
    "posting_date": "Posting date", "value_date": "Value date", "account": "Account", "bai_type_code": "BAI code",
    "type_description": "Type", "direction": "Direction", "amount": "Amount", "currency": "Currency", "bank_ref": "Bank ref",
    "customer_ref": "Customer ref", "description": "Description",
}
BAL_COLUMNS = {"as_of_date": "Date", "account": "Account", "currency": "Currency", "opening": "Opening", "closing": "Closing",
               "ledger": "Ledger", "available": "Available", "collected": "Collected"}
MONEY_COLS = {"amount", "opening", "closing", "ledger", "available", "collected", "subtotal", "total"}
IP_GROUPS = {"file": "File", "type": "Payment type", "processor": "Processor", "status": "Status", "channel": "Source", "sec_code": "SEC code"}


# ======================================================================= BAI2 ingest
async def account_index(session: AsyncSession) -> dict[str, Account]:
    out = {}
    for a in (await session.execute(select(Account))).scalars():
        out[decrypt(a.account_number_enc)] = a
    return out


async def ingest_bai(session: AsyncSession, f: StoredFile, kind: str | None = None) -> BaiIngest:
    """Load one BAI2 file atomically. Read-only work (parsing, account lookup) happens before the first write, and the
    writes are batched (one DELETE per table per chunk, one bulk INSERT per table) so SQLite's single write lock is held
    for as short a time as possible: other users' sign-ins and saves wait on it."""
    from app.core.context import get_ctx
    from app.platform.notifications import notify_ops
    data = storage.read_file(f)
    parsed, parse_error = None, None
    try:
        parsed = bai2.parse(data)
    except bai2.Bai2Error as e:
        parse_error = str(e)
    idx = await account_index(session) if parsed else {}
    ing = BaiIngest(stored_file_id=f.id, file_name=f.original_name, kind=kind or "prior_day", status="loading", started_at=utcnow(),
                    correlation_id=get_ctx().correlation_id)
    session.add(ing)
    if parsed is None:
        ing.status = "rejected"
        ing.error = parse_error
        ing.finished_at = utcnow()
        await audit.record(session, "bai.reject", entity_type="bai_ingest", entity_id=ing.id, outcome="failure",
                           summary=f"BAI2 file {f.original_name} rejected: {parse_error}", link="/ops/file-loads")
        await notify_ops(session, "BAI2 file rejected", f"{f.original_name}: {parse_error}", "/ops/file-loads")
        return ing
    await session.flush()
    intraday = parsed.as_of_modifier in ("3", "4") or kind == "intraday"
    ing.kind = "intraday" if intraday else "prior_day"
    ing.as_of_date = parsed.as_of_date
    unknown = 0
    touched: list[str] = []
    bal_rows: list[dict] = []
    txs: list[dict] = []
    now = utcnow()
    for blk in parsed.accounts:
        acct = idx.get(blk.account_number)
        if acct is None:
            unknown += 1
            continue
        touched.append(acct.id)
        bals = [{"type": CODE_TO_BAL[code], "amount": amt} for code, amt in blk.summaries.items() if CODE_TO_BAL.get(code)]
        if "015" in blk.summaries:
            bals.append({"type": "closing", "amount": blk.summaries["015"]})
        bal_rows += [{"id": _uuid(), "created_at": now, "updated_at": now, "version": 1, "account_id": acct.id, "as_of_date": parsed.as_of_date,
                      "type": b["type"], "amount": b["amount"], "intraday": intraday, "source_file_id": f.id} for b in bals]
        for t in blk.transactions:
            direction = "credit" if bai2.is_credit(t.type_code) else "debit"
            txs.append({"id": _uuid(), "created_at": now, "updated_at": now, "version": 1, "account_id": acct.id,
                        "posting_date": parsed.as_of_date, "value_date": parsed.as_of_date, "bai_type_code": t.type_code, "amount": t.amount,
                        "direction": direction, "bank_ref": t.bank_ref[:40], "customer_ref": t.customer_ref[:40], "description": t.text[:300],
                        "intraday": intraday, "source_file_id": f.id})
    # reloading a file replaces that day's data for the accounts in it (no duplicates)
    for i in range(0, len(touched), 500):
        chunk = touched[i:i + 500]
        await session.execute(delete(BalanceSnapshot).where(BalanceSnapshot.account_id.in_(chunk), BalanceSnapshot.as_of_date == parsed.as_of_date,
                                                            BalanceSnapshot.intraday == intraday))
        await session.execute(delete(Transaction).where(Transaction.account_id.in_(chunk), Transaction.posting_date == parsed.as_of_date,
                                                        Transaction.intraday == intraday))
    if bal_rows:
        await session.execute(BalanceSnapshot.__table__.insert(), bal_rows)
    if txs:
        await session.execute(Transaction.__table__.insert(), txs)
    n_tx = len(txs)
    ing.status = "loaded"
    ing.account_count = len(touched)
    ing.transaction_count = n_tx
    ing.error = f"{unknown} account(s) in the file are not known and were skipped." if unknown else None
    ing.finished_at = utcnow()
    await audit.record(session, "bai.load", entity_type="bai_ingest", entity_id=ing.id,
                       summary=f"BAI2 {ing.kind} file {f.original_name} loaded: {len(touched)} accounts, {n_tx} transactions (as of {parsed.as_of_date})",
                       link="/ops/file-loads")
    await _balance_alerts(session, touched, parsed.as_of_date, intraday)
    return ing


def _uuid() -> str:
    import uuid
    return str(uuid.uuid4())


async def _balance_alerts(session: AsyncSession, account_ids: list[str], as_of: date, intraday: bool) -> None:
    from app.platform.notifications import fire_alert
    from app.platform.models import AlertSubscription
    subs = (await session.execute(select(AlertSubscription).where(AlertSubscription.alert_code.in_(("balance_below", "balance_above")),
                                                                  AlertSubscription.account_id.in_(account_ids)))).scalars().all()
    for sub in subs:
        if sub.last_fired_on == as_of:
            continue
        bal = (await session.execute(select(BalanceSnapshot.amount).where(BalanceSnapshot.account_id == sub.account_id,
                                                                          BalanceSnapshot.as_of_date == as_of, BalanceSnapshot.type == "available",
                                                                          BalanceSnapshot.intraday == intraday))).scalars().first()
        if bal is None:
            continue
        acct = await session.get(Account, sub.account_id)
        n = await fire_alert(session, sub.alert_code, user_ids=[sub.user_id], account_id=sub.account_id, amount_minor=bal,
                             context={"account": f"{acct.nickname} {acct.account_mask}", "balance": f"{bal / 100:,.2f} {acct.currency}"},
                             link="/reporting/balances")
        if n:
            sub.last_fired_on = as_of


async def scan_inbound_bai(session: AsyncSession) -> str:
    folder = get_settings().inbound_dir / "bai"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "processed").mkdir(exist_ok=True)
    (folder / "rejected").mkdir(exist_ok=True)
    done = []
    for p in sorted(folder.iterdir()):
        if not p.is_file() or p.suffix.lower() not in (".bai", ".bai2", ".txt"):
            continue
        data = p.read_bytes()
        f = await storage.store_bytes(session, data, p.name, owner_scope="bank", company_id=None, kind="bai")
        ing = await ingest_bai(session, f, "intraday" if "intraday" in p.name.lower() else None)
        await session.commit()
        dest = folder / ("processed" if ing.status == "loaded" else "rejected") / p.name
        shutil.move(str(p), dest)
        done.append(f"{p.name}: {ing.status}")
    return "; ".join(done) or "No files."


# ======================================================================= accounts & groups
async def entitled_accounts(session: AsyncSession, principal: Principal) -> list[Account]:
    stmt = select(Account).where(Account.company_id == principal.company_id, Account.status == "active")
    ids = (await session.execute(select(CompanyAccountService.account_id).where(CompanyAccountService.company_id == principal.company_id,
                                                                                CompanyAccountService.service_code == "reporting"))).scalars().all()
    stmt = stmt.where(Account.id.in_(ids))
    return (await session.execute(stmt.order_by(Account.nickname))).scalars().all()


async def resolve_group(session: AsyncSession, g: TransactionGroup, accounts: list[Account]) -> list[str]:
    if g.rule_json:
        r = g.rule_json
        return [a.id for a in accounts if (not r.get("account_type") or a.account_type_code == r["account_type"])
                and (not r.get("currency") or a.currency == r["currency"])]
    allowed = {a.id for a in accounts}
    return [i for i in g.account_ids if i in allowed]


async def resolve_accounts(session: AsyncSession, principal: Principal, account_ids: list[str] | None, group_id: str | None) -> list[Account]:
    accts = await entitled_accounts(session, principal)
    if group_id:
        g = await session.get(TransactionGroup, group_id)
        if g is None or g.company_id != principal.company_id:
            raise NotFound("Account group not found.")
        ids = set(await resolve_group(session, g, accts))
        return [a for a in accts if a.id in ids]
    if account_ids:
        s = set(account_ids)
        bad = s - {a.id for a in accts}
        if bad:
            raise ValidationFailed("You can only report on accounts you are entitled to.")
        return [a for a in accts if a.id in s]
    return accts


def acct_label(a: Account) -> str:
    return f"{a.nickname} {a.account_mask}"


async def latest_date(session: AsyncSession, account_ids: list[str], intraday: bool = False) -> date | None:
    return (await session.execute(select(func.max(BalanceSnapshot.as_of_date)).where(BalanceSnapshot.account_id.in_(account_ids),
                                                                                    BalanceSnapshot.intraday == intraday))).scalar()


async def balances(session: AsyncSession, accts: list[Account], on: date, intraday: bool = False) -> list[dict]:
    ids = [a.id for a in accts]
    rows = (await session.execute(select(BalanceSnapshot).where(BalanceSnapshot.account_id.in_(ids), BalanceSnapshot.as_of_date == on,
                                                                BalanceSnapshot.intraday == intraday))).scalars().all()
    by: dict[str, dict] = {}
    for r in rows:
        by.setdefault(r.account_id, {})[r.type] = r.amount
    out = []
    for a in accts:
        b = by.get(a.id, {})
        out.append({"account_id": a.id, "account": acct_label(a), "currency": a.currency, "as_of_date": on.isoformat(),
                    **{t: b.get(t) for t in BALANCE_TYPES}})
    return out


# ======================================================================= report building
async def bai_descriptions(session: AsyncSession) -> dict[str, str]:
    from app.modules.bank_config.service import current_rows
    return {r.code: r.description for r in await current_rows(session, "bai_codes")}


async def build_report(session: AsyncSession, principal: Principal, report_type: str, criteria: dict, columns: list[str] | None = None,
                       limit: int | None = None) -> dict:
    if report_type not in REPORT_TYPES:
        raise ValidationFailed("Unknown report type.")
    accts = await resolve_accounts(session, principal, criteria.get("account_ids"), criteria.get("group_id"))
    if not accts:
        return {"title": REPORT_TYPES[report_type], "columns": [], "rows": [], "summary": {}, "accounts": []}
    by_id = {a.id: a for a in accts}
    hol = await holiday_set(session)
    d = _date(criteria.get("date")) or await latest_date(session, list(by_id)) or prev_business_day(date.today(), hol)
    d_from = _date(criteria.get("date_from")) or d
    d_to = _date(criteria.get("date_to")) or d
    descs = await bai_descriptions(session)
    title = REPORT_TYPES[report_type]
    summary: dict = {}
    if report_type == "prior_day_balance":
        rows = await balances(session, accts, d)
        cols = list(BAL_COLUMNS.keys())
        summary = _currency_totals(rows, ["closing", "available"])
        title += f" for {d:%d %b %Y}"
    elif report_type in ("prior_day_detail", "intraday", "report_plus") and (report_type != "report_plus" or criteria.get("dataset", "transactions") == "transactions"):
        intraday = report_type == "intraday"
        if intraday:
            d_from = d_to = _date(criteria.get("date")) or await latest_date(session, list(by_id), True) or date.today()
        stmt = select(Transaction).where(Transaction.account_id.in_(list(by_id)), Transaction.intraday == intraday,
                                         Transaction.posting_date >= d_from, Transaction.posting_date <= d_to)
        stmt = _txn_filters(stmt, criteria)
        sort = criteria.get("sort") or "posting_date"
        desc_ = sort.startswith("-")
        key = sort.lstrip("-")
        if key in ("posting_date", "amount", "bai_type_code", "bank_ref"):
            col = getattr(Transaction, key)
            stmt = stmt.order_by(col.desc() if desc_ else col, Transaction.id)
        txs = (await session.execute(stmt.limit(limit or 200_000))).scalars().all()
        rows = []
        for t in txs:
            a = by_id[t.account_id]
            rows.append({"posting_date": t.posting_date.isoformat(), "value_date": t.value_date.isoformat(), "account": acct_label(a),
                         "account_id": a.id, "bai_type_code": t.bai_type_code, "type_description": descs.get(t.bai_type_code, ""),
                         "direction": t.direction, "amount": t.amount if t.direction == "credit" else -t.amount, "currency": a.currency,
                         "bank_ref": t.bank_ref, "customer_ref": t.customer_ref, "description": t.description})
        cols = columns or list(TXN_COLUMNS.keys())
        if intraday:
            bals = await balances(session, accts, d_from, intraday=True)
            running = {b["account_id"]: (b.get("available") or 0) for b in bals}
            prior = await balances(session, accts, prev_business_day(d_from, hol))
            for b in prior:
                if running.get(b["account_id"]) in (None, 0) and b.get("available") is not None:
                    running[b["account_id"]] = b["available"]
            for r in sorted(rows, key=lambda x: x["bank_ref"]):
                running[r["account_id"]] = running.get(r["account_id"], 0) + r["amount"]
                r["running_available"] = running[r["account_id"]]
            if "running_available" not in cols:
                cols = cols + ["running_available"]
            title += f" for {d_from:%d %b %Y}"
        elif report_type == "prior_day_detail":
            title += f" for {d:%d %b %Y}" if d_from == d_to else f" {d_from:%d %b} to {d_to:%d %b %Y}"
        summary = {"credits": sum(r["amount"] for r in rows if r["amount"] > 0), "debits": sum(r["amount"] for r in rows if r["amount"] < 0),
                   "count": len(rows)}
        if report_type == "report_plus" and criteria.get("group_by"):
            rows = _group_rows(rows, criteria["group_by"])
            cols = [criteria["group_by"], "count", "subtotal"]
    elif report_type == "report_plus":  # balances dataset
        rows = []
        cur = d_from
        while cur <= d_to and len(rows) < 50_000:
            rows.extend([r for r in await balances(session, accts, cur) if any(r.get(t) is not None for t in BALANCE_TYPES)])
            cur += timedelta(days=1)
        cols = columns or list(BAL_COLUMNS.keys())
        if criteria.get("group_by"):
            rows = _group_rows(rows, criteria["group_by"], amount_key="closing")
            cols = [criteria["group_by"], "count", "subtotal"]
    elif report_type == "sunrise":
        from app.modules.payments.models import Payment
        from app.modules.positivepay.models import PpException
        bals = await balances(session, accts, d)
        today = date.today()
        pays = (await session.execute(select(Payment).where(Payment.company_id == principal.company_id, Payment.value_date == today,
                                                            Payment.status.in_(("approved", "scheduled", "queued", "sent", "pending_approval"))))).scalars().all()
        exc = (await session.execute(select(PpException).where(PpException.company_id == principal.company_id, PpException.decision == "pending"))).scalars().all()
        rows = [{"section": "Closing positions", "item": b["account"], "amount": b.get("closing"), "currency": b["currency"]} for b in bals]
        rows += [{"section": "Expected debits today", "item": f"{p.reference} {p.type} {p.beneficiary_json.get('name', '')}",
                  "amount": -p.amount, "currency": p.currency} for p in pays]
        rows += [{"section": "Positive pay exceptions due", "item": f"Check {e.check_number} ({e.reason.replace('_', ' ')})",
                  "amount": -e.presented_amount, "currency": "USD"} for e in exc]
        cols = ["section", "item", "amount", "currency"]
        summary = {"closing_total": sum(b.get("closing") or 0 for b in bals), "expected_debits": sum(p.amount for p in pays),
                   "exceptions_due": len(exc)}
        title += f" for {today:%d %b %Y}"
    elif report_type == "ach_activity":
        from app.modules.payments.models import AchBatch, AchEntry, Payment
        pays = (await session.execute(select(Payment).where(Payment.company_id == principal.company_id, Payment.type == "ach",
                                                            Payment.value_date >= d_from - timedelta(days=30) if d_from == d_to else Payment.value_date >= d_from,
                                                            Payment.value_date <= d_to + timedelta(days=5)))).scalars().all()
        rows = []
        for p in pays:
            if p.from_account_id not in by_id:
                continue
            entries = []
            if p.batch_id:
                entries = (await session.execute(select(AchEntry).where(AchEntry.batch_id == p.batch_id))).scalars().all()
            if entries:
                for e in entries:
                    rows.append({"reference": p.reference, "effective_date": p.value_date.isoformat(), "sec_code": p.details_json.get("sec_code", ""),
                                 "receiver": e.receiver_name, "account": e.receiver_account_mask, "amount": e.amount,
                                 "status": e.status if e.status != "pending" else p.status, "return_code": e.return_code or "",
                                 "noc_code": e.noc_code or "", "trace": e.trace_number or ""})
            else:
                rows.append({"reference": p.reference, "effective_date": p.value_date.isoformat(), "sec_code": p.details_json.get("sec_code", ""),
                             "receiver": p.beneficiary_json.get("name", ""), "account": p.beneficiary_json.get("account_mask", ""),
                             "amount": p.amount, "status": p.status, "return_code": p.return_reason or "", "noc_code": "", "trace": ""})
        cols = ["reference", "effective_date", "sec_code", "receiver", "account", "amount", "status", "return_code", "noc_code", "trace"]
        summary = {"entries": len(rows), "returns": sum(1 for r in rows if r["return_code"]), "total": sum(r["amount"] for r in rows)}
    elif report_type == "ip_activity":
        rows, cols, summary = await _ip_activity(session, principal, by_id, d_from if d_from != d_to else d_from - timedelta(days=30), d_to,
                                                 criteria.get("group_by") or "file")
        title += f" by {IP_GROUPS.get(criteria.get('group_by') or 'file', 'file').lower()}"
    if columns and report_type != "report_plus":
        cols = [c for c in cols if c in columns] or cols
    rows_out = rows[:limit] if limit else rows
    return {"title": title, "report_type": report_type, "columns": [{"key": c, "label": _col_label(c), "money": c in MONEY_COLS or c == "running_available"}
                                                                    for c in cols],
            "rows": rows_out, "total_rows": len(rows), "summary": summary, "as_of": d.isoformat(),
            "accounts": [{"id": a.id, "label": acct_label(a), "currency": a.currency} for a in accts]}


async def _ip_activity(session: AsyncSession, principal: Principal, by_id: dict, d_from: date, d_to: date, group_by: str) -> tuple[list, list, dict]:
    """Integrated Payables activity (spec 7): by file, type, processor, status or source, with source totals and ACH SEC code volumes."""
    from app.modules.payments.models import Payment, PaymentFile
    if group_by not in IP_GROUPS:
        raise ValidationFailed(f"Group by one of {', '.join(IP_GROUPS)}.")
    pays = (await session.execute(select(Payment).where(Payment.company_id == principal.company_id, Payment.value_date >= d_from,
                                                        Payment.value_date <= d_to + timedelta(days=40)))).scalars().all()
    pays = [p for p in pays if p.from_account_id in by_id or p.from_account_id is None]
    files = {f.id: f for f in (await session.execute(select(PaymentFile).where(PaymentFile.id.in_({p.payment_file_id for p in pays if p.payment_file_id} or {""}))))
             .scalars()}

    def key(p) -> str:
        f = files.get(p.payment_file_id)
        return {"file": f.file_name if f else "Entered online", "type": p.type, "processor": p.processor_code or "Not routed yet", "status": p.status,
                "channel": f.channel if f else "web", "sec_code": (p.details_json or {}).get("sec_code") or ("Not ACH" if p.type != "ach" else "CCD")}[group_by]
    groups: dict[str, dict] = {}
    for p in pays:
        g = groups.setdefault(key(p), {"group": key(p), "count": 0, "total": 0, "completed": 0, "in_flight": 0, "returned_or_rejected": 0,
                                        "currency": p.currency})
        g["count"] += 1
        g["total"] += p.amount
        if p.status == "completed":
            g["completed"] += 1
        elif p.status in ("returned", "rejected", "failed", "unsuccessful"):
            g["returned_or_rejected"] += 1
        elif p.status in ("approved", "scheduled", "queued", "sent", "acknowledged"):
            g["in_flight"] += 1
    rows = sorted(groups.values(), key=lambda g: -g["total"])
    by_source: dict[str, int] = {}
    sec: dict[str, int] = {}
    for p in pays:
        f = files.get(p.payment_file_id)
        by_source[f.channel if f else "web"] = by_source.get(f.channel if f else "web", 0) + p.amount
        if p.type == "ach":
            code = (p.details_json or {}).get("sec_code") or "CCD"
            sec[code] = sec.get(code, 0) + 1
    summary = {"payments": len(pays), "total": sum(p.amount for p in pays), "source_totals": by_source, "sec_code_volumes": sec,
               "files": len({p.payment_file_id for p in pays if p.payment_file_id})}
    return rows, ["group", "count", "total", "completed", "in_flight", "returned_or_rejected", "currency"], summary


def _col_label(c: str) -> str:
    return {**TXN_COLUMNS, **BAL_COLUMNS, "running_available": "Running available", "count": "Count", "subtotal": "Subtotal",
            "section": "Section", "item": "Item", "reference": "Reference", "effective_date": "Effective date", "sec_code": "SEC",
            "receiver": "Receiver", "status": "Status", "return_code": "Return", "noc_code": "NOC", "trace": "Trace"}.get(c, c.replace("_", " ").capitalize())


def _date(v) -> date | None:
    if not v:
        return None
    return v if isinstance(v, date) else date.fromisoformat(str(v)[:10])


def _txn_filters(stmt, c: dict):
    if c.get("bai_codes"):
        stmt = stmt.where(Transaction.bai_type_code.in_(c["bai_codes"]))
    if c.get("direction") in ("credit", "debit"):
        stmt = stmt.where(Transaction.direction == c["direction"])
    if c.get("amount_min") not in (None, ""):
        stmt = stmt.where(Transaction.amount >= int(float(c["amount_min"]) * 100))
    if c.get("amount_max") not in (None, ""):
        stmt = stmt.where(Transaction.amount <= int(float(c["amount_max"]) * 100))
    if c.get("reference"):
        like = f"%{c['reference']}%"
        stmt = stmt.where(or_(Transaction.bank_ref.ilike(like), Transaction.customer_ref.ilike(like), Transaction.description.ilike(like)))
    return stmt


def _group_rows(rows: list[dict], key: str, amount_key: str = "amount") -> list[dict]:
    g: dict = {}
    for r in rows:
        k = r.get(key, "")
        b = g.setdefault(k, {key: k, "count": 0, "subtotal": 0})
        b["count"] += 1
        b["subtotal"] += r.get(amount_key) or 0
    return sorted(g.values(), key=lambda x: str(x[key]))


def _currency_totals(rows: list[dict], keys: list[str]) -> dict:
    out: dict = {}
    for r in rows:
        c = out.setdefault(r["currency"], {k: 0 for k in keys})
        for k in keys:
            c[k] += r.get(k) or 0
    return {"by_currency": out}


# ======================================================================= rendering
def fmt_money(v) -> str:
    if v is None or v == "":
        return ""
    return f"{v / 100:,.2f}"


def render_csv(rep: dict) -> bytes:
    import csv
    buf = io.StringIO()
    w = csv.writer(buf)
    cols = rep["columns"]
    w.writerow([c["label"] for c in cols])
    for r in rep["rows"]:
        w.writerow([fmt_money(r.get(c["key"])) if c["money"] else r.get(c["key"], "") for c in cols])
    return buf.getvalue().encode()


def render_xlsx(rep: dict) -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Font
    wb = Workbook()
    ws = wb.active
    ws.title = "Report"
    ws.append([rep["title"]])
    ws["A1"].font = Font(bold=True, size=12)
    ws.append([])
    cols = rep["columns"]
    ws.append([c["label"] for c in cols])
    for cell in ws[3]:
        cell.font = Font(bold=True)
    for r in rep["rows"]:
        ws.append([(r.get(c["key"]) / 100 if isinstance(r.get(c["key"]), int) else r.get(c["key"])) if c["money"] else r.get(c["key"], "") for c in cols])
    for i, c in enumerate(cols, start=1):
        if c["money"]:
            for row in ws.iter_rows(min_row=4, min_col=i, max_col=i):
                for cell in row:
                    cell.number_format = "#,##0.00"
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def render_pdf(rep: dict, password: str | None = None) -> bytes:
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import landscape, letter
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
    buf = io.BytesIO()
    enc = None
    if password:
        from reportlab.lib import pdfencrypt
        enc = pdfencrypt.StandardEncryption(password, canPrint=1, canModify=0, canCopy=1)
    doc = SimpleDocTemplate(buf, pagesize=landscape(letter), leftMargin=28, rightMargin=28, topMargin=28, bottomMargin=28,
                            title=rep["title"], encrypt=enc)
    styles = getSampleStyleSheet()
    els = [Paragraph(rep["title"], styles["Title"]), Paragraph(f"Generated {datetime.now():%d %b %Y %H:%M} · TreasuryHub", styles["Normal"]), Spacer(1, 10)]
    cols = rep["columns"]
    data = [[c["label"] for c in cols]]
    for r in rep["rows"][:5000]:
        data.append([fmt_money(r.get(c["key"])) if c["money"] else str(r.get(c["key"], ""))[:40] for c in cols])
    if len(data) == 1:
        data.append(["No data for these criteria."] + [""] * (len(cols) - 1))
    t = Table(data, repeatRows=1)
    style = [("FONT", (0, 0), (-1, -1), "Helvetica", 7.5), ("FONT", (0, 0), (-1, 0), "Helvetica-Bold", 7.5),
             ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#f6f9f7")), ("LINEBELOW", (0, 0), (-1, -1), 0.25, colors.HexColor("#e3e9e5")),
             ("TEXTCOLOR", (0, 0), (-1, 0), colors.HexColor("#3a4940"))]
    for i, c in enumerate(cols):
        if c["money"]:
            style.append(("ALIGN", (i, 0), (i, -1), "RIGHT"))
    t.setStyle(TableStyle(style))
    els.append(t)
    doc.build(els)
    return buf.getvalue()


async def render_bai2(session: AsyncSession, principal: Principal, rep: dict) -> bytes:
    accts = await resolve_accounts(session, principal, [a["id"] for a in rep["accounts"]], None)
    d = date.fromisoformat(rep["as_of"])
    comp = await session.get(Company, principal.company_id)
    from app.platform.models import Bank
    bank = (await session.execute(select(Bank))).scalars().first()
    f = bai2.Bai2File(sender=bank.routing_number, receiver=comp.company_code, created=datetime.now(), file_id=datetime.now().strftime("%H%M%S"),
                      as_of_date=d)
    bals = {b["account_id"]: b for b in await balances(session, accts, d)}
    for a in accts:
        b = bals.get(a.id, {})
        blk = bai2.AccountBlock(decrypt(a.account_number_enc), a.currency)
        for code, key in (("010", "opening"), ("015", "ledger"), ("045", "available"), ("901", "collected")):
            if b.get(key) is not None:
                blk.summaries[code] = b[key]
        for t in (await session.execute(select(Transaction).where(Transaction.account_id == a.id, Transaction.posting_date == d,
                                                                  Transaction.intraday.is_(False)))).scalars():
            blk.transactions.append(bai2.Txn(t.bai_type_code, t.amount, t.bank_ref, t.customer_ref, t.description))
        f.accounts.append(blk)
    return bai2.write(f)


async def run_report(session: AsyncSession, principal: Principal, report_type: str, criteria: dict, fmt: str, columns: list[str] | None = None,
                     definition_id: str | None = None, schedule_id: str | None = None) -> tuple[ReportRun, dict, StoredFile | None]:
    if fmt not in FORMATS:
        raise ValidationFailed("Unknown output format.")
    run = ReportRun(definition_id=definition_id, company_id=principal.company_id, report_type=report_type, format=fmt, status="running",
                    started_at=utcnow(), schedule_id=schedule_id)
    session.add(run)
    await session.flush()
    try:
        rep = await build_report(session, principal, report_type, criteria, columns)
        sf = None
        if fmt != "screen":
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            name = f"{report_type}_{stamp}.{ 'txt' if fmt == 'bai2' else fmt}"
            if fmt == "csv":
                data = render_csv(rep)
            elif fmt == "xlsx":
                data = render_xlsx(rep)
            elif fmt == "pdf":
                pw = decrypt(principal.user.report_password_enc) if principal.user.report_password_enc else None
                data = render_pdf(rep, pw)
            else:
                if report_type not in ("prior_day_balance", "prior_day_detail"):
                    raise ValidationFailed("BAI2 output is available for previous day balance and detail reports.")
                data = await render_bai2(session, principal, rep)
                name = f"{report_type}_{stamp}.bai"
            sf = await storage.store_bytes(session, data, name, owner_scope=f"user:{principal.id}", company_id=principal.company_id,
                                           kind="report", vault_user_id=principal.id)
            run.output_file_id = sf.id
        run.row_count = rep["total_rows"]
        run.status = "completed"
        run.finished_at = utcnow()
    except Exception as e:
        run.status = "failed"
        run.error = getattr(e, "message", str(e))
        run.finished_at = utcnow()
        raise
    await audit.record(session, "report.run", entity_type="report_run", entity_id=run.id, company_id=principal.company_id,
                       summary=f"Ran {REPORT_TYPES[report_type]} ({fmt}, {run.row_count} rows)", link="/reporting/saved",
                       after={"criteria": criteria, "format": fmt})
    return run, rep, sf


# ======================================================================= schedules
FREQ_CRON = {"daily": "0 11 * * *", "business_days": "0 11 * * 1-5", "weekly": "0 11 * * 1", "monthly": "0 11 1 * *"}


def next_run(cron: str, after: datetime | None = None) -> datetime:
    from datetime import UTC
    from apscheduler.triggers.cron import CronTrigger
    nxt = CronTrigger.from_crontab(cron, timezone="UTC").get_next_fire_time(None, (after or utcnow()).replace(tzinfo=UTC))
    return nxt.replace(tzinfo=None)


async def run_schedule(session: AsyncSession, sch: ReportSchedule) -> str:
    from app.platform.entitlements import resolve_principal
    from app.platform.notifications import fire_alert, notify
    d = await session.get(ReportDefinition, sch.definition_id)
    owner = await session.get(User, sch.owner_id)
    if d is None or owner is None or owner.status != "active":
        sch.enabled = False
        return "Owner or definition missing; schedule disabled."
    principal = await resolve_principal(session, owner, company_id=sch.company_id, session_id=None, channel="job")
    attempts = 0
    last_err = None
    while attempts < 2:
        attempts += 1
        try:
            run, rep, sf = await run_report(session, principal, d.report_type, d.criteria_json, sch.format if sch.format != "screen" else "csv",
                                            d.columns_json or None, d.id, sch.id)
            run.attempt = attempts
            await deliver_report(session, sch, owner, d, sf)
            sch.last_status = "completed"
            sch.last_run_at = utcnow()
            sch.next_run_at = next_run(sch.cron)
            return f"Delivered {d.name} to {sch.delivery_channel}."
        except Exception as e:  # noqa: BLE001
            last_err = getattr(e, "message", str(e))
    sch.last_status = "failed"
    sch.last_run_at = utcnow()
    sch.next_run_at = next_run(sch.cron)
    await notify(session, owner.id, "alert", "Scheduled report failed", f"{d.name} failed twice: {last_err}", "/reporting/saved")
    await fire_alert(session, "report_failed", user_ids=[owner.id], context={"report": d.name, "reason": last_err or ""})
    return f"Failed: {last_err}"


async def deliver_report(session: AsyncSession, sch: ReportSchedule, owner: User, d: ReportDefinition, sf: StoredFile | None) -> None:
    from app.platform.notifications import notify, send_email
    ch = sch.delivery_channel
    if sf is None:
        raise ValidationFailed("Nothing to deliver.")
    if ch == "file_vault":
        sf.in_vault = True
        sf.vault_user_id = owner.id
        await notify(session, owner.id, "message", "Scheduled report ready", f"{d.name} is in your file vault.", "/settings/vault")
    elif ch == "email":
        link = f"{get_settings().frontend_origin}/settings/vault"
        sf.in_vault = True
        sf.vault_user_id = owner.id
        for to in (sch.recipients_json or {}).get("emails") or [owner.email]:
            await send_email(session, to, f"Report ready: {d.name}", f"Your scheduled report {d.name} is ready. Sign in to download it:\n{link}\n"
                             "For your security, reports are never sent as attachments.", owner.id)
    elif ch == "sft":
        from app.modules.sft.service import deliver_to_client
        await deliver_to_client(session, sch.company_id, sf, "Reports", f"Scheduled report {d.name}")
    elif ch == "webhook":
        from app import adapters
        url = (sch.recipients_json or {}).get("url")
        res = adapters.deliver("rest_webhook", {"url": url}, sf.original_name, storage.read_file(sf), {"report": d.name})
        if not res.ok:
            raise ValidationFailed(f"Webhook delivery failed: {res.response}")
    await audit.record(session, "report.deliver", entity_type="report_schedule", entity_id=sch.id, company_id=sch.company_id,
                       summary=f"Delivered {d.name} via {ch}")


async def run_due_schedules(session: AsyncSession) -> str:
    due = (await session.execute(select(ReportSchedule).where(ReportSchedule.enabled.is_(True), ReportSchedule.next_run_at <= utcnow()))).scalars().all()
    out = []
    for sch in due:
        out.append(await run_schedule(session, sch))
    return "; ".join(out) or "Nothing due."
