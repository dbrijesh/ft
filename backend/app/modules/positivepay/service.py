"""Positive pay (spec 12.1): issues, presentments, exceptions, decisions and default decisions."""
from __future__ import annotations

from datetime import date, datetime, timedelta

from rapidfuzz import fuzz
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import utcnow
from app.core.errors import Conflict, NotFound, ValidationFailed
from app.core.security import decrypt
from app.modules.bank_config.service import get_setting
from app.modules.positivepay.models import CheckIssue, PpException
from app.platform import audit
from app.platform.calendar import cutoff_datetime_utc, holiday_set, local_today, next_business_day
from app.platform.models import Account, Company

REASONS = {"amount_mismatch": "Amount does not match the issue", "no_issue": "No issue record", "already_paid": "Already paid",
           "stale_date": "Stale-dated check", "payee_mismatch": "Payee name does not match", "void": "Check was voided"}


async def _account_by_number(session: AsyncSession, company_id: str | None) -> dict[str, Account]:
    stmt = select(Account)
    if company_id:
        stmt = stmt.where(Account.company_id == company_id)
    return {decrypt(a.account_number_enc): a for a in (await session.execute(stmt)).scalars()}


async def add_issue(session: AsyncSession, *, company_id: str, account_id: str, check_number: str, amount: int, issue_date: date,
                    payee: str = "", void: bool = False, source: str = "manual", run_id: str | None = None) -> CheckIssue:
    existing = (await session.execute(select(CheckIssue).where(CheckIssue.account_id == account_id,
                                                               CheckIssue.check_number == check_number))).scalars().first()
    if existing:
        if void:
            if existing.status == "paid":
                raise Conflict(f"Check {check_number} has already been paid and cannot be voided.")
            existing.status = "void"
            return existing
        if existing.status != "void":
            raise Conflict(f"Check {check_number} is already issued on this account.", code="duplicate_issue")
        existing.amount, existing.issue_date, existing.payee, existing.status = amount, issue_date, payee, "issued"
        return existing
    ci = CheckIssue(company_id=company_id, account_id=account_id, check_number=check_number, amount=amount, issue_date=issue_date,
                    payee=payee, status="void" if void else "issued", source=source, source_run_id=run_id)
    session.add(ci)
    await session.flush()
    return ci


async def issues_from_run(session: AsyncSession, run) -> int:
    """After a positive-pay issue file is delivered, load its records as check issues."""
    from app.modules.mapping import engine
    stored = engine.load_records(run.id)
    accts = await _account_by_number(session, run.company_id)
    n = 0
    for r in stored["records"]:
        if r["status"] == "rejected":
            continue
        rec = r["record"]
        a = accts.get(str(rec.get("account") or ""))
        if a is None:
            continue
        try:
            d = rec.get("issue_date")
            d = d if isinstance(d, date) else date.fromisoformat(str(d)[:10])
            await add_issue(session, company_id=a.company_id, account_id=a.id, check_number=str(rec.get("check_number")).lstrip("0") or "0",
                            amount=int(rec.get("amount_minor") or 0), issue_date=d, payee=str(rec.get("payee") or ""),
                            void=bool(rec.get("void")), source="file", run_id=run.id)
            n += 1
        except Conflict:
            continue
    await audit.record(session, "positivepay.issue.load", entity_type="mapping_run", entity_id=run.id, company_id=run.company_id,
                       summary=f"Loaded {n} check issue(s) from {run.input_name}", link="/positive-pay/issues")
    return n


async def present(session: AsyncSession, *, account_id: str, check_number: str, amount: int, presented: date | None = None,
                  payee: str | None = None) -> PpException | None:
    """A check is presented for payment. Returns an exception when it does not match an issue."""
    a = await session.get(Account, account_id)
    if a is None:
        raise NotFound("Account not found.")
    presented = presented or local_today()
    check_number = check_number.lstrip("0") or "0"
    issue = (await session.execute(select(CheckIssue).where(CheckIssue.account_id == account_id,
                                                            CheckIssue.check_number == check_number))).scalars().first()
    stale_days = int(await get_setting(session, "positive_pay_stale_days") or 180)
    threshold = float(await get_setting(session, "payee_match_threshold") or 85)
    reason = None
    score = None
    if issue is None:
        reason = "no_issue"
    elif issue.status == "void":
        reason = "void"
    elif issue.status == "paid":
        reason = "already_paid"
    elif issue.amount != amount:
        reason = "amount_mismatch"
    elif (presented - issue.issue_date).days > stale_days:
        reason = "stale_date"
    elif payee and issue.payee:
        score = float(fuzz.token_sort_ratio(payee.upper(), issue.payee.upper()))
        if score < threshold:
            reason = "payee_mismatch"
    if reason is None:
        issue.status = "paid"
        await audit.record(session, "positivepay.paid", entity_type="check_issue", entity_id=issue.id, company_id=a.company_id,
                           summary=f"Check {check_number} paid ({amount / 100:,.2f})")
        return None
    hol = await holiday_set(session)
    day = presented if presented >= local_today() else local_today()
    deadline = await cutoff_datetime_utc(session, "positivepay", day) or (datetime.combine(next_business_day(day, hol), datetime.min.time()) + timedelta(hours=15))
    if deadline <= utcnow():
        deadline = await cutoff_datetime_utc(session, "positivepay", next_business_day(day, hol)) or utcnow() + timedelta(days=1)
    ex = PpException(company_id=a.company_id, account_id=a.id, check_number=check_number, presented_amount=amount,
                     issued_amount=issue.amount if issue else None, presented_payee=payee, payee_score=score, presented_date=presented,
                     reason=reason, decision_deadline=deadline)
    session.add(ex)
    await session.flush()
    await audit.record(session, "positivepay.exception", entity_type="pp_exception", entity_id=ex.id, company_id=a.company_id,
                       summary=f"Exception on check {check_number}: {REASONS[reason]}", link="/positive-pay/exceptions")
    from app.platform.notifications import fire_alert, notify_many, users_with_permission
    users = await users_with_permission(session, a.company_id, "positivepay.exception.decide")
    await notify_many(session, [u.id for u in users], "action", "Positive pay decision needed",
                      f"Check {check_number} on {a.nickname} {a.account_mask}: {REASONS[reason]}. Decide by {deadline:%d %b %H:%M} UTC.",
                      "/positive-pay/exceptions")
    await fire_alert(session, "pp_exception", company_id=a.company_id, account_id=a.id,
                     context={"check": check_number, "reason": REASONS[reason]}, link="/positive-pay/exceptions")
    return ex


async def decide(session: AsyncSession, principal, ex: PpException, decision: str, reason: str) -> None:
    if decision not in ("pay", "return"):
        raise ValidationFailed("Choose pay or return.")
    if ex.decision != "pending":
        raise Conflict(f"Check {ex.check_number} was already decided ({ex.decision}).")
    if ex.decision_deadline <= utcnow():
        raise Conflict("The decision deadline has passed. The company's default decision was applied.", code="past_deadline")
    if decision == "return" and not reason.strip():
        raise ValidationFailed("Give a reason for returning the check.", field_errors=[{"field": "reason", "message": "Required."}])
    ex.decision, ex.decision_reason, ex.decided_by, ex.decided_at = decision, reason, principal.id, utcnow()
    if decision == "pay":
        issue = (await session.execute(select(CheckIssue).where(CheckIssue.account_id == ex.account_id,
                                                                CheckIssue.check_number == ex.check_number))).scalars().first()
        if issue and issue.status == "issued":
            issue.status = "paid"
    await audit.record(session, "positivepay.decide", entity_type="pp_exception", entity_id=ex.id, company_id=ex.company_id,
                       reason=reason or None, after={"decision": decision},
                       summary=f"Check {ex.check_number}: decided to {decision}", link="/positive-pay/exceptions")


async def apply_defaults(session: AsyncSession) -> str:
    """Decisions past their deadline get the company's default decision."""
    from app.platform.notifications import notify_many, users_with_permission
    due = (await session.execute(select(PpException).where(PpException.decision == "pending", PpException.decision_deadline <= utcnow()))).scalars().all()
    for ex in due:
        comp = await session.get(Company, ex.company_id)
        default = (comp.settings_json or {}).get("pp_default_decision", "return")
        ex.decision, ex.defaulted, ex.decided_at = default, True, utcnow()
        ex.decision_reason = "Default decision applied after the deadline"
        await audit.record(session, "positivepay.default", entity_type="pp_exception", entity_id=ex.id, company_id=ex.company_id,
                           summary=f"Check {ex.check_number}: no decision by the deadline, default '{default}' applied")
        users = await users_with_permission(session, ex.company_id, "positivepay.exception.decide")
        await notify_many(session, [u.id for u in users], "alert", "Positive pay default applied",
                          f"Check {ex.check_number} was not decided in time. The default decision ({default}) was applied.",
                          "/positive-pay/exceptions")
    return f"Applied default decision to {len(due)} exception(s)."


def issue_dict(i: CheckIssue, accts: dict) -> dict:
    a = accts.get(i.account_id)
    return {"id": i.id, "account_id": i.account_id, "account": f"{a.nickname} {a.account_mask}" if a else "", "check_number": i.check_number,
            "amount_minor": i.amount, "issue_date": i.issue_date, "payee": i.payee, "status": i.status, "source": i.source, "created_at": i.created_at}


def exception_dict(e: PpException, accts: dict) -> dict:
    a = accts.get(e.account_id)
    return {"id": e.id, "account_id": e.account_id, "account": f"{a.nickname} {a.account_mask}" if a else "", "check_number": e.check_number,
            "presented_amount": e.presented_amount, "issued_amount": e.issued_amount, "presented_payee": e.presented_payee,
            "payee_score": e.payee_score, "presented_date": e.presented_date, "reason": e.reason, "reason_label": REASONS.get(e.reason, e.reason),
            "decision": e.decision, "decision_reason": e.decision_reason, "decided_at": e.decided_at, "decision_deadline": e.decision_deadline,
            "defaulted": e.defaulted, "overdue": e.decision == "pending" and e.decision_deadline <= utcnow()}
