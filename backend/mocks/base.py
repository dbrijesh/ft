"""Shared helpers for the mocks: folders, settings, keys, state."""
from __future__ import annotations

import json
import random
import time
from datetime import datetime
from pathlib import Path

from app.core.config import get_settings

NODES = {"ach": "ACHPROC", "check": "CHECKPROC", "card": "CARDGW"}


def data_dir(*parts: str) -> Path:
    p = get_settings().data_dir.joinpath(*parts)
    p.mkdir(parents=True, exist_ok=True)
    return p


def inbox(node: str) -> Path:
    return data_dir("cd", node, "to_node")


def outbox(node: str) -> Path:
    return data_dir("cd", node, "from_node")


def pending_files(node: str, delay: float) -> list[Path]:
    # delay <= 0 means at once: on Windows a fresh file's mtime can be a hair ahead of time.time()
    now = time.time()
    return sorted(p for p in inbox(node).iterdir()
                  if p.is_file() and not p.name.endswith((".meta.json", ".part")) and (delay <= 0 or now - p.stat().st_mtime >= delay))


def meta_of(p: Path) -> dict:
    m = p.with_name(p.name + ".meta.json")
    return json.loads(m.read_text()) if m.exists() else {}


def done(p: Path) -> None:
    d = p.parent / "processed"
    d.mkdir(exist_ok=True)
    p.replace(d / p.name)
    m = p.with_name(p.name + ".meta.json")
    if m.exists():
        m.replace(d / m.name)


def reply(node: str, name: str, data: bytes, original_filename: str, **meta) -> Path:
    path = outbox(node) / name
    tmp = path.with_name(path.name + ".part")
    tmp.write_bytes(data)
    tmp.replace(path)
    path.with_name(path.name + ".meta.json").write_text(json.dumps({"original_filename": original_filename, "filename": name,
                                                                    "created": datetime.now().isoformat(), **meta}))
    return path


def stamp() -> str:
    n = datetime.now()
    return n.strftime("%Y%m%d_%H%M%S") + f"{n.microsecond // 1000:03d}"


# ---------------------------------------------------------------- keys (each mock processor holds its own private key)
def keys_dir() -> Path:
    return data_dir("mocks", "keys")


def ensure_key(name: str) -> tuple[str, str]:
    """Return (public, private) armored keys for a mock, generating them on first use."""
    from app.platform import pgp
    pub_p, priv_p = keys_dir() / f"{name}.pub.asc", keys_dir() / f"{name}.sec.asc"
    if not priv_p.exists():
        kp = pgp.generate(f"Mock {name}", f"{name}@mock.example.test", protect=False)
        pub_p.write_text(kp.public_armored)
        priv_p.write_text(kp.private_armored)
    return pub_p.read_text(), priv_p.read_text()


def maybe_decrypt(name: str, data: bytes) -> bytes:
    from app.platform import pgp
    if not pgp.is_pgp(data):
        return data
    _, priv = ensure_key(name)
    return pgp.decrypt_with_private(data, priv)


# ---------------------------------------------------------------- state and settings
def state_path() -> Path:
    return data_dir("mocks") / "state.json"


def load_state() -> dict:
    p = state_path()
    st = json.loads(p.read_text()) if p.exists() else {}
    st.setdefault("wires", {})
    st.setdefault("returns_due", [])
    st.setdefault("checks_due", [])
    st.setdefault("settle_due", [])
    return st


def save_state(st: dict) -> None:
    state_path().write_text(json.dumps(st, default=str))


_settings_cache: dict = {}


def settings() -> dict:
    return {"delay_seconds": 2, "reject_rate": 0.0, "return_rate": 0.0, "stall_rate": 0.0, "settlement_break_rate": 0.0, **_settings_cache}


def set_settings(v: dict | None) -> None:
    _settings_cache.clear()
    _settings_cache.update(v or {})


def chance(rate: float) -> bool:
    return bool(rate) and random.random() < rate
