"""Authentication and session (spec 5.1): password + TOTP, lockout, single active session,
idle timeout, refresh via httpOnly cookie with CSRF double-submit, recovery, enrollment, view-as."""
from __future__ import annotations

import re
import secrets
from datetime import timedelta

import pyotp
from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.context import get_ctx
from app.core.db import get_session, utcnow
from app.core.errors import AppError, Forbidden, NotFound, Unauthorized, ValidationFailed
from app.core.security import (decrypt, encrypt, hash_password, make_token, read_token, sha256_hex, verify_password)
from app.platform import audit
from app.platform.deps import current_principal, require
from app.platform.entitlements import Principal, navigation, route_permissions
from app.platform.models import AuthToken, Company, MfaDevice, OutboxMessage, User, UserSession
from app.platform.notifications import notify, send_email

router = APIRouter(prefix="/api/auth", tags=["auth"])
REFRESH_COOKIE = "th_refresh"
CSRF_COOKIE = "th_csrf"


class LoginIn(BaseModel):
    login_id: str = Field(min_length=1, max_length=80)
    password: str = Field(min_length=1, max_length=200)


class MfaIn(BaseModel):
    mfa_token: str
    code: str = Field(min_length=6, max_length=8)
    method: str = "totp"  # totp | hardware | sms


class SmsCodeIn(BaseModel):
    mfa_token: str


class ForgotIn(BaseModel):
    login_id: str


class ResetIn(BaseModel):
    token: str
    password: str


class EnrollStartIn(BaseModel):
    token: str


class EnrollCompleteIn(BaseModel):
    token: str
    password: str
    code: str


def password_problems(pw: str) -> list[str]:
    out = []
    if len(pw) < 10:
        out.append("Use at least 10 characters.")
    if not re.search(r"[A-Za-z]", pw) or not re.search(r"\d", pw):
        out.append("Use letters and at least one number.")
    return out


def hardware_totp(serial: str) -> pyotp.TOTP:
    """Hardware tokens are simulated: each serial has a fixed seed, so its codes can be shown at /api/dev/hwtoken/{serial}."""
    import base64
    import hashlib
    seed = base64.b32encode(hashlib.sha256(("th-hw:" + serial + ":" + get_settings().secret_key).encode()).digest()[:20]).decode()
    return pyotp.TOTP(seed, digits=6, interval=60)


async def mfa_methods(session: AsyncSession, user: User) -> list[dict]:
    out = []
    if user.totp_secret_enc:
        out.append({"method": "totp", "label": "Authenticator app"})
    hw = (await session.execute(select(MfaDevice).where(MfaDevice.user_id == user.id, MfaDevice.type == "hardware",
                                                          MfaDevice.status == "active"))).scalars().first()
    if hw and hw.serial:
        out.append({"method": "hardware", "label": f"Hardware token ending {hw.serial[-4:]}"})
    if user.phone and user.sms_opt_in:
        out.append({"method": "sms", "label": f"Text message to the phone ending {re.sub(r'\D', '', user.phone)[-4:]}"})
    return out


def totp_for(user: User) -> pyotp.TOTP | None:
    if not user.totp_secret_enc:
        return None
    return pyotp.TOTP(decrypt(user.totp_secret_enc))


def user_summary(u: User) -> dict:
    return {"id": u.id, "login_id": u.login_id, "first_name": u.first_name, "last_name": u.last_name, "email": u.email,
            "realm": u.realm, "company_id": u.company_id, "preferences": u.preferences_json or {}}


async def _fail(session: AsyncSession, user: User | None, login_id: str, why: str) -> None:
    s = get_settings()
    if user is not None:
        user.failed_attempts = (user.failed_attempts or 0) + 1
        if user.failed_attempts >= s.lockout_attempts:
            user.locked_until = utcnow() + timedelta(minutes=s.lockout_minutes)
            user.failed_attempts = 0
            await audit.record(session, "auth.lockout", entity_type="user", entity_id=user.id, actor_id=user.id, actor_realm=user.realm,
                               company_id=user.company_id, outcome="failure",
                               summary=f"{user.login_id} locked for {s.lockout_minutes} minutes after {s.lockout_attempts} failed sign-ins")
    await audit.record(session, "auth.login_failed", entity_type="user", entity_id=user.id if user else None,
                       actor_id=user.id if user else None, actor_realm=user.realm if user else None,
                       company_id=user.company_id if user else None, outcome="failure", summary=f"Failed sign-in for {login_id}: {why}")
    await session.commit()


@router.post("/login")
async def login(body: LoginIn, request: Request, response: Response, session: AsyncSession = Depends(get_session)):
    s = get_settings()
    user = (await session.execute(select(User).where(User.login_id == body.login_id.strip()))).scalars().first()
    generic = "That user ID or password is not right. Check them and try again."
    if user is not None and user.locked_until and user.locked_until > utcnow():
        mins = max(1, int((user.locked_until - utcnow()).total_seconds() // 60) + 1)
        await audit.record(session, "auth.login_failed", entity_type="user", entity_id=user.id, actor_id=user.id, actor_realm=user.realm,
                           company_id=user.company_id, outcome="failure", summary=f"Sign-in attempt while locked: {user.login_id}")
        await session.commit()
        raise AppError(f"Your user is locked after too many failed attempts. Try again in {mins} minute(s), or reset your password.",
                       code="locked", status=423)
    if user is None or not verify_password(body.password, user.password_hash):
        await _fail(session, user, body.login_id, "wrong password" if user else "unknown user")
        user2 = user
        if user2 is not None and user2.locked_until and user2.locked_until > utcnow():
            raise AppError(f"Your user is now locked for {s.lockout_minutes} minutes after {s.lockout_attempts} failed attempts. "
                           f"You can reset your password to unlock it.", code="locked", status=423)
        raise Unauthorized(generic, code="bad_credentials")
    if user.status != "active":
        raise Forbidden("Your user is not active. Ask your administrator.", code="user_inactive")
    if user.company_id:
        comp = await session.get(Company, user.company_id)
        if comp and comp.status != "active":
            raise Forbidden("Your company is not active yet. Ask your relationship manager.", code="company_inactive")
    if not s.mfa_required:
        # password-only sign-in (MFA_REQUIRED=false): for demo environments only; audited like any sign-in
        out = await _complete_login(session, user, request, response)
        return {**out, "mfa_required": False}
    methods = await mfa_methods(session, user)
    if not methods:
        raise Forbidden("Your user has no second factor set up. Ask your administrator to reset your MFA.", code="mfa_missing")
    token = make_token({"typ": "mfa", "uid": user.id}, 5)
    return {"mfa_required": True, "mfa_token": token, "methods": methods}


def _mfa_user_id(mfa_token: str) -> str:
    try:
        claims = read_token(mfa_token)
    except Exception:  # noqa: BLE001
        raise Unauthorized("Your sign-in took too long. Start again.", code="mfa_expired")
    if claims.get("typ") != "mfa":
        raise Unauthorized("Start the sign-in again.", code="mfa_expired")
    return claims["uid"]


@router.post("/mfa/sms")
async def mfa_send_sms(body: SmsCodeIn, session: AsyncSession = Depends(get_session)):
    """Send a one-time sign-in code by text message (simulated: it lands in the outbox, see /dev/mail)."""
    user = await session.get(User, _mfa_user_id(body.mfa_token))
    if user is None or user.status != "active" or not (user.phone and user.sms_opt_in):
        raise ValidationFailed("Text message codes are not set up for your user.")
    from app.platform.notifications import send_sms
    code = f"{secrets.randbelow(1_000_000):06d}"
    session.add(AuthToken(user_id=user.id, purpose="sms_mfa", token_hash=sha256_hex(code), expires_at=utcnow() + timedelta(minutes=5)))
    await send_sms(session, user.phone, f"Your TreasuryHub sign-in code is {code}. It expires in 5 minutes.", user_id=user.id)
    await audit.record(session, "auth.mfa_sms_sent", entity_type="user", entity_id=user.id, actor_id=user.id, actor_realm=user.realm,
                       company_id=user.company_id, summary="Sign-in code sent by text message")
    return {"sent": True}


async def _verify_second_factor(session: AsyncSession, user: User, method: str, code: str) -> bool:
    code = code.strip()
    if method == "hardware":
        hw = (await session.execute(select(MfaDevice).where(MfaDevice.user_id == user.id, MfaDevice.type == "hardware",
                                                              MfaDevice.status == "active"))).scalars().first()
        return bool(hw and hw.serial and hardware_totp(hw.serial).verify(code, valid_window=1))
    if method == "sms":
        row = (await session.execute(select(AuthToken).where(AuthToken.user_id == user.id, AuthToken.purpose == "sms_mfa",
                                                             AuthToken.token_hash == sha256_hex(code), AuthToken.used_at.is_(None),
                                                             AuthToken.expires_at > utcnow()))).scalars().first()
        if row:
            row.used_at = utcnow()
        return row is not None
    totp = totp_for(user)
    return bool(totp and totp.verify(code, valid_window=1))


def _set_cookies(response: Response, refresh: str, csrf: str) -> None:
    s = get_settings()
    secure = s.env == "prod"
    response.set_cookie(REFRESH_COOKIE, refresh, httponly=True, secure=secure, samesite="strict", path="/api/auth",
                        max_age=s.refresh_token_hours * 3600)
    response.set_cookie(CSRF_COOKIE, csrf, httponly=False, secure=secure, samesite="strict", path="/",
                        max_age=s.refresh_token_hours * 3600)


async def _issue(session: AsyncSession, user: User, request: Request, response: Response, *, previous_ended: bool) -> dict:
    s = get_settings()
    refresh = secrets.token_urlsafe(32)
    csrf = secrets.token_urlsafe(16)
    sess = UserSession(user_id=user.id, refresh_hash=sha256_hex(refresh), csrf_token=csrf, last_seen_at=utcnow(),
                       device=(request.headers.get("user-agent") or "")[:300], ip=request.client.host if request.client else None)
    session.add(sess)
    await session.flush()
    _set_cookies(response, f"{sess.id}.{refresh}", csrf)
    access = make_token({"typ": "access", "sid": sess.id, "uid": user.id}, s.access_token_minutes)
    landing = (user.preferences_json or {}).get("landing_page", "history")
    return {"access_token": access, "expires_in": s.access_token_minutes * 60, "csrf_token": csrf, "user": user_summary(user),
            "previous_session_ended": previous_ended, "landing": "/dashboard" if landing == "dashboard" else "/history",
            "idle_timeout_seconds": s.idle_timeout_minutes * 60}


@router.post("/mfa")
async def mfa(body: MfaIn, request: Request, response: Response, session: AsyncSession = Depends(get_session)):
    try:
        claims = read_token(body.mfa_token)
    except Exception:  # noqa: BLE001
        raise Unauthorized("Your sign-in took too long. Start again.", code="mfa_expired")
    if claims.get("typ") != "mfa":
        raise Unauthorized("Start the sign-in again.", code="mfa_expired")
    user = await session.get(User, claims["uid"])
    if user is None or user.status != "active":
        raise Unauthorized("Start the sign-in again.", code="mfa_expired")
    if not await _verify_second_factor(session, user, body.method, body.code):
        await _fail(session, user, user.login_id, f"wrong MFA code ({body.method})")
        hint = {"hardware": "your hardware token", "sms": "the text message"}.get(body.method, "your authenticator app")
        raise Unauthorized(f"That code is not right. Check {hint} and try again.", code="bad_mfa")
    return await _complete_login(session, user, request, response)


async def _complete_login(session: AsyncSession, user: User, request: Request, response: Response) -> dict:
    """Start the session once the user has proved who they are (password and, when required, a second factor)."""
    ctx = get_ctx()
    ctx.actor_id, ctx.actor_realm = user.id, user.realm
    # single active session: end the others
    others = (await session.execute(select(UserSession).where(UserSession.user_id == user.id, UserSession.revoked_at.is_(None)))).scalars().all()
    for o in others:
        o.revoked_at = utcnow()
        o.revoke_reason = "You signed in somewhere else, so this session ended."
    user.failed_attempts = 0
    user.locked_until = None
    user.last_login_at = utcnow()
    dev = (await session.execute(select(MfaDevice).where(MfaDevice.user_id == user.id, MfaDevice.status == "active"))).scalars().first()
    if dev:
        dev.last_used_at = utcnow()
    out = await _issue(session, user, request, response, previous_ended=bool(others))
    await audit.record(session, "auth.login", entity_type="user", entity_id=user.id, company_id=user.company_id,
                       summary=f"Signed in{' (previous session ended)' if others else ''}")
    if others:
        await notify(session, user.id, "message", "Previous session ended",
                     "You signed in again, so your earlier session was signed out.")
    return out


@router.post("/refresh")
async def refresh(request: Request, response: Response, session: AsyncSession = Depends(get_session)):
    raw = request.cookies.get(REFRESH_COOKIE, "")
    sid, _, tok = raw.partition(".")
    sess = await session.get(UserSession, sid) if sid else None
    if sess is None or sess.revoked_at is not None or sess.refresh_hash != sha256_hex(tok):
        raise Unauthorized((sess.revoke_reason if sess and sess.revoked_at else None) or "Sign in to continue.", code="session_ended")
    if request.headers.get("x-csrf-token") != sess.csrf_token:
        raise Forbidden("The request could not be verified. Reload the page.", code="csrf")
    s = get_settings()
    if utcnow() - sess.last_seen_at > timedelta(minutes=s.idle_timeout_minutes):
        sess.revoked_at = utcnow()
        sess.revoke_reason = "You were signed out after 15 minutes without activity."
        await session.commit()
        raise Unauthorized(sess.revoke_reason, code="session_expired")
    new_refresh = secrets.token_urlsafe(32)
    sess.refresh_hash = sha256_hex(new_refresh)
    _set_cookies(response, f"{sess.id}.{new_refresh}", sess.csrf_token)
    user = await session.get(User, sess.user_id)
    return {"access_token": make_token({"typ": "access", "sid": sess.id, "uid": sess.user_id}, s.access_token_minutes),
            "expires_in": s.access_token_minutes * 60, "csrf_token": sess.csrf_token, "user": user_summary(user)}


@router.post("/logout")
async def logout(response: Response, principal: Principal = Depends(current_principal), session: AsyncSession = Depends(get_session)):
    sess = await session.get(UserSession, principal.session_id) if principal.session_id else None
    if sess:
        sess.revoked_at = utcnow()
        sess.revoke_reason = "You signed out."
    await audit.record(session, "auth.logout", entity_type="user", entity_id=principal.id, company_id=principal.company_id, summary="Signed out")
    response.delete_cookie(REFRESH_COOKIE, path="/api/auth")
    response.delete_cookie(CSRF_COOKIE, path="/")
    return {"ok": True}


@router.post("/ping")
async def ping(principal: Principal = Depends(current_principal), session: AsyncSession = Depends(get_session)):
    sess = await session.get(UserSession, principal.session_id)
    if sess:
        sess.last_seen_at = utcnow()
    return {"ok": True, "idle_timeout_seconds": get_settings().idle_timeout_minutes * 60}


@router.post("/forgot")
async def forgot(body: ForgotIn, session: AsyncSession = Depends(get_session)):
    user = (await session.execute(select(User).where(User.login_id == body.login_id.strip()))).scalars().first()
    if user and user.status == "active":
        token = secrets.token_urlsafe(24)
        session.add(AuthToken(user_id=user.id, purpose="reset", token_hash=sha256_hex(token), expires_at=utcnow() + timedelta(hours=1)))
        link = f"{get_settings().frontend_origin}/reset-password?token={token}"
        await send_email(session, user.email, "Reset your TreasuryHub password",
                         f"Hello {user.first_name},\n\nUse this link within one hour to set a new password:\n{link}\n\n"
                         f"If you did not ask for this, you can ignore this email.", user.id)
        await audit.record(session, "auth.reset_requested", entity_type="user", entity_id=user.id, actor_id=user.id,
                           actor_realm=user.realm, company_id=user.company_id, summary="Password reset requested")
    return {"ok": True, "message": "If that user ID exists, we sent a reset link to the email on file."}


async def _consume(session: AsyncSession, token: str, purpose: str, consume: bool = True) -> AuthToken:
    row = (await session.execute(select(AuthToken).where(AuthToken.token_hash == sha256_hex(token), AuthToken.purpose == purpose))).scalars().first()
    if row is None or row.used_at is not None or row.expires_at < utcnow():
        raise ValidationFailed("That link has expired or was already used. Ask for a new one.", code="token_invalid")
    if consume:
        row.used_at = utcnow()
    return row


@router.post("/reset")
async def reset(body: ResetIn, session: AsyncSession = Depends(get_session)):
    probs = password_problems(body.password)
    if probs:
        raise ValidationFailed("Choose a stronger password.", field_errors=[{"field": "password", "message": " ".join(probs)}])
    tok = await _consume(session, body.token, "reset")
    user = await session.get(User, tok.user_id)
    user.password_hash = hash_password(body.password)
    user.locked_until = None
    user.failed_attempts = 0
    for o in (await session.execute(select(UserSession).where(UserSession.user_id == user.id, UserSession.revoked_at.is_(None)))).scalars():
        o.revoked_at = utcnow()
        o.revoke_reason = "Your password was changed. Sign in again."
    await audit.record(session, "auth.password_reset", entity_type="user", entity_id=user.id, actor_id=user.id, actor_realm=user.realm,
                       company_id=user.company_id, summary="Password reset and user unlocked")
    return {"ok": True, "message": "Password changed. Sign in with your new password."}


@router.post("/enroll/start")
async def enroll_start(body: EnrollStartIn, session: AsyncSession = Depends(get_session)):
    tok = await _consume(session, body.token, "enroll", consume=False)
    user = await session.get(User, tok.user_id)
    secret = tok.payload_json.get("totp_secret")
    if not secret:
        secret = pyotp.random_base32()
        tok.payload_json = {**tok.payload_json, "totp_secret": secret}
    uri = pyotp.TOTP(secret).provisioning_uri(name=user.login_id, issuer_name="TreasuryHub")
    return {"login_id": user.login_id, "first_name": user.first_name, "totp_secret": secret, "otpauth_uri": uri}


@router.post("/enroll/complete")
async def enroll_complete(body: EnrollCompleteIn, session: AsyncSession = Depends(get_session)):
    probs = password_problems(body.password)
    if probs:
        raise ValidationFailed("Choose a stronger password.", field_errors=[{"field": "password", "message": " ".join(probs)}])
    tok = await _consume(session, body.token, "enroll", consume=False)
    secret = tok.payload_json.get("totp_secret")
    if not secret or not pyotp.TOTP(secret).verify(body.code.strip(), valid_window=1):
        raise ValidationFailed("That code is not right. Check your authenticator app and try again.",
                               field_errors=[{"field": "code", "message": "Code does not match."}])
    tok.used_at = utcnow()
    user = await session.get(User, tok.user_id)
    user.password_hash = hash_password(body.password)
    user.totp_secret_enc = encrypt(secret)
    if user.status == "invited":
        user.status = "active"
    session.add(MfaDevice(user_id=user.id, type="totp", status="active", assigned_at=utcnow()))
    await audit.record(session, "auth.enrolled", entity_type="user", entity_id=user.id, actor_id=user.id, actor_realm=user.realm,
                       company_id=user.company_id, summary=f"{user.login_id} set a password and enrolled an authenticator")
    return {"ok": True, "message": "You are set up. Sign in with your user ID, password and a code from your app."}


async def create_enrollment(session: AsyncSession, user: User) -> str:
    token = secrets.token_urlsafe(24)
    session.add(AuthToken(user_id=user.id, purpose="enroll", token_hash=sha256_hex(token), expires_at=utcnow() + timedelta(days=7)))
    link = f"{get_settings().frontend_origin}/enroll?token={token}"
    await send_email(session, user.email, "You are invited to TreasuryHub",
                     f"Hello {user.first_name},\n\nYour user ID is {user.login_id}. Use this link within 7 days to set your password "
                     f"and set up your authenticator app:\n{link}\n", user.id)
    return token


# ---------------------------------------------------------------- /me
me_router = APIRouter(prefix="/api/me", tags=["me"])


@me_router.get("")
async def me(principal: Principal = Depends(current_principal), session: AsyncSession = Depends(get_session)):
    return await entitlements(principal, session)


@me_router.get("/entitlements")
async def entitlements(principal: Principal = Depends(current_principal), session: AsyncSession = Depends(get_session)):
    from app.modules.bank_config.service import maintenance_banners
    comp = await session.get(Company, principal.company_id) if principal.company_id else None
    companies = []
    u = principal.user
    if u.realm == "client":
        ids = [u.company_id, *(u.extra_company_ids or [])]
        for cid in ids:
            c = await session.get(Company, cid)
            if c:
                companies.append({"id": c.id, "name": c.display_name, "code": c.company_code})
    sess = await session.get(UserSession, principal.session_id) if principal.session_id else None
    return {
        "user": user_summary(u), "realm": principal.realm, "permissions": sorted(principal.permissions),
        "nav": navigation(principal), "routes": route_permissions(), "services": sorted(principal.services.keys()),
        "company": {"id": comp.id, "name": comp.display_name, "code": comp.company_code} if comp else None,
        "companies": companies, "view_as": {"company_id": principal.company_id, "reason": sess.view_as_reason} if principal.view_as else None,
        "ai_enabled": get_settings().ai_enabled, "env": get_settings().env,
        "idle_timeout_seconds": get_settings().idle_timeout_minutes * 60,
        "banners": await maintenance_banners(session),
        "bank": await _bank_identity(session),
    }


async def _bank_identity(session: AsyncSession) -> dict:
    from app.platform.models import Bank
    b = (await session.execute(select(Bank).limit(1))).scalars().first()
    return {"name": b.name, "short_name": b.short_name} if b else {"name": "TreasuryHub", "short_name": "TreasuryHub"}


@router.get("/bank")
async def bank_identity(session: AsyncSession = Depends(get_session)):
    """Public: the bank's display name for the sign-in page."""
    return {**await _bank_identity(session), "env": get_settings().env}


class CompanySwitchIn(BaseModel):
    company_id: str


@me_router.post("/company")
async def switch_company(body: CompanySwitchIn, principal: Principal = Depends(current_principal), session: AsyncSession = Depends(get_session)):
    u = principal.user
    if body.company_id not in [u.company_id, *(u.extra_company_ids or [])]:
        raise Forbidden("You do not belong to that company.")
    sess = await session.get(UserSession, principal.session_id)
    sess.active_company_id = body.company_id
    await audit.record(session, "auth.company_switch", entity_type="user", entity_id=u.id, company_id=body.company_id,
                       summary="Switched company")
    return {"ok": True}


# ---------------------------------------------------------------- view as
view_router = APIRouter(prefix="/api/bank/view-as", tags=["bank"])
REASON_CODES = {"support_call": "Client support call", "issue_investigation": "Investigating a reported issue",
                "onboarding": "Onboarding assistance", "audit_review": "Audit review"}


class ViewAsIn(BaseModel):
    company_id: str
    reason_code: str
    note: str = ""


@view_router.get("/reasons")
async def view_reasons():
    return [{"code": k, "label": v} for k, v in REASON_CODES.items()]


@view_router.post("")
async def start_view_as(body: ViewAsIn, principal: Principal = Depends(require("bank.viewas")), session: AsyncSession = Depends(get_session)):
    if body.reason_code not in REASON_CODES:
        raise ValidationFailed("Choose a reason.", field_errors=[{"field": "reason_code", "message": "Required."}])
    comp = await session.get(Company, body.company_id)
    if comp is None:
        raise NotFound("Company not found.")
    sess = await session.get(UserSession, principal.session_id)
    sess.view_as_company_id = comp.id
    sess.view_as_reason = f"{REASON_CODES[body.reason_code]}{': ' + body.note if body.note else ''}"
    await audit.record(session, "bank.view_as.start", entity_type="company", entity_id=comp.id, company_id=comp.id,
                       reason=sess.view_as_reason, summary=f"Started read-only view of {comp.display_name}")
    return {"ok": True}


@view_router.post("/end")
async def end_view_as(principal: Principal = Depends(current_principal), session: AsyncSession = Depends(get_session)):
    sess = await session.get(UserSession, principal.session_id)
    if sess and sess.view_as_company_id:
        cid = sess.view_as_company_id
        sess.view_as_company_id = None
        sess.view_as_reason = None
        await audit.record(session, "bank.view_as.end", entity_type="company", entity_id=cid, company_id=cid, summary="Ended read-only view")
    return {"ok": True}


# ---------------------------------------------------------------- dev helpers
dev_router = APIRouter(prefix="/api/dev", tags=["dev"])


@dev_router.get("/mail")
async def dev_mail(session: AsyncSession = Depends(get_session), to: str | None = None, limit: int = 50):
    if not get_settings().is_dev:
        raise NotFound("Not found.")
    stmt = select(OutboxMessage).order_by(OutboxMessage.created_at.desc()).limit(min(limit, 200))
    if to:
        stmt = stmt.where(OutboxMessage.to_address == to)
    rows = (await session.execute(stmt)).scalars().all()
    return [{"id": m.id, "channel": m.channel, "to": m.to_address, "subject": m.subject, "body": m.body, "created_at": m.created_at} for m in rows]


@dev_router.get("/hwtoken/{serial}")
async def dev_hwtoken(serial: str):
    """Development only: the code a simulated hardware token with this serial shows now."""
    if not get_settings().is_dev:
        raise NotFound("Not found.")
    return {"code": hardware_totp(serial).now()}


@dev_router.get("/totp/{login_id}")
async def dev_totp(login_id: str, session: AsyncSession = Depends(get_session)):
    """Development only: the current TOTP code for a seeded user (so demos and tests can sign in)."""
    if not get_settings().is_dev:
        raise NotFound("Not found.")
    user = (await session.execute(select(User).where(User.login_id == login_id))).scalars().first()
    if user is None or not user.totp_secret_enc:
        raise NotFound("No such user or no authenticator.")
    return {"code": totp_for(user).now()}
