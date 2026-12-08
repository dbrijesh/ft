"""Test setup: a fresh SQLite database and data folder per session, seeded in 'small' mode,
and an in-process HTTP client. Background work runs inline (env=test)."""
from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path

_TMP = Path(tempfile.mkdtemp(prefix="th_test_"))
os.environ.update({"ENV": "test", "DATA_DIR": str(_TMP), "RUN_SCHEDULER": "false", "RUN_MOCKCORE": "true", "OPENROUTER_API_KEY": "",
                   "MOCKCORE_ACK_DELAY_SECONDS": "0", "SECRET_KEY": "test-secret-key"})

import httpx  # noqa: E402
import pyotp  # noqa: E402
import pytest  # noqa: E402

from app.core.config import get_settings  # noqa: E402

get_settings.cache_clear()


@pytest.fixture(scope="session")
async def app():
    from app.core.db import create_all
    from app.main import app as fastapi_app
    from app.seed.generator import seed
    await create_all()
    await seed("small")
    await pin_test_settings()
    from app import jobs
    from app.platform import scheduler
    await scheduler.ensure_definitions(jobs.DEFINITIONS)
    yield fastapi_app
    from app.core.db import dispose_engine
    await dispose_engine()
    shutil.rmtree(_TMP, ignore_errors=True)


async def pin_test_settings() -> None:
    """Wire hours open all day every day and mocks answering at once, so tests do not depend on the clock."""
    from sqlalchemy import update

    from app.core.db import sessionmaker
    from app.modules.bank_config.models import BankSetting
    async with sessionmaker()() as s:
        await s.execute(update(BankSetting).where(BankSetting.key == "wire_hours")
                        .values(value_json={"value": {"open": "00:00", "close": "23:59", "all_days": True}}))
        await s.execute(update(BankSetting).where(BankSetting.key == "mocks").values(value_json={"value": {"delay_seconds": 0}}))
        await s.commit()


class Api:
    """Thin client that signs in as a persona and unwraps JSON."""

    def __init__(self, app, login_id: str | None = None):
        self.app = app
        self.login_id = login_id
        self.token: str | None = None
        self.csrf: str | None = None
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")

    async def login(self, login_id: str, password: str = "Password1!") -> dict:
        from app.seed.generator import totp_secret
        r = await self.client.post("/api/auth/login", json={"login_id": login_id, "password": password})
        assert r.status_code == 200, r.text
        r = await self.client.post("/api/auth/mfa", json={"mfa_token": r.json()["mfa_token"], "code": pyotp.TOTP(totp_secret(login_id)).now()})
        assert r.status_code == 200, r.text
        body = r.json()
        self.token, self.csrf, self.login_id = body["access_token"], body["csrf_token"], login_id
        return body

    def _h(self, extra=None):
        h = {"Authorization": f"Bearer {self.token}"} if self.token else {}
        return {**h, **(extra or {})}

    async def get(self, url, **kw):
        return await self.client.get(url, headers=self._h(kw.pop("headers", None)), **kw)

    async def post(self, url, json=None, **kw):
        return await self.client.post(url, json=json, headers=self._h(kw.pop("headers", None)), **kw)

    async def put(self, url, json=None, **kw):
        return await self.client.put(url, json=json, headers=self._h(kw.pop("headers", None)), **kw)

    async def patch(self, url, json=None, **kw):
        return await self.client.patch(url, json=json, headers=self._h(kw.pop("headers", None)), **kw)

    async def delete(self, url, **kw):
        return await self.client.delete(url, headers=self._h(kw.pop("headers", None)), **kw)

    async def ok(self, method: str, url: str, **kw) -> dict:
        r = await getattr(self, method)(url, **kw)
        assert r.status_code < 300, f"{method.upper()} {url} -> {r.status_code}: {r.text[:800]}"
        return r.json() if r.headers.get("content-type", "").startswith("application/json") else r


@pytest.fixture
async def as_user(app):
    clients: list[Api] = []

    async def make(login_id: str) -> Api:
        a = Api(app)
        await a.login(login_id)
        clients.append(a)
        return a
    yield make
    for c in clients:
        await c.client.aclose()


@pytest.fixture
def samples_dir() -> Path:
    from app.seed.samples import SAMPLES
    return SAMPLES
