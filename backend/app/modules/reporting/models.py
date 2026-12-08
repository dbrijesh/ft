"""Reporting tables (spec 4.3)."""
from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import JSON, BigInteger, Boolean, Date, DateTime, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Entity


class BalanceSnapshot(Entity):
    __tablename__ = "balance_snapshot"
    account_id: Mapped[str] = mapped_column(String(36), index=True)
    as_of_date: Mapped[date] = mapped_column(Date, index=True)
    type: Mapped[str] = mapped_column(String(12))  # ledger|available|collected|opening|closing
    amount: Mapped[int] = mapped_column(BigInteger)
    intraday: Mapped[bool] = mapped_column(Boolean, default=False)
    source_file_id: Mapped[str | None] = mapped_column(String(36), nullable=True)


class Transaction(Entity):
    __tablename__ = "transaction"
    account_id: Mapped[str] = mapped_column(String(36), index=True)
    posting_date: Mapped[date] = mapped_column(Date, index=True)
    value_date: Mapped[date] = mapped_column(Date)
    bai_type_code: Mapped[str] = mapped_column(String(3))
    amount: Mapped[int] = mapped_column(BigInteger)  # positive minor units
    direction: Mapped[str] = mapped_column(String(6))  # credit | debit
    bank_ref: Mapped[str] = mapped_column(String(40), default="")
    customer_ref: Mapped[str] = mapped_column(String(40), default="")
    description: Mapped[str] = mapped_column(String(300), default="")
    intraday: Mapped[bool] = mapped_column(Boolean, default=False)
    source_file_id: Mapped[str | None] = mapped_column(String(36), nullable=True)


Index("ix_txn_acct_date", Transaction.account_id, Transaction.posting_date)
Index("ix_bal_acct_date", BalanceSnapshot.account_id, BalanceSnapshot.as_of_date)


class ReportDefinition(Entity):
    __tablename__ = "report_definition"
    company_id: Mapped[str] = mapped_column(String(36), index=True)
    name: Mapped[str] = mapped_column(String(160))
    report_type: Mapped[str] = mapped_column(String(40))
    criteria_json: Mapped[dict] = mapped_column(JSON, default=dict)
    columns_json: Mapped[list] = mapped_column(JSON, default=list)
    owner_id: Mapped[str] = mapped_column(String(36))
    shared: Mapped[bool] = mapped_column(Boolean, default=False)


class ReportRun(Entity):
    __tablename__ = "report_run"
    definition_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    company_id: Mapped[str] = mapped_column(String(36), index=True)
    report_type: Mapped[str] = mapped_column(String(40))
    format: Mapped[str] = mapped_column(String(10))
    status: Mapped[str] = mapped_column(String(20), default="running")
    output_file_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    row_count: Mapped[int] = mapped_column(Integer, default=0)
    started_at: Mapped[datetime] = mapped_column(DateTime)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    attempt: Mapped[int] = mapped_column(Integer, default=1)
    schedule_id: Mapped[str | None] = mapped_column(String(36), nullable=True)


class ReportSchedule(Entity):
    __tablename__ = "report_schedule"
    definition_id: Mapped[str] = mapped_column(String(36), index=True)
    company_id: Mapped[str] = mapped_column(String(36))
    owner_id: Mapped[str] = mapped_column(String(36))
    frequency: Mapped[str] = mapped_column(String(20))  # daily|business_days|weekly|monthly|cron
    cron: Mapped[str] = mapped_column(String(60))
    delivery_channel: Mapped[str] = mapped_column(String(20))  # file_vault|email|sft|webhook
    format: Mapped[str] = mapped_column(String(10))
    recipients_json: Mapped[dict] = mapped_column(JSON, default=dict)
    next_run_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_status: Mapped[str | None] = mapped_column(String(20), nullable=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)


class TransactionGroup(Entity):
    __tablename__ = "transaction_group"
    company_id: Mapped[str] = mapped_column(String(36), index=True)
    name: Mapped[str] = mapped_column(String(120))
    kind: Mapped[str] = mapped_column(String(20))  # bank_group | company_group
    account_ids: Mapped[list] = mapped_column(JSON, default=list)
    rule_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)  # {"account_type": "DDA", "currency": "USD"}


class BaiIngest(Entity):
    """One BAI2 file load (visible in Operations > File Load Events)."""
    __tablename__ = "bai_ingest"
    stored_file_id: Mapped[str] = mapped_column(String(36))
    file_name: Mapped[str] = mapped_column(String(300))
    kind: Mapped[str] = mapped_column(String(12))  # prior_day | intraday
    status: Mapped[str] = mapped_column(String(20))  # loaded | rejected
    as_of_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    account_count: Mapped[int] = mapped_column(Integer, default=0)
    transaction_count: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime] = mapped_column(DateTime)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    correlation_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
