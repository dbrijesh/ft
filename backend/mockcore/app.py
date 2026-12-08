"""Mock core as a small FastAPI app, mounted at /mockcore in dev mode."""
from __future__ import annotations

from datetime import date

from fastapi import FastAPI
from pydantic import BaseModel

from mockcore import core

app = FastAPI(title="TreasuryHub mock core", docs_url="/docs")


@app.get("/status")
async def status():
    st = core.load_state()
    return {"accounts_tracked": len(st["ledger"]), "bai_days": st["bai_days"][-10:], "checks_presented": len(st["presented"])}


class OutboundIn(BaseModel):
    reject_rate: float | None = None
    return_rate: float | None = None


@app.post("/process-outbound")
async def process_outbound(body: OutboundIn):
    return await core.process_outbound(min_age_seconds=0, reject_rate=body.reject_rate, return_rate=body.return_rate)


class BaiIn(BaseModel):
    day: date | None = None
    intraday: bool = False


@app.post("/generate-bai")
async def generate_bai(body: BaiIn):
    p = await core.generate_bai(body.day, body.intraday, seed=None, ingest=True)
    return {"file": p.name if p else None}


class PresentIn(BaseModel):
    mismatch_rate: float = 0.2


@app.post("/present-checks")
async def present_checks(body: PresentIn):
    return await core.present_checks(body.mismatch_rate)
