"""FastAPI dependencies: current principal and `require("perm")`."""
from __future__ import annotations

from datetime import timedelta

import jwt
from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.context import get_ctx
from app.core.db import get_session, utcnow
from app.core.errors import Forbidden, Unauthorized
from app.core.security import read_token
from app.platform.entitlements import Principal, check, resolve_principal
from app.platform.models import ApiClient, User, UserSession


async def current_principal(request: Request, session: AsyncSession = Depends(get_session)) -> Principal:
    cached = getattr(request.state, "principal", None)
    if cached is not None:
        return cached
    auth = request.headers.get("authorization", "")
    if not auth.lower().startswith("bearer "):
        raise Unauthorized("Sign in to continue.", code="not_signed_in")
    try:
        claims = read_token(auth[7:])
    except jwt.ExpiredSignatureError:
        raise Unauthorized("Your session token has expired.", code="token_expired")
    except jwt.PyJWTError:
        raise Unauthorized("Sign in to continue.", code="not_signed_in")
    kind = claims.get("typ")
    s = get_settings()
    ctx = get_ctx()
    if kind == "access":
        sess = await session.get(UserSession, claims.get("sid"))
        if sess is None or sess.revoked_at is not None:
            reason = sess.revoke_reason if sess else "Your session has ended."
            raise Unauthorized(reason or "Your session has ended.", code="session_ended")
        now = utcnow()
        if now - sess.last_seen_at > timedelta(minutes=s.idle_timeout_minutes):
            sess.revoked_at = now
            sess.revoke_reason = "You were signed out after 15 minutes without activity."
            await session.commit()
            raise Unauthorized(sess.revoke_reason, code="session_expired")
        if request.headers.get("x-idle-ping") != "passive" and now - sess.last_seen_at > timedelta(seconds=20):
            sess.last_seen_at = now
        user = await session.get(User, sess.user_id)
        if user is None or user.status != "active":
            raise Unauthorized("Your user is not active.", code="session_ended")
        company_id = sess.active_company_id or user.company_id
        principal = await resolve_principal(session, user, company_id=company_id, session_id=sess.id,
                                            view_as_company_id=sess.view_as_company_id, channel="web")
        ctx.channel = "web"
    elif kind == "api":
        client = await session.get(ApiClient, claims.get("cid"))
        if client is None or client.status != "active":
            raise Unauthorized("API client is not active.", code="api_client_inactive")
        user = await session.get(User, client.user_id)
        if user is None or user.status != "active":
            raise Unauthorized("API client owner is not active.", code="api_client_inactive")
        client.last_used_at = utcnow()
        principal = await resolve_principal(session, user, company_id=client.company_id, session_id=None,
                                            api_scopes=set(client.scopes or []), channel="api")
        ctx.channel = "api"
    else:
        raise Unauthorized("Sign in to continue.", code="not_signed_in")
    ctx.actor_id = principal.user.id
    ctx.actor_realm = principal.user.realm
    ctx.on_behalf_company_id = principal.company_id if principal.view_as else None
    if principal.view_as and request.method not in ("GET", "HEAD", "OPTIONS"):
        path = request.url.path
        if not (path.startswith("/api/auth") or path.startswith("/api/bank/view-as") or "/notifications" in path
                or path.startswith("/api/reporting/run")):
            raise Forbidden("You are viewing this company read-only. Changes are not allowed.", code="view_as_read_only")
    request.state.principal = principal
    return principal


def require(permission: str):
    async def dep(principal: Principal = Depends(current_principal), session: AsyncSession = Depends(get_session)) -> Principal:
        d = await check(session, principal, permission, company_id=principal.company_id)
        if not d.allowed:
            raise Forbidden(d.reason, code="not_entitled", extra={"permission": permission})
        return principal
    return dep


def require_any(*permissions: str):
    async def dep(principal: Principal = Depends(current_principal)) -> Principal:
        if not principal.has_any(list(permissions)):
            from app.platform.catalog import destination_for
            raise Forbidden(f"You do not have access to {destination_for(permissions[0])}. Ask your administrator.",
                            code="not_entitled", extra={"permission": permissions[0]})
        return principal
    return dep


def require_realm(realm: str):
    async def dep(principal: Principal = Depends(current_principal)) -> Principal:
        if principal.realm != realm or principal.view_as and realm == "bank":
            raise Forbidden("This area is not available to you.", code="wrong_realm")
        return principal
    return dep


def require_writable(principal: Principal) -> None:
    if principal.view_as:
        raise Forbidden("You are viewing this company read-only. Changes are not allowed.", code="view_as_read_only")
