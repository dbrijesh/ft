# TreasuryHub: Build Specification

Working name: **TreasuryHub**. Rename freely.

TreasuryHub is a commercial online-banking and treasury platform for business clients and the bank staff who serve them. Clients use it to see balances and reports, send payments, exchange files with the bank, and manage their own users. Bank staff use it to onboard companies, control entitlements, configure services, and run daily operations.

Three capabilities carry the most weight:

1. **Integrated payables.** One intake for payment files that can hold ACH, check, wire and commercial card payments together. TreasuryHub validates the file, splits it by payment type, separates batch from real-time items, translates each part to the format its downstream processor expects, sends it over the right transport, and returns acknowledgements and status to the right customer.
2. **Visual file mapping.** Clients upload files in whatever layout their ERP produces. A visual mapping canvas turns that layout into a standard format, with live previews of real values flowing through each step.
3. **Transition kit.** Existing customers already send files to a legacy platform with mappings set up there. The transition kit moves them across with as little change on their side as possible: an SDK and agent, a compatible SFTP endpoint, import of legacy mappings, mapping inferred from old input and output files, and a shadow-run mode that proves parity before cutover.

This document is written to be handed to Claude Code. Section 0 explains how to use it.

---

## 0. Instructions for the builder (Claude Code)

1. Build in the phase order in section 21. Finish each phase's acceptance criteria before starting the next.
2. Keep this file at `docs/SPEC.md`. Where something here is ambiguous, pick the simplest option that meets the acceptance criteria and record it in `docs/DECISIONS.md` (one line per decision).
3. Every state-changing action goes through three platform services: the entitlement check, the approval engine and the audit log (section 5). No module writes around them.
4. TreasuryHub is **not the system of record** for payments. Each payment type has a downstream processor that owns the final state. TreasuryHub owns intake, validation, translation, routing, tracking and customer-facing status.
5. All downstream processors and transports are mocked locally (section 19). Each mock sits behind the same interface a real connector would use, so real connectors can be swapped in later without touching module code.
6. Never use real account numbers, card numbers, routing numbers or personal data. All seed and test data comes from the synthetic data generator.
7. The app runs locally with one command per side, on SQLite, with no Docker. Keep the data layer behind SQLAlchemy so PostgreSQL can be swapped in through config.
8. AI features are optional. With no `OPENROUTER_API_KEY`, each AI feature falls back to its rule-based path and the UI hides AI controls.
9. Write tests alongside code. Each phase ends with its journey tests passing (section 23).

---

## 1. Product scope

| # | Area | What it lets people do |
|---|------|------------------------|
| A | Home | Land after login, see what needs attention, jump to any entitled area |
| B | Account information and reporting | Balances, transactions, standard and custom reports, schedules, account groups, exports |
| C | Integrated payables and payments | Upload mixed payment files or key payments one at a time; track each item to its processor and back |
| D | Acknowledgements and status | Receive processor acknowledgements and returns, translate them, route them to the right customer in the format they chose |
| E | Secure file transfer and channels | Exchange files over web, desktop agent, SFTP, FTPS, PGP-encrypted FTP, Connect:Direct, and API; notify by email, SMS and fax |
| F | Visual file mapping | Build, test, version and publish mappings on a visual canvas; run them on every inbound file |
| G | Transition kit | Move existing customers from the legacy upload and mapping setup with SDK, agent, compatible endpoints, mapping import and shadow runs |
| H | Positive pay | Check issue files, exceptions, pay or return decisions |
| I | Company and user administration | Onboard companies, manage users, roles, limits and approvals |
| J | Operations | Audit, file and message monitoring, wire end-of-day board, scheduled jobs, MFA devices, migration cockpit |
| K | Bank configuration | Routing directories, processors, transports, processing windows, vendor profiles, PGP keys, alerts, services, holidays |
| L | My settings | Profile, history, alert subscriptions, personal file vault, API clients and devices |
| M | AI assistance | Mapping suggestions, natural-language reporting, payment anomaly flags, ops triage, parity diff explanation |

**Two portals, one codebase.** Client portal at `/app` for users of client companies. Bank portal at `/bank` for bank staff, with its own login realm and role set. A bank user can "view as" a client company for support, read-only by default, always audit-logged with a reason code.

---

## 2. Users, roles and entitlements

### 2.1 Personas

| Persona | Portal | Typical work |
|---------|--------|--------------|
| Client administrator | Client | Adds users, sets limits, approves admin changes |
| Payment maker | Client | Builds payments, uploads payment files |
| Payment approver | Client | Approves or rejects payments and files |
| Reporting user | Client | Balances and reports |
| File transfer user | Client | Sends and receives files, maintains mapping profiles |
| Client IT integrator | Client | Installs the SDK or agent, manages API credentials and PGP keys |
| Relationship manager | Bank | Onboards companies, assigns service packages |
| Implementation specialist | Bank | Builds mappings for customers, runs migrations and shadow runs |
| Bank operations analyst | Bank | Watches files and messages, resolves failures, works the wire end-of-day board |
| Bank administrator | Bank | Bank-wide configuration |
| Bank security officer | Bank | MFA devices, user locks, keys, audit review |
| Auditor | Bank | Read-only access to audit and history |

### 2.2 Entitlement model

A user can act only if all four layers allow it:

1. **Bank grants the company a service** (for example Integrated Payables with ACH, checks and cards enabled, wires disabled).
2. **Company enables the service on specific accounts** (for example ACH debits only from the account ending 4401).
3. **Company administrator gives the user a role plus overrides.**
4. **Limits** per transaction, per day and per file at company, account and user level. The lowest limit wins.

Permissions are strings `<service>.<resource>.<action>`, for example `ip.file.upload`, `ip.file.approve`, `ach.payment.create`, `wire.payment.release`, `card.payment.create`, `mapping.profile.publish`, `transition.shadow.manage`, `admin.user.create`.

One function serves every endpoint:

```python
check(user, permission, *, company_id, account_id=None, amount=None) -> Decision
# Decision(allowed: bool, reason: str, limit_remaining: Decimal | None)
```

The engine also returns the user's entitled navigation destinations. Destinations the user lacks are hidden. A direct URL to one returns a 403 page that says in plain words which access is missing and who can grant it.

### 2.3 Dual control

Configurable per company and action type: payments or files over a threshold, templates, user and limit changes, mapping profile publishing, transport and key changes, cutover of a migrating customer. Bank-side configuration changes are always dual-controlled. Makers cannot approve their own items.

---

## 3. Technology and repo layout

| Layer | Choice |
|-------|--------|
| Frontend | React 18, TypeScript, Vite, React Router, TanStack Query, TanStack Table, React Hook Form + Zod, Tailwind CSS |
| Visual canvas | React Flow (`@xyflow/react`) with elkjs for auto-layout; Monaco editor for expressions and raw format previews |
| Backend | Python 3.12, FastAPI, Pydantic v2, SQLAlchemy 2 (async), Alembic |
| Database | SQLite locally (`./data/treasuryhub.db`), PostgreSQL-ready |
| Jobs | APScheduler in-process for local; job table so a separate worker can take over |
| Messaging | `MessageTransport` interface; local implementation is a SQLite-backed queue with named queues, so MQ semantics (put, get, correlation ID, reply-to, backout count) can be tested |
| File storage | `StorageBackend` interface over `./data/vault/` |
| Crypto | `pgpy` for PGP encrypt, decrypt, sign, verify; `cryptography` for AES-256-GCM field encryption; SHA-512 file hashing |
| Auth | Login ID + password (argon2), TOTP MFA (pyotp), hardware-token serial support, JWT access token (15 min) + httpOnly refresh cookie |
| SFTP endpoint | `asyncssh` server for the compatible SFTP endpoint (section 12.4) |
| Expression language | `lark` parser |
| Formats | lxml + XSD for ISO 20022; in-house writers and parsers for NACHA, BAI2, X12 820/997/824, fixed-width layouts |
| AI | OpenRouter via `httpx` behind `LLMClient` |
| PDF | WeasyPrint or ReportLab, with password protection via `pypdf` |
| Excel | openpyxl |
| Tests | pytest + httpx, Vitest, Playwright |

```
treasuryhub/
  docs/SPEC.md, docs/DECISIONS.md
  backend/
    app/
      core/            # config, security, db, errors, pagination
      platform/        # entitlements, approvals, audit, notifications, scheduler,
                       # storage, crypto, idempotency, calendar_windows
      modules/
        home/ reporting/ payables/ acks/ sft/ mapping/ transition/
        positivepay/ admin_company/ operations/ bank_config/ settings/ ai/
      formats/         # nacha, bai2, iso20022, x12_820, x12_997, x12_824, csv_vendor,
                       # fixed_layout (configurable), checkissue, hif_wire, positivepay
      transports/      # folder_drop, connect_direct_sim, mq_sim, sftp_client_sim,
                       # rest_webhook, email_sim, sms_sim, fax_sim
      processors/      # one connector per downstream processor (section 8.3)
      sftp_server/     # compatible SFTP endpoint
      seed/
    mocks/             # mock downstream ecosystem (section 19)
    tests/
  frontend/
    src/
      app/ bank/ components/ features/<module>/ canvas/ lib/api/ lib/auth/
    tests/e2e/
  sdk/
    python/            # treasuryhub-sdk (pip)
    typescript/        # @treasuryhub/sdk (npm)
    cli/               # `thub` command, built on the Python SDK
    agent/             # folder-watch agent, built on the Python SDK
    widget/            # embeddable upload web component
  samples/
  Makefile             # make dev | test | seed | reset | mocks
```

Each backend module has `models.py`, `schemas.py`, `service.py`, `router.py`, `tests/`. Routers stay thin.

---

## 4. Core data model

Every table has `id` (UUID string), `created_at`, `created_by`, `updated_at`, `updated_by`, `version`. Money is integer minor units plus currency. Account and card identifiers are encrypted with AES-256-GCM and shown masked (last 4).

### 4.1 Organisation and identity

`bank`, `company`, `company_service`, `account`, `company_account_service`, `user` (realm client|bank), `role`, `role_permission`, `user_role`, `user_permission_override`, `limit_rule`, `mfa_device` (type totp|hardware|sms, serial, status).

### 4.2 Platform

`approval_policy`, `approval_request`, `approval_decision`, `audit_event` (hash-chained, see 5.4), `notification`, `alert_definition`, `alert_subscription`, `alert_delivery`, `undeliverable_address`, `job_definition`, `job_run`, `stored_file` (sha512, size, mime, scan_status, pgp_state, retention_until), `pgp_key` (owner: bank|company|processor, fingerprint, public_key, private_key_ref for bank keys only, expires_at, status).

### 4.3 Reporting

`balance_snapshot`, `transaction`, `report_definition`, `report_run`, `report_schedule`, `transaction_group`.

### 4.4 Integrated payables and payments

- `payment_file` (company_id, channel, stored_file_id, original_filename, mapping_run_id, status, item_count, total_amount, by_type_json, duplicate_of, received_at)
- `payment` (company_id, payment_file_id nullable, type: ach|check|wire_domestic|wire_intl_usd|card, mode: batch|realtime, status, from_account_id, amount, currency, value_date, beneficiary_json, remittance_json, record_indicator, buyer_id, template_id, idempotency_key, duplicate_of, processor_id, processor_ref, fed_ref)
- `payment_event` (payment_id, from_status, to_status, actor, source: user|system|processor, reason, at)
- `outbound_file` (processor_id, vendor_profile_id, company_id, filename, format, stored_file_id, item_count, total_amount, window_id nullable, status, transport_id, sent_at, ack_status)
- `outbound_file_item` (outbound_file_id, payment_id)
- `ach_batch`, `ach_entry` (as standard NACHA structures)
- `card_program` (company_id, network: visa|bora, buyer_id, record_indicator_values, vendor_profile_id, status)
- `lodged_account` (card_program_id, default_card_account_enc, alias_account_number, status). Card numbers never leave TreasuryHub in BORA files; VISA payments post to the lodged account.
- `check_stock` (company_id, logo_file_id, signature_file_id, layout_id)
- `payment_template`, `beneficiary`, `company_map`
- `wire_message` (payment_id, direction: out|in, msg_type: FTREQ|FTRINF|FTRREP, correlation_id, payload, queue, status, at)

### 4.5 Acknowledgements

- `ack_record` (source_processor_id, vendor_profile_id, format: x12_997|x12_824|csv|nacha_return|mq_reply, stored_file_id nullable, received_at, parse_status)
- `ack_item` (ack_record_id, outbound_file_id nullable, payment_id nullable, level: file|batch|item, result: accepted|accepted_with_errors|rejected, codes_json, message)
- `customer_ack_delivery` (ack_record_id, company_id, format, channel, filename, status, delivered_at)

### 4.6 File transfer and channels

`sft_mailbox` (company_id, direction, name, allowed_types, max_size_mb, require_pgp, default_mapping_profile_id, filename_rule), `sft_transfer`, `channel_endpoint` (company_id, kind: web|desktop_agent|sftp|ftps|ftp_pgp|connect_direct|api|email|fax|sms, config_json, ip_allowlist, status).

### 4.7 Mapping

`mapping_profile`, `mapping_profile_version` (definition_json **and** canvas_json, see 11.5), `mapping_lookup_table`, `mapping_run`, `mapping_run_issue`, `mapping_lineage`.

### 4.8 Transition

- `migration_case` (company_id, legacy_customer_ref, wave, stage, owner_id, target_cutover_date, rollback_route_json)
- `legacy_artifact` (migration_case_id, kind: legacy_profile_export|sample_input|legacy_output|filename_convention|channel_config, stored_file_id, notes)
- `example_pair` (migration_case_id, input_file_id, expected_output_file_id, target_format)
- `shadow_run` (migration_case_id, mapping_profile_version_id, input_file_id, legacy_output_file_id, new_output_file_id, parity_score, diff_json, verdict: match|mismatch|explained)
- `parity_rule` (migration_case_id, rule: ignore_field|tolerance|normalise, config_json, reason) for known, accepted differences such as file creation timestamps
- `sdk_installation` (company_id, client_id, sdk_kind: python|typescript|cli|agent|widget, version, host_label, last_seen_at, mode: direct|dual_send|shadow_only)

### 4.9 Positive pay

`check_issue`, `pp_exception`.

### 4.10 Bank configuration

`routing_directory`, `bic_directory`, `market_segment`, `service`, `service_package`, `service_package_item`, `account_type`, `bai_type_code`, `holiday_calendar`, `cutoff_time`, `delivery_channel`, `bank_setting`, plus:

- `processor` (code, name, payment_types, system_of_record: bool, inbound_format, ack_formats, transport_id, mode: batch|realtime|on_receipt)
- `transport` (kind, config_json, pgp_key_id, enabled)
- `processing_window` (processor_id, cutoff_local_time, processing_time, business_days_only, send_null_file_if_empty)
- `vendor_profile` (processor_id, company_id nullable, profile_name, filename_pay_pattern, filename_ack_pattern, record_indicator_rule, pgp_key_id)
- `fixed_layout` (name, record_types_json) used for check issue, check print, wire host and positive-pay layouts so layouts change by configuration

All bank configuration rows are versioned with effective dates. Reads ask "as of when" (default now). Restoring a prior version and scheduling future changes both come from this.

---

## 5. Platform services

### 5.1 Authentication and session

- Login ID + password, then second factor: TOTP app, hardware token serial (simulated codes in dev), or SMS code (simulated). Lock after 5 failed attempts for 15 minutes (configurable).
- Forgot-password flow via email outbox, viewable at `/dev/mail`.
- 15-minute idle timeout with warning at 13 minutes. After re-login, return to the page the user was on.
- One active session per user. Channel IP allow-lists apply to web and file channels where the company has set them.
- Land on **My History** after login; users can set the dashboard as landing page.

### 5.2 Entitlement engine

FastAPI dependency `Depends(require("ach.payment.create"))`. Resolved permission set cached per request and invalidated on any role or entitlement change. `GET /me/entitlements` feeds menus and button states.

### 5.3 Approval engine

`submit(action_type, entity, payload)` matches an approval policy, freezes a payload snapshot, moves the entity to `pending_approval`. `decide(...)` enforces entitlement, maker ≠ approver, one decision per approver. Enough approvals call the module's `on_approved`; one reject ends it. Entity version change voids the request. Requests expire after 5 business days or at the relevant cut-off. The dashboard Action Center lists all requests the user can decide.

### 5.4 Audit log

Append-only, each row carrying `prev_hash` and `hash = sha512(prev_hash + canonical_json(row))`. Nightly chain verification; a break raises an operations alert. Logged: logins and failures, every create, update and delete, approvals, file uploads, downloads, map runs, outbound sends, ack routing, report runs, "view as" sessions, entitlement, limit, key and transport changes. Sensitive fields masked. Every request carries a `correlation_id` stamped on audit rows, jobs, messages and deliveries, so one customer file can be traced end to end.

**Monthly audit export:** a scheduled job produces a CSV of user-administration changes and user activity for the month and sends it over the configured internal transport (Connect:Direct simulator by default).

### 5.5 Notifications and alerts

In-app streams: Messages, Actions, Alerts. Channels: in-app, email (with optional password-protected PDF attachment for reports and acknowledgement summaries), SMS, fax (simulated). Retries at 1, 5 and 30 minutes; three permanent failures mark the address undeliverable until fixed.

### 5.6 Storage, crypto and file safety

- Store each file once under a content-hash path.
- On every inbound file: allow-list check on type and size, SHA-512 hash, malware scan (ClamAV if reachable, else a stub that flags the EICAR string), PGP decrypt and signature verify when the channel requires PGP.
- On every outbound file to a processor: PGP encrypt with the processor's public key and sign with the bank key when the transport requires it.
- Duplicate file check: same SHA-512 from the same company within 30 days, or same customer filename and same item count and total within 3 days. Policy per company: warn, hold for approval, or reject.
- Retention per file type; nightly purge job logged.

### 5.7 Processing windows and calendar

`platform/calendar_windows.py` answers: is this a business day, next business day, next window for a processor, is a date within the future-dating limit. Rules (all configurable, these are defaults):

| Rule | Default |
|------|---------|
| Future-dated ACH, card and wire payments | up to 33 calendar days ahead |
| Value date in the past | rejected |
| ACH windows | cut-offs 11:00, 18:00, 20:00 local; items after the last cut-off roll to the next business day |
| Check windows | cut-offs 11:00 and 20:00 |
| Commercial card | sent on receipt, no batching |
| Wires | sent in real time during business hours; received outside hours are held and released at opening |
| ACH null file | if a window has no activity for a vendor profile that requires it, send a NULL file |

### 5.8 Idempotency, lists and errors

- `Idempotency-Key` on all create endpoints, 24-hour replay window.
- Server-side pagination with page sizes 10, 20, 50; sort and filter params; every list has a written empty state and CSV export.
- One error envelope `{ error: { code, message, field_errors[], correlation_id } }`. Inline field errors plus summary. Money-moving actions have a review step that restates amount, account, beneficiary and date. Every success shows a reference number. Cancel before submit leaves nothing saved except an explicit draft.

---

## 6. Module A: Home

- **My History**: the user's recent actions from the audit log, filterable, each linked to its item.
- **Dashboard widgets** (show, hide, reorder; layout saved per user):
  - Navigation Center: most-used and pinned destinations
  - Message Center: unread messages and bank notices
  - Action Center: approvals waiting, files held for review, positive-pay decisions due, mapping failures, migration tasks
  - Balances: prior-day and current-day available by account and currency
  - Payables today: a small flow graphic (rendered with React Flow, read-only) showing today's files splitting into ACH, check, wire and card lanes with counts, totals and status per lane
  - Acknowledgements: files acknowledged, pending, rejected
- **Navigation**: left nav with Dashboard, Account Information, Payments & Payables, Secure File Transfer, Administration, My Settings, System (bank). Global search finds destinations by name.

---

## 7. Module B: Account information and reporting

- **BAI2 ingest** from the core (simulated drops into `./data/inbound/bai/`), with group and file control totals checked; mismatch rejects the file and alerts operations.
- **Standard reports**: Previous Day Balance, Previous Day Detail, Current Day, Early-Day Summary ("Sunrise": yesterday's positions, today's scheduled debits, positive-pay exceptions due), ACH activity with returns and notifications of change, Integrated Payables activity (by file, type, processor, status; source totals and SEC code volumes for ACH).
- **Report Plus builder**: data set, columns, filters, grouping, subtotals, sort, 50-row live preview, save private or shared.
- **Delivery**: schedule any saved report; deliver to file vault, email (link or password-protected PDF), outbound SFT mailbox, or webhook. Failed runs retry once then alert the owner.
- **Transaction groups**: bank groups and company groups, static or rule-based, usable in every account picker.
- Downloads and prints are audit-logged and follow retention rules.

---

## 8. Module C: Integrated payables and payments

### 8.1 Intake

A payment file can arrive through any channel in section 10. Every file follows one path:

```
receive → decrypt/verify → scan → hash + duplicate check → store
→ map (section 11) to canonical payment records
→ validate file level (items and dollars match control totals, dates, limits)
→ validate item level (per payment type rules)
→ approval (if company policy requires)
→ split by payment type and by mode (batch | realtime | on_receipt)
→ route each part to its processor connector
→ track acknowledgements and status per item
→ return acknowledgements to the customer
```

Single payments keyed in the UI enter at the "validate item level" step and follow the same path.

**Payment type detection** comes from the mapping: the profile sets `payment_type` per record, usually from a method code column. For cards, a **record indicator** in the customer's file decides whether the payment goes to VISA or BORA (mapped to `card.network` via a lookup on the indicator value, configured per card program).

### 8.2 Validations

File level: duplicate file check, record count and total match the file's own control totals (or the totals the user typed at upload), file within company daily limit, no mixing of customers in one file.

Item level (common): amount > 0, value date not in the past and within 33 days, from-account entitled for the payment type, user and account limits, duplicate item check (same beneficiary, amount, date within 3 days → warn).

Per type:

| Type | Extra checks |
|------|--------------|
| ACH | Routing in directory and ACH-enabled, ABA checksum, SEC code allowed for company (PPD, CCD, CTX; IAT is excluded), transaction code fits account type, addenda length |
| Check | Payee name and address present, check number unique per account, check stock configured, remittance detail within layout limits |
| Wire domestic | Beneficiary bank ABA is Fedwire-enabled, beneficiary name and account present, OBI length |
| Wire international (USD only) | BIC valid and in directory, IBAN checksum where the country uses IBAN, currency must be USD (non-USD is excluded) |
| Card | Company has an active card program for the network, buyer ID present, supplier mapped, no card number present in the file for BORA; VISA uses the lodged account |

Errors follow the profile's error policy: reject file, reject items and continue, or hold for review.

### 8.3 Processor routing

Processors are configured in Bank Configuration. Defaults seeded to mirror the target estate:

| Payment type | Processor (system of record) | Outbound format | Transport | Mode |
|--------------|------------------------------|-----------------|-----------|------|
| ACH | ACH processor (PEP+ style) | NACHA | Connect:Direct simulator via managed file transfer | Batch per window, NULL file when empty |
| Check | Check print and issue processor (Broadridge style) | Check issue fixed layout ("A03-style", configurable) plus print file with remittance, logo and signature references | Connect:Direct simulator | Batch per window |
| Wire (domestic and USD international) | Wire host (PAYplus style) then Fed | Wire host message (HIF-style fixed layout, configurable) wrapped in FTREQ | MQ simulator, request queue and reply queue | Real time in business hours |
| Card, VISA | VISA | X12 EDI 820 | Connect:Direct simulator to a card gateway (Momentum style) then VISA | On receipt |
| Card, BORA | BORA | Vendor CSV | Connect:Direct simulator to the card gateway then BORA | On receipt |
| Settlement | Payer Direct Hub | CSV settlement file | Folder drop | Daily |

Each processor connector implements:

```python
class ProcessorConnector(Protocol):
    code: str
    def build_outbound(self, items: list[CanonicalPayment], ctx: SendContext) -> list[OutboundFile]: ...
    def send(self, outbound: OutboundFile) -> SendResult: ...
    def parse_ack(self, raw: bytes, meta: AckMeta) -> AckRecord: ...
```

The HIF-style wire layout and the A03-style check layout are defined as `fixed_layout` configuration because the real specifications are owned by the processors; the seeded layouts are plausible placeholders, and swapping in the real field map is a configuration change.

### 8.4 Filename isolation and no commingling

- Every outbound file contains one customer's data only. The splitter groups by `(company, processor, vendor_profile, window)` and never across companies.
- Outbound filenames come from the vendor profile pattern. Defaults:
  - Payments: `{profile_name}_pay.{yyyyMMdd}_{HHmmssSSS}`, with VISA and BORA prefixes: `visa_{profile_name}_pay…`, `bora_{profile_name}_pay…`
  - Acknowledgements: `{profile_name}_ack.{yyyyMMdd}_{HHmmssSSS}`, `visa_{profile_name}_ack…`, `bora_{profile_name}_ack…`
- A uniqueness check against all filenames sent in the last 400 days runs before send; a collision adds a sequence suffix and logs it.
- Card files carry buyer and record identifiers so each file and acknowledgement maps back to one customer and route.

### 8.5 Payment lifecycle

States: `draft → pending_approval → approved → scheduled → queued → sent → acknowledged → completed`, side exits `rejected`, `cancelled`, `held` (outside hours, review), `failed`, `returned`, `unsuccessful`.

- State machine in `payables/state.py`; every transition writes a `payment_event` and audit row.
- **Release jobs** per processing window collect approved batch items whose window has arrived; the card path sends each item or file as soon as it is approved; the wire path sends each wire as an FTREQ message immediately in business hours.
- **Cancellation** until `sent`. After that, wires show "Recall through Customer Support" with a button that opens a support case (logged); TreasuryHub does not send recall messages itself.

### 8.6 Wires in real time

- On release, put an FTREQ message on the request queue with `correlation_id = payment.id`, `reply_to = wires.reply`.
- The wire host replies with FTRINF (status updates: received, in process, sent to Fed) and FTRREP (final: completed with Fed reference, or unsuccessful with reason).
- A listener job consumes the reply queue, matches by correlation ID, updates the payment, and notifies the maker and approver. Customers see live status and the Fed reference in Payment Activity.
- Messages that fail parsing move to a backout queue after 3 attempts and raise an operations alert.
- **End-of-day rule:** at close, every wire sent that day must be `completed` or `unsuccessful`. A job lists the rest on the Wire End-of-Day board (section 15) for manual resolution, and the day cannot be marked closed until the list is empty.

### 8.7 ACH specifics

- NACHA file per window per company per vendor profile, file ID modifier rotating A–Z then 0–9 per day.
- NULL file sent when the profile requires one and the window is empty.
- Returns and notifications of change come back from the ACH processor as NACHA return files; they update payments to `returned` with R-codes, appear in the ACH activity report, and alert the maker.
- Source totals and SEC code volumes are reported per file in Integrated Payables activity.

### 8.8 Checks

- Create issue records for every check payment (these feed positive pay automatically).
- Print file includes remittance detail, logo and signature references from `check_stock`.
- The check processor returns a status file (printed, mailed, voided) that updates payments.

### 8.9 Commercial cards

- VISA: payments post to the buyer's lodged account (default card account). The 820 carries buyer, supplier and remittance data; the card account number is resolved by the network from the lodged account and is not included.
- BORA: the CSV carries buyer and supplier identifiers and amounts with no card number; an alias account number is included when the card program requires one.
- Card files go out on receipt.

### 8.10 Creating payments by hand

Single-entry wizard per type (type and account, beneficiary, amount and date, review, submit) with live validation, templates with locked fields, company maps that translate ERP vendor IDs to beneficiaries, drafts that autosave, recurring schedules for ACH and book transfers. Wire templates are supported in the app; they can be switched off per bank setting if the bank's policy excludes them.

### 8.11 Payment Activity and file view

- Payment Activity: filter by type, status, processor, date, amount, account, beneficiary, file, creator. Detail shows fields (masked), event timeline, approvals, outbound file, processor reference, Fed reference, acknowledgement, any return.
- **File view**: for each uploaded payment file, a React Flow diagram of its journey: the source file node splits into payment-type lanes, each lane flows into its outbound file node, transport node and processor node, then back through the acknowledgement node to the customer. Node colours show status; clicking a node opens its details (items, filename, send time, ack codes). This is the main way a customer or analyst answers "where is my file".

---

## 9. Module D: Acknowledgements and status return

### 9.1 Ingest

| Source | Format | Handling |
|--------|--------|----------|
| VISA | X12 997 (functional ack) and 824 (application advice) | Parse ISA/GS/ST envelopes, AK1–AK9 for 997, OTI and TED for 824; map to file and item results |
| BORA | X12 997/824 or CSV, per vendor profile | Same parsers plus a CSV ack parser configured by mapping profile |
| ACH processor | NACHA return and NOC files, processing reports | Update items, build return report |
| Check processor | Status CSV | Update items |
| Wire host | FTRINF and FTRREP over MQ | Section 8.6 |
| Payer Direct Hub | Settlement CSV, error and confirmation notices | Reconcile against sent card items; alert on breaks |

Every acknowledgement is matched back to the outbound file using the filename pattern, interchange control numbers, buyer and record identifiers, or correlation ID. Unmatched acknowledgements land on an operations queue.

### 9.2 Route to the customer

- Each company chooses per processor how it wants acknowledgements: in-app only, file in the outbound mailbox, pushed via SDK or webhook, or email (summary with password-protected PDF).
- File format per company: CSV (TreasuryHub standard layout), the original X12 997/824 passed through, or a custom layout built with a mapping profile whose source is the canonical acknowledgement.
- Customer ack filenames follow the `{profile}_ack.{timestamp}` pattern and are unique per customer.
- A customer only ever receives acknowledgements for its own files.

---

## 10. Module E: Secure file transfer and channels

### 10.1 Channels

| Channel | Behaviour |
|---------|-----------|
| Web upload | Drag-and-drop, chunked resumable upload over 20 MB, progress per file |
| Desktop agent | The transition kit agent (12.3) running on the customer's machine |
| SFTP and FTPS | Compatible SFTP endpoint (12.4); FTPS accepted through the same mailbox model (simulated) |
| FTP with PGP | Accepted only when the file is PGP-encrypted to the bank's key; plain unencrypted FTP is refused |
| Connect:Direct | Simulated inbound node that drops files into the mailbox |
| API | REST upload and download with API client credentials, used by the SDK |
| Email, SMS, fax | Outbound notifications and documents only |

Each company has `channel_endpoint` records with IP allow-lists and PGP requirements. Customers and processors exchange PGP public keys through Bank Configuration and My Settings, with expiry reminders 30 days ahead.

### 10.2 Send

1. Pick a mailbox ("Integrated Payables", "Positive Pay Issues", "General Documents"); each has allowed types, size limit, PGP requirement and an optional default mapping profile.
2. Upload; safety checks run (5.6).
3. If the mailbox has a mapping profile or the file matches a profile fingerprint, the mapping runs and the result screen (11.8) appears before confirm.
4. Confirm. Receipt shows reference, filename, SHA-512, size, item count, total, received time.
5. Status: `received → decrypted → scanned → mapped → validated → approved → routed → acknowledged` or `failed` with a reason at the step that failed.

### 10.3 Receive

Outbound mailboxes hold statements, BAI2 files, acknowledgements, return files and report deliveries. Download is entitled and logged; files can be marked acknowledged; new files raise subscribed alerts.

### 10.4 Recovery

Failed outbound transports retry 3 times with backoff, then the item shows on File Load Events for reprocess. Users can cancel transfers that have not been routed.

---

## 11. Module F: Visual file mapping

### 11.1 Concepts

- **Source**: CSV and delimited text, fixed-width, Excel, JSON, XML, X12 (for inbound 820s some customers already produce).
- **Canonical model**: every mapping goes source → canonical → target writer. Canonical types: `canonical_payment`, `canonical_check_issue`, `canonical_ack`, `canonical_document`.
- **Target writers**: NACHA, X12 820, vendor CSV (BORA), check issue layout, check print layout, wire host layout, ISO 20022 pain.001 and pacs.008 (kept for future rails), BAI2, positive-pay issue, customer ack CSV, X12 997/824 pass-through.
- **Mapping profile**: a named, versioned mapping for one kind of source file. Company-owned or bank-wide (shared starting points such as "QuickBooks AP export" or "SAP payment run").

### 11.2 Canonical payment record

```json
{
  "record_type": "payment",
  "payment_type": "ach|check|wire_domestic|wire_intl_usd|card",
  "record_indicator": "V",
  "debtor_account_ref": "string",
  "amount_minor": 125000,
  "currency": "USD",
  "requested_date": "2026-12-08",
  "creditor": { "name": "", "account": "", "routing": "", "bic": "", "iban": "",
                "address": { "line1": "", "city": "", "state": "", "postal": "", "country": "" } },
  "ach":   { "sec_code": "CCD", "transaction_code": "22", "individual_id": "", "addenda": "" },
  "wire":  { "purpose": "", "obi": "", "intermediary_bic": "" },
  "check": { "check_number": "", "memo": "", "deliver_by": "mail|courier" },
  "card":  { "network": "visa|bora", "buyer_id": "", "supplier_id": "", "alias_account": "" },
  "remittance": { "invoices": [ { "number": "", "date": "", "amount_minor": 0, "discount_minor": 0 } ],
                  "free_text": "" },
  "end_to_end_id": "string",
  "source": { "file_id": "uuid", "rows": [12] }
}
```

### 11.3 Profile definition (stored JSON)

```json
{
  "source": { "kind": "delimited", "encoding": "utf-8", "delimiter": ",", "header_rows": 1,
              "skip_footer_rows": 1, "row_filter": "row['Status'] != 'VOID'" },
  "fingerprint": { "required_headers": ["Vendor ID", "Amount", "Pay Date"],
                   "filename_pattern": "^AP_.*\\.csv$" },
  "target": "canonical_payment",
  "field_mappings": [
    { "target": "amount_minor", "expr": "to_minor(col('Amount'), 'USD')" },
    { "target": "requested_date", "expr": "parse_date(col('Pay Date'), 'MM/DD/YYYY')" },
    { "target": "payment_type", "expr": "lookup('pay_method', col('Method'), default='ach')" },
    { "target": "card.network", "expr": "lookup('card_indicator', col('Rec Ind'))", "when": "payment_type == 'card'" }
  ],
  "aggregations": [ { "group_by": ["Vendor ID", "Pay Date"], "sum": "amount_minor",
                      "collect": { "remittance.invoices": "{number: col('Invoice'), amount_minor: to_minor(col('Amount'),'USD')}" } } ],
  "validations": [ { "rule": "required", "fields": ["amount_minor", "creditor.name", "requested_date"] },
                   { "rule": "date_window", "field": "requested_date", "min_days": 0, "max_days": 33 } ],
  "error_policy": "reject_items",
  "control_totals": { "count": "footer_row.col(2)", "amount": "to_minor(footer_row.col(3),'USD')" }
}
```

### 11.4 Expression language

Parsed with `lark`, interpreted over a whitelist. Never Python `eval`.

- Access: `col('Name')`, `col(3)`, `row['Name']`, `header_row.col(n)`, `footer_row.col(n)`
- Text: `trim upper lower left right substr pad_left pad_right replace regex_extract concat split`
- Numbers and money: `to_number to_minor abs round sum_group`
- Dates: `parse_date format_date today next_business_day add_days`
- Logic: `if coalesce is_blank`, comparisons, `and or not in`
- Reference: `lookup(table, key, default=)`, `company_map(id)`, `routing_info(aba)`, `bic_info(bic)`, `card_program(buyer_id)`
- Ids: `uuid seq hash`

Expressions are type-checked on save.

### 11.5 The mapping canvas (React Flow)

The canvas is the main way to build and read a mapping. It lives at Secure File Transfer > Mapping Profiles, and in the bank portal under Implementation.

**Layout**

- **Left column: source node.** One tall node listing the source columns (or JSON/XML paths), each with detected type and the value from the currently selected sample row. Each column has an output handle.
- **Right column: target node.** The canonical (or target format) fields grouped in collapsible sections (Amount and dates, Creditor, ACH, Check, Card, Remittance). Required fields show a marker; unmapped required fields show a warning badge. Each field has an input handle.
- **Middle: transform nodes** placed by the user from a palette. Node types:

| Node | Purpose |
|------|---------|
| Format | trim, case, pad, replace, regex extract |
| Convert | to number, to money (minor units), parse date, format date |
| Combine | concatenate, split, coalesce |
| Condition | if / else with a condition expression; two outputs |
| Lookup | pick a lookup table; key in, value out; inline table editor |
| Company map | ERP vendor ID in, beneficiary fields out |
| Constant | fixed value |
| Expression | free expression in a Monaco editor with autocomplete for columns and functions |
| Group / Aggregate | group rows, sum amounts, collect invoices into remittance |
| Filter | drop rows that fail a condition |
| Split by type | routes records by payment type or record indicator (shows which processor each branch reaches) |
| Validate | attaches a validation rule to a field, shows pass/fail counts |

- Dragging from a source column straight to a target field makes a direct mapping (one edge, no transform).

**Live data on the canvas**

- A sample-row picker steps through rows of the loaded sample file. Every node shows the value entering and leaving it for the current row, so a user sees `"1,250.00"` become `125000`.
- Edges carry a small type tag (text, number, date, money). A type mismatch turns the edge amber with a tooltip.
- Each target field shows a success rate across all sample rows (e.g. "98/100 valid"); clicking it lists the failing rows.

**Helpers**

- **Auto-layout** with elkjs (left to right) and a "tidy" button.
- **Suggest mappings**: rule-based first (header synonyms, type fit, value patterns such as ABA checksums and dates), AI second when enabled (masked headers and five masked rows sent to the LLM; output type-checked). Suggestions appear as dashed edges with a confidence label; the user accepts, edits or rejects each one.
- **Mini-map, zoom, search** ("find field creditor.routing" centres and highlights it).
- **Focus mode**: click a target field to dim everything except the path that feeds it.
- **Table view toggle**: the same mapping as a two-column grid (target field, expression) for users who prefer text. Edits in either view update the other.
- **Undo/redo**, copy and paste of node groups, comments as sticky-note nodes.

**Graph and definition stay in sync**

- `canvas_json` stores nodes, edges and positions; `definition_json` stores the executable mapping.
- A compiler (`mapping/compile_graph.py`) turns the graph into `field_mappings` expressions; a decompiler turns any valid definition (including imported or AI-made ones) into a graph with auto-layout. Round-trip must be lossless for everything the canvas can express; anything it cannot draw becomes an Expression node.

### 11.6 Profile lifecycle

1. Upload sample file → layout sniffed (delimiter, encoding, header row, types, date patterns), first 100 rows shown.
2. Pick target.
3. Build on the canvas (or start from a bank template, an imported legacy profile, or an inferred mapping from 12.5).
4. Add lookups and validations; set error policy and control totals.
5. **Test run** against the sample: summary, output preview in the real target format (NACHA text, X12, CSV, fixed width) in Monaco with field highlighting, issue list linked to source cells, lineage from any output record back to source rows.
6. Save draft → submit → approve (dual control) → published. Published versions are immutable. Version history shows a visual diff on the canvas: added nodes and edges in green, removed in red, changed expressions in amber.
7. Retire with a named replacement; files matching a retired profile are blocked with a message naming the replacement.

### 11.7 Runtime pipeline

Each file run is an async job with stages written to `mapping_run` for the live stage tracker: Detect (fingerprint match) → Parse (streaming) → Transform → Aggregate → Enrich (company maps, routing data, card programs) → Validate → Reconcile (control totals) → Review gate → Hand off to Integrated Payables or the target route → Close (stats, lineage, receipt). Process 100,000 rows within 60 seconds locally. Re-runs link to the original run.

### 11.8 Mapping result screen

Stage tracker with timings; totals by payment type and processor; rejects table with inline fix and single-row re-validation; downloads (outputs, error report CSV, lineage report); confirm or cancel.

### 11.9 Format writers and parsers

`backend/app/formats/<name>.py`, each with `write(records, ctx) -> bytes` and, where possible, `parse(bytes) -> records` for round-trip tests:

- NACHA: 94-character records, file/batch headers and controls, entry hash, blocking factor 10, NULL file variant.
- X12 820, 997, 824: ISA/GS/ST envelopes, configurable separators, control numbers per trading partner, segment counts in SE, GE and IEA.
- BORA CSV and Payer Direct Hub CSV: column layouts defined as configuration.
- Fixed layouts (check issue, check print, wire host, positive pay): driven by `fixed_layout` rows (field order, start, length, padding, justification, date format, record types).
- ISO 20022 pain.001 and pacs.008 with XSD validation.
- BAI2 including continuation records.

---

## 12. Module G: Transition kit

Goal: an existing customer moves from the legacy upload and mapping setup to TreasuryHub with as little change on their side as possible, and the bank can prove that TreasuryHub produces the same downstream result before anything is switched.

### 12.1 Approach in four moves

1. **Keep the customer's habits.** Same files, same filenames, same folder structure, same PGP keys where possible. The customer changes a hostname or installs an agent, and nothing else.
2. **Carry the mappings over.** Import what the legacy system can export; infer the rest from examples of old inputs and outputs.
3. **Run in shadow.** TreasuryHub processes copies of live files and compares its output to what the legacy system produced, without sending anything downstream.
4. **Cut over per customer with a switch back.** Once parity holds, flip the route. A rollback route stays ready for a set period.

### 12.2 SDKs and CLI

Packages in `sdk/`, generated from the OpenAPI spec and wrapped with a hand-written convenience layer.

**Python (`treasuryhub-sdk`) and TypeScript (`@treasuryhub/sdk`)** expose:

```python
client = TreasuryHub(base_url, client_id, client_secret)          # OAuth client credentials
upload = client.files.upload("AP_20261204.csv", mailbox="integrated-payables",
                             pgp=True, expected_count=412, expected_total="1250000.00")
upload.wait(until="validated")                                     # polls or uses SSE
for ack in client.acks.stream(since=last_seen):                    # acknowledgements as they arrive
    ...
client.files.download_new(mailbox="outbound", to="./inbox")
client.payments.status(end_to_end_id="INV-2291")
client.mapping.test(profile="ap-export", file="sample.csv")        # dry run, returns issues and preview
```

Features: automatic PGP encryption with the bank's published key, retry with idempotency keys, checksum verification, resumable uploads, webhook signature verification helpers.

**CLI `thub`** (built on the Python SDK) for scripts and schedulers already running on customer servers:

```
thub login --client-id ... --secret-file ...
thub send AP_20261204.csv --mailbox integrated-payables --pgp
thub status <reference>
thub acks pull --to ./acks
thub map test --profile ap-export --file sample.csv
thub map pull ap-export --as yaml        # mapping as code
thub map push ap-export.yaml             # creates a draft version for approval
```

**Mapping as code**: profiles export and import as YAML with the same structure as `definition_json`, so customer IT teams can keep them in their own repos and review changes in pull requests. Pushed profiles always arrive as drafts and go through the normal approval path.

### 12.3 Desktop and server agent

A small service (`sdk/agent`, Python, packaged with PyInstaller for Windows and Linux) for customers who drop files into folders today:

- Watches configured folders (for example the folder their ERP already writes to), waits for files to finish writing, then uploads.
- Encrypts with PGP, keeps the original filename, moves sent files to `sent/` and failures to `error/` with a reason file.
- Pulls acknowledgements and outbound files into configured folders using the customer's existing naming convention.
- **Modes**:
  - `direct`: send to TreasuryHub only.
  - `dual_send`: send to the legacy endpoint and to TreasuryHub in shadow mode. Used during parallel run.
  - `shadow_only`: copy to TreasuryHub for comparison; the legacy send is done by the customer's existing process.
- Reports heartbeat, version and mode to TreasuryHub (`sdk_installation`) so the migration cockpit shows which customers are connected and how.
- Config is a single YAML file; mode changes can be pushed from the bank side when the customer allows remote config.

### 12.4 Compatible SFTP endpoint

For customers who connect by SFTP today and want no software change:

- An `asyncssh` server presents per-customer home directories that mirror the legacy layout (configurable per migration case, for example `/inbound/ach`, `/outbound/acks`).
- Accepts the customer's existing SSH public key and existing PGP key (imported in the migration case).
- Files landing in a mirrored folder are routed to the mapped mailbox; acknowledgements are written back to the mirrored outbound folder with the legacy filename convention.
- The customer changes the hostname only.

### 12.5 Bringing mappings across

**Import legacy profile exports.** An importer framework (`transition/importers/`) with one plugin per legacy export shape. Ship plugins for: CSV field-map sheets (source column, target field, rule text), generic XML map exports, and simple fixed-width layout sheets. Each importer produces a draft mapping profile plus a list of rules it could not translate, shown as Expression nodes marked "needs review" on the canvas.

**Infer from example pairs.** The implementation specialist uploads pairs of a legacy input file and the output file the legacy system produced from it (for example a customer CSV and the NACHA file that went to the ACH processor). The inference engine:

1. Parses the output with the target parser into canonical records.
2. Aligns output records to input rows (by matching amounts, then names and references, then position).
3. For each canonical field, searches for a source column or simple transform that reproduces the output value across all aligned pairs: direct copy, trim and case, padding, date pattern change, number to minor units, constant, lookup table built from observed value pairs.
4. Proposes a mapping with a per-field confidence (share of pairs reproduced exactly) and a list of fields it could not explain.
5. Opens the result on the canvas, unexplained fields highlighted. AI suggestions, when enabled, are offered only for the unexplained fields.

More pairs give higher confidence; the screen shows how many pairs each field was proven on.

**Carry over the surroundings.** The migration case also imports filename conventions, mailbox and folder structure, ack preferences, PGP keys, IP allow-lists and notification contacts, so the customer's experience stays the same.

### 12.6 Shadow runs and parity

- In shadow mode, every customer file received (via `dual_send`, `shadow_only`, or the bank forwarding copies from the legacy side through a drop folder) is processed by TreasuryHub up to outbound file creation. Nothing is sent to processors.
- The legacy system's output for the same file is collected (dropped by the bank into the case's legacy-output folder, matched by customer filename and date).
- The **comparator** parses both outputs with the same parser and compares record by record and field by field:
  - Parity score per file = matching fields / compared fields, plus counts and totals match as hard checks.
  - Parity rules let the specialist mark accepted differences (file creation time, file ID modifier, trace number sequence) with a reason; these are excluded from the score and listed separately.
- **Diff view**: side-by-side records with differing fields highlighted, grouped by field so one systematic difference (for example date format) shows as one issue across all records. One click opens the mapping canvas focused on the field that produced the difference.
- **Readiness rule** (configurable per wave): for example 10 consecutive business-day files at 100% parity on counts and totals and at least 99.9% field parity after rules.

### 12.7 Migration cockpit (bank portal)

- Board of all migration cases by wave and stage: `discovered → artefacts collected → profiles built → connected (agent / SFTP / API) → shadow running → parity reached → cutover approved → live → legacy decommissioned`.
- Each case page: legacy artefacts, profiles and their confidence, connection status and agent version, shadow run history with parity trend chart, open differences, readiness check, cutover checklist, contacts.
- **Cutover**: dual-controlled. Switches the customer's routes from shadow to live, sets agent mode to `direct` (if remote config is allowed), and records the rollback route.
- **Rollback**: a single dual-controlled action within the rollback period re-points the customer to the legacy route and puts TreasuryHub back into shadow. All in-flight files are listed so nothing is sent twice.
- Wave reporting: customers per stage, average days per stage, parity blockers by cause.

### 12.8 Customer-facing side

Clients in transition see a "Moving to TreasuryHub" page: what changes for them (usually only a hostname or an agent install), downloads for the agent and SDK, their API credentials, a self-test that sends a sample file in shadow and shows the result, and the planned cutover date.

### 12.9 Embeddable upload widget

`sdk/widget` is a web component `<treasuryhub-upload mailbox="integrated-payables">` that customers can drop into their ERP or intranet page. It handles sign-in through a short-lived token from the customer's backend (via the SDK), upload, the mapping result summary, and confirm.

---

## 13. Module H: Positive pay

Issue files through mapping (target `positivepay.issue`) or manual entry; check payments from Integrated Payables create issues automatically. Daily exceptions (amount mismatch, no issue, already paid, stale), decision deadline at cut-off, pay or return with reason, bulk decide, default decision applied after deadline with notice, payee name fuzzy match when presentment includes it.

---

## 14. Module I: Company and user administration

**Bank side**: search companies; onboarding wizard (profile, accounts, service package, Integrated Payables settings including processors, card programs, lodged accounts, vendor profiles, processing windows, ack preferences, approval policies, channels and PGP keys, initial administrator), dual-controlled; company detail tabs.

**Client side**: My Company profile, users (create, edit, disable, unlock, reset MFA), roles, limits, **User Approval** queue with a side-by-side change view. Invited users set a password and enroll MFA on first login. Access changes take effect on the next request; removed access ends dependent sessions.

---

## 15. Module J: Operations (bank side)

| Screen | Purpose |
|--------|---------|
| Audit Service | Search by actor, company, action, entity, date, correlation ID; verify chain; export |
| Channel Audit | Activity by channel (web, agent, SFTP, API, Connect:Direct), failed-login spikes |
| File Load Events | Every inbound and outbound file with stage, timings, counts, errors; open the file journey graph; reprocess or cancel |
| Message Monitor | MQ request, reply and backout queues: depth, age of oldest message, browse, replay a backout message |
| Transport Monitor | Each transport and processor: last send, last ack, failures, current window, NULL files sent |
| Wire End-of-Day | Wires not yet completed or unsuccessful; actions: query wire host status, mark unsuccessful with reason, escalate; "close day" enabled when empty |
| Unmatched Acknowledgements | Acks that matched no outbound file; link manually or dismiss with reason |
| Scheduled Events | Jobs, next run, history, run now, pause |
| Token Administration | MFA devices and hardware token serials |
| Undeliverable List Maintenance | Suppressed email, SMS and fax addresses |
| File Upload | Bank-side upload of inbound files with full safety checks |
| Migration Cockpit | Section 12.7 |

Every operations action needs a reason and is audit-logged.

---

## 16. Module K: Bank configuration

Screens for: routing directory (ABA, with ACH, Fedwire, RTP and FedNow flags, bulk import), BIC directory, alerts, bank settings, market segments, services and packages, file vault retention, delivery channels, account types with permission flags, BAI and type codes, holidays, cut-offs, Service Maintenance (maintenance mode with banner), and:

- **Processors and routing table** (8.3), editable as a table and shown as a React Flow diagram of payment types → processors → transports
- **Processing windows** per processor
- **Vendor profiles** with filename patterns and a live preview of the next filename
- **Transports** (Connect:Direct, MQ queues, SFTP, folder, webhook) with a "send test" button against the mocks
- **PGP keys** for bank, processors and customers, with expiry tracking
- **Fixed layouts** editor with a ruler view showing field positions on a sample line
- **Card programs** templates and record indicator lookups

All changes dual-controlled, effective-dated, audited, with restore and dependency protection (a change that would break a live route lists what depends on it and is blocked).

---

## 17. Module L: My settings

My Profile (user ID, names, email, phone, extension, SMS preference, encrypted report password, "Last modified" per field, explicit Save, unsaved-change prompt, re-verification for email and phone), My History, Subscriptions, File Vault, API clients and devices (create credentials shown once, scope, rotate, revoke; list SDK and agent installations with version and mode; trusted devices), PGP keys for the user's company (integrators only).

---

## 18. Module M: AI assistance

All through `LLMClient` with masking, per-feature model and token budget, and size and latency logs without raw data.

| Feature | Where | What it does | Without AI |
|---------|-------|--------------|------------|
| Mapping suggestions | Canvas | Proposes edges and transform nodes | Rule-based suggestions |
| Explain a parity difference | Shadow diff view | Describes the systematic difference in plain words and points at the node to change | Grouped diff by field |
| Ask your accounts | Reporting | Turns a question into a report query the user reviews and runs | Report builder |
| Payment anomaly flags | Approver view | Flags unusual items with a short reason | Rule-based flags |
| Ops triage | File Load Events, Message Monitor | Summarises why a file or message failed and the likely fix | Top issues by count |

AI never acts on its own. A person confirms through the normal entitlement and approval path.

---

## 19. Mock downstream ecosystem

`backend/mocks/` runs with `make mocks` (and automatically in dev). Each mock is configurable for delay, reject rate and error codes.

| Mock | Behaviour |
|------|-----------|
| ACH processor | Watches its Connect:Direct inbox, parses NACHA, writes a processing report, sends returns and NOCs for a share of entries, accepts NULL files |
| Check processor | Parses check issue and print files, returns status CSV (printed, mailed, voided) |
| Wire host | Reads FTREQ from the MQ request queue, replies FTRINF then FTRREP with a Fed reference or a rejection; can be set to stall some wires to exercise the end-of-day board |
| Card gateway, VISA, BORA | Receive 820 and CSV files, return 997 and 824 (or CSV) acks with configurable rejects |
| Payer Direct Hub | Sends daily settlement CSV for card items, with optional breaks |
| Core banking | Produces prior-day and intraday BAI2 consistent with completed payments; presents checks for positive pay |
| Legacy platform | For transition testing: given a customer input file, produces the legacy output using a fixed "legacy" mapping, with optional deliberate quirks (date format, padding) so parity diffs can be exercised |

---

## 20. UI and design

- White background, green primary `#54B848`, neutral grays, amber for warnings, red for errors. Inter font.
- Fixed left navigation, top bar with company switcher, global search, notification bell (Messages, Actions, Alerts), user menu.
- Flat cards with thin borders; no thick coloured side or top bars.
- Tables: sticky header, column chooser, density toggle, 10/20/50 page sizes, export, saved filters.
- Status chips: draft gray, pending amber, done green, failed red, in flight blue.
- **React Flow canvases** share one style: white nodes with thin gray borders and a small icon per node type, status shown by a coloured dot and label, edges in gray with animated dashes for in-flight paths, green when complete, red when failed. Canvases appear in: mapping studio, file journey, dashboard payables flow, routing table, version diff, migration case journey.
- Masked identifiers with an entitled, audited 30-second reveal.
- Keyboard navigable, labelled controls, WCAG AA contrast. Desktop first, tablet supported; phone layouts for dashboard, approvals, balances and file status.

---

## 21. Build plan

**Phase 1: Foundation.** Config, DB, migrations, auth with MFA, sessions, entitlements, approvals, audit hash chain, notifications, storage with crypto and safety checks, calendar and windows, list and error conventions, app shell, seed generator.
*Done when:* each persona logs in and sees only its menu; unentitled URLs return the 403 page; audit chain verifies; PGP round-trip test passes.

**Phase 2: Administration and bank configuration.** All bank config screens including processors, transports, windows, vendor profiles, layouts, PGP keys; onboarding; users, roles, limits, user approval.
*Done when:* a bank user onboards a company with Integrated Payables (ACH, check, card VISA and BORA, wires) with a second bank user approving; the client admin enrolls and sets up a maker and approver.

**Phase 3: Mocks and transports.** MQ simulator, Connect:Direct simulator, folder and webhook transports, all mocks in section 19.
*Done when:* each transport's "send test" round-trips through its mock.

**Phase 4: Mapping engine and canvas.** Formats, expression language, profile schema, runtime pipeline, React Flow canvas with live values, compile and decompile round-trip, suggestions, test run, versioning with visual diff, result screen.
*Done when:* every sample in section 22 maps correctly through a profile built on the canvas; round-trip of graph ↔ definition is lossless on all samples.

**Phase 5: Integrated payables and acknowledgements.** Intake, validations, split, processor connectors, filename isolation, windows, NULL files, wires over MQ with end-of-day board, cards on receipt, checks, ack ingest and customer routing, file journey graph, Payment Activity.
*Done when:* the mixed sample file splits into NACHA, check issue, wire FTREQ messages, VISA 820 and BORA CSV; every item reaches `completed`, `returned` or `unsuccessful` from mock responses; VISA and BORA acks route only to the owning customer with correct filenames; an ACH window with no activity sends a NULL file; a stalled wire blocks day close until resolved.

**Phase 6: Channels and SFT.** Web upload, API, compatible SFTP endpoint, FTP-with-PGP acceptance, email and SMS outbox, receive mailboxes.

**Phase 7: Transition kit.** Python and TypeScript SDKs, CLI, agent with three modes, mapping as code, legacy importers, example-pair inference, shadow runs, comparator and diff view, parity rules, migration cockpit, cutover and rollback, customer transition page, upload widget.
*Done when:* journey J10 passes end to end.

**Phase 8: Reporting, positive pay, settings, remaining operations.**

**Phase 9: AI assistance** with fallbacks.

---

## 22. Sample files (`samples/`, all synthetic, each with expected outputs in `samples/expected/`)

1. `ap_mixed_payables.csv`: ERP export with method codes for ACH, check, wire and card, record indicators V and B for cards, footer with count and total.
2. `payroll_fixed_width.txt`: 120-character records with header and trailer → NACHA PPD.
3. `usd_intl_wires.xlsx`: IBAN, BIC, purpose → wire host messages.
4. `payables_nested.json`: invoices per payee summed into one payment with remittance list.
5. `issued_checks.csv`: positive-pay issues with voids.
6. `bad_payables.csv`: bad ABA checksum, missing amount, past date, date 40 days out, card row with a card number for BORA, non-USD wire, IAT SEC code, duplicate end-to-end ID, footer total mismatch.
7. `legacy_pairs/`: five input files with the legacy NACHA and 820 outputs for the example-pair inference test, including one deliberate quirk.
8. `legacy_profile_export.csv`: a field-map sheet for the importer test.

---

## 23. End-to-end journeys (Playwright, against seed data and mocks)

| ID | Journey | Must prove |
|----|---------|-----------|
| J01 | Sign in and orient | MFA login, My History landing, dashboard counts match data, menu matches entitlements, refused direct URL, session expiry returns to the same page, lockout and recovery |
| J02 | Balances and reports | BAI2 loads with control totals, pagination at 10/20/50, custom report saved and rerun, PDF and CSV downloads audited, scheduled delivery arrives |
| J03 | Integrated payables file | Upload `ap_mixed_payables.csv`, approve, split into five outbound files with correct filenames, file journey graph shows every lane reaching its final state, acks route to the right customer |
| J04 | Wire in real time | Keyed wire, dual approval, FTREQ sent, FTRINF and FTRREP update status with Fed reference; wire after hours is held and released at opening; stalled wire handled on end-of-day board |
| J05 | Validation and rejects | `bad_payables.csv` produces one clear issue per defect; inline fix accepts a corrected row; duplicate file is caught |
| J06 | Secure file transfer | Web, SFTP-compatible and PGP FTP uploads; plain FTP refused; EICAR blocked; receipt with SHA-512; outbound file download |
| J07 | Companies, users, approvals | Onboarding, user creation with approval, self-approval blocked, access change takes effect next request |
| J08 | Operations | Failed outbound reprocessed, backout message replayed, unmatched ack linked, correlation ID trace across audit, jobs and messages |
| J09 | Visual mapping | Build a profile on the canvas from `ap_mixed_payables.csv` with suggestions, lookup node, split-by-type node; live values visible; test run; publish with approval; edit; visual diff shows the change; table view and canvas stay in sync |
| J10 | Customer transition | Create migration case, import legacy profile, infer mapping from `legacy_pairs/`, connect agent in `dual_send`, run 10 shadow files, see the deliberate quirk in the diff, fix it on the canvas, reach parity, cut over with dual approval, roll back, cut over again |
| J11 | Personal settings | Profile edit, unsaved-change prompt, explicit save, email re-verification, alert subscription delivered |

Unit tests also cover: entitlement layers, limits, approval edge cases, expression parser and functions, graph compile and decompile, every format writer against expected output, NACHA hash and blocking, X12 envelopes and control numbers, filename uniqueness, window and 33-day rules, inference engine on each transform kind, comparator and parity rules, audit chain.

---

## 24. Security and non-functional requirements (prototype level)

- Argon2 password hashing; secrets from environment only; AES-256-GCM for account, card and alias numbers; SHA-512 for file hashes; PGP for files in transit to and from processors and customers that require it.
- No card numbers in any BORA file or any log. Card data handling is isolated in `payables/cards/` to keep a future PCI assessment scope small.
- CSRF protection on cookie refresh, strict CORS, CSP and frame denial, rate limits on login, upload and SFTP auth.
- Structured JSON logs with correlation IDs and no sensitive values.
- API p95 under 500 ms on seeded data (20 companies, 200 users, 1,000 accounts, 50,000 transactions, 5,000 payments).
- OpenAPI at `/api/docs`; frontend client and SDKs generated from it.
- Resilience notes for the production design (documented in `docs/DECISIONS.md`, not built locally): Tier 1 service, recovery target 0–6 hours, primary and secondary sites with continuous replication, tested recovery procedures.

---

## 25. Out of scope

- Real connections to processors, networks, MQ managers, Connect:Direct nodes or core banking (mocked)
- Non-USD international wires, consumer credit cards, Canadian payments, ACH IAT, customer MT100/MT103 wire file delivery
- Wire recall messaging (handled by Customer Support outside the app)
- Real email, SMS and fax sending (outbox and dev viewer)
- Production identity provider integration (auth stays behind an interface)
- Multi-bank tenancy beyond the single `bank` row
- Native mobile apps
