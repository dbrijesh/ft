"""Content-addressed file storage with safety checks (spec 5.6)."""
from __future__ import annotations

import hashlib
import mimetypes
import os
import socket
import struct
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from typing import Protocol

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.db import utcnow
from app.platform import audit
from app.platform.models import StoredFile

EICAR = b"X5O!P%@AP[4\\PZX54(P^)7CC)7}$EICAR-STANDARD-ANTIVIRUS-TEST-FILE!$H+H*"

DEFAULT_RETENTION_DAYS = {"upload": 90, "report": 30, "output": 365, "statement": 400, "bai": 400,
                          "receipt": 365, "export": 30, "sample": 365, "vault": 90}


class StorageBackend(Protocol):
    def put(self, data: bytes, sha: str) -> str: ...
    def get(self, path: str) -> bytes: ...
    def delete(self, path: str) -> None: ...


class LocalDiskStorage:
    def __init__(self, root: Path):
        self.root = root

    def put(self, data: bytes, sha: str) -> str:
        rel = f"{sha[:2]}/{sha[2:4]}/{sha}"
        p = self.root / rel
        if not p.exists():
            p.parent.mkdir(parents=True, exist_ok=True)
            tmp = p.with_suffix(".tmp")
            tmp.write_bytes(data)
            os.replace(tmp, p)
        return rel

    def get(self, path: str) -> bytes:
        return (self.root / path).read_bytes()

    def delete(self, path: str) -> None:
        p = self.root / path
        if p.exists():
            p.unlink()


def backend() -> StorageBackend:
    return LocalDiskStorage(get_settings().vault_dir)


# ---------- malware scanning ----------
def _clamd_scan(data: bytes) -> tuple[str, str] | None:
    s = get_settings()
    try:
        with socket.create_connection((s.clamd_host, s.clamd_port), timeout=0.3) as sock:
            sock.sendall(b"zINSTREAM\0")
            for i in range(0, len(data), 8192):
                chunk = data[i:i + 8192]
                sock.sendall(struct.pack("!L", len(chunk)) + chunk)
            sock.sendall(struct.pack("!L", 0))
            resp = sock.recv(4096).decode(errors="ignore").strip("\0 \n")
            if resp.endswith("OK"):
                return "clean", "ClamAV: no threats found"
            return "infected", f"ClamAV: {resp}"
    except OSError:
        return None


def scan(data: bytes) -> tuple[str, str]:
    res = _clamd_scan(data)
    if res:
        return res
    if EICAR in data:
        return "infected", "Test virus signature found (EICAR)."
    return "clean", "No threats found (stub scanner)."


@dataclass
class UploadResult:
    file: StoredFile | None
    outcome: str  # passed | warning | blocked
    checks: list[dict] = field(default_factory=list)
    duplicate_of: dict | None = None
    message: str = ""


def guess_mime(name: str, data: bytes) -> str:
    m, _ = mimetypes.guess_type(name)
    if name.lower().endswith(".xlsx"):
        return "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    return m or ("text/plain" if _looks_text(data) else "application/octet-stream")


def _looks_text(data: bytes) -> bool:
    sample = data[:2048]
    return b"\0" not in sample


EXEC_MAGIC = (b"MZ", b"\x7fELF", b"\xca\xfe\xba\xbe", b"\xcf\xfa\xed\xfe")
TEXT_TYPES = {"csv", "txt", "json", "xml", "ach", "dat", "prn", "tsv"}


def content_problem(name: str, data: bytes) -> str | None:
    """The extension must match the content: no executables, and text types must hold text."""
    if data.startswith(EXEC_MAGIC):
        return "The file is a program, not a data file."
    if ext_of(name) in TEXT_TYPES and not _looks_text(data):
        return f"The file is named .{ext_of(name)} but holds binary data."
    return None


def ext_of(name: str) -> str:
    return name.rsplit(".", 1)[-1].lower() if "." in name else ""


async def retention_days(session: AsyncSession, kind: str) -> int:
    from app.modules.bank_config.models import FileVaultSetting
    from app.platform.calendar import current_filter
    row = (await session.execute(select(FileVaultSetting).where(current_filter(FileVaultSetting),
                                                                FileVaultSetting.file_kind == kind))).scalars().first()
    return row.retention_days if row else DEFAULT_RETENTION_DAYS.get(kind, 90)


async def store_bytes(session: AsyncSession, data: bytes, name: str, *, owner_scope: str, company_id: str | None,
                      kind: str = "output", mime: str | None = None, scan_status: str = "clean",
                      vault_user_id: str | None = None) -> StoredFile:
    sha = hashlib.sha512(data).hexdigest()
    path = backend().put(data, sha)
    days = await retention_days(session, kind)
    f = StoredFile(owner_scope=owner_scope, company_id=company_id, path=path, original_name=name, size=len(data),
                   sha512=sha, mime=mime or guess_mime(name, data), scan_status=scan_status, file_kind=kind,
                   retention_until=date.today() + timedelta(days=days), in_vault=vault_user_id is not None,
                   vault_user_id=vault_user_id)
    session.add(f)
    await session.flush()
    return f


async def safe_upload(session: AsyncSession, data: bytes, name: str, *, owner_scope: str, company_id: str | None,
                      allowed_types: list[str] | None = None, max_size_mb: int | None = None,
                      kind: str = "upload", confirm_duplicate: bool = False) -> UploadResult:
    """Run the checks from spec 5.6. Blocked files are not stored."""
    checks: list[dict] = []
    ext = ext_of(name)
    mime = guess_mime(name, data)
    if allowed_types:
        ok = ext in [t.lower().lstrip(".") for t in allowed_types]
        checks.append({"check": "type", "ok": ok, "message": "File type allowed." if ok else
                       f"Files of type .{ext or '?'} are not allowed in this mailbox. Allowed: {', '.join(allowed_types)}."})
        if not ok:
            return UploadResult(None, "blocked", checks, message=checks[-1]["message"])
    size_ok = max_size_mb is None or len(data) <= max_size_mb * 1024 * 1024
    checks.append({"check": "size", "ok": size_ok, "message": "Size within limit." if size_ok else
                   f"The file is {len(data) / 1048576:.1f} MB. The limit for this mailbox is {max_size_mb} MB."})
    if not size_ok:
        return UploadResult(None, "blocked", checks, message=checks[-1]["message"])
    if len(data) == 0:
        checks.append({"check": "content", "ok": False, "message": "The file is empty."})
        return UploadResult(None, "blocked", checks, message="The file is empty.")
    sha = hashlib.sha512(data).hexdigest()
    checks.append({"check": "sha512", "ok": True, "message": sha})
    if problem := content_problem(name, data):
        checks.append({"check": "content", "ok": False, "message": problem})
        await audit.record(session, "file.blocked", entity_type="stored_file", summary=f"Upload blocked: {name} ({problem})",
                           company_id=company_id, outcome="failure", after={"name": name, "sha512": sha, "reason": problem})
        return UploadResult(None, "blocked", checks, message=f"The file was blocked. {problem}")
    status, detail = scan(data)
    checks.append({"check": "malware", "ok": status == "clean", "message": detail})
    if status != "clean":
        await audit.record(session, "file.blocked", entity_type="stored_file", summary=f"Upload blocked: {name} ({detail})",
                           company_id=company_id, outcome="failure", after={"name": name, "sha512": sha, "reason": detail})
        return UploadResult(None, "blocked", checks, message=f"The file was blocked. {detail}")
    dup = None
    if company_id:
        since = utcnow() - timedelta(days=30)
        prior = (await session.execute(select(StoredFile).where(StoredFile.sha512 == sha, StoredFile.company_id == company_id,
                                                                StoredFile.created_at >= since, StoredFile.file_kind == kind)
                                       .order_by(StoredFile.created_at.desc()))).scalars().first()
        if prior:
            dup = {"file_id": prior.id, "name": prior.original_name, "uploaded_at": prior.created_at.isoformat()}
            checks.append({"check": "duplicate", "ok": False, "message":
                           f"The same file was uploaded on {prior.created_at:%d %b %Y %H:%M} as {prior.original_name}."})
            if not confirm_duplicate:
                return UploadResult(None, "warning", checks, dup, "This file looks like a duplicate. Confirm to upload it again.")
    f = await store_bytes(session, data, name, owner_scope=owner_scope, company_id=company_id, kind=kind, mime=mime,
                          scan_status="clean")
    f.scan_detail = detail
    await audit.record(session, "file.upload", entity_type="stored_file", entity_id=f.id,
                       summary=f"Uploaded {name} ({len(data):,} bytes)", company_id=company_id,
                       after={"name": name, "sha512": sha, "size": len(data), "duplicate_confirmed": bool(dup)})
    return UploadResult(f, "warning" if dup else "passed", checks, dup, "Upload passed all checks." if not dup else "Duplicate confirmed.")


def read_file(f: StoredFile) -> bytes:
    if f.purged_at:
        from app.core.errors import AppError
        raise AppError("This file has passed its retention date and was purged.", code="file_purged", status=410)
    return backend().get(f.path)


async def purge_expired(session: AsyncSession) -> int:
    today = date.today()
    rows = (await session.execute(select(StoredFile).where(StoredFile.retention_until < today,
                                                           StoredFile.purged_at.is_(None)))).scalars().all()
    n = 0
    for f in rows:
        others = (await session.execute(select(StoredFile.id).where(StoredFile.path == f.path, StoredFile.id != f.id,
                                                                    StoredFile.purged_at.is_(None)))).first()
        if not others:
            backend().delete(f.path)
        f.purged_at = utcnow()
        n += 1
        await audit.record(session, "file.purge", entity_type="stored_file", entity_id=f.id,
                           summary=f"Purged {f.original_name} after retention ({f.retention_until})", company_id=f.company_id)
    return n


def serialize_file(f: StoredFile) -> dict:
    return {"id": f.id, "name": f.original_name, "size": f.size, "sha512": f.sha512, "mime": f.mime,
            "scan_status": f.scan_status, "kind": f.file_kind, "retention_until": f.retention_until,
            "created_at": f.created_at, "purged": f.purged_at is not None}
