"""PGP for files in transit (spec 5.6): encrypt to a processor or customer key, sign with the bank key,
decrypt with the bank key and verify a sender's signature. Built on pgpy.

Public keys live in the `pgp_key` configuration table. The bank's private key is written to
`data/keys/` protected by a passphrase derived from SECRET_KEY; only its path is stored (`private_key_ref`).
"""
from __future__ import annotations

import hashlib
import warnings
from dataclasses import dataclass
from datetime import date, timedelta
from functools import lru_cache
from pathlib import Path

warnings.filterwarnings("ignore", module="pgpy")
warnings.filterwarnings("ignore", message=".*has been moved to cryptography.hazmat.decrepit.*")
warnings.filterwarnings("ignore", message="Selected compression algorithm not in key preferences")
warnings.filterwarnings("ignore", message=".*not in key preferences.*")

import pgpy  # noqa: E402
from pgpy.constants import (CompressionAlgorithm, HashAlgorithm, KeyFlags, PubKeyAlgorithm,  # noqa: E402
                            SymmetricKeyAlgorithm)

from app.core.config import get_settings  # noqa: E402

ARMOR_MSG = b"-----BEGIN PGP MESSAGE-----"


class PgpError(Exception):
    pass


@dataclass
class KeyPair:
    public_armored: str
    private_armored: str
    fingerprint: str


def _passphrase() -> str:
    return hashlib.sha256(("pgp:" + get_settings().secret_key).encode()).hexdigest()


def generate(name: str, email: str, bits: int = 2048, protect: bool = True) -> KeyPair:
    key = pgpy.PGPKey.new(PubKeyAlgorithm.RSAEncryptOrSign, bits)
    uid = pgpy.PGPUID.new(name, email=email)
    key.add_uid(uid, usage={KeyFlags.Sign, KeyFlags.EncryptCommunications, KeyFlags.EncryptStorage},
                hashes=[HashAlgorithm.SHA256, HashAlgorithm.SHA512], ciphers=[SymmetricKeyAlgorithm.AES256],
                compression=[CompressionAlgorithm.ZLIB, CompressionAlgorithm.Uncompressed])
    if protect:
        key.protect(_passphrase(), SymmetricKeyAlgorithm.AES256, HashAlgorithm.SHA256)
    return KeyPair(str(key.pubkey), str(key), _fp(key))


def _fp(key) -> str:
    return str(key.fingerprint).replace(" ", "")


def fingerprint_of(public_armored: str) -> str:
    try:
        key, _ = pgpy.PGPKey.from_blob(public_armored)
    except Exception as e:  # noqa: BLE001
        raise PgpError(f"That is not a valid PGP public key ({e}).") from e
    return _fp(key)


def keys_dir() -> Path:
    d = get_settings().data_dir / "keys"
    d.mkdir(parents=True, exist_ok=True)
    return d


def save_private(kp: KeyPair, label: str) -> str:
    """Write a protected private key to data/keys and return its reference (file name)."""
    ref = f"{label}_{kp.fingerprint[-16:]}.asc"
    (keys_dir() / ref).write_text(kp.private_armored, encoding="ascii")
    return ref


@lru_cache(maxsize=32)
def _load_private(ref: str):
    path = keys_dir() / ref
    if not path.exists():
        raise PgpError(f"Private key {ref} is missing.")
    key, _ = pgpy.PGPKey.from_file(str(path))
    return key


def _pub(public_armored: str):
    key, _ = pgpy.PGPKey.from_blob(public_armored)
    return key


def is_pgp(data: bytes) -> bool:
    head = data[:64].lstrip()
    if head.startswith(ARMOR_MSG):
        return True
    # binary OpenPGP: first byte has bit 7 set and a packet tag for PKESK (1), SKESK (3), compressed (8) or literal (11)
    if data and data[0] & 0x80:
        tag = (data[0] & 0x3F) if data[0] & 0x40 else ((data[0] >> 2) & 0x0F)
        return tag in (1, 3, 8, 11, 18)
    return False


def encrypt(data: bytes, recipient_public: str, *, sign_with_ref: str | None = None, filename: str = "") -> bytes:
    msg = pgpy.PGPMessage.new(data, file=bool(filename), filename=filename or "", compression=CompressionAlgorithm.Uncompressed)
    if sign_with_ref:
        signer = _load_private(sign_with_ref)
        with signer.unlock(_passphrase()):
            msg |= signer.sign(msg, hash=HashAlgorithm.SHA256)
    enc = _pub(recipient_public).encrypt(msg, cipher=SymmetricKeyAlgorithm.AES256)
    return str(enc).encode("ascii")


@dataclass
class Decrypted:
    data: bytes
    signed: bool
    signature_ok: bool | None  # None when no signer key was given
    signer_fingerprint: str | None


def decrypt(data: bytes, private_ref: str, *, verify_public: str | None = None) -> Decrypted:
    try:
        msg = pgpy.PGPMessage.from_blob(data)
    except Exception as e:  # noqa: BLE001
        raise PgpError("The file is not a readable PGP message.") from e
    key = _load_private(private_ref)
    try:
        with key.unlock(_passphrase()):
            out = key.decrypt(msg)
    except Exception as e:  # noqa: BLE001
        raise PgpError("The file was not encrypted to the bank's key, so it cannot be decrypted.") from e
    body = out.message if isinstance(out.message, (bytes, bytearray)) else str(out.message).encode()
    signed = bool(out.signatures)
    ok = None
    signer = None
    if signed:
        signer = str(out.signatures[0].signer)
        if verify_public:
            try:
                ok = bool(_pub(verify_public).verify(out))
            except Exception:  # noqa: BLE001
                ok = False
    return Decrypted(bytes(body), signed, ok, signer)


def decrypt_with_private(data: bytes, private_armored: str, passphrase: str | None = None) -> bytes:
    """For mocks that hold their own (unprotected) private key."""
    key, _ = pgpy.PGPKey.from_blob(private_armored)
    msg = pgpy.PGPMessage.from_blob(data)
    if key.is_protected:
        with key.unlock(passphrase or _passphrase()):
            out = key.decrypt(msg)
    else:
        out = key.decrypt(msg)
    m = out.message
    return bytes(m) if isinstance(m, (bytes, bytearray)) else str(m).encode()


def expiry_default() -> date:
    return date.today() + timedelta(days=730)
