"""Channel endpoints API (spec 10.1). Customers keep their own SSH and PGP public keys and see how to connect;
the bank enables channels per company. Changes are audit-logged."""
from __future__ import annotations

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.errors import NotFound, ValidationFailed
from app.modules.channels.models import KINDS, ChannelEndpoint
from app.modules.channels.service import endpoint_public
from app.platform import audit, pgp
from app.platform.deps import require, require_any
from app.platform.entitlements import Principal
from app.platform.models import Company

router = APIRouter(prefix="/api/channels", tags=["channels"])
bank = APIRouter(prefix="/api/bank/channels", tags=["channels"])


async def _bank_public_key(session: AsyncSession) -> dict:
    from app.modules.bank_config.models import PgpKey
    from app.platform.calendar import current_filter
    k = (await session.execute(select(PgpKey).where(current_filter(PgpKey), PgpKey.owner == "bank", PgpKey.status == "active"))).scalars().first()
    return {"fingerprint": k.fingerprint, "public_key": k.public_key, "expires_at": k.expires_at} if k else {}


@router.get("")
async def my_channels(principal: Principal = Depends(require_any("settings.api.manage", "settings.sdk.manage", "admin.company.view", "ip.file.upload")),
                      session: AsyncSession = Depends(get_session)):
    comp = await session.get(Company, principal.company_id)
    eps = (await session.execute(select(ChannelEndpoint).where(ChannelEndpoint.company_id == principal.company_id)
                                 .order_by(ChannelEndpoint.kind))).scalars().all()
    return {"items": [endpoint_public(e, comp.company_code) for e in eps], "bank_pgp_key": await _bank_public_key(session),
            "plain_ftp": "Plain FTP is not accepted. Use SFTP, or FTP with files encrypted to the bank's PGP key."}


class KeysIn(BaseModel):
    ssh_public_key: str | None = None
    customer_pgp_key: str | None = None
    ip_allowlist: list[str] | None = None


def _check_keys(body: KeysIn) -> list[dict]:
    errs = []
    if body.ssh_public_key:
        import asyncssh
        try:
            asyncssh.import_authorized_keys(body.ssh_public_key)
        except Exception:  # noqa: BLE001
            errs.append({"field": "ssh_public_key", "message": "That is not an SSH public key. Paste one line starting with ssh-ed25519 or ssh-rsa."})
    if body.customer_pgp_key:
        try:
            pgp.fingerprint_of(body.customer_pgp_key)
        except Exception:  # noqa: BLE001
            errs.append({"field": "customer_pgp_key", "message": "That is not a PGP public key block."})
        if "PRIVATE KEY" in body.customer_pgp_key:
            errs.append({"field": "customer_pgp_key", "message": "That is a private key. Paste the public key only, and keep the private key secret."})
    return errs


async def _apply_keys(session: AsyncSession, ep: ChannelEndpoint, body: KeysIn, company_id: str) -> None:
    errs = _check_keys(body)
    if errs:
        raise ValidationFailed("Some fields need attention.", field_errors=errs)
    before = {"has_ssh_key": bool(ep.ssh_public_key), "has_pgp_key": bool(ep.customer_pgp_key), "ip_allowlist": ep.ip_allowlist}
    if body.ssh_public_key is not None:
        ep.ssh_public_key = body.ssh_public_key.strip()
    if body.customer_pgp_key is not None:
        ep.customer_pgp_key = body.customer_pgp_key.strip()
    if body.ip_allowlist is not None:
        ep.ip_allowlist = [x.strip() for x in body.ip_allowlist if x.strip()]
    await audit.record(session, "channel.keys", entity_type="channel_endpoint", entity_id=ep.id, company_id=company_id, before=before,
                       after={"has_ssh_key": bool(ep.ssh_public_key), "has_pgp_key": bool(ep.customer_pgp_key), "ip_allowlist": ep.ip_allowlist},
                       summary=f"Keys or allow-list changed on the {ep.kind} channel")


@router.put("/{eid}/keys")
async def set_keys(eid: str, body: KeysIn, principal: Principal = Depends(require_any("settings.api.manage", "settings.sdk.manage")),
                   session: AsyncSession = Depends(get_session)):
    ep = await session.get(ChannelEndpoint, eid)
    if ep is None or ep.company_id != principal.company_id:
        raise NotFound("That channel does not exist.")
    await _apply_keys(session, ep, body, principal.company_id)
    return {"message": "Saved."}


# ---------------------------------------------------------------- bank side
@bank.get("/{company_id}")
async def company_channels(company_id: str, principal: Principal = Depends(require("bank.company.view")), session: AsyncSession = Depends(get_session)):
    comp = await session.get(Company, company_id)
    if comp is None:
        raise NotFound("Company not found.")
    eps = (await session.execute(select(ChannelEndpoint).where(ChannelEndpoint.company_id == company_id))).scalars().all()
    return {"items": [endpoint_public(e, comp.company_code) for e in eps], "kinds": KINDS}


class EndpointIn(BaseModel):
    kind: str
    name: str = ""
    require_pgp: bool = False
    username: str | None = None
    home_layout: dict[str, str] | None = None
    profile_id: str | None = None
    auto_submit: bool = False
    submit_as: str | None = None


@bank.post("/{company_id}")
async def add_endpoint(company_id: str, body: EndpointIn, principal: Principal = Depends(require("bank.company.edit")),
                       session: AsyncSession = Depends(get_session)):
    comp = await session.get(Company, company_id)
    if comp is None:
        raise NotFound("Company not found.")
    if body.kind not in KINDS:
        raise ValidationFailed("Choose a channel kind.", field_errors=[{"field": "kind", "message": f"One of {', '.join(KINDS)}."}])
    if body.home_layout and not set(body.home_layout.values()) <= {"payments", "acks"}:
        raise ValidationFailed("Each folder maps to payments or acks.", field_errors=[{"field": "home_layout", "message": "Use payments or acks."}])
    cfg = {k: v for k, v in {"username": body.username, "home_layout": body.home_layout, "profile_id": body.profile_id,
                             "auto_submit": body.auto_submit, "submit_as": body.submit_as}.items() if v not in (None, False)}
    ep = ChannelEndpoint(company_id=company_id, kind=body.kind, name=body.name or body.kind, require_pgp=body.require_pgp or body.kind == "ftp_pgp",
                         config_json=cfg)
    session.add(ep)
    await session.flush()
    await audit.record(session, "bank.channel.add", entity_type="channel_endpoint", entity_id=ep.id, company_id=company_id, after=cfg,
                       summary=f"{body.kind} channel enabled for {comp.display_name}")
    return endpoint_public(ep, comp.company_code)


class StatusIn(BaseModel):
    status: str
    reason: str = ""


@bank.put("/endpoint/{eid}/status")
async def set_status(eid: str, body: StatusIn, principal: Principal = Depends(require("bank.company.edit")), session: AsyncSession = Depends(get_session)):
    ep = await session.get(ChannelEndpoint, eid)
    if ep is None:
        raise NotFound("That channel does not exist.")
    if body.status not in ("active", "disabled"):
        raise ValidationFailed("Status is active or disabled.")
    if len(body.reason.strip()) < 3:
        raise ValidationFailed("Give a reason.", field_errors=[{"field": "reason", "message": "A reason is required."}])
    before = ep.status
    ep.status = body.status
    await audit.record(session, "bank.channel.status", entity_type="channel_endpoint", entity_id=ep.id, company_id=ep.company_id,
                       before={"status": before}, after={"status": ep.status}, reason=body.reason, summary=f"{ep.kind} channel {ep.status}")
    return {"message": f"Channel {ep.status}."}
