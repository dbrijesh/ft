"""Bank configuration screens (spec 12.4)."""
from __future__ import annotations

import csv
import io
from datetime import datetime

from fastapi import APIRouter, Depends, File, Form, UploadFile
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.errors import ValidationFailed
from app.modules.bank_config import service as svc
from app.modules.bank_config.models import ConfigChangeRequest
from app.platform.deps import require
from app.platform.entitlements import Principal

router = APIRouter(prefix="/api/config", tags=["bank-config"])


@router.get("/tables")
async def tables(principal: Principal = Depends(require("config.view")), session: AsyncSession = Depends(get_session)):
    return [{"key": k, "label": v["label"], "key_field": v["key"], "fields": await svc.table_spec(session, k), "bulk": v.get("bulk", False),
             "group": v.get("group", "general")} for k, v in svc.TABLES.items()]


class FilenamePreviewIn(BaseModel):
    pattern: str
    profile_name: str = "acme"


@router.post("/preview/filename")
async def preview_filename(body: FilenamePreviewIn, principal: Principal = Depends(require("config.view"))):
    """Vendor profiles: the next two filenames the pattern would produce (spec 10), or what is wrong with it."""
    from app.modules.payables.filenames import pattern_problems, preview
    problems = pattern_problems(body.pattern)
    return {"problems": problems, "examples": [] if problems else preview(body.pattern, body.profile_name or "acme")}


class LayoutPreviewIn(BaseModel):
    layout: dict
    record_type: str = "detail"


@router.post("/preview/layout")
async def preview_layout(body: LayoutPreviewIn, principal: Principal = Depends(require("config.view"))):
    """Fixed layouts: a sample line with each field's span, for the ruler view (spec 10)."""
    from app.formats import fixed_layout as FL
    problems = FL.check_layout(body.layout)
    types = [r.get("type") for r in body.layout.get("records", []) if isinstance(r, dict)]
    if problems:
        return {"problems": problems, "record_types": types}
    try:
        return {"problems": [], "record_types": types, **FL.ruler(body.layout, body.record_type)}
    except (FL.LayoutError, KeyError, TypeError, ValueError) as e:
        return {"problems": [str(e)], "record_types": types}


@router.get("/banners")
async def banners(session: AsyncSession = Depends(get_session)):
    return await svc.maintenance_banners(session)


@router.get("/changes/list")
async def changes(status: str = "all", principal: Principal = Depends(require("config.view")), session: AsyncSession = Depends(get_session)):
    stmt = select(ConfigChangeRequest)
    if status != "all":
        stmt = stmt.where(ConfigChangeRequest.status == status)
    rows = (await session.execute(stmt.order_by(ConfigChangeRequest.created_at.desc()).limit(200))).scalars().all()
    return [{"id": r.id, "table": r.table_key, "table_label": svc.TABLES[r.table_key]["label"], "key": r.config_key, "op": r.op,
             "values": r.values_json, "before": r.before_json, "effective_from": r.effective_from, "status": r.status, "note": r.note,
             "created_by": r.created_by, "created_at": r.created_at} for r in rows]


@router.get("/{table}")
async def list_table(table: str, as_of: datetime | None = None, q: str | None = None,
                     principal: Principal = Depends(require("config.view")), session: AsyncSession = Depends(get_session)):
    rows = await svc.current_rows(session, table, as_of, q)
    scheduled = await svc.scheduled_rows(session, table)
    pending = (await session.execute(select(ConfigChangeRequest).where(ConfigChangeRequest.table_key == table,
                                                                       ConfigChangeRequest.status == "pending_approval"))).scalars().all()
    return {"table": table, "label": svc.TABLES[table]["label"], "fields": await svc.table_spec(session, table),
            "rows": [svc.serialize_row(table, r) for r in rows],
            "scheduled": [svc.serialize_row(table, r) for r in scheduled],
            "pending": [{"id": p.id, "key": p.config_key, "op": p.op, "values": p.values_json, "effective_from": p.effective_from} for p in pending]}


@router.get("/{table}/history/{key}")
async def row_history(table: str, key: str, principal: Principal = Depends(require("config.view")), session: AsyncSession = Depends(get_session)):
    return [svc.serialize_row(table, r) for r in await svc.history(session, table, key)]


class ChangeIn(BaseModel):
    op: str  # create | update | delete | restore
    values: dict = {}
    key: str | None = None
    effective_from: datetime | None = None
    note: str = ""
    restore_row_id: str | None = None


@router.post("/{table}/changes")
async def propose(table: str, body: ChangeIn, principal: Principal = Depends(require("config.change")),
                  session: AsyncSession = Depends(get_session)):
    if body.op not in ("create", "update", "delete", "restore"):
        raise ValidationFailed("Unknown change type.")
    cr = await svc.propose(session, principal, table, body.op, body.values, body.effective_from, body.note,
                           body.restore_row_id, body.key)
    return {"id": cr.id, "status": cr.status, "reference": cr.id[:8].upper(),
            "message": "Change sent for approval. A second bank user must approve it before it takes effect."}


@router.post("/{table}/import")
async def bulk_import(table: str, file: UploadFile = File(...), effective_from: str | None = Form(None),
                      principal: Principal = Depends(require("config.change")), session: AsyncSession = Depends(get_session)):
    if not svc.TABLES.get(table, {}).get("bulk"):
        raise ValidationFailed("This table does not support bulk import.")
    text = (await file.read()).decode("utf-8-sig")
    reader = csv.DictReader(io.StringIO(text))
    eff = datetime.fromisoformat(effective_from) if effective_from else None
    ok, errors = 0, []
    for i, row in enumerate(reader, start=2):
        try:
            existing = {r.config_key for r in await svc.current_rows(session, table)}
            key = row.get(svc.TABLES[table]["key"], "").strip()
            await svc.propose(session, principal, table, "update" if key in existing else "create", row, eff, f"Bulk import line {i}")
            ok += 1
        except Exception as e:  # noqa: BLE001
            errors.append({"line": i, "message": getattr(e, "message", str(e))})
    return {"proposed": ok, "errors": errors[:100],
            "message": f"{ok} change(s) sent for approval." + (f" {len(errors)} line(s) had problems." if errors else "")}
