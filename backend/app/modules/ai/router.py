"""AI endpoints. Hidden in the UI when no key is configured; each falls back to rules."""
from __future__ import annotations

from datetime import date

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.modules.ai import service as ai
from app.modules.reporting import service as rsvc
from app.platform import audit
from app.platform.deps import require
from app.platform.entitlements import Principal

router = APIRouter(prefix="/api/ai", tags=["ai"])


class AskIn(BaseModel):
    question: str = Field(min_length=3, max_length=400)


@router.post("/ask")
async def ask(body: AskIn, principal: Principal = Depends(require("reporting.report.run")), session: AsyncSession = Depends(get_session)):
    accts = await rsvc.entitled_accounts(session, principal)
    alist = [{"id": a.id, "nickname": a.nickname, "mask": a.account_mask, "label": rsvc.acct_label(a)} for a in accts]
    q = await ai.ask_accounts(body.question, alist)
    await audit.record(session, "ai.ask", company_id=principal.company_id, summary=f"Asked: {body.question[:120]}", after={"source": q["source"]})
    return q


class AskRunIn(BaseModel):
    report_type: str
    criteria: dict = {}


@router.post("/ask/run")
async def ask_run(body: AskRunIn, principal: Principal = Depends(require("reporting.report.run")), session: AsyncSession = Depends(get_session)):
    """Run the (reviewed, possibly edited) structured query."""
    c = body.criteria
    if body.report_type == "balance_change":
        accts = await rsvc.resolve_accounts(session, principal, c.get("account_ids"), None)
        today = date.today()
        df = date.fromisoformat(c["date_from"]) if c.get("date_from") else today
        dt = date.fromisoformat(c["date_to"]) if c.get("date_to") else today
        return await ai.balance_change(session, accts, df, dt, c.get("change_pct"))
    rep = await rsvc.build_report(session, principal, body.report_type, c, limit=500)
    return rep
