"""Transition kit (spec 4.8, 12)."""
from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import JSON, Boolean, Date, DateTime, Float, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Entity

STAGES = ["discovered", "artefacts_collected", "profiles_built", "connected", "shadow_running", "parity_reached", "cutover_approved", "live",
          "legacy_decommissioned"]
STAGE_LABELS = {"discovered": "Discovered", "artefacts_collected": "Artefacts collected", "profiles_built": "Profiles built", "connected": "Connected",
                "shadow_running": "Shadow running", "parity_reached": "Parity reached", "cutover_approved": "Cutover approved", "live": "Live",
                "legacy_decommissioned": "Legacy decommissioned"}


class MigrationCase(Entity):
    __tablename__ = "migration_case"
    company_id: Mapped[str] = mapped_column(String(36), index=True)
    legacy_customer_ref: Mapped[str] = mapped_column(String(60), default="")
    wave: Mapped[str] = mapped_column(String(40), default="Wave 1")
    stage: Mapped[str] = mapped_column(String(30), default="discovered", index=True)
    owner_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    target_cutover_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    route: Mapped[str] = mapped_column(String(10), default="legacy")  # legacy | shadow | live
    rollback_route_json: Mapped[dict] = mapped_column(JSON, default=dict)
    rollback_until: Mapped[date | None] = mapped_column(Date, nullable=True)
    mapping_profile_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    target_format: Mapped[str] = mapped_column(String(40), default="nacha")
    readiness_json: Mapped[dict] = mapped_column(JSON, default=lambda: {"consecutive_files": 10, "field_parity_min": 99.9})
    contacts_json: Mapped[list] = mapped_column(JSON, default=list)
    checklist_json: Mapped[dict] = mapped_column(JSON, default=dict)
    stage_history_json: Mapped[list] = mapped_column(JSON, default=list)
    planned_note: Mapped[str] = mapped_column(Text, default="")
    pending_action: Mapped[str | None] = mapped_column(String(20), nullable=True)  # cutover | rollback while waiting for approval


class LegacyArtifact(Entity):
    __tablename__ = "legacy_artifact"
    migration_case_id: Mapped[str] = mapped_column(String(36), index=True)
    kind: Mapped[str] = mapped_column(String(30))  # legacy_profile_export|sample_input|legacy_output|filename_convention|channel_config
    stored_file_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    file_name: Mapped[str] = mapped_column(String(200), default="")
    notes: Mapped[str] = mapped_column(Text, default="")


class ExamplePair(Entity):
    __tablename__ = "example_pair"
    migration_case_id: Mapped[str] = mapped_column(String(36), index=True)
    input_file_id: Mapped[str] = mapped_column(String(36))
    expected_output_file_id: Mapped[str] = mapped_column(String(36))
    target_format: Mapped[str] = mapped_column(String(40), default="nacha")
    label: Mapped[str] = mapped_column(String(200), default="")


class ShadowRun(Entity):
    __tablename__ = "shadow_run"
    migration_case_id: Mapped[str] = mapped_column(String(36), index=True)
    mapping_profile_version_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    input_file_id: Mapped[str] = mapped_column(String(36))
    input_name: Mapped[str] = mapped_column(String(200), default="")
    legacy_output_file_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    new_output_file_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    parity_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    hard_checks_ok: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    diff_json: Mapped[dict] = mapped_column(JSON, default=dict)
    verdict: Mapped[str] = mapped_column(String(20), default="waiting")  # waiting | match | mismatch | explained | error
    source: Mapped[str] = mapped_column(String(20), default="bank")  # bank | agent | sftp | api
    business_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    rerun_of: Mapped[str | None] = mapped_column(String(36), nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)


class ParityRule(Entity):
    __tablename__ = "parity_rule"
    migration_case_id: Mapped[str] = mapped_column(String(36), index=True)
    rule: Mapped[str] = mapped_column(String(20))  # ignore_field | tolerance | normalise
    config_json: Mapped[dict] = mapped_column(JSON, default=dict)  # {"field": "header.file_creation_date"} | {"field", "amount"} | {"field", "how"}
    reason: Mapped[str] = mapped_column(Text, default="")
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class SdkInstallation(Entity):
    __tablename__ = "sdk_installation"
    company_id: Mapped[str] = mapped_column(String(36), index=True)
    client_id: Mapped[str] = mapped_column(String(64), default="")
    sdk_kind: Mapped[str] = mapped_column(String(20))  # python | typescript | cli | agent | widget
    sdk_version: Mapped[str] = mapped_column(String(30), default="")  # "version" is the optimistic-lock column
    host_label: Mapped[str] = mapped_column(String(120), default="")
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    mode: Mapped[str] = mapped_column(String(20), default="direct")  # direct | dual_send | shadow_only
    remote_config_allowed: Mapped[bool] = mapped_column(Boolean, default=False)
    desired_mode: Mapped[str | None] = mapped_column(String(20), nullable=True)  # pushed from the bank, applied at next heartbeat
    folders_json: Mapped[dict] = mapped_column(JSON, default=dict)
    files_sent: Mapped[int] = mapped_column(Integer, default=0)
