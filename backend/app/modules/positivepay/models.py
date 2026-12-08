"""Positive pay tables (spec 4.6)."""
from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import BigInteger, Date, DateTime, String, Float
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Entity


class CheckIssue(Entity):
    __tablename__ = "check_issue"
    company_id: Mapped[str] = mapped_column(String(36), index=True)
    account_id: Mapped[str] = mapped_column(String(36), index=True)
    check_number: Mapped[str] = mapped_column(String(15), index=True)
    amount: Mapped[int] = mapped_column(BigInteger)
    issue_date: Mapped[date] = mapped_column(Date)
    payee: Mapped[str] = mapped_column(String(140), default="")
    status: Mapped[str] = mapped_column(String(10), default="issued")  # issued|void|paid|stale
    source: Mapped[str] = mapped_column(String(10), default="manual")  # manual | file
    source_run_id: Mapped[str | None] = mapped_column(String(36), nullable=True)


class PpException(Entity):
    __tablename__ = "pp_exception"
    company_id: Mapped[str] = mapped_column(String(36), index=True)
    account_id: Mapped[str] = mapped_column(String(36), index=True)
    check_number: Mapped[str] = mapped_column(String(15))
    presented_amount: Mapped[int] = mapped_column(BigInteger)
    issued_amount: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    presented_payee: Mapped[str | None] = mapped_column(String(140), nullable=True)
    payee_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    presented_date: Mapped[date] = mapped_column(Date)
    reason: Mapped[str] = mapped_column(String(30))  # amount_mismatch|no_issue|already_paid|stale_date|payee_mismatch|void
    decision: Mapped[str] = mapped_column(String(10), default="pending")  # pay|return|pending
    decision_reason: Mapped[str | None] = mapped_column(String(300), nullable=True)
    decided_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    decision_deadline: Mapped[datetime] = mapped_column(DateTime)
    defaulted: Mapped[bool] = mapped_column(default=False)
