"""Treasury assistant: ask in plain words, get charts, pin them to the dashboard. Read-only: no tool changes anything."""
from __future__ import annotations

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.modules.ai.service import LLMClient
from app.modules.assistant import agent
from app.modules.assistant.tools import CHARTS, TOOLS, allowed_tools, run_widget
from app.platform import audit
from app.platform.deps import current_principal
from app.platform.entitlements import Principal
from app.core.errors import NotFound, ValidationFailed

router = APIRouter(prefix="/api/assistant", tags=["assistant"])
MAX_PINS = 12


class Turn(BaseModel):
    question: str = ""
    widgets: list[dict] = []


class AskIn(BaseModel):
    question: str = Field(min_length=2, max_length=500)
    history: list[Turn] = []


@router.get("/tools")
async def tools(principal: Principal = Depends(current_principal)):
    return {"ai": LLMClient().enabled, "charts": list(CHARTS),
            "tools": [{"name": t.name, "title": t.title, "description": t.description, "params": t.params} for t in allowed_tools(principal)],
            "examples": _examples(principal)}


def _examples(principal: Principal) -> list[str]:
    names = {t.name for t in allowed_tools(principal)}
    ex = [("balances_by_account", "What is our available balance by account?"), ("balance_trend", "How has our total balance moved over the last 30 days?"),
          ("transactions_by_day", "Show credits and debits by day for the last 2 weeks"), ("top_counterparties", "Who did we pay the most this month?"),
          ("payments_summary", "Payments by status this week"), ("payment_files_status", "Where are the payment files we uploaded?"),
          ("acknowledgements", "Which processors have acknowledged our files?"), ("outbound_by_processor", "Outbound files by processor today"),
          ("migration_status", "How many customers are at each migration stage?")]
    return [q for n, q in ex if n in names][:6]


@router.post("/ask")
async def ask(body: AskIn, principal: Principal = Depends(current_principal), session: AsyncSession = Depends(get_session)):
    if not allowed_tools(principal):
        raise ValidationFailed("Your role has no data the assistant can read.")
    res = await agent.ask(session, principal, body.question, [t.model_dump() for t in body.history[-4:]])
    await audit.record(session, "assistant.ask", company_id=principal.company_id, summary=f"Asked the assistant: {body.question[:120]}",
                       after={"tools": [w.get("tool") for w in res["widgets"]], "plan": res["plan_source"]})
    return res


class WidgetIn(BaseModel):
    tool: str
    args: dict = {}
    chart: str = "bar"
    title: str = Field(default="", max_length=120)


@router.post("/widgets/run")
async def run(body: WidgetIn, principal: Principal = Depends(current_principal), session: AsyncSession = Depends(get_session)):
    return await run_widget(session, principal, body.model_dump())


def _pins(principal: Principal) -> list[dict]:
    return list((principal.user.preferences_json or {}).get("assistant_widgets", []))


async def _save(session: AsyncSession, principal: Principal, pins: list[dict]) -> None:
    u = principal.user
    u.preferences_json = {**(u.preferences_json or {}), "assistant_widgets": pins}
    session.add(u)
    await session.flush()


@router.get("/dashboard")
async def dashboard(principal: Principal = Depends(current_principal), session: AsyncSession = Depends(get_session)):
    """Pinned widgets, re-run now with fresh data and the user's current entitlements."""
    out = []
    for i, w in enumerate(_pins(principal)):
        out.append({"index": i, **(await run_widget(session, principal, w))})
    return {"widgets": out}


@router.post("/dashboard")
async def pin(body: WidgetIn, principal: Principal = Depends(current_principal), session: AsyncSession = Depends(get_session)):
    t = TOOLS.get(body.tool)
    if t is None or not t.allowed(principal):
        raise ValidationFailed("You do not have access to this data.")
    pins = _pins(principal)
    if len(pins) >= MAX_PINS:
        raise ValidationFailed(f"You can pin up to {MAX_PINS} charts. Remove one first.")
    spec = (await run_widget(session, principal, body.model_dump()))
    pins.append({k: spec[k] for k in ("tool", "args", "chart", "title")})
    await _save(session, principal, pins)
    await audit.record(session, "assistant.pin", company_id=principal.company_id, summary=f"Pinned {spec['title']} to the dashboard")
    return {"message": f"{spec['title']} pinned to your dashboard.", "count": len(pins)}


class MoveIn(BaseModel):
    to: int


@router.put("/dashboard/{index}")
async def move(index: int, body: MoveIn, principal: Principal = Depends(current_principal), session: AsyncSession = Depends(get_session)):
    pins = _pins(principal)
    if not 0 <= index < len(pins):
        raise NotFound("Chart not found.")
    w = pins.pop(index)
    pins.insert(max(0, min(body.to, len(pins))), w)
    await _save(session, principal, pins)
    return {"ok": True}


@router.delete("/dashboard/{index}")
async def unpin(index: int, principal: Principal = Depends(current_principal), session: AsyncSession = Depends(get_session)):
    pins = _pins(principal)
    if not 0 <= index < len(pins):
        raise NotFound("Chart not found.")
    w = pins.pop(index)
    await _save(session, principal, pins)
    await audit.record(session, "assistant.unpin", company_id=principal.company_id, summary=f"Removed {w.get('title')} from the dashboard")
    return {"message": "Removed from your dashboard."}
