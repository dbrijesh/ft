"""Payments tables (spec 4.4)."""
from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import JSON, BigInteger, Boolean, Date, DateTime, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Entity, utcnow


class Payment(Entity):
    __tablename__ = "payment"
    company_id: Mapped[str] = mapped_column(String(36), index=True)
    reference: Mapped[str] = mapped_column(String(20), unique=True, index=True)
    type: Mapped[str] = mapped_column(String(20), index=True)
    status: Mapped[str] = mapped_column(String(20), index=True)
    from_account_id: Mapped[str] = mapped_column(String(36), index=True)
    to_account_id: Mapped[str | None] = mapped_column(String(36), nullable=True)  # book transfers
    amount: Mapped[int] = mapped_column(BigInteger)
    currency: Mapped[str] = mapped_column(String(3), default="USD")
    value_date: Mapped[date] = mapped_column(Date, index=True)
    beneficiary_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    beneficiary_json: Mapped[dict] = mapped_column(JSON, default=dict)
    details_json: Mapped[dict] = mapped_column(JSON, default=dict)  # type-specific: sec_code, charges, memo...
    purpose: Mapped[str] = mapped_column(String(200), default="")
    template_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    batch_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    payment_file_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    idempotency_key: Mapped[str | None] = mapped_column(String(120), nullable=True)
    duplicate_of: Mapped[str | None] = mapped_column(String(36), nullable=True)
    duplicate_acknowledged: Mapped[bool] = mapped_column(Boolean, default=False)
    external_ref: Mapped[str | None] = mapped_column(String(60), nullable=True)
    output_file_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    output_run_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    ack_status: Mapped[str | None] = mapped_column(String(20), nullable=True)
    return_reason: Mapped[str | None] = mapped_column(String(200), nullable=True)
    recurrence_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    recurrence_parent_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    recall_status: Mapped[str | None] = mapped_column(String(20), nullable=True)
    submitted_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    anomaly_flags: Mapped[list] = mapped_column(JSON, default=list)
    # v2: integrated payables (spec 4.4)
    mode: Mapped[str] = mapped_column(String(12), default="batch")  # batch | realtime | on_receipt
    record_indicator: Mapped[str | None] = mapped_column(String(10), nullable=True)
    buyer_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    remittance_json: Mapped[dict] = mapped_column(JSON, default=dict)
    end_to_end_id: Mapped[str | None] = mapped_column(String(60), nullable=True, index=True)
    processor_code: Mapped[str | None] = mapped_column(String(40), nullable=True, index=True)
    processor_ref: Mapped[str | None] = mapped_column(String(60), nullable=True)
    fed_ref: Mapped[str | None] = mapped_column(String(60), nullable=True)
    outbound_file_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    window_code: Mapped[str | None] = mapped_column(String(40), nullable=True)
    hold_reason: Mapped[str | None] = mapped_column(String(200), nullable=True)
    status_detail: Mapped[str | None] = mapped_column(String(300), nullable=True)


class AchBatch(Entity):
    __tablename__ = "ach_batch"
    company_id: Mapped[str] = mapped_column(String(36), index=True)
    sec_code: Mapped[str] = mapped_column(String(3))
    company_entry_description: Mapped[str] = mapped_column(String(10))
    effective_date: Mapped[date] = mapped_column(Date)
    from_account_id: Mapped[str] = mapped_column(String(36))
    total_credit: Mapped[int] = mapped_column(BigInteger, default=0)
    total_debit: Mapped[int] = mapped_column(BigInteger, default=0)
    entry_count: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(20), default="draft")
    payment_id: Mapped[str | None] = mapped_column(String(36), nullable=True)


class AchEntry(Entity):
    __tablename__ = "ach_entry"
    batch_id: Mapped[str] = mapped_column(String(36), index=True)
    transaction_code: Mapped[str] = mapped_column(String(2))
    receiver_name: Mapped[str] = mapped_column(String(22))
    receiver_account_enc: Mapped[str] = mapped_column(Text)
    receiver_account_mask: Mapped[str] = mapped_column(String(12))
    receiver_routing: Mapped[str] = mapped_column(String(9))
    amount: Mapped[int] = mapped_column(BigInteger)
    individual_id: Mapped[str] = mapped_column(String(15), default="")
    addenda: Mapped[str | None] = mapped_column(String(80), nullable=True)
    trace_number: Mapped[str | None] = mapped_column(String(15), nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="pending")
    return_code: Mapped[str | None] = mapped_column(String(3), nullable=True)
    noc_code: Mapped[str | None] = mapped_column(String(3), nullable=True)


class PaymentTemplate(Entity):
    __tablename__ = "payment_template"
    company_id: Mapped[str] = mapped_column(String(36), index=True)
    type: Mapped[str] = mapped_column(String(20))
    name: Mapped[str] = mapped_column(String(120))
    fields_json: Mapped[dict] = mapped_column(JSON, default=dict)
    locked_fields: Mapped[list] = mapped_column(JSON, default=list)
    status: Mapped[str] = mapped_column(String(20), default="draft")  # draft|pending_approval|active|rejected|inactive
    expires_on: Mapped[date | None] = mapped_column(Date, nullable=True)


class Beneficiary(Entity):
    __tablename__ = "beneficiary"
    company_id: Mapped[str] = mapped_column(String(36), index=True)
    name: Mapped[str] = mapped_column(String(140))
    account_enc: Mapped[str] = mapped_column(Text)
    account_mask: Mapped[str] = mapped_column(String(12))
    routing_or_bic: Mapped[str] = mapped_column(String(11))
    iban_enc: Mapped[str | None] = mapped_column(Text, nullable=True)
    bank_name: Mapped[str] = mapped_column(String(160), default="")
    address_json: Mapped[dict] = mapped_column(JSON, default=dict)
    country: Mapped[str] = mapped_column(String(2), default="US")
    verified_status: Mapped[str] = mapped_column(String(20), default="unverified")  # unverified|verified
    first_paid_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class CompanyMap(Entity):
    __tablename__ = "company_map"
    company_id: Mapped[str] = mapped_column(String(36), index=True)
    external_company_id: Mapped[str] = mapped_column(String(60), index=True)
    internal_company_id: Mapped[str | None] = mapped_column(String(36), nullable=True)  # beneficiary id
    description: Mapped[str] = mapped_column(String(200), default="")


class PaymentFile(Entity):
    """An integrated payables file (spec 4.4): one intake for ACH, check, wire and card items together."""
    __tablename__ = "payment_file"
    company_id: Mapped[str] = mapped_column(String(36), index=True)
    channel: Mapped[str] = mapped_column(String(20), default="web")  # web | desktop_agent | sftp | ftp_pgp | connect_direct | api
    by_type_json: Mapped[dict] = mapped_column(JSON, default=dict)
    duplicate_of: Mapped[str | None] = mapped_column(String(36), nullable=True)
    received_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    sft_transfer_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    expected_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    expected_total: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    shadow: Mapped[bool] = mapped_column(Boolean, default=False)  # transition kit: process up to outbound files, never send
    stored_file_id: Mapped[str] = mapped_column(String(36))
    mapping_run_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    file_name: Mapped[str] = mapped_column(String(300), default="")
    status: Mapped[str] = mapped_column(String(20), default="mapping")  # mapping|review|submitted|cancelled|failed
    total_count: Mapped[int] = mapped_column(Integer, default=0)
    total_amount: Mapped[int] = mapped_column(BigInteger, default=0)
    accepted_count: Mapped[int] = mapped_column(Integer, default=0)
    rejected_count: Mapped[int] = mapped_column(Integer, default=0)
    from_account_id: Mapped[str | None] = mapped_column(String(36), nullable=True)


class PaymentEvent(Entity):
    __tablename__ = "payment_event"
    payment_id: Mapped[str] = mapped_column(String(36), index=True)
    from_status: Mapped[str | None] = mapped_column(String(20), nullable=True)
    to_status: Mapped[str] = mapped_column(String(20))
    actor_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    reason: Mapped[str] = mapped_column(Text, default="")
    source: Mapped[str] = mapped_column(String(12), default="system")  # user | system | processor
    at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
