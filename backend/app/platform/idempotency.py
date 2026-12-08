"""Idempotency-Key support for create endpoints (spec 5.7). Replays within 24h return the original response."""
from __future__ import annotations

import base64
import hashlib
from datetime import timedelta

from sqlalchemy import delete, select
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response

from app.core.db import sessionmaker, utcnow
from app.platform.models import IdempotencyRecord


class IdempotencyMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        key = request.headers.get("idempotency-key")
        if request.method != "POST" or not key:
            return await call_next(request)
        auth = request.headers.get("authorization", "")
        scope = hashlib.sha256(auth.encode()).hexdigest()[:16]
        full = f"{scope}:{request.url.path}:{key}"[:200]
        async with sessionmaker()() as s:
            rec = await s.get(IdempotencyRecord, full)
            if rec and rec.created_at > utcnow() - timedelta(hours=24):
                return Response(base64.b64decode(rec.body), status_code=rec.status_code, media_type=rec.media_type,
                                headers={"Idempotent-Replay": "true"})
        response = await call_next(request)
        if 200 <= response.status_code < 300:
            body = b""
            async for chunk in response.body_iterator:
                body += chunk
            async with sessionmaker()() as s:
                await s.execute(delete(IdempotencyRecord).where(IdempotencyRecord.key == full))
                s.add(IdempotencyRecord(key=full, status_code=response.status_code, body=base64.b64encode(body).decode(),
                                        media_type=response.media_type or "application/json"))
                await s.commit()
            headers = {k: v for k, v in response.headers.items() if k.lower() != "content-length"}
            return Response(body, status_code=response.status_code, headers=headers, media_type=response.media_type)
        return response


async def purge_old(session) -> int:
    res = await session.execute(delete(IdempotencyRecord).where(IdempotencyRecord.created_at < utcnow() - timedelta(hours=24)))
    return res.rowcount or 0
