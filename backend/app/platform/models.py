"""Organisation, identity and platform tables (spec 4.1, 4.2)."""
from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import JSON, BigInteger, Boolean, Date, DateTime, Integer, String, Text, UniqueConstraint, Index
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, Entity, utcnow


# ---------- organisation ----------
class Bank(Entity):
    __tablename__ = "bank"
    name: Mapped[str] = mapped_column(String(120))
    short_name: Mapped[str] = mapped_column(String(40))
    routing_number: Mapped[str] = mapped_column(String(9))
    immediate_origin: Mapped[str] = mapped_column(String(10))
    immediate_destination: Mapped[str] = mapped_column(String(10))
    bic: Mapped[str] = mapped_column(String(11))


class Company(Entity):
    __tablename__ = "company"
    legal_name: Mapped[str] = mapped_column(String(200))
    display_name: Mapped[str] = mapped_column(String(200))
    company_code: Mapped[str] = mapped_column(String(20), unique=True, index=True)
    tax_id_mask: Mapped[str | None] = mapped_column(String(20), nullable=True)
    ach_company_id: Mapped[str | None] = mapped_column(String(10), nullable=True)
    market_segment_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    status: Mapped[str] = mapped_column(String(30), default="active")  # pending_approval|active|suspended|closed
    onboarding_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    relationship_manager_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    contacts_json: Mapped[dict] = mapped_column(JSON, default=dict)
    settings_json: Mapped[dict] = mapped_column(JSON, default=dict)  # dual control, defaults, etc.
    service_package_id: Mapped[str | None] = mapped_column(String(36), nullable=True)


class CompanyService(Entity):
    __tablename__ = "company_service"
    company_id: Mapped[str] = mapped_column(String(36), index=True)
    service_code: Mapped[str] = mapped_column(String(40))
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    settings_json: Mapped[dict] = mapped_column(JSON, default=dict)
    effective_from: Mapped[date | None] = mapped_column(Date, nullable=True)
    effective_to: Mapped[date | None] = mapped_column(Date, nullable=True)


class Account(Entity):
    __tablename__ = "account"
    company_id: Mapped[str] = mapped_column(String(36), index=True)
    account_number_enc: Mapped[str] = mapped_column(Text)
    account_mask: Mapped[str] = mapped_column(String(12))
    routing_number: Mapped[str] = mapped_column(String(9))
    account_type_code: Mapped[str] = mapped_column(String(20))
    currency: Mapped[str] = mapped_column(String(3), default="USD")
    nickname: Mapped[str] = mapped_column(String(120))
    status: Mapped[str] = mapped_column(String(20), default="active")


class CompanyAccountService(Entity):
    __tablename__ = "company_account_service"
    company_id: Mapped[str] = mapped_column(String(36), index=True)
    account_id: Mapped[str] = mapped_column(String(36), index=True)
    service_code: Mapped[str] = mapped_column(String(40))
    flags_json: Mapped[dict] = mapped_column(JSON, default=dict)  # {"credit": true, "debit": false}


class User(Entity):
    __tablename__ = "user"
    realm: Mapped[str] = mapped_column(String(10))  # client | bank
    company_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    login_id: Mapped[str] = mapped_column(String(80), unique=True, index=True)
    password_hash: Mapped[str | None] = mapped_column(Text, nullable=True)
    totp_secret_enc: Mapped[str | None] = mapped_column(Text, nullable=True)
    first_name: Mapped[str] = mapped_column(String(80))
    last_name: Mapped[str] = mapped_column(String(80))
    email: Mapped[str] = mapped_column(String(200))
    phone: Mapped[str | None] = mapped_column(String(40), nullable=True)
    phone_ext: Mapped[str | None] = mapped_column(String(10), nullable=True)
    sms_opt_in: Mapped[bool] = mapped_column(Boolean, default=False)
    status: Mapped[str] = mapped_column(String(30), default="active")  # invited|pending_approval|active|disabled|rejected
    failed_attempts: Mapped[int] = mapped_column(Integer, default=0)
    locked_until: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    preferences_json: Mapped[dict] = mapped_column(JSON, default=dict)  # landing page, dashboard layout, density
    field_meta_json: Mapped[dict] = mapped_column(JSON, default=dict)  # last-modified per profile field
    report_password_enc: Mapped[str | None] = mapped_column(Text, nullable=True)
    extra_company_ids: Mapped[list] = mapped_column(JSON, default=list)  # company switcher
    entitlement_epoch: Mapped[int] = mapped_column(Integer, default=0)  # bump to invalidate caches


class Role(Entity):
    __tablename__ = "role"
    realm: Mapped[str] = mapped_column(String(10))
    company_id: Mapped[str | None] = mapped_column(String(36), nullable=True)  # null => bank-supplied
    code: Mapped[str] = mapped_column(String(60))
    name: Mapped[str] = mapped_column(String(120))
    description: Mapped[str] = mapped_column(Text, default="")
    cloned_from: Mapped[str | None] = mapped_column(String(36), nullable=True)


class RolePermission(Entity):
    __tablename__ = "role_permission"
    role_id: Mapped[str] = mapped_column(String(36), index=True)
    permission: Mapped[str] = mapped_column(String(120))


class UserRole(Entity):
    __tablename__ = "user_role"
    user_id: Mapped[str] = mapped_column(String(36), index=True)
    role_id: Mapped[str] = mapped_column(String(36))


class UserPermissionOverride(Entity):
    __tablename__ = "user_permission_override"
    user_id: Mapped[str] = mapped_column(String(36), index=True)
    permission: Mapped[str] = mapped_column(String(120))
    effect: Mapped[str] = mapped_column(String(5))  # grant | deny


class LimitRule(Entity):
    __tablename__ = "limit_rule"
    scope: Mapped[str] = mapped_column(String(10))  # company | account | user
    scope_id: Mapped[str] = mapped_column(String(36), index=True)
    service: Mapped[str] = mapped_column(String(40))
    per_txn: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    per_day: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    per_batch: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    currency: Mapped[str] = mapped_column(String(3), default="USD")


class MfaDevice(Entity):
    __tablename__ = "mfa_device"
    user_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    type: Mapped[str] = mapped_column(String(10))  # totp | hardware | sms
    serial: Mapped[str | None] = mapped_column(String(40), nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="active")  # unassigned|active|locked|reset
    assigned_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class UserSession(Entity):
    __tablename__ = "user_session"
    user_id: Mapped[str] = mapped_column(String(36), index=True)
    refresh_hash: Mapped[str] = mapped_column(String(64))
    csrf_token: Mapped[str] = mapped_column(String(64))
    last_seen_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    revoke_reason: Mapped[str | None] = mapped_column(String(200), nullable=True)
    device: Mapped[str] = mapped_column(String(300), default="")
    ip: Mapped[str | None] = mapped_column(String(64), nullable=True)
    view_as_company_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    view_as_reason: Mapped[str | None] = mapped_column(String(200), nullable=True)
    active_company_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    trusted: Mapped[bool] = mapped_column(Boolean, default=False)


class AuthToken(Entity):
    """One-time tokens: password reset, enrollment invitations, verification codes."""
    __tablename__ = "auth_token"
    user_id: Mapped[str] = mapped_column(String(36), index=True)
    purpose: Mapped[str] = mapped_column(String(30))  # reset | enroll | verify_email | verify_phone
    token_hash: Mapped[str] = mapped_column(String(64), index=True)
    payload_json: Mapped[dict] = mapped_column(JSON, default=dict)
    expires_at: Mapped[datetime] = mapped_column(DateTime)
    used_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class ApiClient(Entity):
    __tablename__ = "api_client"
    user_id: Mapped[str] = mapped_column(String(36), index=True)
    company_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    name: Mapped[str] = mapped_column(String(120))
    client_id: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    secret_hash: Mapped[str] = mapped_column(Text)
    scopes: Mapped[list] = mapped_column(JSON, default=list)
    status: Mapped[str] = mapped_column(String(20), default="active")
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    rotated_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


# ---------- approvals ----------
class ApprovalPolicy(Entity):
    __tablename__ = "approval_policy"
    company_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    action_type: Mapped[str] = mapped_column(String(60))
    condition_json: Mapped[dict] = mapped_column(JSON, default=dict)  # {"min_amount": 100000}
    approvals_required: Mapped[int] = mapped_column(Integer, default=1)
    approver_roles: Mapped[list] = mapped_column(JSON, default=list)  # role codes (optional narrowing)


class ApprovalRequest(Entity):
    __tablename__ = "approval_request"
    company_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    realm: Mapped[str] = mapped_column(String(10), default="client")
    action_type: Mapped[str] = mapped_column(String(60), index=True)
    entity_type: Mapped[str] = mapped_column(String(60))
    entity_id: Mapped[str] = mapped_column(String(36), index=True)
    entity_version: Mapped[int] = mapped_column(Integer, default=1)
    summary: Mapped[str] = mapped_column(String(300), default="")
    amount_minor: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    currency: Mapped[str | None] = mapped_column(String(3), nullable=True)
    payload_snapshot_json: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(20), default="pending")  # pending|approved|rejected|void|expired|cancelled
    maker_id: Mapped[str] = mapped_column(String(36))
    required_count: Mapped[int] = mapped_column(Integer, default=1)
    approved_count: Mapped[int] = mapped_column(Integer, default=0)
    approve_permission: Mapped[str] = mapped_column(String(120))
    approver_roles: Mapped[list] = mapped_column(JSON, default=list)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    link: Mapped[str] = mapped_column(String(300), default="")


class ApprovalDecision(Entity):
    __tablename__ = "approval_decision"
    request_id: Mapped[str] = mapped_column(String(36), index=True)
    approver_id: Mapped[str] = mapped_column(String(36))
    decision: Mapped[str] = mapped_column(String(10))
    comment: Mapped[str] = mapped_column(Text, default="")
    decided_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


# ---------- audit (append-only, no Entity mixin version bumps) ----------
class AuditEvent(Base):
    __tablename__ = "audit_event"
    seq: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    id: Mapped[str] = mapped_column(String(36), unique=True)
    occurred_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    actor_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    actor_realm: Mapped[str | None] = mapped_column(String(10), nullable=True)
    company_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    on_behalf_company_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    channel: Mapped[str] = mapped_column(String(10))
    action: Mapped[str] = mapped_column(String(80), index=True)
    entity_type: Mapped[str | None] = mapped_column(String(60), nullable=True)
    entity_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    summary: Mapped[str] = mapped_column(String(300), default="")
    link: Mapped[str | None] = mapped_column(String(300), nullable=True)
    before_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    after_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    reason: Mapped[str | None] = mapped_column(String(300), nullable=True)
    outcome: Mapped[str] = mapped_column(String(10), default="success")
    ip: Mapped[str | None] = mapped_column(String(64), nullable=True)
    user_agent: Mapped[str | None] = mapped_column(String(300), nullable=True)
    correlation_id: Mapped[str] = mapped_column(String(36), index=True)
    prev_hash: Mapped[str] = mapped_column(String(128))
    hash: Mapped[str] = mapped_column(String(128))


# ---------- notifications & alerts ----------
class Notification(Entity):
    __tablename__ = "notification"
    user_id: Mapped[str] = mapped_column(String(36), index=True)
    kind: Mapped[str] = mapped_column(String(10))  # message | action | alert
    title: Mapped[str] = mapped_column(String(200))
    body: Mapped[str] = mapped_column(Text, default="")
    link: Mapped[str | None] = mapped_column(String(300), nullable=True)
    read_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class OutboxMessage(Entity):
    """Simulated email / SMS (viewable at /dev/mail)."""
    __tablename__ = "outbox_message"
    channel: Mapped[str] = mapped_column(String(10))  # email | sms
    to_address: Mapped[str] = mapped_column(String(200))
    subject: Mapped[str] = mapped_column(String(200), default="")
    body: Mapped[str] = mapped_column(Text)
    user_id: Mapped[str | None] = mapped_column(String(36), nullable=True)


class AlertDefinition(Entity):
    __tablename__ = "alert_definition"
    code: Mapped[str] = mapped_column(String(60), unique=True)
    name: Mapped[str] = mapped_column(String(120))
    event_type: Mapped[str] = mapped_column(String(60))
    template: Mapped[str] = mapped_column(Text)
    allowed_channels: Mapped[list] = mapped_column(JSON, default=list)
    supports_threshold: Mapped[bool] = mapped_column(Boolean, default=False)
    realm: Mapped[str] = mapped_column(String(10), default="client")
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)


class AlertSubscription(Entity):
    __tablename__ = "alert_subscription"
    user_id: Mapped[str] = mapped_column(String(36), index=True)
    alert_code: Mapped[str] = mapped_column(String(60))
    channels: Mapped[list] = mapped_column(JSON, default=list)
    account_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    threshold_minor: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    last_fired_on: Mapped[date | None] = mapped_column(Date, nullable=True)


class AlertDelivery(Entity):
    __tablename__ = "alert_delivery"
    subscription_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    user_id: Mapped[str] = mapped_column(String(36), index=True)
    channel: Mapped[str] = mapped_column(String(10))
    address: Mapped[str] = mapped_column(String(200))
    subject: Mapped[str] = mapped_column(String(200))
    body: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(20), default="pending")  # pending|sent|retrying|failed|suppressed
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)


class UndeliverableAddress(Entity):
    __tablename__ = "undeliverable_address"
    address: Mapped[str] = mapped_column(String(200), index=True)
    channel: Mapped[str] = mapped_column(String(10))
    reason: Mapped[str] = mapped_column(String(300))
    first_seen: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    last_seen: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    suppressed: Mapped[bool] = mapped_column(Boolean, default=True)
    user_id: Mapped[str | None] = mapped_column(String(36), nullable=True)


# ---------- jobs ----------
class JobDefinition(Entity):
    __tablename__ = "job_definition"
    code: Mapped[str] = mapped_column(String(60), unique=True)
    name: Mapped[str] = mapped_column(String(120))
    description: Mapped[str] = mapped_column(Text, default="")
    cron: Mapped[str | None] = mapped_column(String(60), nullable=True)
    interval_seconds: Mapped[int | None] = mapped_column(Integer, nullable=True)
    paused: Mapped[bool] = mapped_column(Boolean, default=False)
    next_run_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_status: Mapped[str | None] = mapped_column(String(20), nullable=True)
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class JobRun(Entity):
    __tablename__ = "job_run"
    job_code: Mapped[str] = mapped_column(String(60), index=True)
    trigger: Mapped[str] = mapped_column(String(20), default="schedule")  # schedule | manual
    status: Mapped[str] = mapped_column(String(20), default="running")  # running|completed|failed
    started_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    log_excerpt: Mapped[str] = mapped_column(Text, default="")
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    correlation_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    reason: Mapped[str | None] = mapped_column(String(300), nullable=True)


# ---------- storage ----------
class StoredFile(Entity):
    __tablename__ = "stored_file"
    owner_scope: Mapped[str] = mapped_column(String(60), index=True)  # company:<id> | user:<id> | bank
    company_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    path: Mapped[str] = mapped_column(String(400))
    original_name: Mapped[str] = mapped_column(String(300))
    size: Mapped[int] = mapped_column(BigInteger)
    sha512: Mapped[str] = mapped_column(String(128), index=True)
    mime: Mapped[str] = mapped_column(String(120))
    scan_status: Mapped[str] = mapped_column(String(20), default="pending")  # pending|clean|infected|error
    scan_detail: Mapped[str | None] = mapped_column(String(300), nullable=True)
    file_kind: Mapped[str] = mapped_column(String(40), default="upload")  # upload|report|output|statement|...
    retention_until: Mapped[date | None] = mapped_column(Date, nullable=True)
    purged_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    in_vault: Mapped[bool] = mapped_column(Boolean, default=False)
    vault_user_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)


class UploadSession(Entity):
    """Chunked, resumable upload for files over 20 MB."""
    __tablename__ = "upload_session"
    user_id: Mapped[str] = mapped_column(String(36))
    filename: Mapped[str] = mapped_column(String(300))
    total_size: Mapped[int] = mapped_column(BigInteger)
    received: Mapped[int] = mapped_column(BigInteger, default=0)
    temp_path: Mapped[str] = mapped_column(String(400))
    status: Mapped[str] = mapped_column(String(20), default="open")


class IdempotencyRecord(Base):
    __tablename__ = "idempotency_record"
    key: Mapped[str] = mapped_column(String(200), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    status_code: Mapped[int] = mapped_column(Integer)
    body: Mapped[bytes] = mapped_column(Text)
    media_type: Mapped[str] = mapped_column(String(80))


class LlmCallLog(Entity):
    __tablename__ = "llm_call_log"
    feature: Mapped[str] = mapped_column(String(40))
    model: Mapped[str] = mapped_column(String(120))
    prompt_chars: Mapped[int] = mapped_column(Integer)
    response_chars: Mapped[int] = mapped_column(Integer, default=0)
    latency_ms: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(20))


Index("ix_notification_user_kind", Notification.user_id, Notification.kind)
