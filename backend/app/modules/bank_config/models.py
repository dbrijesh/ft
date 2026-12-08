"""Bank configuration tables (spec 4.7). Every row is effective-dated: a change inserts a new
row with effective_from and closes the prior row with effective_to. Reads ask "as of when"."""
from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import JSON, Boolean, Date, DateTime, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Entity


class Versioned(Entity):
    __abstract__ = True
    config_key: Mapped[str] = mapped_column(String(120), index=True)
    effective_from: Mapped[datetime] = mapped_column(DateTime, index=True)
    effective_to: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    deleted: Mapped[bool] = mapped_column(Boolean, default=False)  # a "delete" is a version with deleted=True
    change_note: Mapped[str] = mapped_column(Text, default="")


class RoutingDirectory(Versioned):
    __tablename__ = "routing_directory"
    aba: Mapped[str] = mapped_column(String(9), index=True)
    bank_name: Mapped[str] = mapped_column(String(160))
    city: Mapped[str] = mapped_column(String(80), default="")
    state: Mapped[str] = mapped_column(String(2), default="")
    fedwire_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    ach_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    rtp_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    fednow_enabled: Mapped[bool] = mapped_column(Boolean, default=False)


class BicDirectory(Versioned):
    __tablename__ = "bic_directory"
    bic: Mapped[str] = mapped_column(String(11), index=True)
    bank_name: Mapped[str] = mapped_column(String(160))
    country: Mapped[str] = mapped_column(String(2))


class MarketSegment(Versioned):
    __tablename__ = "market_segment"
    code: Mapped[str] = mapped_column(String(30))
    name: Mapped[str] = mapped_column(String(120))


class Service(Versioned):
    __tablename__ = "service"
    code: Mapped[str] = mapped_column(String(40))
    name: Mapped[str] = mapped_column(String(120))
    description: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(20), default="active")  # active | retired
    maintenance: Mapped[bool] = mapped_column(Boolean, default=False)
    maintenance_message: Mapped[str] = mapped_column(Text, default="")
    maintenance_from: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    maintenance_to: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class ServicePackage(Versioned):
    __tablename__ = "service_package"
    code: Mapped[str] = mapped_column(String(40))
    name: Mapped[str] = mapped_column(String(120))
    service_codes: Mapped[list] = mapped_column(JSON, default=list)  # service_package_item folded in (DECISIONS)


class AccountType(Versioned):
    __tablename__ = "account_type"
    code: Mapped[str] = mapped_column(String(20))
    name: Mapped[str] = mapped_column(String(120))
    permission_flags_json: Mapped[dict] = mapped_column(JSON, default=dict)


class BaiTypeCode(Versioned):
    __tablename__ = "bai_type_code"
    code: Mapped[str] = mapped_column(String(3))
    description: Mapped[str] = mapped_column(String(200))
    category: Mapped[str] = mapped_column(String(40))  # status | credit | debit
    level: Mapped[str] = mapped_column(String(10), default="detail")  # summary | detail | status


class HolidayCalendar(Versioned):
    __tablename__ = "holiday_calendar"
    date: Mapped[date] = mapped_column(Date, index=True)
    name: Mapped[str] = mapped_column(String(120))
    applies_to: Mapped[str] = mapped_column(String(10), default="fed")  # fed | bank


class CutoffTime(Versioned):
    __tablename__ = "cutoff_time"
    service: Mapped[str] = mapped_column(String(40))
    time: Mapped[str] = mapped_column(String(5))  # HH:MM
    timezone: Mapped[str] = mapped_column(String(40), default="America/New_York")


class DeliveryChannel(Versioned):
    __tablename__ = "delivery_channel"
    code: Mapped[str] = mapped_column(String(20))
    name: Mapped[str] = mapped_column(String(80))
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)


class BankSetting(Versioned):
    __tablename__ = "bank_setting"
    key: Mapped[str] = mapped_column(String(120))
    value_json: Mapped[dict] = mapped_column(JSON, default=dict)
    description: Mapped[str] = mapped_column(Text, default="")


class FileVaultSetting(Versioned):
    __tablename__ = "file_vault_setting"
    file_kind: Mapped[str] = mapped_column(String(40))
    retention_days: Mapped[int] = mapped_column(default=90)
    quota_mb: Mapped[int] = mapped_column(default=500)


class ConfigChangeRequest(Entity):
    """A proposed change to one configuration row (always dual-controlled, spec 12.4)."""
    __tablename__ = "config_change_request"
    table_key: Mapped[str] = mapped_column(String(40), index=True)
    config_key: Mapped[str] = mapped_column(String(120))
    op: Mapped[str] = mapped_column(String(10))  # create | update | delete | restore
    values_json: Mapped[dict] = mapped_column(JSON, default=dict)
    before_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    effective_from: Mapped[datetime] = mapped_column(DateTime)
    status: Mapped[str] = mapped_column(String(20), default="pending_approval")  # pending_approval|applied|rejected|void
    note: Mapped[str] = mapped_column(Text, default="")
    applied_row_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    restore_of_row_id: Mapped[str | None] = mapped_column(String(36), nullable=True)


# ---------------------------------------------------------------- v2: integrated payables configuration (spec 4.10)
class Transport(Versioned):
    """How files and messages reach a processor: connect_direct | mq | sftp | folder | webhook."""
    __tablename__ = "transport"
    code: Mapped[str] = mapped_column(String(40))
    name: Mapped[str] = mapped_column(String(120))
    kind: Mapped[str] = mapped_column(String(20))
    config_json: Mapped[dict] = mapped_column(JSON, default=dict)
    pgp_key_code: Mapped[str] = mapped_column(String(60), default="")  # encrypt to this key before sending ("" = no PGP)
    sign: Mapped[bool] = mapped_column(Boolean, default=False)  # sign with the bank key
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)


class Processor(Versioned):
    """A downstream system of record for one or more payment types (spec 8.3)."""
    __tablename__ = "processor"
    code: Mapped[str] = mapped_column(String(40))
    name: Mapped[str] = mapped_column(String(120))
    payment_types: Mapped[list] = mapped_column(JSON, default=list)
    system_of_record: Mapped[bool] = mapped_column(Boolean, default=True)
    inbound_format: Mapped[str] = mapped_column(String(40))  # the format the processor accepts
    ack_formats: Mapped[list] = mapped_column(JSON, default=list)
    transport_code: Mapped[str] = mapped_column(String(40))
    mode: Mapped[str] = mapped_column(String(20), default="batch")  # batch | realtime | on_receipt
    layout_code: Mapped[str] = mapped_column(String(40), default="")  # fixed layout used by the writer, if any
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)


class ProcessingWindow(Versioned):
    __tablename__ = "processing_window"
    code: Mapped[str] = mapped_column(String(40))
    processor_code: Mapped[str] = mapped_column(String(40))
    cutoff_local_time: Mapped[str] = mapped_column(String(5))  # HH:MM
    processing_time: Mapped[str] = mapped_column(String(40), default="")  # free text, e.g. "same day"
    business_days_only: Mapped[bool] = mapped_column(Boolean, default=True)
    send_null_file_if_empty: Mapped[bool] = mapped_column(Boolean, default=False)


class VendorProfile(Versioned):
    """Per processor (and optionally per company) filename and indicator rules (spec 8.4)."""
    __tablename__ = "vendor_profile"
    code: Mapped[str] = mapped_column(String(60))
    profile_name: Mapped[str] = mapped_column(String(60))
    processor_code: Mapped[str] = mapped_column(String(40))
    company_id: Mapped[str] = mapped_column(String(36), default="")  # "" = bank default for the processor
    filename_pay_pattern: Mapped[str] = mapped_column(String(200), default="{profile_name}_pay.{yyyyMMdd}_{HHmmssSSS}")
    filename_ack_pattern: Mapped[str] = mapped_column(String(200), default="{profile_name}_ack.{yyyyMMdd}_{HHmmssSSS}")
    record_indicator_rule: Mapped[str] = mapped_column(String(200), default="")
    pgp_key_code: Mapped[str] = mapped_column(String(60), default="")
    requires_null_file: Mapped[bool] = mapped_column(Boolean, default=False)


class FixedLayout(Versioned):
    """Fixed-width layouts by configuration (check issue A03-style, check print, HIF-style wire, positive pay)."""
    __tablename__ = "fixed_layout"
    code: Mapped[str] = mapped_column(String(40))
    name: Mapped[str] = mapped_column(String(120))
    record_length: Mapped[int] = mapped_column(default=0)  # 0 = variable (no right padding to a fixed length)
    record_types_json: Mapped[dict] = mapped_column(JSON, default=dict)


class PgpKey(Versioned):
    """Public keys for the bank, processors and customers; the bank's private key stays on disk (private_key_ref)."""
    __tablename__ = "pgp_key"
    code: Mapped[str] = mapped_column(String(60))
    name: Mapped[str] = mapped_column(String(120))
    owner: Mapped[str] = mapped_column(String(20))  # bank | processor | company
    owner_ref: Mapped[str] = mapped_column(String(60), default="")  # processor code or company id
    public_key: Mapped[str] = mapped_column(Text, default="")
    fingerprint: Mapped[str] = mapped_column(String(60), default="")
    expires_at: Mapped[date | None] = mapped_column(Date, nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="active")  # active | revoked
    private_key_ref: Mapped[str] = mapped_column(String(200), default="")


class CardProgramTemplate(Versioned):
    __tablename__ = "card_program_template"
    code: Mapped[str] = mapped_column(String(40))
    name: Mapped[str] = mapped_column(String(120))
    network: Mapped[str] = mapped_column(String(10))  # visa | bora
    record_indicator_values: Mapped[list] = mapped_column(JSON, default=list)
    requires_alias_account: Mapped[bool] = mapped_column(Boolean, default=False)
