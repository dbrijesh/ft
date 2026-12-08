"""TreasuryHub API entry point."""
from __future__ import annotations

import json
import logging
import time
import uuid
from collections import defaultdict, deque
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.core.config import get_settings
from app.core.context import RequestContext, reset_ctx, set_ctx
from app.core.errors import envelope, install_error_handlers


class JsonFormatter(logging.Formatter):
    def format(self, r: logging.LogRecord) -> str:
        from app.core.context import get_ctx
        d = {"ts": self.formatTime(r), "level": r.levelname, "logger": r.name, "msg": r.getMessage(), "correlation_id": get_ctx().correlation_id}
        if r.exc_info:
            d["exc"] = self.formatException(r.exc_info)[-2000:]
        return json.dumps(d)


def _logging() -> None:
    h = logging.StreamHandler()
    h.setFormatter(JsonFormatter())
    root = logging.getLogger("treasuryhub")
    if not root.handlers:
        root.addHandler(h)
        root.setLevel(logging.INFO)


class RequestContextMiddleware:
    """Pure ASGI: correlation id, client ip, size limit, rate limits, security headers."""

    LIMITED = {"/api/auth/login": "login", "/api/auth/mfa": "login", "/api/sft/send": "upload", "/api/payments/imports": "upload",
               "/api/positive-pay/issues/upload": "upload", "/api/ops/upload": "upload", "/api/oauth/token": "login"}

    def __init__(self, app):
        self.app = app
        self.hits: dict[tuple, deque] = defaultdict(deque)

    def _limited(self, kind: str, ip: str) -> bool:
        s = get_settings()
        if s.env == "test":
            return False
        limit = s.login_rate_limit_per_minute if kind == "login" else s.upload_rate_limit_per_minute
        q = self.hits[(kind, ip)]
        now = time.monotonic()
        while q and now - q[0] > 60:
            q.popleft()
        if len(q) >= limit:
            return True
        q.append(now)
        return False

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = {k.decode().lower(): v.decode() for k, v in scope.get("headers", [])}
        cid = headers.get("x-correlation-id") or str(uuid.uuid4())
        try:
            uuid.UUID(cid)
        except ValueError:
            cid = str(uuid.uuid4())
        ip = (headers.get("x-forwarded-for", "").split(",")[0].strip() or (scope.get("client") or ("?",))[0])
        ctx = RequestContext(correlation_id=cid, ip=ip, user_agent=headers.get("user-agent", "")[:300], channel="web")
        token = set_ctx(ctx)
        s = get_settings()

        async def reply(status: int, body: dict):
            data = json.dumps(body).encode()
            await send({"type": "http.response.start", "status": status,
                        "headers": [(b"content-type", b"application/json"), (b"x-correlation-id", cid.encode())]})
            await send({"type": "http.response.body", "body": data})

        try:
            if int(headers.get("content-length") or 0) > s.max_request_bytes:
                return await reply(413, envelope("too_large", "The request is too large."))
            kind = self.LIMITED.get(scope["path"])
            if kind and scope["method"] == "POST" and self._limited(kind, ip):
                return await reply(429, envelope("rate_limited", "Too many attempts. Wait a minute and try again."))

            async def send_wrapper(msg):
                if msg["type"] == "http.response.start":
                    h = list(msg.get("headers", []))
                    h += [(b"x-correlation-id", cid.encode()), (b"x-content-type-options", b"nosniff"), (b"x-frame-options", b"DENY"),
                          (b"referrer-policy", b"same-origin"),
                          (b"content-security-policy", b"default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
                                                       b"script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; frame-ancestors 'none'")]
                    if s.env == "prod":
                        h.append((b"strict-transport-security", b"max-age=31536000; includeSubDomains"))
                    msg["headers"] = h
                await send(msg)
            await self.app(scope, receive, send_wrapper)
        finally:
            reset_ctx(token)


@asynccontextmanager
async def lifespan(app: FastAPI):
    from app.core.db import create_all, dispose_engine
    from app.platform import scheduler
    import app.jobs as jobs
    s = get_settings()
    _logging()
    s.data_dir.mkdir(parents=True, exist_ok=True)
    await create_all()
    if s.env != "test":
        from app.seed.generator import seed_if_empty
        await seed_if_empty()
        defs = [d for d in jobs.DEFINITIONS if s.run_mockcore or not d["code"].startswith(("mockcore", "mocks"))]
        await scheduler.ensure_definitions(defs)
        if s.run_scheduler:
            scheduler.start()
        if s.run_sftp:
            from app.modules.channels.service import start_sftp
            try:
                await start_sftp()
            except OSError as e:
                logging.getLogger("treasuryhub").warning("SFTP endpoint not started: %s", e)
    yield
    scheduler.stop()
    if s.run_sftp:
        from app.modules.channels.service import stop_sftp
        await stop_sftp()
    await dispose_engine()


def create_app() -> FastAPI:
    s = get_settings()
    app = FastAPI(title="TreasuryHub API", version="1.0.0", docs_url="/api/docs", openapi_url="/api/openapi.json", redoc_url=None,
                  lifespan=lifespan)
    install_error_handlers(app)
    from app.platform.idempotency import IdempotencyMiddleware
    app.add_middleware(IdempotencyMiddleware)
    app.add_middleware(CORSMiddleware, allow_origins=[o.strip() for o in s.frontend_origin.split(",") if o.strip()] + ["http://127.0.0.1:5173"],
                       allow_credentials=True,
                       allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
                       allow_headers=["Authorization", "Content-Type", "X-CSRF-Token", "Idempotency-Key", "X-Correlation-Id", "X-Idle-Ping"],
                       expose_headers=["X-Correlation-Id", "Content-Disposition"])
    app.add_middleware(RequestContextMiddleware)

    from app import jobs as _jobs  # noqa: F401  (registers jobs)
    from app.internal.router import router as internal_router
    from app.modules.admin_company.router import bank as bank_admin, client as client_admin
    from app.modules.ai.router import router as ai_router
    from app.modules.assistant.router import router as assistant_router
    from app.modules.bank_config.router import router as config_router
    from app.modules.home.router import router as home_router
    from app.modules.mapping.router import router as mapping_router
    from app.modules.operations.router import router as ops_router
    from app.modules.channels.router import bank as channels_bank_router, router as channels_router
    from app.modules.payables.router import ops as payables_ops_router, router as payables_router
    from app.modules.payments.router import router as payments_router
    from app.modules.positivepay.router import router as pp_router
    from app.modules.reporting.router import router as reporting_router
    from app.modules.settings.router import router as settings_router
    from app.modules.transition.router import moving as moving_router, router as transition_router, sdk as sdk_router
    from app.modules.transition.switch import router as switch_router
    from app.modules.sft.router import router as sft_router, token_router
    from app.platform.auth import dev_router, me_router, router as auth_router, view_router
    from app.platform.router import router as platform_router
    for r in (auth_router, me_router, view_router, platform_router, home_router, reporting_router, payments_router, sft_router, token_router,
              mapping_router, pp_router, client_admin, bank_admin, ops_router, config_router, settings_router, ai_router, internal_router,
              payables_router, payables_ops_router, channels_router, channels_bank_router, transition_router, moving_router, sdk_router, assistant_router, switch_router):
        app.include_router(r)
    if s.is_dev:
        app.include_router(dev_router)
        from mockcore.app import app as mock_app
        app.mount("/mockcore", mock_app)

    @app.get("/api/health", tags=["platform"])
    async def health():
        return {"ok": True, "env": s.env, "ai_enabled": s.ai_enabled, "build": _frontend_build()}

    _mount_frontend(app)
    return app


def _frontend_build() -> str | None:
    """The entry script of the built UI (its name carries a content hash). Browsers compare it with their own to notice a new build."""
    import re
    from app.core.config import REPO_DIR
    try:
        m = re.search(r'src="/assets/(index-[^"]+\.js)"', (REPO_DIR / "frontend" / "dist" / "index.html").read_text(encoding="utf-8"))
        return m.group(1) if m else None
    except OSError:
        return None


def _mount_frontend(app: FastAPI) -> None:
    """Serve the built React app (frontend/dist) with a fallback to index.html for client-side routes."""
    from fastapi.responses import FileResponse
    from fastapi.staticfiles import StaticFiles
    from app.core.config import REPO_DIR
    dist = REPO_DIR / "frontend" / "dist"
    if not (dist / "index.html").exists():
        return
    app.mount("/assets", StaticFiles(directory=dist / "assets"), name="assets")

    @app.get("/{path:path}", include_in_schema=False)
    async def spa(path: str):
        if path.startswith(("api/", "mockcore")):
            from app.core.errors import NotFound
            raise NotFound("Not found.")
        f = (dist / path).resolve()
        if path and f.is_file() and dist.resolve() in f.parents:
            return FileResponse(f)
        return FileResponse(dist / "index.html", headers={"Cache-Control": "no-cache"})


app = create_app()
