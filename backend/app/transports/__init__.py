"""Transports to downstream processors (spec 3, 8.3, 10.4).

Every transport implements `send(transport_row, filename, data, meta) -> SendResult`. The local implementations
are simulators that real connectors can replace without touching module code:

  connect_direct  data/cd/<node>/to_node/<file> (+ <file>.meta.json); replies arrive in data/cd/<node>/from_node/
  folder          data/<path>/<file>
  sftp            data/sftp_remote/<host>/<remote_dir>/<file>
  mq              a message on the transport's request queue (MessageTransport), replies on its reply queue
  webhook         HTTP POST (mock:// URLs are answered in-process by the mocks)

When the transport names a PGP key, the file is encrypted to that key and, when `sign` is set, signed with the
bank's key, before it is written.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings


@dataclass
class SendResult:
    ok: bool
    ref: str = ""
    detail: str = ""
    pgp_encrypted: bool = False
    location: str = ""
    extra: dict = field(default_factory=dict)


def data_path(*parts: str) -> Path:
    p = get_settings().data_dir.joinpath(*parts)
    p.mkdir(parents=True, exist_ok=True)
    return p


def cd_dir(node: str, direction: str) -> Path:
    """direction: to_node (bank -> processor) or from_node (processor -> bank)."""
    return data_path("cd", node, direction)


async def bank_signing_ref(session: AsyncSession) -> str | None:
    from app.modules.bank_config.models import PgpKey
    from app.platform.calendar import current_filter
    k = (await session.execute(select(PgpKey).where(current_filter(PgpKey), PgpKey.owner == "bank", PgpKey.status == "active",
                                                    PgpKey.private_key_ref != "").order_by(PgpKey.effective_from.desc()))).scalars().first()
    return k.private_key_ref if k else None


async def public_key(session: AsyncSession, code: str) -> str | None:
    from app.modules.bank_config.models import PgpKey
    from app.platform.calendar import current_filter
    k = (await session.execute(select(PgpKey).where(current_filter(PgpKey), PgpKey.code == code, PgpKey.status == "active"))).scalars().first()
    return k.public_key if k else None


async def protect(session: AsyncSession, transport, filename: str, data: bytes, pgp_key_code: str | None = None) -> tuple[bytes, bool]:
    code = pgp_key_code or getattr(transport, "pgp_key_code", "")
    if not code:
        return data, False
    from app.platform import pgp
    pub = await public_key(session, code)
    if not pub:
        raise RuntimeError(f"PGP key {code} is not active, so the file cannot be encrypted.")
    signer = await bank_signing_ref(session) if getattr(transport, "sign", False) else None
    return pgp.encrypt(data, pub, sign_with_ref=signer, filename=filename), True


def _write(path: Path, data: bytes, meta: dict) -> None:
    tmp = path.with_name(path.name + ".part")
    tmp.write_bytes(data)
    tmp.replace(path)
    path.with_name(path.name + ".meta.json").write_text(json.dumps(meta, default=str))


async def send(session: AsyncSession, transport, filename: str, data: bytes, meta: dict, *, pgp_key_code: str | None = None) -> SendResult:
    """Send one file over a configured transport row (bank_config.Transport)."""
    cfg = transport.config_json or {}
    if not transport.enabled:
        return SendResult(False, detail=f"Transport {transport.code} is disabled.")
    kind = transport.kind
    try:
        payload, encrypted = await protect(session, transport, filename, data, pgp_key_code) if kind != "mq" else (data, False)
        meta = {**meta, "pgp": encrypted, "sent_at": datetime.now().isoformat(), "transport": transport.code}
        if kind == "connect_direct":
            node = cfg.get("node") or transport.code
            if cfg.get("fail_next"):
                raise RuntimeError(f"Connect:Direct node {node} refused the session (simulated).")
            path = cd_dir(node, "to_node") / filename
            _write(path, payload, meta)
            return SendResult(True, ref=f"CD:{node}:{filename}", pgp_encrypted=encrypted, location=str(path))
        if kind == "folder":
            path = data_path(*(cfg.get("path") or f"drop/{transport.code}").split("/")) / filename
            _write(path, payload, meta)
            return SendResult(True, ref=f"FOLDER:{filename}", pgp_encrypted=encrypted, location=str(path))
        if kind == "sftp":
            path = data_path("sftp_remote", cfg.get("host", transport.code), *(cfg.get("remote_dir") or "in").strip("/").split("/")) / filename
            _write(path, payload, meta)
            return SendResult(True, ref=f"SFTP:{cfg.get('host', transport.code)}:{filename}", pgp_encrypted=encrypted, location=str(path))
        if kind == "mq":
            from app.platform.messaging import transport as mq
            mid = await mq.put(session, cfg.get("request_queue", "requests"), data.decode("utf-8"), correlation_id=meta.get("correlation_id"),
                               reply_to=cfg.get("reply_queue"), msg_type=meta.get("msg_type", ""), headers={"filename": filename})
            return SendResult(True, ref=f"MQ:{mid}", location=cfg.get("request_queue", "requests"), extra={"msg_id": mid})
        if kind == "webhook":
            url = cfg.get("url", "")
            if url.startswith("mock://"):
                from mocks import webhooks
                status = webhooks.receive(url, filename, payload, meta)
            else:
                import httpx
                async with httpx.AsyncClient(timeout=10) as c:
                    r = await c.post(url, content=payload, headers={"X-Filename": filename, "Content-Type": "application/octet-stream"})
                    status = r.status_code
            if status >= 300:
                raise RuntimeError(f"Webhook answered HTTP {status}.")
            return SendResult(True, ref=f"HTTP:{status}", pgp_encrypted=encrypted, location=url)
        return SendResult(False, detail=f"Unknown transport kind {kind}.")
    except Exception as e:  # noqa: BLE001
        return SendResult(False, detail=str(e)[:500])


def list_replies(node: str) -> list[Path]:
    d = cd_dir(node, "from_node")
    return sorted(p for p in d.iterdir() if p.is_file() and not p.name.endswith((".meta.json", ".part")))
