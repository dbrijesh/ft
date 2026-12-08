"""Shared list conventions (spec 5.8): page, page_size, sort, filter[...], CSV export."""
from __future__ import annotations

import csv
import io
from dataclasses import dataclass
from typing import Any, Callable, Iterable

from fastapi import Query, Request
from fastapi.responses import Response
from sqlalchemy import Select, asc, desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from .errors import ValidationFailed

PAGE_SIZES = (10, 20, 50)


@dataclass
class ListParams:
    page: int
    page_size: int
    sort: str | None
    filters: dict[str, str]
    export: str | None


def list_params(request: Request, page: int = Query(1, ge=1), page_size: int = Query(20),
                sort: str | None = None, export: str | None = None) -> ListParams:
    if page_size not in PAGE_SIZES:
        raise ValidationFailed("Page size must be 10, 20 or 50.", field_errors=[{"field": "page_size", "message": "Use 10, 20 or 50."}])
    filters = {}
    for k, v in request.query_params.items():
        if k.startswith("filter[") and k.endswith("]") and v != "":
            filters[k[7:-1]] = v
    return ListParams(page, page_size, sort, filters, export)


def apply_sort(stmt: Select, model, sort: str | None, allowed: Iterable[str], default: str | None = None) -> Select:
    s = sort or default
    if not s:
        return stmt
    direction = desc if s.startswith("-") else asc
    name = s.lstrip("-")
    if name not in allowed:
        raise ValidationFailed(f"Cannot sort by {name}.")
    return stmt.order_by(direction(getattr(model, name)))


async def paginate(session: AsyncSession, stmt: Select, params: ListParams, serialize: Callable[[Any], dict],
                   scalars: bool = True) -> dict:
    total = (await session.execute(select(func.count()).select_from(stmt.order_by(None).subquery()))).scalar_one()
    page_stmt = stmt.limit(params.page_size).offset((params.page - 1) * params.page_size)
    res = await session.execute(page_stmt)
    rows = res.scalars().all() if scalars else res.all()
    return {"items": [serialize(r) for r in rows], "total": total, "page": params.page, "page_size": params.page_size}


async def all_rows(session: AsyncSession, stmt: Select, serialize: Callable[[Any], dict], scalars: bool = True, cap: int = 100_000) -> list[dict]:
    res = await session.execute(stmt.limit(cap))
    rows = res.scalars().all() if scalars else res.all()
    return [serialize(r) for r in rows]


def csv_response(rows: list[dict], filename: str, columns: list[str] | None = None) -> Response:
    buf = io.StringIO()
    cols = columns or (list(rows[0].keys()) if rows else [])
    w = csv.DictWriter(buf, fieldnames=cols, extrasaction="ignore")
    w.writeheader()
    for r in rows:
        w.writerow({k: _flat(r.get(k)) for k in cols})
    return Response(buf.getvalue(), media_type="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="{filename}"'})


def _flat(v):
    if isinstance(v, (dict, list)):
        import json
        return json.dumps(v, default=str)
    return v
