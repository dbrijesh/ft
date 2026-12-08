"""Password hashing, tokens, field encryption and masking."""
from __future__ import annotations

import hashlib
import hmac
import secrets
from datetime import UTC, timedelta

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError, InvalidHashError
from cryptography.fernet import Fernet

from .config import get_settings
from .db import utcnow

_ph = PasswordHasher(time_cost=2, memory_cost=19456, parallelism=1)


def hash_password(pw: str) -> str:
    return _ph.hash(pw)


def verify_password(pw: str, hashed: str | None) -> bool:
    if not hashed:
        return False
    try:
        return _ph.verify(hashed, pw)
    except (VerifyMismatchError, InvalidHashError):
        return False


def make_token(claims: dict, minutes: float) -> str:
    s = get_settings()
    now = utcnow().replace(tzinfo=UTC)  # naive UTC -> aware, else .timestamp() assumes local time
    payload = {**claims, "iat": int(now.timestamp()), "exp": int((now + timedelta(minutes=minutes)).timestamp())}
    return jwt.encode(payload, s.secret_key, algorithm="HS256")


def read_token(token: str) -> dict:
    s = get_settings()
    return jwt.decode(token, s.secret_key, algorithms=["HS256"], options={"verify_iat": False},
                      leeway=5)


def _fernet() -> Fernet:
    return Fernet(get_settings().fernet)


def encrypt(value: str | None) -> str | None:
    if value is None:
        return None
    return _fernet().encrypt(value.encode()).decode()


def decrypt(value: str | None) -> str | None:
    if value is None:
        return None
    return _fernet().decrypt(value.encode()).decode()


def mask(value: str | None, keep: int = 4) -> str:
    if not value:
        return ""
    return "••••" + value[-keep:]


def random_secret(n: int = 32) -> str:
    return secrets.token_urlsafe(n)


def sha256_hex(b: bytes | str) -> str:
    if isinstance(b, str):
        b = b.encode()
    return hashlib.sha256(b).hexdigest()


def hmac_sign(key: str, body: bytes) -> str:
    return hmac.new(key.encode(), body, hashlib.sha256).hexdigest()
