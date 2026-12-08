"""Inbound channels (spec 10.1, 12.4).

Folders (all under data/):
  sftp_home/<company code>/...      compatible SFTP endpoint homes; the layout mirrors the legacy one (endpoint config
                                    home_layout maps a folder to "payments" or "acks"); default inbound/payments, outbound/acks
  ftp/<company code>/in             FTP drop: accepted only when the file is PGP encrypted to the bank key
  ftp_plain/<company code>/in       stands in for a plain FTP login: every file is refused
  cd/CUST_<company code>/to_node    inbound Connect:Direct node from the customer

Every file goes through the same intake: PGP (when used) -> safety checks -> payment file -> mapping -> review, or
straight to approval when the endpoint is set to auto-submit. Refusals are audit-logged and the company is told.
"""
from __future__ import annotations

import logging
import shutil
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.modules.channels.models import ChannelEndpoint
from app.platform import audit, pgp, storage
from app.platform.models import Company

log = logging.getLogger("treasuryhub.channels")
DEFAULT_LAYOUT = {"inbound/payments": "payments", "outbound/acks": "acks"}
ALLOWED = ["csv", "txt", "xlsx", "json", "xml", "pgp", "gpg", "asc"]


def data_path(*parts: str) -> Path:
    p = get_settings().data_dir.joinpath(*parts)
    p.mkdir(parents=True, exist_ok=True)
    return p


def sftp_home(code: str) -> Path:
    return data_path("sftp_home", code)


def layout_of(ep: ChannelEndpoint) -> dict[str, str]:
    return (ep.config_json or {}).get("home_layout") or DEFAULT_LAYOUT


def ensure_home(code: str, ep: ChannelEndpoint) -> Path:
    home = sftp_home(code)
    for folder in layout_of(ep):
        (home / folder).mkdir(parents=True, exist_ok=True)
    return home


class Refused(Exception):
    pass


async def _bank_key_ref(session: AsyncSession) -> str | None:
    from app.transports import bank_signing_ref
    return await bank_signing_ref(session)


async def intake_file(session: AsyncSession, company: Company, channel: str, filename: str, data: bytes,
                      endpoint: ChannelEndpoint | None = None) -> dict:
    """Accept one inbound file from a non-web channel. Returns {"outcome": accepted|refused|held, ...}."""
    from app.modules.mapping import engine
    from app.modules.payments.models import PaymentFile
    cfg = (endpoint.config_json if endpoint else {}) or {}
    is_pgp = pgp.is_pgp(data)
    try:
        if channel == "ftp":
            raise Refused("Plain FTP is not accepted. Encrypt the file to the bank's PGP key, or use SFTP.")
        if (channel == "ftp_pgp" or (endpoint and endpoint.require_pgp)) and not is_pgp:
            raise Refused("This channel accepts only files encrypted to the bank's PGP key. The file was not encrypted.")
        signed = None
        if is_pgp:
            ref = await _bank_key_ref(session)
            if not ref:
                raise Refused("The bank has no active PGP key to decrypt the file.")
            try:
                dec = pgp.decrypt(data, ref, verify_public=(endpoint.customer_pgp_key or None) if endpoint else None)
            except Exception as e:  # noqa: BLE001
                raise Refused(f"The file could not be decrypted with the bank's key: {e}")
            if endpoint and endpoint.customer_pgp_key and dec.signed and not dec.signature_ok:
                raise Refused("The file's PGP signature does not match the key on file for your company.")
            data, signed = dec.data, dec.signed
            for ext in (".pgp", ".gpg", ".asc"):
                if filename.lower().endswith(ext):
                    filename = filename[: -len(ext)]
    except Refused as e:
        await audit.record(session, "channel.refused", entity_type="channel", entity_id=channel, company_id=company.id, outcome="failure",
                           summary=f"{filename} refused on {channel}: {e}", after={"filename": filename, "pgp": is_pgp})
        from app.platform.notifications import notify_many, users_with_permission
        users = await users_with_permission(session, company.id, "ip.file.upload")
        await notify_many(session, [u.id for u in users], "alert", "File refused", f"{filename}: {e}", "/payables/files")
        return {"outcome": "refused", "message": str(e)}
    up = await storage.safe_upload(session, data, filename, owner_scope=f"company:{company.id}", company_id=company.id, allowed_types=ALLOWED,
                                   max_size_mb=100, confirm_duplicate=False)
    if up.file is None or up.outcome != "passed":
        await audit.record(session, "channel.held", entity_type="channel", entity_id=channel, company_id=company.id, outcome="failure",
                           summary=f"{filename} held on {channel}: {up.message}", after={"checks": up.checks})
        return {"outcome": "blocked" if up.outcome == "blocked" else "held", "message": up.message, "checks": up.checks,
                "duplicate_of": up.duplicate_of}
    run = await engine.create_run(session, company_id=company.id, file=up.file, profile_id=cfg.get("profile_id"), purpose="payment_import",
                                  triggered_by=cfg.get("submit_as"))
    imp = PaymentFile(company_id=company.id, stored_file_id=up.file.id, mapping_run_id=run.id, file_name=up.file.original_name,
                      status="mapping", channel=channel)
    session.add(imp)
    await session.flush()
    await audit.record(session, "channel.receive", entity_type="payment_file", entity_id=imp.id, company_id=company.id,
                       summary=f"{filename} received on {channel}" + (" (PGP decrypted" + (", signed)" if signed else ")") if is_pgp else ""),
                       after={"sha512": up.file.sha512, "size": up.file.size}, link=f"/payables/files/{imp.id}")
    return {"outcome": "accepted", "payment_file_id": imp.id, "run_id": run.id, "auto_submit": bool(cfg.get("auto_submit")),
            "submit_as": cfg.get("submit_as")}


async def process_accepted(res: dict) -> None:
    """Run mapping; when the endpoint auto-submits and every row mapped, send the file for approval as the endpoint's user."""
    from app.core.db import sessionmaker
    from app.modules.payments.models import PaymentFile
    from app.modules.payments.router import _import_pipeline
    if res.get("outcome") != "accepted":
        return
    await _import_pipeline(res["run_id"], res["payment_file_id"], None)
    if not (res.get("auto_submit") and res.get("submit_as")):
        return
    async with sessionmaker()() as s:
        imp = await s.get(PaymentFile, res["payment_file_id"])
        if imp.status != "review" or imp.rejected_count:
            return
        from app.modules.payments.service import submit_import
        from app.platform.entitlements import resolve_principal
        from app.platform.models import User
        user = await s.get(User, res["submit_as"])
        principal = await resolve_principal(s, user, company_id=imp.company_id, session_id=None, channel="api")
        await submit_import(s, principal, imp)
        await s.commit()


def _files(folder: Path) -> list[Path]:
    if not folder.exists():
        return []
    return sorted(p for p in folder.iterdir() if p.is_file() and not p.name.endswith((".part", ".meta.json")) and not p.name.startswith("."))


def _archive(p: Path, sub: str) -> None:
    d = p.parent / sub
    d.mkdir(exist_ok=True)
    shutil.move(str(p), d / p.name)


async def scan_inbound(session: AsyncSession) -> str:
    """Pick up files from SFTP homes, FTP drops and inbound Connect:Direct nodes."""
    companies = {c.id: c for c in (await session.execute(select(Company))).scalars()}
    eps = (await session.execute(select(ChannelEndpoint).where(ChannelEndpoint.status == "active"))).scalars().all()
    accepted, refused = [], 0
    jobs: list[tuple[Company, str, Path, ChannelEndpoint | None]] = []
    for ep in eps:
        comp = companies.get(ep.company_id)
        if comp is None:
            continue
        code = comp.company_code
        if ep.kind in ("sftp", "ftps"):
            home = ensure_home(code, ep)
            for folder, purpose in layout_of(ep).items():
                if purpose == "payments":
                    jobs += [(comp, ep.kind, p, ep) for p in _files(home / folder)]
        elif ep.kind == "ftp_pgp":
            jobs += [(comp, "ftp_pgp", p, ep) for p in _files(data_path("ftp", code, "in"))]
        elif ep.kind == "connect_direct":
            jobs += [(comp, "connect_direct", p, ep) for p in _files(data_path("cd", f"CUST_{code}", "to_node"))]
    for comp in companies.values():  # plain FTP logins are refused for everyone
        jobs += [(comp, "ftp", p, None) for p in _files(get_settings().data_dir / "ftp_plain" / comp.company_code / "in")]
    for comp, channel, path, ep in jobs:
        try:
            res = await intake_file(session, comp, channel, path.name, path.read_bytes(), ep)
        except Exception as e:  # noqa: BLE001
            log.exception("intake failed for %s", path)
            res = {"outcome": "held", "message": str(e)}
        await session.commit()
        _archive(path, "processed" if res["outcome"] == "accepted" else "refused")
        if res["outcome"] == "accepted":
            accepted.append(res)
        else:
            refused += 1
            path.parent.joinpath("refused", path.name + ".reason.txt").write_text(res.get("message", ""), encoding="utf-8")
    for res in accepted:
        await process_accepted(res)
    return f"{len(accepted)} file(s) accepted, {refused} refused or held."


async def write_back_ack(session: AsyncSession, company_id: str, filename: str, data: bytes) -> list[str]:
    """Acknowledgements go back to the mirrored outbound folder of each SFTP endpoint, in the legacy naming."""
    comp = await session.get(Company, company_id)
    out = []
    eps = (await session.execute(select(ChannelEndpoint).where(ChannelEndpoint.company_id == company_id, ChannelEndpoint.status == "active",
                                                               ChannelEndpoint.kind.in_(("sftp", "ftps"))))).scalars().all()
    for ep in eps:
        home = ensure_home(comp.company_code, ep)
        for folder, purpose in layout_of(ep).items():
            if purpose == "acks":
                p = home / folder / filename
                tmp = p.with_name(p.name + ".part")
                tmp.write_bytes(data)
                tmp.replace(p)
                out.append(str(p))
    return out


def endpoint_public(ep: ChannelEndpoint, code: str = "") -> dict:
    cfg = ep.config_json or {}
    out = {"id": ep.id, "company_id": ep.company_id, "kind": ep.kind, "name": ep.name, "status": ep.status, "require_pgp": ep.require_pgp,
           "ip_allowlist": ep.ip_allowlist, "has_ssh_key": bool(ep.ssh_public_key), "has_customer_pgp_key": bool(ep.customer_pgp_key),
           "auto_submit": bool(cfg.get("auto_submit")), "profile_id": cfg.get("profile_id"), "username": cfg.get("username"),
           "home_layout": layout_of(ep) if ep.kind in ("sftp", "ftps") else None}
    if ep.kind in ("sftp", "ftps"):
        out["connect"] = {"host": "localhost", "port": get_settings().sftp_port, "username": cfg.get("username") or code.lower()}
    elif ep.kind == "ftp_pgp":
        out["connect"] = {"folder": f"ftp/{code}/in"}
    elif ep.kind == "connect_direct":
        out["connect"] = {"node": f"CUST_{code}"}
    return out


# ============================================================================ compatible SFTP endpoint (asyncssh)
_server = None
_HOMES: dict[str, str] = {}  # SFTP user name -> company code (home folder)


def _host_key_path() -> Path:
    return data_path("keys") / "sftp_host_key"


def host_key():
    import asyncssh
    p = _host_key_path()
    if not p.exists():
        p.write_bytes(asyncssh.generate_private_key("ssh-ed25519").export_private_key())
    return asyncssh.read_private_key(str(p))


async def _endpoint_for(username: str) -> ChannelEndpoint | None:
    from app.core.db import sessionmaker
    async with sessionmaker()() as s:
        for ep in (await s.execute(select(ChannelEndpoint).where(ChannelEndpoint.kind.in_(("sftp", "ftps")),
                                                                ChannelEndpoint.status == "active"))).scalars():
            comp = await s.get(Company, ep.company_id)
            if comp and ((ep.config_json or {}).get("username") or comp.company_code.lower()) == username:
                _HOMES[username] = comp.company_code
                ensure_home(comp.company_code, ep)
                return ep
    return None


async def start_sftp(port: int | None = None, host: str = "127.0.0.1"):
    """Start the endpoint. Only the SSH public key on the customer's endpoint is accepted (no passwords), and each
    user sees only its own home, laid out like the legacy server."""
    import asyncssh
    global _server

    class Server(asyncssh.SSHServer):
        def password_auth_supported(self):
            return False

        def public_key_auth_supported(self):
            return True

        async def validate_public_key(self, username, key):
            ep = await _endpoint_for(username)
            if ep is None or not ep.ssh_public_key:
                return False
            try:
                return asyncssh.import_authorized_keys(ep.ssh_public_key).validate(key, "", "127.0.0.1") is not None  # {} means allowed
            except Exception:  # noqa: BLE001
                return False

    class Chrooted(asyncssh.SFTPServer):
        def __init__(self, chan):
            code = _HOMES.get(chan.get_extra_info("username"))
            root = sftp_home(code) if code else data_path("sftp_home", "_nobody")
            super().__init__(chan, chroot=str(root).encode())

    _server = await asyncssh.listen(host, port or get_settings().sftp_port, server_host_keys=[host_key()], server_factory=Server,
                                    sftp_factory=Chrooted, allow_scp=False)
    log.info("SFTP endpoint listening on %s:%s", host, port or get_settings().sftp_port)
    return _server


async def stop_sftp() -> None:
    global _server
    if _server is not None:
        _server.close()
        await _server.wait_closed()
        _server = None
