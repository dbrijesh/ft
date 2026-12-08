"""Integrated payables tables (spec 4.4). Payment and PaymentFile live in modules/payments/models.py."""
from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import JSON, BigInteger, Boolean, Date, DateTime, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Entity, utcnow


class OutboundFile(Entity):
    """One file (or one wire message) sent to a processor. Always one customer's data only (spec 8.4)."""
    __tablename__ = "outbound_file"
    processor_code: Mapped[str] = mapped_column(String(40), index=True)
    vendor_profile_code: Mapped[str] = mapped_column(String(60), default="")
    company_id: Mapped[str] = mapped_column(String(36), index=True)
    filename: Mapped[str] = mapped_column(String(200), index=True)
    format: Mapped[str] = mapped_column(String(30))
    stored_file_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    item_count: Mapped[int] = mapped_column(Integer, default=0)
    total_amount: Mapped[int] = mapped_column(BigInteger, default=0)
    window_code: Mapped[str | None] = mapped_column(String(40), nullable=True)
    window_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="built", index=True)  # built|sending|sent|failed|acknowledged|rejected|shadow
    transport_code: Mapped[str] = mapped_column(String(40), default="")
    sent_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    ack_status: Mapped[str | None] = mapped_column(String(24), nullable=True)  # accepted|accepted_with_errors|rejected
    ack_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    is_null_file: Mapped[bool] = mapped_column(Boolean, default=False)
    payment_file_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    control_json: Mapped[dict] = mapped_column(JSON, default=dict)  # interchange control numbers, file id modifier, buyer id...
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    correlation_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    pgp_encrypted: Mapped[bool] = mapped_column(Boolean, default=False)
    shadow: Mapped[bool] = mapped_column(Boolean, default=False)


class OutboundFileItem(Entity):
    __tablename__ = "outbound_file_item"
    outbound_file_id: Mapped[str] = mapped_column(String(36), index=True)
    payment_id: Mapped[str] = mapped_column(String(36), index=True)
    item_ref: Mapped[str] = mapped_column(String(60), default="")  # trace number, check number, TRN, record id


class CardProgram(Entity):
    __tablename__ = "card_program"
    company_id: Mapped[str] = mapped_column(String(36), index=True)
    template_code: Mapped[str] = mapped_column(String(40), default="")
    network: Mapped[str] = mapped_column(String(10))  # visa | bora
    buyer_id: Mapped[str] = mapped_column(String(40))
    record_indicator_values: Mapped[list] = mapped_column(JSON, default=list)
    vendor_profile_code: Mapped[str] = mapped_column(String(60), default="")
    requires_alias_account: Mapped[bool] = mapped_column(Boolean, default=False)
    supplier_ids: Mapped[dict] = mapped_column(JSON, default=dict)  # supplier name or ERP id -> network supplier id
    status: Mapped[str] = mapped_column(String(20), default="active")


class LodgedAccount(Entity):
    """VISA payments post to the lodged account; card numbers never leave TreasuryHub in BORA files."""
    __tablename__ = "lodged_account"
    card_program_id: Mapped[str] = mapped_column(String(36), index=True)
    default_card_account_enc: Mapped[str] = mapped_column(Text)
    default_card_account_mask: Mapped[str] = mapped_column(String(12))
    alias_account_number: Mapped[str] = mapped_column(String(40), default="")
    status: Mapped[str] = mapped_column(String(20), default="active")


class CheckStock(Entity):
    __tablename__ = "check_stock"
    company_id: Mapped[str] = mapped_column(String(36), index=True)
    logo_file_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    signature_file_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    layout_id: Mapped[str] = mapped_column(String(40), default="check_print")
    logo_ref: Mapped[str] = mapped_column(String(60), default="")
    signature_ref: Mapped[str] = mapped_column(String(60), default="")


class WireMessage(Entity):
    __tablename__ = "wire_message"
    payment_id: Mapped[str] = mapped_column(String(36), index=True)
    direction: Mapped[str] = mapped_column(String(4))  # out | in
    msg_type: Mapped[str] = mapped_column(String(10))  # FTREQ | FTRINF | FTRREP
    correlation_id: Mapped[str] = mapped_column(String(64), index=True)
    payload: Mapped[str] = mapped_column(Text)
    queue: Mapped[str] = mapped_column(String(80))
    status: Mapped[str] = mapped_column(String(20), default="ok")
    at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class WindowRun(Entity):
    """A processing window that has been executed for a business date (so it runs once)."""
    __tablename__ = "window_run"
    window_code: Mapped[str] = mapped_column(String(40), index=True)
    run_date: Mapped[date] = mapped_column(Date, index=True)
    files_sent: Mapped[int] = mapped_column(Integer, default=0)
    null_files: Mapped[int] = mapped_column(Integer, default=0)
    items: Mapped[int] = mapped_column(Integer, default=0)
    trigger: Mapped[str] = mapped_column(String(20), default="schedule")


class AckPreference(Entity):
    """How a company wants acknowledgements from one processor (spec 9.2)."""
    __tablename__ = "ack_preference"
    company_id: Mapped[str] = mapped_column(String(36), index=True)
    processor_code: Mapped[str] = mapped_column(String(40))
    delivery: Mapped[str] = mapped_column(String(20), default="in_app")  # in_app | mailbox | webhook | email
    format: Mapped[str] = mapped_column(String(20), default="csv")  # csv | x12_passthrough | custom
    mapping_profile_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    webhook_url: Mapped[str] = mapped_column(String(300), default="")
    email: Mapped[str] = mapped_column(String(200), default="")


class SupportCase(Entity):
    """Wire recall through Customer Support: TreasuryHub only logs the request (spec 8.5)."""
    __tablename__ = "support_case"
    company_id: Mapped[str] = mapped_column(String(36), index=True)
    payment_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    kind: Mapped[str] = mapped_column(String(30), default="wire_recall")
    reason: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(20), default="open")
    reference: Mapped[str] = mapped_column(String(20))


class BusinessDayClose(Entity):
    """Wire end-of-day: a day can be closed only when every wire sent that day is final (spec 8.6)."""
    __tablename__ = "business_day_close"
    day: Mapped[date] = mapped_column(Date, index=True)
    closed_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    closed_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    note: Mapped[str] = mapped_column(Text, default="")
