# TreasuryHub: Build Specification

Working name: **TreasuryHub**. Rename freely.

TreasuryHub is a commercial online-banking and treasury platform for business clients and the bank staff who serve them. Clients use it to see balances and reports, move money, exchange files with the bank, and manage their own users. Bank staff use it to onboard companies, control entitlements, configure services, and run day-to-day operations.

One capability gets special weight: **file mapping**. Clients upload files in whatever layout their ERP or accounting system produces. TreasuryHub maps each file to a standard format (NACHA, ISO 20022, BAI2, positive-pay issue files, or an internal canonical JSON), validates it, and hands it to backend systems.

This document is written to be handed to Claude Code. Section 0 explains how to use it.

---

## 0. Instructions for the builder (Claude Code)

1. Build in the phase order in section 14. Finish each phase's acceptance criteria before you start the next.
2. Keep this file in the repo at `docs/SPEC.md`. When a decision here is ambiguous, pick the simplest option that meets the acceptance criteria, then record the decision in `docs/DECISIONS.md` (one line each).
3. Every state-changing action goes through three platform services: the **entitlement check**, the **approval engine**, and the **audit log** (section 5). No module writes to the database around them.
4. Never use real account numbers, routing numbers, or personal data. All seed and test data comes from the synthetic data generator (section 12).
5. The app must run locally with one command on each side, using SQLite, with no Docker. Keep the data layer behind SQLAlchemy so PostgreSQL can be swapped in later through config.
6. AI features are optional. If no `OPENROUTER_API_KEY` is set, every AI feature falls back to its rule-based path and the UI hides the AI controls.
7. Write tests alongside code. Each phase ends with its end-to-end journey tests passing (section 13).

---

## 1. Product scope

### 1.1 Capability areas

| # | Area | What it lets people do |
|---|------|------------------------|
| A | Home | Land after login, see what needs attention, jump to any entitled area |
| B | Account information and reporting | View balances and transactions, run and schedule reports, group accounts, export data |
| C | Payments and transfers | Create, import, approve, and track ACH, wire, instant, book transfer, check print and card payments |
| D | Secure file transfer | Send files to the bank and receive files from it, with receipts and delivery tracking |
| E | File mapping and transformation | Turn any client file layout into a standard format and route it to backend systems |
| F | Positive pay | Upload check issue files, review exceptions, make pay or return decisions |
| G | Company and user administration | Onboard companies, manage users, roles, limits and approvals |
| H | Operations | Audit, file load monitoring, scheduled jobs, MFA device admin, undeliverable messages |
| I | Bank configuration | Routing directory, alerts, services, packages, account types, holidays, cut-offs, delivery channels |
| J | My settings | Profile, activity history, alert subscriptions, personal file vault, API clients and devices |
| K | AI assistance | Mapping suggestions, natural-language reporting, payment anomaly flags, ops triage |

### 1.2 Two audiences, one app

- **Client portal** (`/app`): users who belong to a client company.
- **Bank portal** (`/bank`): bank employees. Same codebase, separate route tree, separate role set, separate login realm.

A bank user can "view as" a client company for support, read-only by default, and every such session is audit-logged with a reason code.

---

## 2. Users, roles and entitlements

### 2.1 Personas

| Persona | Portal | Typical work |
|---------|--------|--------------|
| Client administrator | Client | Adds users, sets their limits, approves admin changes |
| Payment maker | Client | Builds payments and imports files |
| Payment approver | Client | Approves or rejects payments |
| Reporting user | Client | Views balances, runs reports |
| File transfer user | Client | Sends and receives files, manages mapping profiles |
| Relationship manager | Bank | Onboards companies, assigns service packages |
| Bank operations analyst | Bank | Watches file loads, investigates failures, reprocesses |
| Bank administrator | Bank | Configures bank-wide settings, holidays, cut-offs, alerts |
| Bank security officer | Bank | Manages MFA devices, locks users, reviews audit |
| Auditor | Bank | Read-only access to audit and history everywhere |

### 2.2 Entitlement model

Entitlements are evaluated as four layers. A user can do something only if every layer allows it.

1. **Bank grants the company a service.** Example: company ACME has the ACH Origination service with credit and debit enabled.
2. **Company grants the service on specific accounts.** Example: ACH debits only from account ending 4401.
3. **Company administrator grants the user a role plus overrides.** Example: role "Payment Maker", plus the ability to import files.
4. **Limits.** Per-transaction, per-day and per-batch limits at company, account and user level. The lowest applicable limit wins.

Represent permissions as strings: `<service>.<resource>.<action>`, for example `ach.payment.create`, `ach.payment.approve`, `wire.template.manage`, `sft.file.send`, `mapping.profile.publish`, `admin.user.create`.

The entitlement engine exposes one function used by every endpoint:

```python
check(user, permission, *, company_id, account_id=None, amount=None) -> Decision
# Decision(allowed: bool, reason: str, limit_remaining: Decimal | None)
```

The engine also returns the full set of entitled navigation destinations for a user, which drives the menu. A destination the user is not entitled to is hidden from the menu, and a direct URL to it returns a 403 page that names the missing entitlement in plain words ("You do not have access to Wire Transfer. Ask your company administrator.").

### 2.3 Dual control

Some actions need a second person. Configure this per company and per action type:

- Payments over a threshold, or all payments of a given type
- Template creation and changes
- User creation, role changes, limit increases
- Bank-side configuration changes (always dual-controlled)
- Publishing a file mapping profile

The maker can never approve their own item. The approval engine is described in 5.3.

---

## 3. Technology and repo layout

### 3.1 Stack

| Layer | Choice |
|-------|--------|
| Frontend | React 18, TypeScript, Vite, React Router, TanStack Query, TanStack Table, React Hook Form + Zod, Tailwind CSS |
| Backend | Python 3.12, FastAPI, Pydantic v2, SQLAlchemy 2 (async), Alembic |
| Database | SQLite for local (file at `./data/treasuryhub.db`), PostgreSQL-ready |
| Background jobs | APScheduler inside the API process for local; job table so a separate worker can take over later |
| File storage | Local folder `./data/vault/` behind a `StorageBackend` interface (local disk now, blob storage later) |
| Auth | Local username + password (argon2), TOTP MFA (pyotp), JWT access token (15 min) + refresh token (httpOnly cookie) |
| AI | OpenRouter via `httpx`, behind an `LLMClient` interface |
| PDF export | WeasyPrint or ReportLab |
| Excel read/write | openpyxl |
| XML | lxml with XSD validation |
| Tests | pytest + httpx for API, Vitest for units, Playwright for end-to-end |

### 3.2 Repo layout

```
treasuryhub/
  docs/SPEC.md, docs/DECISIONS.md
  backend/
    app/
      main.py
      core/            # config, security, db session, errors, pagination
      platform/        # entitlements, approvals, audit, notifications, scheduler, storage, idempotency
      modules/
        home/ reporting/ payments/ sft/ mapping/ positivepay/
        admin_company/ operations/ bank_config/ settings/ ai/
      formats/         # writers and parsers: nacha, iso20022, bai2, positivepay, csv, fixedwidth, excel
      adapters/        # outbound delivery: folder_drop, rest_webhook, sftp_stub
      seed/            # synthetic data generator
    tests/
    alembic/
  frontend/
    src/
      app/ (client routes)  bank/ (bank routes)
      components/  features/<module>/  lib/api/  lib/auth/
    tests/e2e/
  samples/            # sample client files for mapping (synthetic)
  Makefile            # make dev, make test, make seed, make reset
```

Each backend module has the same internal shape: `models.py`, `schemas.py`, `service.py`, `router.py`, `tests/`. Routers stay thin; logic lives in services.

---

## 4. Core data model

Every table has `id` (UUID string), `created_at`, `created_by`, `updated_at`, `updated_by`, and `version` (integer, used for optimistic locking). Money is stored as integer minor units plus a currency code. Account numbers are stored encrypted and shown masked (last 4).

### 4.1 Organisation and identity

- `bank` (single row for now; keeps the design multi-bank ready)
- `company` (legal_name, display_name, company_code, market_segment_id, status, onboarding_date, relationship_manager_id)
- `company_service` (company_id, service_id, enabled, settings_json, effective_from, effective_to)
- `account` (company_id, account_number_enc, account_mask, routing_number, account_type_id, currency, nickname, status)
- `company_account_service` (company_id, account_id, service_id, flags_json) for example ACH credit allowed, ACH debit allowed
- `user` (realm: client|bank, company_id nullable for bank users, login_id, first_name, last_name, email, phone, phone_ext, sms_opt_in, status, locked_until, last_login_at)
- `role`, `role_permission`, `user_role`, `user_permission_override` (grant or deny)
- `limit_rule` (scope: company|account|user, scope_id, service, per_txn, per_day, per_batch, currency)
- `mfa_device` (user_id, type: totp|hardware|sms, serial, status, assigned_at, last_used_at)

### 4.2 Platform

- `approval_policy` (company_id nullable, action_type, condition_json, approvals_required, approver_roles)
- `approval_request` (action_type, entity_type, entity_id, payload_snapshot_json, status, maker_id, required_count, expires_at)
- `approval_decision` (request_id, approver_id, decision, comment, decided_at)
- `audit_event` (seq, occurred_at, actor_id, actor_realm, on_behalf_company_id, channel: web|api|job|system, action, entity_type, entity_id, before_json, after_json, ip, user_agent, correlation_id, prev_hash, hash)
- `notification` (user_id, kind: message|action|alert, title, body, link, read_at)
- `alert_definition`, `alert_subscription`, `alert_delivery` (channel, status, attempts, last_error)
- `undeliverable_address` (address, channel, reason, first_seen, last_seen, suppressed)
- `job_definition`, `job_run` (status, started_at, finished_at, log_excerpt, error)
- `stored_file` (owner_scope, path, original_name, size, sha256, mime, scan_status, retention_until)

### 4.3 Reporting

- `balance_snapshot` (account_id, as_of_date, type: ledger|available|collected|opening|closing, amount)
- `transaction` (account_id, posting_date, value_date, bai_type_code, amount, direction, bank_ref, customer_ref, description, source_file_id)
- `report_definition` (company_id, name, report_type, criteria_json, columns_json, owner_id, shared)
- `report_run` (definition_id, status, output_file_id, row_count, started_at, finished_at, error)
- `report_schedule` (definition_id, cron, delivery_channel, format, recipients_json, next_run_at)
- `transaction_group` (company_id, name, kind: bank_group|company_group, member account ids, rule_json)

### 4.4 Payments

- `payment` (company_id, type: ach|wire_domestic|wire_intl|instant|book|check|card, status, from_account_id, amount, currency, value_date, beneficiary_json, purpose, template_id, batch_id, import_id, idempotency_key, duplicate_of, external_ref)
- `ach_batch` (company_id, sec_code, company_entry_description, effective_date, from_account_id, totals, entry_count, status)
- `ach_entry` (batch_id, transaction_code, receiver_name, receiver_account_enc, receiver_routing, amount, individual_id, addenda)
- `payment_template` (company_id, type, name, fields_json, locked_fields, status)
- `beneficiary` (company_id, name, account_enc, routing_or_bic, bank_name, address_json, country, verified_status)
- `company_map` (company_id, external_company_id, internal_company_id, description) used to translate ERP vendor or company IDs into payee records
- `payment_import` (company_id, stored_file_id, mapping_run_id, status, total_count, total_amount, accepted_count, rejected_count)
- `payment_event` (payment_id, from_status, to_status, actor_id, reason, at)

### 4.5 File transfer and mapping

- `sft_mailbox` (company_id, direction: inbound|outbound, name, allowed_file_types, max_size_mb)
- `sft_transfer` (mailbox_id, stored_file_id, direction, status, mapping_profile_id nullable, receipt_json, delivered_at, acknowledged_at)
- `mapping_profile` (company_id or bank-wide, name, source_kind, target_format, status: draft|pending_approval|published|retired, current_version_id)
- `mapping_profile_version` (profile_id, version_no, definition_json, published_at, published_by, change_note)
- `mapping_lookup_table` (company_id, name, rows_json)
- `mapping_run` (profile_version_id, input_file_id, output_file_ids, status, stats_json, started_at, finished_at)
- `mapping_run_issue` (run_id, source_row, source_column, severity: error|warning, rule, message)
- `mapping_lineage` (run_id, output_record_ref, source_row_numbers)
- `delivery_route` (target_format, adapter: folder_drop|rest_webhook|sftp_stub, config_json, enabled)
- `delivery_attempt` (run_id, route_id, status, attempt_no, response, at)

### 4.6 Positive pay

- `check_issue` (company_id, account_id, check_number, amount, issue_date, payee, status: issued|void|paid|stale)
- `pp_exception` (account_id, check_number, presented_amount, issued_amount, reason, decision: pay|return|pending, decided_by, decision_deadline)

### 4.7 Bank configuration

- `routing_directory` (aba, bank_name, city, state, fedwire_enabled, ach_enabled, rtp_enabled, fednow_enabled)
- `bic_directory` (bic, bank_name, country)
- `market_segment`, `service`, `service_package`, `service_package_item`
- `account_type` (code, name, permission_flags_json for ACH credit, ACH debit, wire out, transfer credit, transfer debit)
- `bai_type_code` (code, description, category)
- `holiday_calendar` (date, name, applies_to: fed|bank)
- `cutoff_time` (service, time, timezone)
- `delivery_channel` (email, sms, in-app, file vault, webhook)
- `bank_setting` (key, value_json, effective_from)

Bank configuration rows are **versioned with effective dates**. A change creates a new row with `effective_from`; the old row gets `effective_to`. Reads always ask "as of when", defaulting to now. This gives rollback (re-activate a prior version) and lets changes be scheduled.

---

## 5. Platform services

These sit under every module. Build them in phase 1.

### 5.1 Authentication and session

- Login with login ID + password, then TOTP. Lock the user after 5 failed attempts for 15 minutes (bank-configurable).
- Self-service recovery: "forgot password" sends a reset link (email is simulated by writing to the notification outbox and a dev mail viewer at `/dev/mail`).
- Session: 15-minute idle timeout with a warning at 13 minutes and a "stay signed in" button. On expiry, return to login and keep the intended route so the user lands back where they were.
- Single active session per user (new login ends the old one, with a notice).
- After login, land on **My History** (recent activity) with the dashboard one click away. The user can set dashboard as their landing page in settings.

### 5.2 Entitlement engine

Described in 2.2. Implement as a FastAPI dependency: `Depends(require("ach.payment.create"))`. Cache the user's resolved permission set per request. Expose `GET /me/entitlements` for the frontend to build menus and disable buttons.

### 5.3 Approval engine

- `submit(action_type, entity, payload)` looks up the matching `approval_policy`, creates an `approval_request` with a frozen payload snapshot, and puts the entity in `pending_approval`.
- `decide(request_id, approver, approve|reject, comment)` checks the approver is entitled, is not the maker, and has not already decided. When enough approvals arrive, it calls the module's `on_approved` handler. One reject ends the request.
- If the entity changed after submission (version mismatch), the request is void and the maker must resubmit.
- Requests expire (default 5 business days, or at payment cut-off for same-day payments).
- The **Action Center** on the dashboard lists every request the current user can decide on.

### 5.4 Audit log

- Append-only table. Each row stores `prev_hash` and `hash = sha256(prev_hash + canonical_json(row))`, so tampering is detectable. A nightly job verifies the chain and raises an operations alert on a break.
- Logged: logins, failed logins, every create/update/delete, every approval decision, every file upload, download, map run and delivery, every report run, every "view as" session, every entitlement or limit change.
- Sensitive fields are masked in `before_json`/`after_json`.
- Every API request carries a `correlation_id` (generated if absent) that is stamped on audit rows, job runs and delivery attempts, so one user action can be traced end to end.

### 5.5 Notifications and alerts

- Three in-app streams: **Messages** (bank to client announcements and system notices), **Actions** (things waiting for this user), **Alerts** (events the user subscribed to).
- Alert definitions are bank-configured (event type, template, allowed channels). Users subscribe in My Settings.
- Channels: in-app always; email and SMS simulated through an outbox with a dev viewer.
- Delivery failures go to `alert_delivery` with retries (1 min, 5 min, 30 min). Three permanent failures mark the address undeliverable and suppress it until fixed (shown in Operations).

### 5.6 Storage and file safety

- Every uploaded file is stored once under a content hash path, with a `stored_file` row.
- On upload: check extension and MIME against the mailbox allow-list, check size, compute SHA-256, run the malware scanner. Use ClamAV if `clamd` is reachable, otherwise a stub scanner that flags the EICAR test string so the flow can be tested.
- Duplicate detection: same SHA-256 from the same company within 30 days triggers a warning that the user must confirm.
- Retention: each file gets `retention_until` based on its type; a nightly job purges expired files and logs the purge.

### 5.7 Idempotency and duplicates

- All create endpoints accept an `Idempotency-Key` header. Replays within 24 hours return the original response.
- Payment duplicate check: same company, beneficiary, amount and value date within 3 days raises a soft warning the maker must acknowledge, with a link to the likely duplicate.

### 5.8 Lists, search and pagination (shared conventions)

- Server-side pagination: `page`, `page_size` (10, 20 or 50; default 20), `sort`, `filter[...]`. Responses return `items`, `total`, `page`, `page_size`.
- Every list has a defined empty state with a plain sentence and, where the user is entitled, a primary action ("No payments yet. Create a payment.").
- Every list can be exported to CSV respecting current filters (export is audit-logged).

### 5.9 Error and confirmation handling

- One error envelope: `{ "error": { "code", "message", "field_errors": [{ "field", "message" }], "correlation_id" } }`.
- Forms show field errors inline and a summary at the top. Required fields are marked and validated on both client and server.
- Destructive or money-moving actions show a confirmation step that restates the key facts (amount, account, beneficiary, date).
- Every successful state change shows a confirmation with a reference number and a link to the item.
- Cancel is always available before final submit and leaves no saved data unless the user saved a draft.

---

## 6. Module A: Home

### 6.1 My History

Timeline of the user's recent actions (from the audit log, filtered to the user): payments created, files sent, reports run, settings changed. Each entry links to the item. Filter by type and date.

### 6.2 Dashboard

Widgets the user can show, hide and reorder (layout saved per user):

- **Navigation Center**: shortcuts to the user's most used destinations (computed from history) plus pinned favourites.
- **Message Center**: unread messages and bank announcements.
- **Action Center**: approvals waiting for this user, positive-pay decisions due, files that failed mapping and need attention, expiring templates. Each row has a count and a link.
- **Balances**: prior-day and current-day available balance per entitled account, with total by currency.
- **Payments today**: counts and totals by status.
- **File activity**: files sent and received today, with any failures highlighted.

All counts come from real queries. A widget the user has no entitlement for does not render.

### 6.3 Navigation

Left navigation with seven groups, built from `GET /me/entitlements`: Dashboard, Account Information, Payments & Transfers, Secure File Transfer, Administration, My Settings, System (bank only). Groups expand in place without leaving the current page. Global search box finds destinations by name ("wire", "users").

---

## 7. Module B: Account information and reporting

### 7.1 Data ingestion

- **BAI2 ingest**: parse prior-day and intraday BAI2 files (from the bank's core, simulated by files dropped into `./data/inbound/bai/` or uploaded by Operations). Populate `balance_snapshot` and `transaction`. Validate record counts and control totals from group and file trailers; reject the file if they do not match and raise an operations alert.
- Ingest status is visible in Operations > File Load Events.

### 7.2 Standard reports

| Report | Contents |
|--------|----------|
| Previous Day Balance | Opening, closing, ledger, available and collected balances per account for a date |
| Previous Day Detail | All posted transactions for a date with BAI type codes |
| Current Day (Intraday) | Running available balance and intraday transactions |
| Early-Day Summary ("Sunrise") | A one-page morning summary: yesterday's closing positions, expected debits today (scheduled payments), positive-pay exceptions due |
| ACH Activity (NACHA) | Originated batches and entries, returns and notifications of change |
| Report Plus (custom) | User-built report from a column picker over balances and transactions |

Every report screen has: account or account-group picker, date or date range, report type, output format (screen, CSV, PDF, BAI2, Excel), and a "save as template" option.

### 7.3 Report builder (Report Plus)

- Pick a data set (balances or transactions), columns, filters (BAI type, amount range, direction, reference contains), grouping and subtotals, sort.
- Preview the first 50 rows live.
- Save as a named definition, private or shared with the company.

### 7.4 Report delivery

- Schedule any saved report: daily, business days, weekly, monthly, or a cron expression.
- Delivery channels: file vault, email notification with a link (no attachments), SFT outbound mailbox, or webhook.
- Missed or failed runs are retried once and then raise an alert to the owner.
- Generated files follow retention rules; downloads and prints are audit-logged.

### 7.5 Transaction groups

- **Bank groups**: defined by the bank for a company (e.g., "All operating accounts").
- **Company groups**: defined by the client.
- A group can be a static list of accounts or a rule (account type = DDA and currency = USD). Groups are usable anywhere an account picker appears.

---

## 8. Module C: Payments and transfers

### 8.1 Payment types

| Type | Key fields | Output format to backend |
|------|-----------|--------------------------|
| ACH | SEC code (PPD, CCD, CTX), company entry description, effective date, entries, addenda | NACHA file |
| Domestic wire | Beneficiary, beneficiary bank ABA, amount, purpose, OBI | ISO 20022 pacs.008 (Fedwire ISO) |
| International wire | Beneficiary, BIC, IBAN or account, intermediary bank, charges (OUR/SHA/BEN), FX option | ISO 20022 pacs.008 |
| Instant payment | Beneficiary, routing (must be RTP or FedNow enabled), amount up to network limit | ISO 20022 pacs.008 |
| Book transfer | From and to accounts within the bank, optionally recurring | Internal canonical JSON |
| Check print | Payee, address, amount, memo, check number range | Check print vendor file (fixed-width) |
| Card payment | Card program, recipient, amount | Internal canonical JSON |
| Integrated payables import | A file with mixed payment types | Split per type into the formats above |

### 8.2 Payment lifecycle

States: `draft → pending_approval → approved → scheduled → released → sent → acknowledged → completed`, with side exits `rejected`, `cancelled`, `failed`, `returned`.

- A state machine in `payments/state.py` defines allowed transitions and who can trigger each. Every transition writes a `payment_event` and an audit row.
- **Cut-offs and calendar**: value dates are validated against the holiday calendar and service cut-off times. After cut-off, the UI offers the next business day. ACH effective dates must be a business day at least one day out unless same-day ACH is enabled.
- **Release**: a scheduler job releases approved payments whose value date has arrived, groups them by type, and calls the format writer and delivery route. The backend "acknowledgement" is simulated by a mock core service (section 11) that returns accept or reject after a delay.
- **Returns**: the mock core can send ACH returns (R01, R03 etc.) and wire rejects; these move the payment to `returned` with the reason, and alert the maker.
- **Cancellation**: allowed until `released`. After that, a recall request can be raised (wires only), which is logged and sent as a camt.056 stub.

### 8.3 Creating payments

- **Single entry form** per type, with live validation: routing number checked against the routing directory (and network capability), IBAN checksum, BIC format, amount within limits, available balance warning, duplicate warning.
- **From template**: pick a template; locked fields cannot be edited, open fields can.
- **Search company maps**: when a user types an external vendor or company ID (from their ERP), the company map translates it to a saved beneficiary and pre-fills the form.
- **Wizard**: step 1 type and account, step 2 beneficiary, step 3 amount and date, step 4 review, step 5 submit. Drafts autosave.
- **Recurring**: book transfers and ACH batches can recur (weekly, monthly, end of month), each occurrence created as a draft or auto-submitted per company setting.

### 8.4 Templates and beneficiaries

- Templates need approval to create or change (dual control per company setting).
- Beneficiary records keep a verification status. New beneficiaries on wires above a threshold show a "new payee" warning to the approver.

### 8.5 Payment Activity

- Filterable list of all payments the user can see (type, status, date range, amount range, account, beneficiary, created by).
- Detail view: all fields (masked where sensitive), full event history, approval trail, the generated output file reference, backend acknowledgement and any return.
- Bulk approve or reject for approvers, with a summary confirmation showing count and total.

### 8.6 Payment imports

A user uploads a payment file in Payments > Import. The file goes through the mapping engine (section 10) with a profile whose target is `canonical_payment`. The result becomes a `payment_import` with one payment per mapped record. The user sees accepted and rejected records side by side, fixes or drops the rejects, and submits the accepted set for approval as one unit.

---

## 9. Module D: Secure file transfer (SFT)

### 9.1 Send (client to bank)

1. Open SFT Send, pick a mailbox (e.g., "ACH Origination", "Positive Pay Issues", "General Documents"). Each mailbox defines allowed file types, size limit, and an optional default mapping profile.
2. Drag and drop or browse for one or more files. Show name, size and type before upload.
3. Upload with progress bar; resumable for files over 20 MB (chunked upload).
4. Safety checks from 5.6 run. Results show per file: passed, warning (duplicate), or blocked (type, size, malware).
5. If the mailbox has a mapping profile, or the file matches a profile fingerprint, the mapping engine runs and the user sees the mapping result (section 10.7) before confirming.
6. Confirm send. The system issues a **receipt**: reference number, file name, SHA-256, size, record count and control total if known, time received.
7. Status follows the transfer through `received → scanned → mapped → validated → delivered → acknowledged` (or `failed` at any step with a reason).

### 9.2 Receive (bank to client)

- Outbound mailboxes hold files the bank sends to the client: statements, BAI2 files, ACH return files, report deliveries.
- List shows new, downloaded and expired files. Download requires the entitlement and is logged. Optional "mark as acknowledged".
- New files raise an alert to subscribed users.

### 9.3 Delivery confirmation and recovery

- When a backend adapter accepts a delivered file, the transfer moves to `delivered`. When the backend sends back an acknowledgement (simulated), it moves to `acknowledged`.
- Failed deliveries retry with backoff (3 attempts). After that, the transfer is `failed`, Operations is alerted, and an operations analyst can reprocess it from the file load events screen.
- Users can cancel a transfer that has not been delivered yet.

### 9.4 API access

The same send and receive flows are available over REST for client systems using API client credentials (section 12.5 of settings), so an ERP can push files without a person logging in.

---

## 10. Module E: File mapping and transformation engine

This is the core differentiator. Clients rarely produce files in the bank's format. The engine accepts the file as the client has it and produces the standard format the backend needs, with full traceability from every output record back to the source row.

### 10.1 Concepts

- **Source file**: any uploaded file. Supported layouts: CSV and other delimited text, fixed-width text, Excel (.xlsx, first sheet or a named sheet), JSON (array of objects or JSON Lines), XML.
- **Target format**: one of the registered writers.

| Target | Used for |
|--------|----------|
| `nacha` | ACH origination |
| `iso20022.pain001` | Customer credit transfer initiation (wires, mixed payables) |
| `iso20022.pacs008` | Interbank credit transfer to wire and instant rails |
| `bai2` | Balance and transaction reporting |
| `positivepay.issue` | Check issue file (bank's fixed-width layout) |
| `checkprint` | Check print vendor file |
| `canonical_payment` | Internal JSON, the common shape all payment types reduce to |
| `canonical_document` | Pass-through with metadata, for non-payment documents |

- **Mapping profile**: a named, versioned definition that turns one kind of source file into one target format. Owned by a company, or bank-wide (shared templates the bank publishes, e.g., "QuickBooks vendor payments export").
- **Canonical model**: every target writer reads from a canonical record set. Mapping always goes source → canonical → target. Adding a new target means writing one writer; adding a new source layout means writing one profile.

### 10.2 Canonical payment record

```json
{
  "record_type": "payment",
  "payment_type": "ach|wire_domestic|wire_intl|instant|book|check|card",
  "debtor_account_ref": "string",
  "amount_minor": 125000,
  "currency": "USD",
  "requested_date": "2026-12-08",
  "creditor": {
    "name": "string", "account": "string", "routing": "string",
    "bic": "string", "iban": "string", "address": { "line1": "", "city": "", "state": "", "postal": "", "country": "" }
  },
  "ach": { "sec_code": "CCD", "transaction_code": "22", "individual_id": "string", "addenda": "string" },
  "wire": { "charges": "SHA", "purpose": "string", "intermediary_bic": "string" },
  "check": { "check_number": "string", "memo": "string" },
  "remittance": { "invoice_numbers": ["string"], "free_text": "string" },
  "end_to_end_id": "string",
  "source": { "file_id": "uuid", "rows": [12] }
}
```

### 10.3 Mapping profile definition

Stored as JSON in `mapping_profile_version.definition_json`. Validate it with a Pydantic schema. Shape:

```json
{
  "source": {
    "kind": "delimited|fixed_width|excel|json|xml",
    "encoding": "utf-8",
    "delimiter": ",",
    "quote": "\"",
    "header_rows": 1,
    "skip_footer_rows": 0,
    "sheet": "Payments",
    "record_path": "$.payments[*]",
    "fixed_width_columns": [{ "name": "amount", "start": 41, "length": 12 }],
    "row_filter": "row['Status'] != 'VOID'"
  },
  "fingerprint": { "required_headers": ["Vendor ID", "Amount", "Pay Date"], "filename_pattern": "^AP_.*\\.csv$" },
  "target": "canonical_payment",
  "field_mappings": [
    { "target": "amount_minor", "expr": "to_minor(col('Amount'), 'USD')" },
    { "target": "requested_date", "expr": "parse_date(col('Pay Date'), 'MM/DD/YYYY')" },
    { "target": "creditor.name", "expr": "trim(col('Vendor Name'))" },
    { "target": "payment_type", "expr": "lookup('pay_method_codes', col('Method'), default='ach')" },
    { "target": "creditor.account", "expr": "company_map(col('Vendor ID')).account" },
    { "target": "ach.sec_code", "const": "CCD" }
  ],
  "validations": [
    { "rule": "required", "fields": ["amount_minor", "creditor.name", "requested_date"] },
    { "rule": "routing_valid", "field": "creditor.routing", "when": "payment_type in ['ach','wire_domestic','instant']" },
    { "rule": "range", "field": "amount_minor", "min": 1 },
    { "rule": "business_day", "field": "requested_date" },
    { "rule": "unique", "fields": ["end_to_end_id"] }
  ],
  "grouping": { "by": ["payment_type", "requested_date", "debtor_account_ref"] },
  "error_policy": "reject_file|reject_rows|hold_for_review",
  "control_totals": { "expect_count_from": "footer_row.col(2)", "expect_amount_from": "footer_row.col(3)" },
  "routing": { "route_id": "uuid-or-null" }
}
```

### 10.4 Expression language

Small, safe, purpose-built. Do not use Python `eval`. Implement a parser (e.g., with `lark`) and an interpreter over a whitelist of functions:

- Column access: `col('Name')`, `col(3)`, `row['Name']`, `footer_row.col(n)`, `header_row.col(n)`
- Text: `trim`, `upper`, `lower`, `left`, `right`, `substr`, `pad_left`, `pad_right`, `replace`, `regex_extract`, `concat`, `split`
- Numbers and money: `to_number`, `to_minor(value, currency)`, `abs`, `round`, `sum_group(field)`
- Dates: `parse_date(value, pattern)`, `format_date`, `today()`, `next_business_day(date)`, `add_days`
- Logic: `if(cond, a, b)`, `coalesce(a, b, ...)`, `is_blank`, comparisons, `and`, `or`, `not`, `in`
- Reference data: `lookup(table, key, default=)`, `company_map(external_id)`, `routing_info(aba)`, `bic_info(bic)`
- Identifiers: `uuid()`, `seq('name')` (per-run sequence), `hash(fields...)`

Expressions are type-checked when a profile is saved, so typos show up in the editor before any file runs.

### 10.5 Building a profile (the mapping studio)

A dedicated screen at SFT > Mapping Profiles > New. Steps:

1. **Upload a sample file.** The engine sniffs the layout: delimiter, encoding, header row, data types per column (text, number, date with detected pattern, money), and shows the first 100 rows in a grid.
2. **Choose the target format.** The right side of the screen shows the target's fields, grouped and marked required or optional.
3. **Map fields.** Drag a source column onto a target field, or click a target field and write an expression. Unmapped required fields are highlighted.
4. **Get suggestions.** A "Suggest mappings" button proposes a mapping for every target field with a confidence score:
   - Rule-based first: header name similarity (normalised tokens and a synonym list, e.g., "Payee", "Vendor Name", "Beneficiary" → `creditor.name`), data type fit, value patterns (9-digit numbers passing the ABA checksum → routing; values like `\d{4}-\d{2}-\d{2}` → date).
   - AI second, when enabled: send the target schema, the headers and 5 masked sample rows (digits replaced with `9`, names replaced with `NAME_n`) to the LLM, and ask for a JSON mapping with expressions. Run the AI output through the same type checker; drop anything that fails.
   - The user accepts, edits or rejects each suggestion. Nothing is applied silently.
5. **Add lookups.** Create or attach lookup tables (e.g., the client's payment method codes "01, 02, 03" to `ach`, `wire_domestic`, `check`). Lookups can be uploaded from CSV.
6. **Set validations and error policy.** Pick from the rule library; set what happens on errors (reject the whole file, reject bad rows and continue, or hold for review).
7. **Test run.** Run the profile against the sample file. Show:
   - Summary: rows read, records produced, errors, warnings, control totals
   - Output preview in the target format (the actual NACHA or XML text, syntax highlighted)
   - Issue list with row, column, rule and message; clicking an issue highlights the cell in the source grid
   - Lineage: click any output record to see the source rows it came from
8. **Save as draft, then publish.** Publishing needs approval if the company has dual control for mapping. Published versions are immutable; edits create a new draft version. The version history shows who changed what and a field-by-field diff between versions.

### 10.6 Runtime pipeline

Each file run is one `mapping_run`, processed as an async job with these stages. Each stage writes progress to the run so the UI can show a live stage tracker.

1. **Detect**: if no profile was chosen, match the file against published profile fingerprints (required headers, file name pattern, column count). One match → use it. Several → ask the user. None → offer to create a profile from this file.
2. **Parse**: read the source with the profile's source settings into a row stream. Record row numbers. Fail cleanly on encoding or structure errors with the line number.
3. **Transform**: evaluate field mappings per row into canonical records. Expression errors become row issues.
4. **Enrich**: resolve company maps, beneficiaries, routing directory data, and account references.
5. **Validate**: run profile validations plus the target writer's own rules (e.g., NACHA field lengths, allowed characters, ISO 20022 XSD).
6. **Reconcile**: compare record count and total amount with control totals in the source footer or with values the user typed on upload. Mismatch follows the error policy.
7. **Group and write**: group canonical records per the grouping rule and call the target writer. Writers generate headers, trailers, batch control records, hash totals, file IDs and sequence numbers.
8. **Review gate**: depending on error policy and company settings, either continue automatically or pause for the user to review rejects and confirm.
9. **Route and deliver**: send output files through the configured delivery route; record each attempt.
10. **Close**: final stats, lineage written, receipt updated, alerts raised.

Requirements:
- Process files up to 100,000 rows within 60 seconds locally. Stream rows; do not load the whole file into memory for delimited and fixed-width sources.
- A run can be re-run (same input, same or newer profile version) by an entitled user. Re-runs link to the original.
- Every output file records the profile version and run ID in a comment or reference field where the format allows (e.g., NACHA file header reference code, ISO 20022 `MsgId`).

### 10.7 Mapping result screen

Shown after upload (in SFT Send and Payment Import) and from Operations:

- Stage tracker with timings
- Totals: rows in, records out, accepted, rejected, warnings, amount totals by type and currency
- Rejects table with inline fix: the user edits the source value for a rejected row, re-validates that row only, and moves it to accepted
- Download options: output file(s), error report (CSV with row, column, rule, message, original value), lineage report
- Confirm and send, or cancel (nothing is delivered on cancel; the run is kept for audit)

### 10.8 Format writers and parsers

Put each in `backend/app/formats/<name>.py` with `write(records, context) -> bytes` and, where it makes sense, `parse(bytes) -> records` so round-trip tests are possible.

- **NACHA**: 94-character records, file header (1), batch header (5), entry detail (6), addenda (7), batch control (8), file control (9), blocking factor 10 with `9`-filled padding lines, entry hash (sum of first 8 digits of RDFI routing, last 10 digits), immediate destination and origin from bank settings, file ID modifier A–Z then 0–9 per day.
- **ISO 20022 pain.001.001.09 and pacs.008.001.08**: build with lxml, validate against bundled XSDs in `formats/xsd/`. `MsgId` unique per file, `EndToEndId` per transaction, `CtrlSum` and `NbOfTxs` filled.
- **BAI2**: parse and write record types 01, 02, 03, 16, 49, 98, 99, including continuation records (88).
- **Positive pay issue**: bank-defined fixed-width layout configured in bank settings (field order, widths, padding, date format), so the bank can change layout without code changes.
- **Check print**: configurable fixed-width layout, same mechanism.

### 10.9 Delivery routes and adapters

A route links a target format to a backend destination. Adapters:

- `folder_drop`: write to a configured folder (e.g., `./data/outbound/tibco/ach/`) with an atomic rename from `.tmp`, plus a `.done` marker file. This stands in for the middleware hand-off.
- `rest_webhook`: POST the file (or a signed URL plus metadata) to an endpoint, with HMAC signature header and retry.
- `sftp_stub`: interface only for now; logs what it would send.

Each delivery attempt is recorded. The mock core (section 11) watches the folders and sends acknowledgements back through `POST /internal/acks`.

### 10.10 Governance

- Profiles are entitlement-controlled: `mapping.profile.view`, `.edit`, `.publish`, `.run`.
- Bank-wide profiles can only be published by bank users.
- A published profile can be retired; running files against a retired profile is blocked with a message naming the replacement.
- Lookup table and company map changes are versioned and audited like profiles.

---

## 11. Mock backend (for local end-to-end testing)

A small FastAPI app at `backend/mockcore/` started with the main app in dev mode. It:

- Watches outbound folders, parses NACHA and ISO 20022 files, and posts acknowledgements (accept, or reject with a reason) after a configurable delay
- Generates ACH returns and notifications of change for a configurable share of entries
- Produces daily prior-day and intraday BAI2 files for all seeded accounts, consistent with payments that were released
- Presents checks against issued positive-pay items, with a configurable mismatch rate to create exceptions

This lets every journey run to completion locally, including the outcomes a read-only capture cannot show.

---

## 12. Remaining modules

### 12.1 Module F: Positive pay

- Upload issue files (through the mapping engine, target `positivepay.issue`) or enter issues manually. Void issues.
- Daily exceptions list: amount mismatch, no issue record, already paid, stale date. Each has a decision deadline (bank cut-off).
- Decide pay or return per exception, with reason. Bulk decide. Decisions past the deadline apply the company's default decision and notify.
- Payee name match (when the presentment includes it) uses fuzzy matching with a configurable threshold.

### 12.2 Module G: Company and user administration

**Bank side**
- Search companies by name, code, segment, status, RM. Results paginate; empty state explains no match.
- Company onboarding wizard: profile, accounts, service package, per-service settings, approval policies, initial administrator. Submission goes to dual control. On approval, the initial admin gets an enrollment invitation.
- Company detail: tabs for profile, accounts, services, users, limits, approval policies, activity.

**Client side (My Company)**
- Company profile (read-only fields set by the bank, editable contacts).
- Users: search, create, edit, disable, unlock, reset MFA (bank security officer for hardware tokens).
- Roles: use bank-supplied roles or clone and adjust.
- Limits per user within company limits.
- **User approval** queue: pending user creations and changes, with a side-by-side view of what changes, approve or reject with comment.
- Enrollment: invited user sets password and enrolls TOTP on first login.

Access propagation rule: a role or entitlement change takes effect on the user's next request (cache invalidated on change). Removing access ends any open sessions that depended on it.

### 12.3 Module H: Operations (bank side)

| Screen | Purpose |
|--------|---------|
| Audit Service | Search audit events by actor, company, action, entity, date, correlation ID. Verify chain integrity on demand. Export. |
| Channel Audit | Same data grouped by channel (web, API, job) with volume charts and failed-login spikes. |
| File Load Events | Every inbound and outbound file: stage, status, timing, counts, errors. Drill into a run, view issues, reprocess, or cancel. |
| Scheduled Events | Job definitions and runs: next run, last result, run history, run now, pause. |
| Token Administration | MFA devices: assign hardware token serials, reset, lock, unlock, see last use. |
| Undeliverable List Maintenance | Suppressed email and SMS addresses with reason; clear suppression after a fix. |
| File Upload | Bank-side upload for inbound files (e.g., a BAI2 file from core) with the same safety checks. |

Every operations action (reprocess, cancel, run now, unlock) is audit-logged with a mandatory reason.

### 12.4 Module I: Bank configuration

Screens for each configuration table in 4.7: routing directory (ABA) with search and bulk import, BIC directory, alert definitions, bank settings, market segments, services and service packages, file vault settings (retention per file type), delivery channels, account types with permission flags (ACH credit/debit, wires, account transfer credit/debit shown as tabs), BAI and other type codes, holiday calendar, cut-off times, and Service Maintenance (put a service into maintenance mode with a banner message and schedule).

All changes are dual-controlled, versioned with an effective date, and audited. Each screen shows the current value, any scheduled future value, and history with "restore this version". A change that would break a dependency (e.g., retiring a service still in a package used by active companies) is blocked with a list of what depends on it.

### 12.5 Module J: My settings

- **My Profile**: user ID, name, email, phone, extension, SMS preference, encrypted report password (used to protect PDF exports). Each field shows "Last modified" (or "Never"). Changes save only on explicit **Save**; leaving with unsaved changes prompts. Email and phone changes need re-verification by code.
- **My History**: as in 6.1.
- **Subscriptions**: subscribe to alerts by type, channel and threshold (e.g., "balance below $50,000 on account 4401").
- **File Vault**: personal storage of exported reports and received files, with quota and expiry.
- **API clients and devices**: create API client credentials (client ID and secret shown once) for system-to-system SFT and reporting, scope them to permissions, rotate and revoke; list trusted devices and sign out of them.

### 12.6 Module K: AI assistance

All AI features go through `LLMClient` with a per-feature model setting, a token budget, and a log of prompt size, response size and latency (no raw sensitive data in logs). Masking is applied before any data leaves the app.

| Feature | Where | What it does | Fallback without AI |
|---------|-------|--------------|---------------------|
| Mapping suggestions | Mapping studio | Proposes field mappings and expressions (10.5) | Rule-based suggestions only |
| Ask your accounts | Reporting | Natural-language question ("which accounts dropped more than 20% this week?") turned into a structured report query the user can review, edit and run | Report builder |
| Payment anomaly flags | Approver view | Flags unusual payments (new beneficiary with large amount, amount far from the beneficiary's history, odd hour, round amounts in a burst) with a short plain-language reason | Rule-based flags with the same reasons |
| Ops triage | File Load Events | Summarises why a run failed and suggests the fix (e.g., "Column 'Pay Date' uses DD/MM/YYYY; the profile expects MM/DD/YYYY") | Show top issue groups by count |

The AI never takes an action. It suggests; a person confirms through the normal entitlement and approval path.

---

## 13. UI and design

- Theme: white background, green primary `#54B848`, neutral grays, one accent for warnings (amber) and one for errors (red). Inter font.
- Layout: fixed left navigation (section 6.3), top bar with company switcher (for users in more than one company), global search, notifications bell with three tabs (Messages, Actions, Alerts), user menu.
- Cards and tables are flat with thin borders. No thick coloured side or top bars on cards.
- Tables: sticky header, column chooser, density toggle, page sizes 10/20/50, CSV export, saved filters.
- Forms: labels above fields, required marker, inline errors, review step before money moves.
- Status chips use a consistent colour per status family (draft gray, pending amber, approved/complete green, failed/rejected red, in-flight blue).
- Masking: account numbers show last 4; a "reveal" control (entitled, audited) shows the full value for 30 seconds.
- Accessibility: keyboard navigable, visible focus, labelled controls, WCAG AA contrast.
- Desktop first, responsive down to tablet width; phone layouts for dashboard, approvals and balances.

---

## 14. Build plan

Each phase lists what must be true at the end. Do not skip ahead.

**Phase 1: Foundation**
Repo, config, DB and migrations, auth with TOTP, session timeout, entitlement engine, approval engine, audit log with hash chain, notifications outbox, storage with safety checks, shared list and error conventions, app shell with entitlement-driven navigation, seed generator.
*Done when:* seeded users for every persona can log in; each sees only their menu; a direct URL to an unentitled page returns the 403 page; audit chain verifies; tests for entitlements and approvals pass.

**Phase 2: Administration and bank configuration**
Bank config screens with effective dating and dual control, company onboarding, users, roles, limits, user approval queue, MFA device admin.
*Done when:* a bank user onboards a company end to end with a second bank user approving; the new client admin enrolls, adds a maker and an approver, and the approver approves the maker's creation.

**Phase 3: Reporting**
BAI2 parser, mock core BAI2 generation, balances, standard reports, report builder, schedules and delivery, transaction groups, exports.
*Done when:* yesterday's BAI2 file loads with control totals checked; all standard reports render and export to CSV, PDF and BAI2; a scheduled report delivers to the file vault.

**Phase 4: Mapping engine and SFT**
Format writers and parsers, expression language, profile schema, mapping studio, runtime pipeline, result screen, delivery adapters, SFT send and receive, receipts, mock core acknowledgements, File Load Events.
*Done when:* each sample file in `samples/` (see 15) maps to its target, passes format validation, delivers to the folder route, and gets acknowledged; a file with errors shows row-level issues and the inline fix works; re-run and lineage work.

**Phase 5: Payments**
All payment types, state machine, templates, beneficiaries, company maps, cut-offs and holidays, duplicates, imports through the mapping engine, release job, returns.
*Done when:* an ACH batch and a wire each go from draft to completed with dual approval; an integrated payables import with mixed types splits into a NACHA file and a pacs.008 file; an ACH return moves a payment to returned and alerts the maker.

**Phase 6: Positive pay, settings, operations polish**
Positive pay module, My Settings in full, API clients, remaining operations screens.

**Phase 7: AI assistance**
LLM client, masking, the four AI features with fallbacks.
*Done when:* every AI feature works with a key and degrades cleanly without one.

---

## 15. Sample files to create in `samples/`

All synthetic. Each comes with its expected output in `samples/expected/` for regression tests.

1. `ap_vendor_payments.csv`: an ERP accounts-payable export with vendor ID, name, amount with currency symbol and thousands separators, pay date as MM/DD/YYYY, method code. Maps to mixed ACH and check.
2. `payroll_fixed_width.txt`: 120-character records with a header and a trailer carrying count and total. Maps to NACHA PPD.
3. `intl_wires.xlsx`: two sheets; the "Wires" sheet has IBAN, BIC, charges code, purpose. Maps to pain.001.
4. `payables.json`: nested JSON with an array of invoices per payee that must be summed into one payment per payee with remittance listing the invoice numbers. Maps to canonical payment then split.
5. `issued_checks.csv`: check issues for positive pay, including voids. Maps to the positive-pay issue layout.
6. `bad_payments.csv`: deliberate problems (invalid routing checksum, missing amount, weekend date, duplicate end-to-end ID, wrong date format, footer total mismatch) to exercise every validation rule.

---

## 16. End-to-end test journeys

Playwright tests, one per journey, run against seeded data plus the mock core. Each asserts the final outcome, the audit trail, and the notifications produced.

| ID | Journey | Must prove |
|----|---------|-----------|
| J01 | Sign in and orient | Login with MFA, land on My History, open dashboard, counts match the database, menu matches entitlements, unentitled direct URL is refused, session expiry returns user to the same page after re-login, failed-login lockout and recovery |
| J02 | Balances and reports | Prior-day report populates from BAI2, pagination works at 10/20/50, custom report saves and reruns, PDF and CSV download with audit entries, scheduled delivery arrives |
| J03 | Payment and import | Single wire with dual approval reaches completed; template use with locked fields; duplicate warning; after-cut-off date rolls forward; payables import with rejects fixed inline; ACH return handled |
| J04 | Secure file transfer | Upload, malware stub blocks EICAR, duplicate warning, mapping runs, receipt issued, delivered and acknowledged, failed delivery retries then reprocesses from operations, receive a bank file and download it |
| J05 | Companies, users, approvals | Onboard company, create user, approval required, maker cannot self-approve, role change takes effect next request, removed access ends session |
| J06 | Operations | Find a failed file run, read issues, reprocess with a fixed profile version, find the related audit trail by correlation ID, run a scheduled job manually |
| J07 | Bank configuration | Add a holiday with a future effective date, see it applied to payment date validation, roll back to a prior version, blocked dependency change shows what depends on it |
| J08 | Personal settings | Edit profile, leave without saving triggers the prompt, save persists, email change requires verification, subscribe to a balance alert and receive it |
| J09 | Mapping studio | Build a profile from `ap_vendor_payments.csv` using suggestions, add a lookup, test run, publish with approval, edit to a new version, diff shows the change |

Unit-level tests must also cover: entitlement layer combinations, limit evaluation, approval edge cases (expiry, version mismatch, self-approval), the expression parser and every function, each format writer against its expected sample output, NACHA entry hash and blocking, ISO 20022 XSD validation, BAI2 control totals, audit chain verification.

---

## 17. Security and non-functional requirements (prototype level)

- Passwords hashed with argon2. Secrets from environment variables only. Account numbers encrypted at rest with a key from env (Fernet).
- CSRF protection for cookie-based refresh; strict CORS; security headers (CSP, HSTS in prod mode, frame denial).
- Rate limiting on login and upload endpoints.
- Input size limits on every endpoint; file size limits per mailbox.
- Structured JSON logging with correlation IDs; no sensitive values in logs.
- API p95 under 500 ms for list and detail endpoints on seeded data (20 companies, 200 users, 1,000 accounts, 50,000 transactions, 5,000 payments).
- OpenAPI docs at `/api/docs`, generated from the FastAPI schemas; frontend API client generated from it.

---

## 18. Out of scope for this build

- Real connections to payment networks, core banking, middleware or SFTP servers (mocked as described)
- Real email or SMS sending (outbox plus dev viewer)
- Production identity provider integration (keep auth behind an interface so SSO can be added)
- Multi-bank tenancy beyond the single `bank` row
- Native mobile apps
