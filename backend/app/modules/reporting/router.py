"""Account information and reporting endpoints (spec 7)."""
from __future__ import annotations

from datetime import date

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.errors import NotFound, ValidationFailed
from app.core.pagination import ListParams, csv_response, list_params
from app.modules.reporting import service as svc
from app.modules.reporting.models import BalanceSnapshot, ReportDefinition, ReportRun, ReportSchedule, Transaction, TransactionGroup
from app.platform import audit
from app.platform.calendar import holiday_set, prev_business_day
from app.platform.deps import current_principal, require, require_any
from app.platform.entitlements import Principal

router = APIRouter(prefix="/api/reporting", tags=["reporting"])


@router.get("/meta")
async def meta(principal: Principal = Depends(require_any("reporting.balance.view", "reporting.report.run")),
               session: AsyncSession = Depends(get_session)):
    return {"report_types": [{"key": k, "label": v} for k, v in svc.REPORT_TYPES.items()], "formats": svc.FORMATS,
            "transaction_columns": svc.TXN_COLUMNS, "balance_columns": svc.BAL_COLUMNS,
            "bai_codes": [{"code": k, "description": v} for k, v in (await svc.bai_descriptions(session)).items()]}


@router.get("/accounts")
async def accounts(principal: Principal = Depends(require_any("reporting.balance.view", "reporting.report.run")),
                   session: AsyncSession = Depends(get_session)):
    accts = await svc.entitled_accounts(session, principal)
    groups = (await session.execute(select(TransactionGroup).where(TransactionGroup.company_id == principal.company_id))).scalars().all()
    return {"accounts": [{"id": a.id, "label": svc.acct_label(a), "mask": a.account_mask, "nickname": a.nickname, "currency": a.currency,
                          "type": a.account_type_code} for a in accts],
            "groups": [{"id": g.id, "name": g.name, "kind": g.kind, "account_ids": await svc.resolve_group(session, g, accts)} for g in groups]}


@router.get("/balances")
async def balances(on: date | None = None, group_id: str | None = None, account_ids: str | None = None,
                   principal: Principal = Depends(require("reporting.balance.view")), session: AsyncSession = Depends(get_session)):
    accts = await svc.resolve_accounts(session, principal, account_ids.split(",") if account_ids else None, group_id)
    if not accts:
        return {"prior_day": [], "current_day": [], "totals": {}, "prior_date": None, "current_date": None}
    ids = [a.id for a in accts]
    hol = await holiday_set(session)
    prior = on or await svc.latest_date(session, ids) or prev_business_day(date.today(), hol)
    current = await svc.latest_date(session, ids, intraday=True)
    pd = await svc.balances(session, accts, prior)
    cd = await svc.balances(session, accts, current, intraday=True) if current else []
    totals: dict = {}
    for r in pd:
        t = totals.setdefault(r["currency"], {"prior_available": 0, "prior_ledger": 0, "current_available": 0})
        t["prior_available"] += r.get("available") or 0
        t["prior_ledger"] += r.get("ledger") or 0
    for r in cd:
        totals.setdefault(r["currency"], {"prior_available": 0, "prior_ledger": 0, "current_available": 0})["current_available"] += r.get("available") or 0
    return {"prior_day": pd, "current_day": cd, "totals": totals, "prior_date": prior, "current_date": current}


@router.get("/balances/history")
async def balance_history(account_id: str, days: int = 30, principal: Principal = Depends(require("reporting.balance.view")),
                          session: AsyncSession = Depends(get_session)):
    accts = await svc.resolve_accounts(session, principal, [account_id], None)
    rows = (await session.execute(select(BalanceSnapshot).where(BalanceSnapshot.account_id == accts[0].id, BalanceSnapshot.type.in_(("ledger", "available")),
                                                                BalanceSnapshot.intraday.is_(False))
                                  .order_by(BalanceSnapshot.as_of_date.desc()).limit(days * 2))).scalars().all()
    by: dict = {}
    for r in rows:
        by.setdefault(r.as_of_date.isoformat(), {"date": r.as_of_date.isoformat()})[r.type] = r.amount
    return sorted(by.values(), key=lambda x: x["date"])


@router.get("/transactions")
async def transactions(date_from: date | None = None, date_to: date | None = None, account_id: str | None = None, group_id: str | None = None,
                       direction: str | None = None, bai_code: str | None = None, reference: str | None = None,
                       amount_min: float | None = None, amount_max: float | None = None, intraday: bool = False,
                       params: ListParams = Depends(list_params), principal: Principal = Depends(require("reporting.transaction.view")),
                       session: AsyncSession = Depends(get_session)):
    accts = await svc.resolve_accounts(session, principal, [account_id] if account_id else None, group_id)
    by = {a.id: a for a in accts}
    hol = await holiday_set(session)
    if not date_from and not date_to:
        latest = await svc.latest_date(session, list(by), intraday) if by else None
        date_from = date_to = latest or prev_business_day(date.today(), hol)
    stmt = select(Transaction).where(Transaction.account_id.in_(list(by)), Transaction.intraday == intraday)
    if date_from:
        stmt = stmt.where(Transaction.posting_date >= date_from)
    if date_to:
        stmt = stmt.where(Transaction.posting_date <= date_to)
    stmt = svc._txn_filters(stmt, {"direction": direction, "bai_codes": [bai_code] if bai_code else None, "reference": reference,
                                   "amount_min": amount_min, "amount_max": amount_max})
    sort = params.sort or "-posting_date"
    key = sort.lstrip("-")
    if key not in ("posting_date", "amount", "bai_type_code", "bank_ref"):
        raise ValidationFailed(f"Cannot sort by {key}.")
    col = getattr(Transaction, key)
    stmt = stmt.order_by(col.desc() if sort.startswith("-") else col, Transaction.id)
    descs = await svc.bai_descriptions(session)

    def ser(t: Transaction) -> dict:
        a = by[t.account_id]
        return {"id": t.id, "posting_date": t.posting_date, "value_date": t.value_date, "account": svc.acct_label(a), "account_id": a.id,
                "bai_type_code": t.bai_type_code, "type_description": descs.get(t.bai_type_code, ""), "direction": t.direction,
                "amount": t.amount if t.direction == "credit" else -t.amount, "currency": a.currency, "bank_ref": t.bank_ref,
                "customer_ref": t.customer_ref, "description": t.description}
    if params.export == "csv":
        rows = [ser(t) for t in (await session.execute(stmt.limit(100_000))).scalars()]
        await audit.record(session, "export.csv", company_id=principal.company_id, summary=f"Exported {len(rows)} transactions")
        for r in rows:
            r["amount"] = f"{r['amount'] / 100:.2f}"
        return csv_response(rows, "transactions.csv", ["posting_date", "value_date", "account", "bai_type_code", "type_description", "direction",
                                                       "amount", "currency", "bank_ref", "customer_ref", "description"])
    from app.core.pagination import paginate
    res = await paginate(session, stmt, params, ser)
    res["date_from"], res["date_to"] = date_from, date_to
    return res


class RunIn(BaseModel):
    report_type: str
    criteria: dict = {}
    format: str = "screen"
    columns: list[str] | None = None
    page: int = 1
    page_size: int = 20


@router.post("/run")
async def run(body: RunIn, principal: Principal = Depends(require("reporting.report.run")), session: AsyncSession = Depends(get_session)):
    rr, rep, sf = await svc.run_report(session, principal, body.report_type, body.criteria, body.format, body.columns)
    if body.page_size not in (10, 20, 50):
        raise ValidationFailed("Page size must be 10, 20 or 50.")
    start = (body.page - 1) * body.page_size
    rep_page = {**rep, "rows": rep["rows"][start:start + body.page_size], "page": body.page, "page_size": body.page_size}
    return {"run_id": rr.id, "report": rep_page if body.format == "screen" else None, "file_id": sf.id if sf else None,
            "file_name": sf.original_name if sf else None,
            "message": "Report ready." if body.format == "screen" else f"{sf.original_name} is ready to download. A copy is in your file vault."}


class PreviewIn(BaseModel):
    dataset: str = "transactions"
    criteria: dict = {}
    columns: list[str] = []


@router.post("/preview")
async def preview(body: PreviewIn, principal: Principal = Depends(require("reporting.report.manage")), session: AsyncSession = Depends(get_session)):
    rep = await svc.build_report(session, principal, "report_plus", {**body.criteria, "dataset": body.dataset}, body.columns or None, limit=50)
    return rep


class DefinitionIn(BaseModel):
    name: str = Field(min_length=2, max_length=160)
    report_type: str
    criteria: dict = {}
    columns: list[str] = []
    shared: bool = False


def def_dict(d: ReportDefinition, principal: Principal) -> dict:
    return {"id": d.id, "name": d.name, "report_type": d.report_type, "report_label": svc.REPORT_TYPES.get(d.report_type), "criteria": d.criteria_json,
            "columns": d.columns_json, "shared": d.shared, "owner_id": d.owner_id, "mine": d.owner_id == principal.id, "updated_at": d.updated_at}


@router.get("/definitions")
async def definitions(principal: Principal = Depends(require("reporting.report.run")), session: AsyncSession = Depends(get_session)):
    rows = (await session.execute(select(ReportDefinition).where(ReportDefinition.company_id == principal.company_id,
                                                                 or_(ReportDefinition.owner_id == principal.id, ReportDefinition.shared.is_(True)))
                                  .order_by(ReportDefinition.name))).scalars().all()
    scheds = (await session.execute(select(ReportSchedule).where(ReportSchedule.definition_id.in_([d.id for d in rows])))).scalars().all()
    runs = (await session.execute(select(ReportRun).where(ReportRun.company_id == principal.company_id).order_by(ReportRun.started_at.desc()).limit(20))).scalars().all()
    return {"definitions": [def_dict(d, principal) for d in rows],
            "schedules": [{"id": s.id, "definition_id": s.definition_id, "frequency": s.frequency, "cron": s.cron, "delivery_channel": s.delivery_channel,
                           "format": s.format, "next_run_at": s.next_run_at, "last_run_at": s.last_run_at, "last_status": s.last_status,
                           "enabled": s.enabled} for s in scheds],
            "recent_runs": [{"id": r.id, "report_type": r.report_type, "format": r.format, "status": r.status, "row_count": r.row_count,
                             "started_at": r.started_at, "output_file_id": r.output_file_id, "error": r.error} for r in runs]}


@router.post("/definitions")
async def create_definition(body: DefinitionIn, principal: Principal = Depends(require("reporting.report.manage")), session: AsyncSession = Depends(get_session)):
    if body.report_type not in svc.REPORT_TYPES:
        raise ValidationFailed("Unknown report type.")
    d = ReportDefinition(company_id=principal.company_id, name=body.name, report_type=body.report_type, criteria_json=body.criteria,
                         columns_json=body.columns, owner_id=principal.id, shared=body.shared)
    session.add(d)
    await session.flush()
    await audit.record(session, "report.definition.create", entity_type="report_definition", entity_id=d.id, company_id=principal.company_id,
                       summary=f"Saved report {d.name}", after={"criteria": body.criteria, "columns": body.columns})
    return {"id": d.id, "message": f"Saved as {d.name}."}


@router.put("/definitions/{did}")
async def update_definition(did: str, body: DefinitionIn, principal: Principal = Depends(require("reporting.report.manage")),
                            session: AsyncSession = Depends(get_session)):
    d = await session.get(ReportDefinition, did)
    if d is None or d.company_id != principal.company_id or d.owner_id != principal.id:
        raise NotFound("Report not found, or it belongs to someone else.")
    d.name, d.report_type, d.criteria_json, d.columns_json, d.shared = body.name, body.report_type, body.criteria, body.columns, body.shared
    await audit.record(session, "report.definition.update", entity_type="report_definition", entity_id=d.id, company_id=principal.company_id,
                       summary=f"Updated report {d.name}")
    return {"ok": True}


@router.delete("/definitions/{did}")
async def delete_definition(did: str, principal: Principal = Depends(require("reporting.report.manage")), session: AsyncSession = Depends(get_session)):
    d = await session.get(ReportDefinition, did)
    if d is None or d.owner_id != principal.id:
        raise NotFound("Report not found, or it belongs to someone else.")
    for s in (await session.execute(select(ReportSchedule).where(ReportSchedule.definition_id == did))).scalars():
        await session.delete(s)
    await session.delete(d)
    await audit.record(session, "report.definition.delete", entity_type="report_definition", entity_id=did, company_id=principal.company_id,
                       summary=f"Deleted report {d.name}")
    return {"ok": True}


class RunDefIn(BaseModel):
    format: str = "screen"
    page: int = 1
    page_size: int = 20


@router.post("/definitions/{did}/run")
async def run_definition(did: str, body: RunDefIn, principal: Principal = Depends(require("reporting.report.run")), session: AsyncSession = Depends(get_session)):
    d = await session.get(ReportDefinition, did)
    if d is None or d.company_id != principal.company_id or not (d.shared or d.owner_id == principal.id):
        raise NotFound("Report not found.")
    return await run(RunIn(report_type=d.report_type, criteria=d.criteria_json, format=body.format, columns=d.columns_json or None,
                           page=body.page, page_size=body.page_size), principal, session)


class ScheduleIn(BaseModel):
    definition_id: str
    frequency: str  # daily|business_days|weekly|monthly|cron
    cron: str | None = None
    delivery_channel: str = "file_vault"
    format: str = "pdf"
    recipients: dict = {}


@router.post("/schedules")
async def create_schedule(body: ScheduleIn, principal: Principal = Depends(require("reporting.schedule.manage")), session: AsyncSession = Depends(get_session)):
    d = await session.get(ReportDefinition, body.definition_id)
    if d is None or d.company_id != principal.company_id:
        raise NotFound("Report not found.")
    if body.frequency == "cron":
        if not body.cron:
            raise ValidationFailed("Enter a cron expression.", field_errors=[{"field": "cron", "message": "Required."}])
        cron = body.cron
    elif body.frequency in svc.FREQ_CRON:
        cron = svc.FREQ_CRON[body.frequency]
    else:
        raise ValidationFailed("Unknown frequency.")
    try:
        nxt = svc.next_run(cron)
    except Exception:  # noqa: BLE001
        raise ValidationFailed("That cron expression is not valid.", field_errors=[{"field": "cron", "message": "Not a valid cron."}])
    if body.delivery_channel not in ("file_vault", "email", "sft", "webhook"):
        raise ValidationFailed("Unknown delivery channel.")
    if body.format not in ("csv", "pdf", "xlsx", "bai2"):
        raise ValidationFailed("Scheduled reports need a file format.")
    s = ReportSchedule(definition_id=d.id, company_id=principal.company_id, owner_id=principal.id, frequency=body.frequency, cron=cron,
                       delivery_channel=body.delivery_channel, format=body.format, recipients_json=body.recipients, next_run_at=nxt)
    session.add(s)
    await session.flush()
    await audit.record(session, "report.schedule.create", entity_type="report_schedule", entity_id=s.id, company_id=principal.company_id,
                       summary=f"Scheduled {d.name} ({body.frequency}) to {body.delivery_channel}")
    return {"id": s.id, "next_run_at": nxt, "message": f"Scheduled. First delivery {nxt:%d %b %Y %H:%M} UTC."}


@router.post("/schedules/{sid}/run-now")
async def run_schedule_now(sid: str, principal: Principal = Depends(require("reporting.schedule.manage")), session: AsyncSession = Depends(get_session)):
    s = await session.get(ReportSchedule, sid)
    if s is None or s.company_id != principal.company_id:
        raise NotFound("Schedule not found.")
    msg = await svc.run_schedule(session, s)
    return {"message": msg, "status": s.last_status}


@router.delete("/schedules/{sid}")
async def delete_schedule(sid: str, principal: Principal = Depends(require("reporting.schedule.manage")), session: AsyncSession = Depends(get_session)):
    s = await session.get(ReportSchedule, sid)
    if s is None or s.company_id != principal.company_id:
        raise NotFound("Schedule not found.")
    await session.delete(s)
    await audit.record(session, "report.schedule.delete", entity_type="report_schedule", entity_id=sid, company_id=principal.company_id, summary="Schedule removed")
    return {"ok": True}


class GroupIn(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    account_ids: list[str] = []
    rule: dict | None = None


@router.post("/groups")
async def create_group(body: GroupIn, principal: Principal = Depends(require("reporting.group.manage")), session: AsyncSession = Depends(get_session)):
    if not body.account_ids and not body.rule:
        raise ValidationFailed("Pick accounts or set a rule.")
    g = TransactionGroup(company_id=principal.company_id, name=body.name, kind="company_group", account_ids=body.account_ids, rule_json=body.rule)
    session.add(g)
    await session.flush()
    await audit.record(session, "group.create", entity_type="transaction_group", entity_id=g.id, company_id=principal.company_id,
                       summary=f"Created account group {g.name}")
    return {"id": g.id, "message": f"Group {g.name} saved."}


@router.put("/groups/{gid}")
async def update_group(gid: str, body: GroupIn, principal: Principal = Depends(require("reporting.group.manage")), session: AsyncSession = Depends(get_session)):
    g = await session.get(TransactionGroup, gid)
    if g is None or g.company_id != principal.company_id:
        raise NotFound("Group not found.")
    if g.kind == "bank_group":
        raise ValidationFailed("Bank groups are set by the bank and cannot be changed here.")
    g.name, g.account_ids, g.rule_json = body.name, body.account_ids, body.rule
    await audit.record(session, "group.update", entity_type="transaction_group", entity_id=g.id, company_id=principal.company_id, summary=f"Updated group {g.name}")
    return {"ok": True}


@router.delete("/groups/{gid}")
async def delete_group(gid: str, principal: Principal = Depends(require("reporting.group.manage")), session: AsyncSession = Depends(get_session)):
    g = await session.get(TransactionGroup, gid)
    if g is None or g.company_id != principal.company_id or g.kind == "bank_group":
        raise NotFound("Group not found.")
    await session.delete(g)
    await audit.record(session, "group.delete", entity_type="transaction_group", entity_id=gid, company_id=principal.company_id, summary=f"Deleted group {g.name}")
    return {"ok": True}
