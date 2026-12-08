"""Database engine, session and the base entity every table inherits."""
from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import AsyncIterator

from sqlalchemy import DateTime, Integer, String, event
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from .config import get_settings
from .context import get_ctx


def utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def new_id() -> str:
    return str(uuid.uuid4())


class Base(DeclarativeBase):
    pass


class Entity(Base):
    """Common columns (spec 4): id, created/updated stamps, optimistic-lock version."""

    __abstract__ = True
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)
    created_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)
    updated_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)


@event.listens_for(Entity, "before_insert", propagate=True)
def _before_insert(mapper, connection, target):  # noqa: ANN001
    actor = get_ctx().actor_id
    if target.created_by is None:
        target.created_by = actor
    target.updated_by = target.updated_by or actor
    if target.version is None:
        target.version = 1


@event.listens_for(Entity, "before_update", propagate=True)
def _before_update(mapper, connection, target):  # noqa: ANN001
    target.updated_at = utcnow()
    target.updated_by = get_ctx().actor_id
    target.version = (target.version or 0) + 1


_engine = None
_sessionmaker: async_sessionmaker[AsyncSession] | None = None


def get_engine():
    global _engine, _sessionmaker
    if _engine is None:
        s = get_settings()
        s.data_dir.mkdir(parents=True, exist_ok=True)
        kwargs = {}
        if s.db_url.startswith("sqlite"):
            kwargs["connect_args"] = {"timeout": 30}
        _engine = create_async_engine(s.db_url, **kwargs)
        if s.db_url.startswith("sqlite"):

            @event.listens_for(_engine.sync_engine, "connect")
            def _pragmas(dbapi_conn, _):  # noqa: ANN001
                cur = dbapi_conn.cursor()
                mode = s.sqlite_journal_mode.upper() if s.sqlite_journal_mode.upper() in ("WAL", "DELETE", "TRUNCATE") else "WAL"
                cur.execute(f"PRAGMA journal_mode={mode}")
                cur.execute("PRAGMA synchronous=NORMAL")
                cur.execute("PRAGMA foreign_keys=OFF")
                cur.close()

        _sessionmaker = async_sessionmaker(_engine, expire_on_commit=False)
    return _engine


def sessionmaker() -> async_sessionmaker[AsyncSession]:
    get_engine()
    assert _sessionmaker is not None
    return _sessionmaker


async def dispose_engine() -> None:
    global _engine, _sessionmaker
    if _engine is not None:
        await _engine.dispose()
    _engine = None
    _sessionmaker = None


async def get_session() -> AsyncIterator[AsyncSession]:
    async with sessionmaker()() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


async def create_all() -> None:
    from app import models_registry  # noqa: F401  ensure all models are imported

    engine = get_engine()
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
