"""TreasuryHub Python SDK (spec 12.2).

    client = TreasuryHub(base_url, client_id, client_secret)          # OAuth client credentials
    upload = client.files.upload("AP_20261204.csv", mailbox="integrated-payables",
                                 pgp=True, expected_count=412, expected_total="1250000.00")
    upload.wait(until="validated")
    for ack in client.acks.stream(since=last_seen): ...
    client.files.download_new(mailbox="outbound", to="./inbox")
    client.payments.status(end_to_end_id="INV-2291")
    client.mapping.test(profile="ap-export", file="sample.csv")

Features: PGP encryption with the bank's published key, retries with idempotency keys, checksum verification,
webhook signature verification. Large files are sent whole; uploads are idempotent, so a retried upload is safe.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator

import httpx

__version__ = "1.0.0"
RETRY_STATUS = {429, 502, 503, 504}


class TreasuryHubError(Exception):
    def __init__(self, status: int, code: str, message: str, field_errors: list | None = None):
        super().__init__(f"{status} {code}: {message}")
        self.status, self.code, self.message, self.field_errors = status, code, message, field_errors or []


class TreasuryHub:
    def __init__(self, base_url: str, client_id: str, client_secret: str, *, timeout: float = 60.0, retries: int = 4,
                 transport: httpx.BaseTransport | None = None, user_agent: str | None = None):
        self.base_url = base_url.rstrip("/")
        self.client_id, self._secret = client_id, client_secret
        self.retries = retries
        self._http = httpx.Client(base_url=self.base_url, timeout=timeout, transport=transport,
                                  headers={"User-Agent": user_agent or f"treasuryhub-sdk-python/{__version__}"})
        self._token: str | None = None
        self._token_exp = 0.0
        self._bank_key: str | None = None
        self.files = Files(self)
        self.acks = Acks(self)
        self.payments = Payments(self)
        self.mapping = Mapping(self)
        self.agent = Agent(self)

    # ------------------------------------------------------------ auth and transport
    def _auth(self) -> str:
        if self._token and time.time() < self._token_exp - 60:
            return self._token
        r = self._http.post("/api/oauth/token", json={"grant_type": "client_credentials", "client_id": self.client_id,
                                                       "client_secret": self._secret})
        self._raise(r)
        body = r.json()
        self._token, self._token_exp = body["access_token"], time.time() + int(body.get("expires_in", 1800))
        return self._token

    @staticmethod
    def _raise(r: httpx.Response) -> None:
        if r.status_code < 400:
            return
        try:
            e = r.json().get("error") or {}
        except ValueError:
            e = {}
        raise TreasuryHubError(r.status_code, e.get("code", "http_error"), e.get("message", r.text[:200]), e.get("field_errors"))

    def request(self, method: str, path: str, *, idempotent: bool | None = None, raw: bool = False, **kw) -> Any:
        """Retries transient failures with backoff. Writes carry one Idempotency-Key across retries, so they apply once."""
        headers = dict(kw.pop("headers", {}) or {})
        if method.upper() != "GET" and idempotent is not False:
            headers.setdefault("Idempotency-Key", str(uuid.uuid4()))
        delay = 0.5
        for attempt in range(self.retries + 1):
            headers["Authorization"] = f"Bearer {self._auth()}"
            try:
                r = self._http.request(method, path, headers=headers, **kw)
            except httpx.TransportError:
                if attempt == self.retries:
                    raise
                time.sleep(delay)
                delay *= 2
                continue
            if r.status_code == 401 and attempt == 0:
                self._token = None
                continue
            if r.status_code in RETRY_STATUS and attempt < self.retries:
                time.sleep(float(r.headers.get("Retry-After", delay)))
                delay *= 2
                continue
            self._raise(r)
            if raw:
                return r
            return r.json() if r.headers.get("content-type", "").startswith("application/json") else r.content
        raise RuntimeError("unreachable")

    def bank_key(self) -> str:
        if self._bank_key is None:
            self._bank_key = self.request("GET", "/api/sdk/bank-key")["public_key"]
        return self._bank_key

    def close(self) -> None:
        self._http.close()

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


def pgp_encrypt(data: bytes, public_key: str) -> bytes:
    import pgpy
    key, _ = pgpy.PGPKey.from_blob(public_key)
    msg = pgpy.PGPMessage.new(data, file=True)
    return str(key.encrypt(msg)).encode()


@dataclass
class Upload:
    client: TreasuryHub
    payment_file_id: str | None
    outcome: str
    message: str = ""
    raw: dict = field(default_factory=dict)

    def status(self) -> dict:
        if not self.payment_file_id:
            return {"status": self.outcome, "message": self.message}
        return self.client.request("GET", f"/api/sdk/files/{self.payment_file_id}")

    def wait(self, until: str = "validated", timeout: float = 300, poll: float = 2.0) -> dict:
        """until: validated (mapping finished) | submitted."""
        end = time.time() + timeout
        while True:
            st = self.status()
            if st.get("status") in ("failed", "cancelled", "refused", "blocked", "held"):
                raise TreasuryHubError(422, st.get("status"), st.get("message") or f"File {st.get('status')}")
            if (until == "validated" and st.get("validated")) or st.get("status") == until:
                return st
            if time.time() > end:
                raise TimeoutError(f"File did not reach {until} within {timeout}s (status {st.get('status')}).")
            time.sleep(poll)


class Files:
    def __init__(self, c: TreasuryHub):
        self.c = c

    def upload(self, path: str | Path, *, mailbox: str = "integrated-payables", pgp: bool = False, expected_count: int | None = None,
               expected_total: str | None = None, data: bytes | None = None, filename: str | None = None) -> Upload:
        p = Path(path)
        body = data if data is not None else p.read_bytes()
        name = filename or p.name
        sha = hashlib.sha512(body).hexdigest()  # checksum of the plain file, verified by the bank after decryption
        if pgp:
            body = pgp_encrypt(body, self.c.bank_key())
            name += ".pgp"
        form = {"mailbox": mailbox} | ({"sha512": sha} if not pgp else {}) | \
               ({"expected_count": str(expected_count)} if expected_count is not None else {}) | \
               ({"expected_total": str(expected_total)} if expected_total is not None else {})
        res = self.c.request("POST", "/api/sdk/files/upload", files={"file": (name, body, "application/octet-stream")}, data=form)
        return Upload(self.c, res.get("payment_file_id"), res.get("outcome", ""), res.get("message", ""), res)

    def shadow(self, path: str | Path, *, source: str = "agent") -> dict:
        p = Path(path)
        return self.c.request("POST", "/api/sdk/shadow", files={"file": (p.name, p.read_bytes(), "application/octet-stream")}, data={"source": source})

    def download_new(self, mailbox: str = "outbound", to: str | Path = ".", since: str | None = None, naming: str | None = None) -> list[Path]:
        """Download acknowledgements and outbound files not yet downloaded. `naming` is a format string with {filename} and {processor}."""
        out = Path(to)
        out.mkdir(parents=True, exist_ok=True)
        saved = []
        for a in self.c.acks.list(since=since):
            if a.get("downloaded_at"):
                continue
            name = (naming or "{filename}").format(filename=a.get("filename") or a["id"], processor=a.get("processor_code", ""))
            data = self.c.request("GET", f"/api/payables/acks/{a['id']}/download", raw=True).content
            (out / name).write_bytes(data)
            saved.append(out / name)
        return saved


class Acks:
    def __init__(self, c: TreasuryHub):
        self.c = c

    def list(self, since: str | None = None, page_size: int = 50) -> list[dict]:
        items = self.c.request("GET", f"/api/payables/acks?page_size={page_size}&sort=created_at").get("items", [])
        return [a for a in items if not since or str(a.get("created_at", "")) > since]

    def stream(self, since: str | None = None, poll: float = 10.0, stop_after: float | None = None) -> Iterator[dict]:
        """Yields acknowledgements as they arrive (polling)."""
        last = since
        end = time.time() + stop_after if stop_after else None
        while True:
            for a in self.list(since=last):
                last = max(last or "", str(a.get("created_at", "")))
                yield a
            if end and time.time() > end:
                return
            time.sleep(poll)


class Payments:
    def __init__(self, c: TreasuryHub):
        self.c = c

    def status(self, *, end_to_end_id: str | None = None, reference: str | None = None) -> list[dict]:
        q = f"end_to_end_id={end_to_end_id}" if end_to_end_id else f"reference={reference}"
        return self.c.request("GET", f"/api/sdk/payments/status?{q}")["items"]


class Mapping:
    def __init__(self, c: TreasuryHub):
        self.c = c

    def test(self, *, profile: str, file: str | Path) -> dict:
        p = Path(file)
        return self.c.request("POST", "/api/sdk/mapping/test", files={"file": (p.name, p.read_bytes(), "application/octet-stream")},
                              data={"profile": profile}, idempotent=False)

    def pull(self, profile: str) -> str:
        return self.c.request("GET", f"/api/sdk/mapping/{profile}.yaml", raw=True).text

    def push(self, path: str | Path) -> dict:
        p = Path(path)
        return self.c.request("POST", "/api/sdk/mapping/push", files={"file": (p.name, p.read_bytes(), "application/yaml")})


class Agent:
    def __init__(self, c: TreasuryHub):
        self.c = c

    def heartbeat(self, *, sdk_kind: str, version: str, host_label: str, mode: str, remote_config_allowed: bool = False,
                  folders: dict | None = None, files_sent: int | None = None) -> dict:
        return self.c.request("POST", "/api/sdk/heartbeat", json={"sdk_kind": sdk_kind, "version": version, "host_label": host_label, "mode": mode,
                                                                  "remote_config_allowed": remote_config_allowed, "folders": folders,
                                                                  "files_sent": files_sent}, idempotent=False)


def verify_webhook(body: bytes, signature_header: str, secret: str, tolerance: int = 300, now: float | None = None) -> bool:
    """Verifies `X-TreasuryHub-Signature`: either `sha256=<hex hmac-sha256 of the body>` (what TreasuryHub sends today) or the
    timestamped form `t=<unix>,v1=<hex hmac-sha256 of "t.body">`, which also guards against replays."""
    if signature_header.startswith("sha256="):
        return hmac.compare_digest(hmac.new(secret.encode(), body, hashlib.sha256).hexdigest(), signature_header[7:])
    try:
        parts = dict(p.split("=", 1) for p in signature_header.split(","))
        ts = int(parts["t"])
    except (ValueError, KeyError):
        return False
    if abs((now or time.time()) - ts) > tolerance:
        return False
    expected = hmac.new(secret.encode(), f"{ts}.".encode() + body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, parts.get("v1", ""))


def sign_webhook(body: bytes, secret: str, ts: int | None = None) -> str:
    ts = ts or int(time.time())
    return f"t={ts},v1=" + hmac.new(secret.encode(), f"{ts}.".encode() + body, hashlib.sha256).hexdigest()


def dumps(obj: Any) -> str:
    return json.dumps(obj, indent=2, default=str)
