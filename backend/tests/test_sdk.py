"""The Python SDK, the thub CLI and the agent, driven against the app (spec 12.2, 12.3).

The SDK is synchronous; it runs in a worker thread and its requests are bridged onto the test's event loop."""
from __future__ import annotations

import asyncio
import io
import sys
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[2] / "sdk"
for sub in ("python", "cli", "agent"):
    sys.path.insert(0, str(ROOT / sub))

from thub import cli as thub_cli  # noqa: E402
from treasuryhub_agent.agent import Agent, Config  # noqa: E402
from treasuryhub_sdk import TreasuryHub, TreasuryHubError, sign_webhook, verify_webhook  # noqa: E402


class LoopBridge(httpx.BaseTransport):
    def __init__(self, app, loop):
        self.inner = httpx.ASGITransport(app=app)
        self.loop = loop

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        async def go():
            request.stream = httpx.ByteStream(request.read())
            r = await self.inner.handle_async_request(request)
            body = await r.aread()
            return httpx.Response(r.status_code, headers=r.headers, content=body, request=request)
        return asyncio.run_coroutine_threadsafe(go(), self.loop).result(60)


async def _client(app, as_user) -> tuple[str, str]:
    it = await as_user("acme.it")
    c = await it.ok("post", "/api/settings/api-clients", json={"name": "ERP agent", "scopes": [
        "ip.file.upload", "ip.file.view", "ip.ack.view", "mapping.profile.view", "mapping.profile.edit", "settings.sdk.manage"]})
    return c["client_id"], c["client_secret"]


def test_webhook_signatures():
    body = b'{"event":"ack"}'
    assert verify_webhook(body, sign_webhook(body, "s3cret"), "s3cret")
    assert not verify_webhook(body, sign_webhook(body, "s3cret", ts=1), "s3cret")  # too old
    import hashlib
    import hmac
    legacy = "sha256=" + hmac.new(b"s3cret", body, hashlib.sha256).hexdigest()
    assert verify_webhook(body, legacy, "s3cret") and not verify_webhook(body + b" ", legacy, "s3cret")


async def test_python_sdk_upload_pgp_status_and_mapping(app, as_user, samples_dir, tmp_path):
    cid, secret = await _client(app, as_user)
    loop = asyncio.get_running_loop()
    th = TreasuryHub("http://testserver", cid, secret, transport=LoopBridge(app, loop))
    src = samples_dir / "ap_mixed_payables.csv"

    def work():
        key = th.bank_key()
        assert "PGP PUBLIC KEY" in key
        up = th.files.upload(src, pgp=True, expected_count=8)
        assert up.outcome == "accepted", up.raw
        st = up.wait(until="validated", timeout=60, poll=0.2)
        dup = th.files.upload(src, filename="AP_copy.csv")
        assert dup.outcome == "held" and "duplicate" in dup.message
        plain = th.files.upload(src, filename="AP_copy.csv", expected_count=99, data=src.read_bytes() + b"\r\n")
        st2 = plain.wait(timeout=60, poll=0.2)
        with pytest.raises(TreasuryHubError) as e:
            th.request("POST", "/api/sdk/files/upload", files={"file": ("x.csv", b"a,b\n1,2\n")}, data={"sha512": "00"})
        with pytest.raises(TreasuryHubError):
            th.payments.status(end_to_end_id="NO-SUCH-ID")
        return st, st2, e.value.code

    st, st2, code = await asyncio.to_thread(work)
    assert st["total_count"] == 8 and not st["control_breaks"]
    assert st2["control_breaks"] and "Expected 99" in st2["control_breaks"][0]
    assert code == "checksum_mismatch"


async def test_cli_and_agent(app, as_user, samples_dir, tmp_path, monkeypatch):
    cid, secret = await _client(app, as_user)
    loop = asyncio.get_running_loop()
    bridge = LoopBridge(app, loop)
    (tmp_path / "secret.txt").write_text(secret)
    monkeypatch.setenv("THUB_CONFIG", str(tmp_path / "cfg.json"))
    monkeypatch.setattr(thub_cli, "CONFIG", tmp_path / "cfg.json")
    real = TreasuryHub.__init__

    def patched(self, *a, **kw):
        kw["transport"] = bridge
        real(self, *a, **kw)
    monkeypatch.setattr(TreasuryHub, "__init__", patched)

    # a migration case so the agent's shadow copies have somewhere to go
    from app.seed.legacy import example_pairs
    impl = await as_user("impl1")
    from sqlalchemy import select

    from app.core.db import sessionmaker
    from app.platform.models import Company
    async with sessionmaker()() as s:
        acme = (await s.execute(select(Company).where(Company.company_code == "ACME"))).scalars().first().id
        from app.modules.transition.models import MigrationCase
        for old in (await s.execute(select(MigrationCase).where(MigrationCase.company_id == acme))).scalars():
            old.stage = "legacy_decommissioned"  # another test's case; this one starts fresh
        await s.commit()
    case = await impl.ok("post", "/api/transition/cases", json={"company_id": acme, "legacy_customer_ref": "LGCY-SDK"})
    name, inp, out = example_pairs()[0]
    await impl.ok("post", f"/api/transition/cases/{case['id']}/pairs",
                  files={"input_file": (f"{name}.csv", io.BytesIO(inp)), "output_file": (f"{name}.ach", io.BytesIO(out))})
    await impl.ok("post", f"/api/transition/cases/{case['id']}/infer", json={"save": True})

    watch, legacy, acks = tmp_path / "watch", tmp_path / "legacy", tmp_path / "acks"
    watch.mkdir()
    (watch / f"{name}.csv").write_bytes(inp)
    (watch / "ignore.txt").write_text("x")
    (tmp_path / "agent.yaml").write_text(
        f"base_url: http://testserver\nclient_id: {cid}\nsecret_file: {(tmp_path / 'secret.txt').as_posix()}\nhost_label: ERP-TEST\n"
        f"mode: dual_send\nremote_config_allowed: true\nwatch:\n  - folder: {watch.as_posix()}\n    pattern: 'AP_*.csv'\n"
        f"legacy:\n  folder: {legacy.as_posix()}\nacks:\n  to: {acks.as_posix()}\nsettle_seconds: 0\n")

    def run_cli_and_agent():
        rc = [thub_cli.main(["login", "--base-url", "http://testserver", "--client-id", cid, "--secret-file", str(tmp_path / "secret.txt")])]
        prof = TreasuryHub("http://testserver", cid, secret).request("GET", "/api/mapping/profiles?page_size=10")["items"][0]["name"]
        rc.append(thub_cli.main(["map", "pull", prof, "--out", str(tmp_path / "p.yaml")]))
        txt = (tmp_path / "p.yaml").read_text().replace(f"profile: {prof}", "profile: from-cli")
        (tmp_path / "p.yaml").write_text(txt)
        rc.append(thub_cli.main(["map", "push", str(tmp_path / "p.yaml")]))
        (tmp_path / "AP_cli.csv").write_bytes((samples_dir / "ap_mixed_payables.csv").read_bytes() + b"\r\n\r\n")
        rc.append(thub_cli.main(["send", str(tmp_path / "AP_cli.csv"), "--wait", "--timeout", "60"]))
        rc.append(thub_cli.main(["status", "PMT-NOPE"]))
        agent = Agent(Config.load(tmp_path / "agent.yaml"))
        tick = agent.tick()
        return rc, tick

    rc, tick = await asyncio.to_thread(run_cli_and_agent)
    assert rc[:4] == [0, 0, 0, 0] and rc[4] == 1
    assert tick["sent"] == 1 and tick["mode"] == "dual_send"
    assert len(list(acks.iterdir())) == tick["acks"]                  # earlier tests' acknowledgements, pulled once
    assert (legacy / f"{name}.csv").read_bytes() == inp              # legacy send kept
    assert (watch / "sent" / f"{name}.csv").exists() and (watch / "ignore.txt").exists()
    detail = await impl.ok("get", f"/api/transition/cases/{case['id']}")
    mine = next(c for c in detail["connections"] if c["host_label"] == "ERP-TEST")
    assert detail["runs"][0]["source"] == "agent" and mine["mode"] == "dual_send"

    # the bank pushes direct mode; the agent applies it at its next heartbeat and saves it
    await impl.ok("post", f"/api/transition/installations/{mine['id']}/mode", json={"mode": "direct"})
    tick = await asyncio.to_thread(lambda: Agent(Config.load(tmp_path / "agent.yaml")).tick())
    assert tick["mode"] == "direct" and "mode: direct" in (tmp_path / "agent.yaml").read_text()
    assert tick["acks"] == 0                                         # nothing new to pull

    # a bad file lands in error/ with a reason
    (watch / "AP_bad.csv").write_bytes(b"MZ\x90\x00" + b"\x00" * 60 + b"This program cannot be run in DOS mode")
    a = Agent(Config.load(tmp_path / "agent.yaml"))
    bad_tick = await asyncio.to_thread(a.tick)
    assert bad_tick["sent"] == 0, (bad_tick, sorted(p.name for p in watch.rglob("*")))
    assert (watch / "error" / "AP_bad.csv").exists() and (watch / "error" / "AP_bad.csv.reason.txt").read_text()
