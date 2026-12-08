"""My settings (spec 12.5): profile, verification codes, subscriptions, file vault, API clients, devices."""
from __future__ import annotations

import secrets
from datetime import timedelta

from fastapi import APIRouter, Depends, File, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session, utcnow
from app.core.errors import Conflict, Forbidden, NotFound, ValidationFailed
from app.core.security import encrypt, hash_password, random_secret, sha256_hex
from app.platform import audit, catalog, storage
from app.platform.deps import current_principal, require
from app.platform.entitlements import Principal
from app.platform.models import (AlertDefinition, AlertSubscription, ApiClient, AuthToken, MfaDevice, StoredFile, User, UserSession)
from app.platform.notifications import send_email, send_sms

router = APIRouter(prefix="/api/settings", tags=["my settings"])
PROFILE_FIELDS = ["first_name", "last_name", "phone_ext", "sms_opt_in", "email", "phone", "report_password"]
VAULT_QUOTA = 200 * 1024 * 1024


def profile_dict(u: User) -> dict:
    meta = u.field_meta_json or {}
    return {"login_id": u.login_id, "first_name": u.first_name, "last_name": u.last_name, "email": u.email, "phone": u.phone or "",
            "phone_ext": u.phone_ext or "", "sms_opt_in": u.sms_opt_in, "has_report_password": bool(u.report_password_enc),
            "last_modified": {f: meta.get(f) for f in PROFILE_FIELDS}, "pending": (u.preferences_json or {}).get("pending_verification", {}),
            "version": u.version}


@router.get("/profile")
async def get_profile(principal: Principal = Depends(current_principal)):
    return profile_dict(principal.user)


class ProfileIn(BaseModel):
    first_name: str = Field(min_length=1, max_length=80)
    last_name: str = Field(min_length=1, max_length=80)
    email: EmailStr
    phone: str = Field("", max_length=40)
    phone_ext: str = Field("", max_length=10)
    sms_opt_in: bool = False
    report_password: str | None = None


@router.put("/profile")
async def save_profile(body: ProfileIn, principal: Principal = Depends(current_principal), session: AsyncSession = Depends(get_session)):
    u = await session.get(User, principal.id)
    now = utcnow().isoformat()
    meta = dict(u.field_meta_json or {})
    prefs = dict(u.preferences_json or {})
    pending = dict(prefs.get("pending_verification", {}))
    changed = []
    for f in ("first_name", "last_name", "phone_ext", "sms_opt_in"):
        v = getattr(body, f)
        if (getattr(u, f) or ("" if f != "sms_opt_in" else False)) != v:
            setattr(u, f, v)
            meta[f] = now
            changed.append(f)
    needs = []
    if body.email != u.email:
        code = f"{secrets.randbelow(1_000_000):06d}"
        session.add(AuthToken(user_id=u.id, purpose="verify_email", token_hash=sha256_hex(code), payload_json={"value": body.email},
                              expires_at=utcnow() + timedelta(minutes=15)))
        await send_email(session, body.email, "Confirm your new email address", f"Your TreasuryHub verification code is {code}. It expires in 15 minutes.", u.id)
        pending["email"] = body.email
        needs.append("email")
    if (body.phone or "") != (u.phone or ""):
        if body.phone:
            code = f"{secrets.randbelow(1_000_000):06d}"
            session.add(AuthToken(user_id=u.id, purpose="verify_phone", token_hash=sha256_hex(code), payload_json={"value": body.phone},
                                  expires_at=utcnow() + timedelta(minutes=15)))
            await send_sms(session, body.phone, f"TreasuryHub code: {code}", u.id)
            pending["phone"] = body.phone
            needs.append("phone")
        else:
            u.phone = None
            meta["phone"] = now
            changed.append("phone")
    if body.report_password:
        if len(body.report_password) < 8:
            raise ValidationFailed("The report password needs at least 8 characters.",
                                   field_errors=[{"field": "report_password", "message": "At least 8 characters."}])
        u.report_password_enc = encrypt(body.report_password)
        meta["report_password"] = now
        changed.append("report_password")
    prefs["pending_verification"] = pending
    u.field_meta_json = meta
    u.preferences_json = prefs
    await audit.record(session, "settings.profile", entity_type="user", entity_id=u.id, summary="Updated my profile",
                       after={"changed": changed, "verification_sent": needs})
    msg = "Profile saved." + (f" We sent a code to confirm your new {' and '.join(needs)}." if needs else "")
    return {**profile_dict(u), "needs_verification": needs, "message": msg}


class VerifyIn(BaseModel):
    field: str
    code: str


@router.post("/profile/verify")
async def verify(body: VerifyIn, principal: Principal = Depends(current_principal), session: AsyncSession = Depends(get_session)):
    if body.field not in ("email", "phone"):
        raise ValidationFailed("Unknown field.")
    u = await session.get(User, principal.id)
    tok = (await session.execute(select(AuthToken).where(AuthToken.user_id == u.id, AuthToken.purpose == f"verify_{body.field}",
                                                         AuthToken.token_hash == sha256_hex(body.code.strip()), AuthToken.used_at.is_(None),
                                                         AuthToken.expires_at > utcnow()))).scalars().first()
    if tok is None:
        raise ValidationFailed("That code is not right or has expired.", field_errors=[{"field": "code", "message": "Check the code."}])
    tok.used_at = utcnow()
    before = getattr(u, body.field)
    setattr(u, body.field, tok.payload_json["value"])
    meta = dict(u.field_meta_json or {})
    meta[body.field] = utcnow().isoformat()
    u.field_meta_json = meta
    prefs = dict(u.preferences_json or {})
    pend = dict(prefs.get("pending_verification", {}))
    pend.pop(body.field, None)
    prefs["pending_verification"] = pend
    u.preferences_json = prefs
    await audit.record(session, f"settings.verify_{body.field}", entity_type="user", entity_id=u.id, before={body.field: before},
                       after={body.field: tok.payload_json["value"]}, summary=f"Confirmed new {body.field}")
    return {**profile_dict(u), "message": f"Your {body.field} is confirmed."}


class PrefsIn(BaseModel):
    preferences: dict


@router.put("/preferences")
async def save_prefs(body: PrefsIn, principal: Principal = Depends(current_principal), session: AsyncSession = Depends(get_session)):
    u = await session.get(User, principal.id)
    allowed = {"dashboard_layout", "landing_page", "density", "favourites", "hidden_widgets", "debits_red"}
    prefs = dict(u.preferences_json or {})
    for k, v in body.preferences.items():
        if k in allowed:
            prefs[k] = v
    u.preferences_json = prefs
    return {"preferences": {k: prefs.get(k) for k in allowed}}


# ---------------------------------------------------------------- subscriptions
@router.get("/subscriptions")
async def subscriptions(principal: Principal = Depends(current_principal), session: AsyncSession = Depends(get_session)):
    defs = (await session.execute(select(AlertDefinition).where(AlertDefinition.enabled.is_(True), AlertDefinition.realm == principal.realm)
                                  .order_by(AlertDefinition.name))).scalars().all()
    subs = (await session.execute(select(AlertSubscription).where(AlertSubscription.user_id == principal.id))).scalars().all()
    accounts = []
    if principal.realm == "client":
        from app.modules.reporting.service import entitled_accounts
        accounts = [{"id": a.id, "label": f"{a.nickname} {a.account_mask}"} for a in await entitled_accounts(session, principal)] \
            if principal.has("reporting.balance.view") else []
    return {"definitions": [{"code": d.code, "name": d.name, "channels": d.allowed_channels, "supports_threshold": d.supports_threshold,
                             "account_scoped": d.code.startswith("balance_")} for d in defs],
            "subscriptions": [{"id": s.id, "alert_code": s.alert_code, "channels": s.channels, "account_id": s.account_id,
                               "threshold_minor": s.threshold_minor} for s in subs],
            "accounts": accounts, "sms_ready": bool(principal.user.phone and principal.user.sms_opt_in)}


class SubIn(BaseModel):
    alert_code: str
    channels: list[str] = ["in_app"]
    account_id: str | None = None
    threshold_minor: int | None = None


@router.post("/subscriptions")
async def subscribe(body: SubIn, principal: Principal = Depends(current_principal), session: AsyncSession = Depends(get_session)):
    d = (await session.execute(select(AlertDefinition).where(AlertDefinition.code == body.alert_code))).scalars().first()
    if d is None or d.realm != principal.realm:
        raise ValidationFailed("Unknown alert.")
    bad = [c for c in body.channels if c not in d.allowed_channels]
    if bad:
        raise ValidationFailed(f"{d.name} cannot be sent by {', '.join(bad)}.")
    if "sms" in body.channels and not (principal.user.phone and principal.user.sms_opt_in):
        raise ValidationFailed("Add and confirm a phone number, and turn on text messages in My profile, to get SMS alerts.")
    if body.alert_code.startswith("balance_"):
        if not body.account_id or body.threshold_minor is None:
            raise ValidationFailed("Choose an account and a threshold.", field_errors=[{"field": "threshold_minor", "message": "Required."}])
        from app.modules.reporting.service import resolve_accounts
        await resolve_accounts(session, principal, [body.account_id], None)
    s = AlertSubscription(user_id=principal.id, alert_code=body.alert_code, channels=body.channels or ["in_app"], account_id=body.account_id,
                          threshold_minor=body.threshold_minor)
    session.add(s)
    await session.flush()
    await audit.record(session, "settings.subscribe", entity_type="alert_subscription", entity_id=s.id, company_id=principal.company_id,
                       summary=f"Subscribed to {d.name}", after={"channels": s.channels, "threshold_minor": s.threshold_minor})
    return {"id": s.id, "message": f"Subscribed to {d.name}."}


@router.delete("/subscriptions/{sid}")
async def unsubscribe(sid: str, principal: Principal = Depends(current_principal), session: AsyncSession = Depends(get_session)):
    s = await session.get(AlertSubscription, sid)
    if s is None or s.user_id != principal.id:
        raise NotFound("Subscription not found.")
    await session.delete(s)
    await audit.record(session, "settings.unsubscribe", entity_type="alert_subscription", entity_id=sid, summary=f"Unsubscribed from {s.alert_code}")
    return {"ok": True}


# ---------------------------------------------------------------- vault
@router.get("/vault")
async def vault(principal: Principal = Depends(current_principal), session: AsyncSession = Depends(get_session)):
    rows = (await session.execute(select(StoredFile).where(StoredFile.vault_user_id == principal.id, StoredFile.in_vault.is_(True),
                                                           StoredFile.purged_at.is_(None)).order_by(StoredFile.created_at.desc()).limit(500))).scalars().all()
    used = sum(f.size for f in rows)
    return {"files": [storage.serialize_file(f) for f in rows], "used": used, "quota": VAULT_QUOTA}


VAULT_MAX_FILE = 25 * 1024 * 1024
VAULT_BLOCKED = {"exe", "bat", "cmd", "com", "scr", "msi", "dll", "js", "vbs", "ps1", "jar", "sh", "apk"}


@router.post("/vault")
async def vault_upload(file: UploadFile = File(...), principal: Principal = Depends(current_principal),
                       session: AsyncSession = Depends(get_session)):
    """Put a file of your own in your vault. Scanned for threats, limited by size, type and your space."""
    name = (file.filename or "").replace("\\", "/").split("/")[-1].strip()[:200]
    if not name:
        raise ValidationFailed("The file needs a name.")
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    if ext in VAULT_BLOCKED:
        raise ValidationFailed(f"Files of type .{ext} cannot be stored in the vault.")
    data = await file.read()
    if not data:
        raise ValidationFailed("That file is empty.")
    if len(data) > VAULT_MAX_FILE:
        raise ValidationFailed("Files must be 25 MB or smaller.")
    used = (await session.execute(select(func.coalesce(func.sum(StoredFile.size), 0)).where(
        StoredFile.vault_user_id == principal.id, StoredFile.in_vault.is_(True), StoredFile.purged_at.is_(None)))).scalar_one()
    if used + len(data) > VAULT_QUOTA:
        raise ValidationFailed("There is not enough space left in your vault. Delete some files first.")
    status, detail = storage.scan(data)
    if status != "clean":
        await audit.record(session, "vault.upload_blocked", summary=f"Blocked {name} from the file vault: {detail}", outcome="failure")
        await session.commit()  # keep the audit entry; the error below would roll it back
        raise ValidationFailed(f"The file was blocked. {detail}")
    f = await storage.store_bytes(session, data, name, owner_scope=f"user:{principal.id}", company_id=principal.company_id, kind="upload",
                                  vault_user_id=principal.id)
    await audit.record(session, "vault.upload", entity_type="stored_file", entity_id=f.id, company_id=principal.company_id,
                       summary=f"Uploaded {name} to the file vault ({len(data)} bytes)")
    return storage.serialize_file(f)


@router.get("/vault/{fid}")
async def vault_download(fid: str, principal: Principal = Depends(current_principal), session: AsyncSession = Depends(get_session)):
    f = await session.get(StoredFile, fid)
    if f is None or f.vault_user_id != principal.id:
        raise NotFound("File not found.")
    data = storage.read_file(f)
    await audit.record(session, "file.download", entity_type="stored_file", entity_id=f.id, company_id=f.company_id,
                       summary=f"Downloaded {f.original_name} from file vault")
    await session.commit()
    return Response(data, media_type=f.mime or "application/octet-stream", headers={"Content-Disposition": f'attachment; filename="{f.original_name}"'})


@router.delete("/vault/{fid}")
async def vault_delete(fid: str, principal: Principal = Depends(current_principal), session: AsyncSession = Depends(get_session)):
    f = await session.get(StoredFile, fid)
    if f is None or f.vault_user_id != principal.id:
        raise NotFound("File not found.")
    f.in_vault = False
    await audit.record(session, "vault.remove", entity_type="stored_file", entity_id=f.id, summary=f"Removed {f.original_name} from file vault")
    return {"ok": True}


# ---------------------------------------------------------------- API clients
def client_dict(c: ApiClient) -> dict:
    return {"id": c.id, "name": c.name, "client_id": c.client_id, "scopes": c.scopes, "status": c.status, "last_used_at": c.last_used_at,
            "rotated_at": c.rotated_at, "created_at": c.created_at}


API_SCOPES = ["sft.file.send", "sft.file.receive", "sft.file.view", "reporting.balance.view", "reporting.transaction.view", "reporting.report.run",
              "ip.file.upload", "ip.file.view", "ip.ack.view", "mapping.profile.view", "mapping.profile.edit", "settings.sdk.manage"]


@router.get("/api-clients")
async def api_clients(principal: Principal = Depends(require("settings.api.manage")), session: AsyncSession = Depends(get_session)):
    rows = (await session.execute(select(ApiClient).where(ApiClient.user_id == principal.id).order_by(ApiClient.created_at))).scalars().all()
    return {"clients": [client_dict(c) for c in rows],
            "scopes": [{"code": s, "label": catalog.describe(s)} for s in API_SCOPES if s in principal.permissions]}


class ApiClientIn(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    scopes: list[str]


@router.post("/api-clients")
async def create_client(body: ApiClientIn, principal: Principal = Depends(require("settings.api.manage")), session: AsyncSession = Depends(get_session)):
    bad = [s for s in body.scopes if s not in API_SCOPES or s not in principal.permissions]
    if bad or not body.scopes:
        raise ValidationFailed("Choose scopes from your own permissions.", field_errors=[{"field": "scopes", "message": "Not allowed: " + ", ".join(bad)}])
    secret = random_secret(32)
    c = ApiClient(user_id=principal.id, company_id=principal.company_id, name=body.name, client_id="th_" + random_secret(12),
                  secret_hash=hash_password(secret), scopes=body.scopes)
    session.add(c)
    await session.flush()
    await audit.record(session, "api.client.create", entity_type="api_client", entity_id=c.id, company_id=principal.company_id,
                       summary=f"Created API client {c.name}", after={"scopes": c.scopes})
    return {**client_dict(c), "client_secret": secret, "message": "Copy the secret now. It will not be shown again."}


@router.post("/api-clients/{cid}/rotate")
async def rotate_client(cid: str, principal: Principal = Depends(require("settings.api.manage")), session: AsyncSession = Depends(get_session)):
    c = await session.get(ApiClient, cid)
    if c is None or c.user_id != principal.id or c.status != "active":
        raise NotFound("API client not found.")
    secret = random_secret(32)
    c.secret_hash = hash_password(secret)
    c.rotated_at = utcnow()
    await audit.record(session, "api.client.rotate", entity_type="api_client", entity_id=c.id, company_id=c.company_id, summary=f"Rotated secret for {c.name}")
    return {**client_dict(c), "client_secret": secret, "message": "New secret created. The old one no longer works."}


@router.post("/api-clients/{cid}/revoke")
async def revoke_client(cid: str, principal: Principal = Depends(require("settings.api.manage")), session: AsyncSession = Depends(get_session)):
    c = await session.get(ApiClient, cid)
    if c is None or c.user_id != principal.id:
        raise NotFound("API client not found.")
    c.status = "revoked"
    await audit.record(session, "api.client.revoke", entity_type="api_client", entity_id=c.id, company_id=c.company_id, summary=f"Revoked {c.name}")
    return {"ok": True}


# ---------------------------------------------------------------- devices and sessions
@router.get("/devices")
async def devices(principal: Principal = Depends(current_principal), session: AsyncSession = Depends(get_session)):
    sess = (await session.execute(select(UserSession).where(UserSession.user_id == principal.id, UserSession.revoked_at.is_(None))
                                  .order_by(UserSession.last_seen_at.desc()))).scalars().all()
    mfa = (await session.execute(select(MfaDevice).where(MfaDevice.user_id == principal.id))).scalars().all()
    return {"sessions": [{"id": s.id, "current": s.id == principal.session_id, "last_seen_at": s.last_seen_at, "created_at": s.created_at,
                          "device": s.device, "ip": s.ip} for s in sess],
            "mfa_devices": [{"id": d.id, "type": d.type, "serial": d.serial, "status": d.status, "last_used_at": d.last_used_at} for d in mfa]}


@router.post("/devices/{sid}/sign-out")
async def sign_out_device(sid: str, principal: Principal = Depends(current_principal), session: AsyncSession = Depends(get_session)):
    s = await session.get(UserSession, sid)
    if s is None or s.user_id != principal.id:
        raise NotFound("Session not found.")
    if s.id == principal.session_id:
        raise Conflict("Use Sign out to end this session.")
    s.revoked_at = utcnow()
    s.revoke_reason = "You signed this device out from My settings."
    await audit.record(session, "settings.device.sign_out", entity_type="user_session", entity_id=s.id, summary="Signed out another device")
    return {"ok": True}
