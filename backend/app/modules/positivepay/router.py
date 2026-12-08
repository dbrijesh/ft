"""Positive pay endpoints (spec 12.1)."""
from __future__ import annotations

from datetime import date

from fastapi import APIRouter, Depends, File, Form, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.errors import AppError, NotFound, ValidationFailed
from app.core.pagination import ListParams, apply_sort, csv_response, list_params, paginate
from app.modules.positivepay import service as svc
from app.modules.positivepay.models import CheckIssue, PpException
from app.platform import audit, storage
from app.platform.deps import require
from app.platform.entitlements import Principal
from app.platform.models import Account

router = APIRouter(prefix="/api/positive-pay", tags=["positive pay"])


async def _accts(session, principal) -> dict:
    return {a.id: a for a in (await session.execute(select(Account).where(Account.company_id == principal.company_id))).scalars()}


@router.get("/issues")
async def issues(status: str | None = None, account_id: str | None = None, q: str | None = None, params: ListParams = Depends(list_params),
                 principal: Principal = Depends(require("positivepay.exception.view")), session: AsyncSession = Depends(get_session)):
    accts = await _accts(session, principal)
    stmt = select(CheckIssue).where(CheckIssue.company_id == principal.company_id)
    if status:
        stmt = stmt.where(CheckIssue.status == status)
    if account_id:
        stmt = stmt.where(CheckIssue.account_id == account_id)
    if q:
        stmt = stmt.where((CheckIssue.check_number.ilike(f"%{q}%")) | (CheckIssue.payee.ilike(f"%{q}%")))
    stmt = apply_sort(stmt, CheckIssue, params.sort, ["issue_date", "check_number", "amount", "status", "created_at"], "-created_at")
    if params.export == "csv":
        rows = [svc.issue_dict(i, accts) for i in (await session.execute(stmt.limit(50_000))).scalars()]
        await audit.record(session, "export.csv", company_id=principal.company_id, summary=f"Exported {len(rows)} check issues")
        return csv_response(rows, "check_issues.csv", ["account", "check_number", "amount_minor", "issue_date", "payee", "status", "source"])
    return await paginate(session, stmt, params, lambda i: svc.issue_dict(i, accts))


class IssueIn(BaseModel):
    account_id: str
    check_number: str = Field(pattern=r"^\d{1,15}$")
    amount_minor: int = Field(gt=0)
    issue_date: date
    payee: str = ""


@router.post("/issues")
async def create_issue(body: IssueIn, principal: Principal = Depends(require("positivepay.issue.manage")), session: AsyncSession = Depends(get_session)):
    a = await session.get(Account, body.account_id)
    if a is None or a.company_id != principal.company_id:
        raise ValidationFailed("Choose one of your accounts.", field_errors=[{"field": "account_id", "message": "Required."}])
    i = await svc.add_issue(session, company_id=principal.company_id, account_id=a.id, check_number=body.check_number.lstrip("0") or "0",
                            amount=body.amount_minor, issue_date=body.issue_date, payee=body.payee)
    await audit.record(session, "positivepay.issue.create", entity_type="check_issue", entity_id=i.id, company_id=principal.company_id,
                       summary=f"Issued check {i.check_number} for {i.amount / 100:,.2f}", link="/positive-pay/issues")
    return {"id": i.id, "message": f"Check {i.check_number} recorded."}


@router.post("/issues/{iid}/void")
async def void_issue(iid: str, principal: Principal = Depends(require("positivepay.issue.manage")), session: AsyncSession = Depends(get_session)):
    i = await session.get(CheckIssue, iid)
    if i is None or i.company_id != principal.company_id:
        raise NotFound("Check issue not found.")
    if i.status != "issued":
        raise ValidationFailed(f"Only issued checks can be voided. This one is {i.status}.")
    i.status = "void"
    await audit.record(session, "positivepay.issue.void", entity_type="check_issue", entity_id=i.id, company_id=i.company_id,
                       summary=f"Voided check {i.check_number}")
    return {"ok": True, "message": f"Check {i.check_number} voided."}


@router.post("/issues/upload")
async def upload_issues(file: UploadFile = File(...), profile_id: str | None = Form(None), confirm_duplicate: bool = Form(False),
                        principal: Principal = Depends(require("positivepay.issue.manage")), session: AsyncSession = Depends(get_session)):
    from app.modules.mapping import engine
    data = await file.read()
    up = await storage.safe_upload(session, data, file.filename or "issues", owner_scope=f"company:{principal.company_id}",
                                   company_id=principal.company_id, allowed_types=["csv", "txt", "xlsx"], max_size_mb=20,
                                   confirm_duplicate=confirm_duplicate)
    if up.file is None or up.outcome == "blocked":
        await session.commit()
        return {"outcome": up.outcome, "checks": up.checks, "message": up.message}
    run = await engine.create_run(session, company_id=principal.company_id, file=up.file, profile_id=profile_id, purpose="positivepay",
                                  triggered_by=principal.id)
    await session.commit()
    await engine.spawn(engine.execute(run.id))
    return {"outcome": up.outcome, "checks": up.checks, "run_id": run.id, "message": "File received. Review the mapping result, then send it."}


@router.get("/exceptions")
async def exceptions(decision: str | None = "pending", reason: str | None = None, params: ListParams = Depends(list_params),
                     principal: Principal = Depends(require("positivepay.exception.view")), session: AsyncSession = Depends(get_session)):
    accts = await _accts(session, principal)
    stmt = select(PpException).where(PpException.company_id == principal.company_id)
    if decision and decision != "all":
        stmt = stmt.where(PpException.decision == decision)
    if reason:
        stmt = stmt.where(PpException.reason == reason)
    stmt = apply_sort(stmt, PpException, params.sort, ["decision_deadline", "presented_date", "presented_amount", "check_number"], "decision_deadline")
    if params.export == "csv":
        rows = [svc.exception_dict(e, accts) for e in (await session.execute(stmt.limit(50_000))).scalars()]
        return csv_response(rows, "exceptions.csv", ["account", "check_number", "presented_amount", "issued_amount", "reason_label", "decision",
                                                      "decision_deadline"])
    res = await paginate(session, stmt, params, lambda e: svc.exception_dict(e, accts))
    res["reasons"] = svc.REASONS
    return res


class DecideIn(BaseModel):
    decision: str
    reason: str = ""


@router.post("/exceptions/{eid}/decide")
async def decide(eid: str, body: DecideIn, principal: Principal = Depends(require("positivepay.exception.decide")),
                 session: AsyncSession = Depends(get_session)):
    e = await session.get(PpException, eid)
    if e is None or e.company_id != principal.company_id:
        raise NotFound("Exception not found.")
    await svc.decide(session, principal, e, body.decision, body.reason)
    return {"ok": True, "message": f"Check {e.check_number} will be {'paid' if body.decision == 'pay' else 'returned'}."}


class BulkIn(BaseModel):
    ids: list[str]
    decision: str
    reason: str = ""


@router.post("/exceptions/bulk")
async def bulk(body: BulkIn, principal: Principal = Depends(require("positivepay.exception.decide")), session: AsyncSession = Depends(get_session)):
    results = []
    for eid in body.ids[:200]:
        e = await session.get(PpException, eid)
        if e is None or e.company_id != principal.company_id:
            results.append({"id": eid, "ok": False, "message": "Not found."})
            continue
        try:
            await svc.decide(session, principal, e, body.decision, body.reason)
            results.append({"id": eid, "ok": True, "check_number": e.check_number})
        except AppError as err:
            results.append({"id": eid, "ok": False, "check_number": e.check_number, "message": err.message})
    ok = sum(1 for r in results if r["ok"])
    return {"results": results, "message": f"{ok} of {len(results)} decided."}
