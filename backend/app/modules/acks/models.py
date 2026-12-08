"""Acknowledgements and status return (spec 4.5)."""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import JSON, DateTime, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Entity, utcnow


class AckRecord(Entity):
    __tablename__ = "ack_record"
    source_processor_code: Mapped[str] = mapped_column(String(40), index=True)
    vendor_profile_code: Mapped[str] = mapped_column(String(60), default="")
    format: Mapped[str] = mapped_column(String(20))  # x12_997 | x12_824 | csv | nacha_return | check_status | mq_reply | settlement | processing_report
    stored_file_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    filename: Mapped[str] = mapped_column(String(200), default="")
    received_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    parse_status: Mapped[str] = mapped_column(String(20), default="parsed")  # parsed | failed
    parse_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    match_status: Mapped[str] = mapped_column(String(20), default="matched", index=True)  # matched | unmatched | linked | dismissed
    company_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    outbound_file_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    match_note: Mapped[str] = mapped_column(Text, default="")
    summary_json: Mapped[dict] = mapped_column(JSON, default=dict)
    correlation_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)


class AckItem(Entity):
    __tablename__ = "ack_item"
    ack_record_id: Mapped[str] = mapped_column(String(36), index=True)
    outbound_file_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    payment_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    level: Mapped[str] = mapped_column(String(8))  # file | batch | item
    result: Mapped[str] = mapped_column(String(24))  # accepted | accepted_with_errors | rejected | returned | noc | printed | mailed | voided | settled
    codes_json: Mapped[list] = mapped_column(JSON, default=list)
    message: Mapped[str] = mapped_column(Text, default="")
    ref: Mapped[str] = mapped_column(String(60), default="")


class CustomerAckDelivery(Entity):
    __tablename__ = "customer_ack_delivery"
    ack_record_id: Mapped[str] = mapped_column(String(36), index=True)
    company_id: Mapped[str] = mapped_column(String(36), index=True)
    processor_code: Mapped[str] = mapped_column(String(40), default="")
    format: Mapped[str] = mapped_column(String(20))
    channel: Mapped[str] = mapped_column(String(20))
    filename: Mapped[str] = mapped_column(String(200), default="", index=True)
    stored_file_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="pending")  # pending | delivered | failed
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    downloaded_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)  # first download (SDK and agent pull only new ones)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
