"""Application settings. All secrets come from environment variables (spec 17)."""
from __future__ import annotations

import base64
import hashlib
from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parents[2]
REPO_DIR = BACKEND_DIR.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=str(BACKEND_DIR / ".env"), extra="ignore")

    env: str = "dev"  # dev | test | prod
    data_dir: Path = REPO_DIR / "data"
    database_url: str = ""  # default: sqlite file under data_dir
    sqlite_journal_mode: str = "WAL"  # DELETE on network file shares (Azure App Service /home), where WAL does not work
    secret_key: str = "dev-only-secret-change-me"
    fernet_key: str = ""  # derived from secret_key when empty (dev only)
    access_token_minutes: int = 15
    refresh_token_hours: int = 12
    idle_timeout_minutes: int = 15
    lockout_attempts: int = 5
    mfa_required: bool = True  # MFA_REQUIRED=false signs in with the password alone (demo environments only)
    seed_password: str = "Password1!"  # SEED_PASSWORD: the password every seeded user gets on first start
    lockout_minutes: int = 15
    frontend_origin: str = "http://localhost:5173"
    api_base_url: str = "http://localhost:8000"
    openrouter_api_key: str = ""
    openrouter_model: str = "anthropic/claude-sonnet-5.5"
    ai_token_budget: int = 4000
    clamd_host: str = "127.0.0.1"
    clamd_port: int = 3310
    run_scheduler: bool = True
    run_mockcore: bool = True
    run_sftp: bool = False  # start the compatible SFTP endpoint (spec 12.4)
    sftp_port: int = 8022
    mockcore_ack_delay_seconds: int = 3
    mockcore_return_rate: float = 0.0
    mockcore_reject_rate: float = 0.0
    login_rate_limit_per_minute: int = 30
    upload_rate_limit_per_minute: int = 60
    max_request_bytes: int = 200 * 1024 * 1024

    @property
    def db_url(self) -> str:
        if self.database_url:
            return self.database_url
        return f"sqlite+aiosqlite:///{(self.data_dir / 'treasuryhub.db').as_posix()}"

    @property
    def fernet(self) -> bytes:
        if self.fernet_key:
            return self.fernet_key.encode()
        digest = hashlib.sha256(("fernet:" + self.secret_key).encode()).digest()
        return base64.urlsafe_b64encode(digest)

    @property
    def vault_dir(self) -> Path:
        return self.data_dir / "vault"

    @property
    def inbound_dir(self) -> Path:
        return self.data_dir / "inbound"

    @property
    def outbound_dir(self) -> Path:
        return self.data_dir / "outbound"

    @property
    def ai_enabled(self) -> bool:
        return bool(self.openrouter_api_key)

    @property
    def is_dev(self) -> bool:
        return self.env in ("dev", "test")


@lru_cache
def get_settings() -> Settings:
    return Settings()


def reset_settings_cache() -> None:
    get_settings.cache_clear()
