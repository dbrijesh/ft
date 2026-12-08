"""Outbound delivery adapters (spec 10.9): folder_drop, rest_webhook, sftp_stub."""
from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass
from pathlib import Path

import httpx

from app.core.config import get_settings
from app.core.security import hmac_sign

log = logging.getLogger("treasuryhub.adapters")


@dataclass
class DeliveryResult:
    ok: bool
    response: str
    permanent: bool = False


def _folder(config: dict) -> Path:
    p = Path(config.get("path", "outbound/misc"))
    return p if p.is_absolute() else get_settings().data_dir / p


def folder_drop(config: dict, name: str, data: bytes, meta: dict) -> DeliveryResult:
    if config.get("simulate_failure"):
        return DeliveryResult(False, "Simulated failure: the middleware folder is not reachable.")
    folder = _folder(config)
    try:
        folder.mkdir(parents=True, exist_ok=True)
        final = folder / name
        tmp = folder / (name + ".tmp")
        tmp.write_bytes(data)
        os.replace(tmp, final)  # atomic rename
        (folder / (name + ".done")).write_text(json.dumps(meta, default=str))
    except OSError as e:
        return DeliveryResult(False, f"Could not write to {folder}: {e}")
    return DeliveryResult(True, f"Written to {final.relative_to(get_settings().data_dir).as_posix()}")


def rest_webhook(config: dict, name: str, data: bytes, meta: dict) -> DeliveryResult:
    url = config.get("url")
    if not url:
        return DeliveryResult(False, "No URL configured for this webhook route.", permanent=True)
    secret = config.get("secret", get_settings().secret_key)
    body = data
    headers = {"Content-Type": "application/octet-stream", "X-TreasuryHub-File": name,
               "X-TreasuryHub-Meta": json.dumps(meta, default=str)[:4000],
               "X-TreasuryHub-Signature": "sha256=" + hmac_sign(secret, body)}
    try:
        r = httpx.post(url, content=body, headers=headers, timeout=config.get("timeout", 5))
    except httpx.HTTPError as e:
        return DeliveryResult(False, f"Webhook not reachable: {e}")
    if 200 <= r.status_code < 300:
        return DeliveryResult(True, f"HTTP {r.status_code}")
    return DeliveryResult(False, f"HTTP {r.status_code}: {r.text[:200]}", permanent=400 <= r.status_code < 500)


def sftp_stub(config: dict, name: str, data: bytes, meta: dict) -> DeliveryResult:
    log.info("sftp_stub would send %s (%d bytes) to %s:%s", name, len(data), config.get("host", "sftp.example"), config.get("path", "/"))
    return DeliveryResult(True, f"SFTP stub: would send {name} ({len(data)} bytes) to {config.get('host', 'sftp.example')}{config.get('path', '/')}")


ADAPTERS = {"folder_drop": folder_drop, "rest_webhook": rest_webhook, "sftp_stub": sftp_stub}


def deliver(adapter: str, config: dict, name: str, data: bytes, meta: dict) -> DeliveryResult:
    fn = ADAPTERS.get(adapter)
    if fn is None:
        return DeliveryResult(False, f"Unknown adapter {adapter}.", permanent=True)
    return fn(config, name, data, meta)
