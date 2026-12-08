"""File transfer and mapping tables (spec 4.5)."""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import JSON, Boolean, DateTime, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Entity, utcnow


class SftMailbox(Entity):
    __tablename__ = "sft_mailbox"
    company_id: Mapped[str] = mapped_column(String(36), index=True)
    direction: Mapped[str] = mapped_column(String(10))  # inbound | outbound
    name: Mapped[str] = mapped_column(String(120))
    allowed_file_types: Mapped[list] = mapped_column(JSON, default=list)  # extensions
    max_size_mb: Mapped[int] = mapped_column(Integer, default=50)
    default_profile_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    purpose: Mapped[str] = mapped_column(String(40), default="general")  # ach|positivepay|payments|general


class SftTransfer(Entity):
    __tablename__ = "sft_transfer"
    company_id: Mapped[str] = mapped_column(String(36), index=True)
    mailbox_id: Mapped[str] = mapped_column(String(36), index=True)
    stored_file_id: Mapped[str] = mapped_column(String(36))
    reference: Mapped[str] = mapped_column(String(24), unique=True, index=True)
    file_name: Mapped[str] = mapped_column(String(300))
    direction: Mapped[str] = mapped_column(String(10))
    status: Mapped[str] = mapped_column(String(20), index=True)
    status_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    mapping_profile_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    mapping_run_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    receipt_json: Mapped[dict] = mapped_column(JSON, default=dict)
    safety_json: Mapped[dict] = mapped_column(JSON, default=dict)
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    acknowledged_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    downloaded_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    channel: Mapped[str] = mapped_column(String(10), default="web")
    sent_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    correlation_id: Mapped[str | None] = mapped_column(String(36), nullable=True)


class MappingProfile(Entity):
    __tablename__ = "mapping_profile"
    company_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)  # null => bank-wide
    name: Mapped[str] = mapped_column(String(160))
    description: Mapped[str] = mapped_column(Text, default="")
    source_kind: Mapped[str] = mapped_column(String(20))
    target_format: Mapped[str] = mapped_column(String(40))
    status: Mapped[str] = mapped_column(String(20), default="draft")  # draft|pending_approval|published|retired
    current_version_id: Mapped[str | None] = mapped_column(String(36), nullable=True)  # latest published
    draft_version_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    replacement_profile_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    sample_file_id: Mapped[str | None] = mapped_column(String(36), nullable=True)


class MappingProfileVersion(Entity):
    __tablename__ = "mapping_profile_version"
    profile_id: Mapped[str] = mapped_column(String(36), index=True)
    version_no: Mapped[int] = mapped_column(Integer)
    definition_json: Mapped[dict] = mapped_column(JSON)
    canvas_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)  # nodes, edges, positions (spec 11.5); rebuilt from the definition when empty
    status: Mapped[str] = mapped_column(String(20), default="draft")  # draft|pending_approval|published|superseded|rejected
    published_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    published_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    change_note: Mapped[str] = mapped_column(Text, default="")


class MappingLookupTable(Entity):
    __tablename__ = "mapping_lookup_table"
    company_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    name: Mapped[str] = mapped_column(String(80))
    rows_json: Mapped[list] = mapped_column(JSON, default=list)  # [{"key": "01", "value": "ach"}]
    history_json: Mapped[list] = mapped_column(JSON, default=list)  # prior versions


class MappingRun(Entity):
    __tablename__ = "mapping_run"
    company_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    profile_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    profile_version_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    input_file_id: Mapped[str] = mapped_column(String(36))
    input_name: Mapped[str] = mapped_column(String(300), default="")
    output_file_ids: Mapped[list] = mapped_column(JSON, default=list)
    status: Mapped[str] = mapped_column(String(20), default="queued", index=True)
    # queued|running|review|completed|failed|cancelled|needs_profile|ambiguous
    stage: Mapped[str] = mapped_column(String(20), default="detect")
    stages_json: Mapped[list] = mapped_column(JSON, default=list)  # [{stage, status, ms}]
    stats_json: Mapped[dict] = mapped_column(JSON, default=dict)
    records_json: Mapped[list] = mapped_column(JSON, default=list)  # canonical records w/ status (for review & fixes)
    source_rows_json: Mapped[dict] = mapped_column(JSON, default=dict)  # rejected rows' raw values, by row no
    candidates_json: Mapped[list] = mapped_column(JSON, default=list)
    purpose: Mapped[str] = mapped_column(String(20), default="sft")  # sft|payment_import|test|positivepay|ops
    test_run: Mapped[bool] = mapped_column(Boolean, default=False)
    control_input_json: Mapped[dict] = mapped_column(JSON, default=dict)
    rerun_of: Mapped[str | None] = mapped_column(String(36), nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    correlation_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    triggered_by: Mapped[str | None] = mapped_column(String(36), nullable=True)


class MappingRunIssue(Entity):
    __tablename__ = "mapping_run_issue"
    run_id: Mapped[str] = mapped_column(String(36), index=True)
    source_row: Mapped[int | None] = mapped_column(Integer, nullable=True)
    source_column: Mapped[str | None] = mapped_column(String(120), nullable=True)
    severity: Mapped[str] = mapped_column(String(10))
    rule: Mapped[str] = mapped_column(String(60))
    message: Mapped[str] = mapped_column(Text)
    original_value: Mapped[str | None] = mapped_column(Text, nullable=True)
    resolved: Mapped[bool] = mapped_column(Boolean, default=False)


class MappingLineage(Entity):
    __tablename__ = "mapping_lineage"
    run_id: Mapped[str] = mapped_column(String(36), index=True)
    output_record_ref: Mapped[str] = mapped_column(String(80))
    source_row_numbers: Mapped[list] = mapped_column(JSON, default=list)


class DeliveryRoute(Entity):
    __tablename__ = "delivery_route"
    name: Mapped[str] = mapped_column(String(120))
    target_format: Mapped[str] = mapped_column(String(40), index=True)
    adapter: Mapped[str] = mapped_column(String(20))  # folder_drop | rest_webhook | sftp_stub
    config_json: Mapped[dict] = mapped_column(JSON, default=dict)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)


class DeliveryAttempt(Entity):
    __tablename__ = "delivery_attempt"
    run_id: Mapped[str] = mapped_column(String(36), index=True)
    route_id: Mapped[str] = mapped_column(String(36))
    output_file_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    file_ref: Mapped[str] = mapped_column(String(80), default="")  # id embedded in output (MsgId / file id)
    status: Mapped[str] = mapped_column(String(20))  # delivered|failed|retrying|acknowledged|rejected
    attempt_no: Mapped[int] = mapped_column(Integer, default=1)
    response: Mapped[str] = mapped_column(Text, default="")
    at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    next_retry_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    correlation_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
