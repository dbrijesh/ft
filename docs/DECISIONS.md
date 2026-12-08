# Decisions

One line each, newest at the bottom of each section. See SPEC.md for requirements and DESIGN.md for the visual system.

## Platform
- FastAPI with async SQLAlchemy 2 on SQLite (aiosqlite) by default; DATABASE_URL can point at PostgreSQL without code changes.
- One process serves the API, the mock core (dev only, at /mockcore) and the built React app (frontend/dist, with an index.html fallback for client routes).
- On start the app runs `create_all` and seeds synthetic data when the database is empty, so a fresh clone runs with one command.
- Alembic (backend/migrations, folder not named `alembic` to avoid shadowing the package) is the upgrade path; `alembic check` must show no drift. A database created by `create_all` is adopted with `alembic stamp head`.
- No `__init__.py` files: implicit namespace packages keep the tree flat.
- Background work uses an in-process scheduler with job definitions and run history in the database; in tests `engine.spawn` runs inline so results are deterministic.
- Every state-changing endpoint goes through the entitlement check (`require`), the approval engine (`approvals.submit`) and the audit log (`audit.record`).
- The audit log is a hash chain (each row hashes the previous hash plus its own content); `/api/ops/audit/verify` walks it.
- Errors use one envelope: `{error: {code, message, field_errors, correlation_id, ...extra}}`.
- Lists share one contract: page, page_size in {10, 20, 50}, sort as `-field`, `export=csv`, response `{items, total, page, page_size}`.
- Money is stored and sent as integer minor units; the UI parses typed amounts with `toMinor` and never uses floats for totals.
- Money-moving POSTs take an Idempotency-Key header; a replay returns the first response.

## Security
- Access token (15 min) is held in memory only; the refresh token is an httpOnly cookie scoped to /api/auth, and refresh also needs the readable `th_csrf` cookie echoed as X-CSRF-Token.
- MFA is TOTP. In dev, `/api/dev/totp/{login}` returns the current code so demos and tests can sign in; it does not exist outside dev and test.
- Token timestamps are timezone-aware UTC (a naive datetime's `.timestamp()` is read as local time and expired MFA tokens early).
- Account numbers are encrypted at rest (Fernet) and shown masked; a reveal is time-boxed (30 s) and audited.
- Bank "view as" is read-only, needs a reason code, and every request during it is recorded with the company it was on behalf of.
- Virus scanning uses clamd when reachable, otherwise a stub that blocks only the EICAR test string, so uploads work without ClamAV.

## Data
- All data is synthetic. Routing numbers are generated with valid ABA check digits from fixed prefixes (5xx00000); emails use example.com.
- Seed data and sample outputs are deterministic: writers stamp files with the run's `created` time, not the wall clock, so samples/expected can be compared byte for byte.
- Six sample files with published bank-wide profiles live in samples/; `python -m app.seed.samples` regenerates the expected outputs.

## Mapping
- Profiles are versioned; live files use the published version, edits create a draft, publishing can require approval.
- Expressions are a small, sandboxed language (no Python eval) with a type checker used live in the studio.
- Rejected rows keep their raw source values so an inline fix re-runs just that row through mapping and validation.
- Error policy is per profile: reject rows, hold the whole file for review, or reject the file.

## AI
- AI is optional. With no OPENROUTER_API_KEY every AI feature falls back to rules (mapping suggestions, triage, ask-a-question) and AI buttons are hidden.
- AI output is always shown as a suggestion with its source ("Suggested by AI" or "by rules"); nothing is applied without a person accepting it.

## Frontend
- React 18, Vite, TypeScript, React Router 6, TanStack Query for server state; no global client store.
- Pages are lazy-loaded per feature; each route is wrapped in a permission guard and an error boundary that keeps the shell usable.
- Tables are server-backed (sort, page, CSV export, column chooser, density) through one DataTable component.
- Copy follows DESIGN.md: sentence case, no exclamation marks, no emoji; every destructive action has a confirm step and, where the audit needs it, a reason.
- Unsaved-changes prompts use an in-app dialog (not `window.confirm`) for links and `beforeunload` for reloads, because the app uses BrowserRouter.

## Testing
- Backend: pytest with an in-process ASGI client; journeys J01 to J09 from the spec run end to end against seeded data.
- Frontend: vitest for helpers; Playwright starts its own server (:8010, data in data_e2e/, higher login rate limit) and drives the real UI: every page per role, detail drill-downs, and three journeys (file send to ops, auto-approved book transfer, wire with maker and approver).

## Concurrency (SQLite)
- The audit chain lock is always taken after SQLite's write lock (a no-op UPDATE starts the write transaction first), so two sessions can never deadlock on the two locks. Regression test: tests/test_audit_locking.py.
- BAI2 ingest parses and looks up accounts before writing, then uses batched DELETEs and bulk INSERTs, so the single write lock is held for about a second instead of 10 or more.

## v2 (payables hub)
- v2 evolves the v1 code in place; v1 is snapshotted at ../treasuryhub-v1-snapshot and its spec kept as docs/SPEC-v1.md.
- Hashes are SHA-512 everywhere (audit chain, stored files, receipts).
- PGP uses pgpy; private keys live in data/keys protected by a passphrase derived from SECRET_KEY; the config table holds public keys only.
- MQ is simulated by a SQLite table (mq_message) with put/get/complete/fail; three failures move a message to `<queue>.backout` and alert operations.
- Connect:Direct is simulated by folders data/cd/<node>/to_node and from_node with a .meta.json sidecar; files are written via .part then renamed.
- Payment imports are renamed payment files (PaymentFile, ip.file.* permissions) because a file now fans out to many processors.
- Book and instant transfers are v1 extras outside the v2 spec; they keep the v1 release path (payments.release). Every other type is routed by payables.dispatch_approved.
- Routing key is the payment type, or card_visa / card_bora for cards; the first enabled processor claiming a key wins.
- Wires outside wire hours are held and released at opening; the wire_hours setting has an `all_days` flag used only by tests.
- Wires are recalled through a logged Customer Support case; TreasuryHub sends no recall message (camt.056 path removed).
- The 33-day future-dating limit is a bank setting (future_dating_days) and is checked after the business-day check, so holiday messages win.
- IAT is refused at intake; international wires are USD only; BORA payments are refused when any field holds a Luhn-valid card number.
- NACHA writer accepts return and NOC transaction codes (21, 26, 31, 36, ...) so the mock ACH processor can produce return files.
- Synthetic card accounts start with 0 and fail Luhn on purpose, so they can never be mistaken for a real card number.
- Acknowledgements that refer to more than one customer are never routed; they go to the unmatched queue for operations.
- Acknowledgement PDFs by email are protected with the company's report password (reportlab encryption); the outbox stores a reference to the stored PDF, not an attachment.
- Mock processors keep their own private keys in data/mocks/keys; only their public keys are seeded into TreasuryHub.
- Tests drive the pipeline with tests/pipeline.py::settle() rather than the scheduler.
- Canvas function nodes are generic (fn + args, each an input edge or a literal); anything else is an Expression node, so every definition round-trips. Losslessness is judged after canonical printing (compile_graph.unparse).
- Expression nodes draw "ref" edges from the columns they read; the compiler ignores those edges.
- Live values evaluate each node's compiled expression on up to 100 sample rows; the type check uses the raw value, before the engine normalizes dates to text.
- Profile detection picks the most specific fingerprint (company profile first, then more required headers, filename rule, column count); only a tie is ambiguous.
- ACH has no completion message: accepted entries complete on their effective date; a later return still moves them to returned.
- An unknown card record indicator is refused at intake; it never falls back to the network's default program.
- Replies on a shared transport (VISA and BORA on the card gateway) belong to the processor that received the original file, else to the one whose ack formats fit the content.
- Payer Direct Hub settlement may update payments owned by the card processors; other processors may not touch each other's payments.
- Inbound channels (SFTP homes, FTP drops, customer Connect:Direct nodes) are folders under data/ scanned by the channels.scan job; the asyncssh endpoint (RUN_SFTP, port 8022) accepts only the SSH key on the endpoint, chrooted to the company home.
- Plain FTP is simulated by data/ftp_plain/<code>/in and every file there is refused with a reason file and an audit event.
- Automated channels hold duplicates instead of asking for confirmation; auto-submit happens only when the endpoint has a submit_as user and every row mapped.
- Transition: the synthetic legacy platform lives in app/seed/legacy.py; its deliberate quirk rewrites '&' as 'AND' in payee names, and samples/legacy_pairs is generated from it.
- Inference tries copy, trim, upper-case, padding, date patterns, minor units and constants per field; lookup tables are proposed only for categorical columns (few distinct values) and only when no transform explains at least half the records.
- Confidence is the share of aligned records a candidate reproduces exactly; ties prefer the simplest transform (copy before trim before upper-case).
- Importers translate COPY, TRIM, UPPER, DOLLARS TO CENTS, DATE <pattern>, PAD LEFT, MAP k=v;… and CONST; anything else becomes a "needs review" Expression node on the canvas.
- New cases get ignore rules for file creation date, file ID modifier, reference code, origin and company name/ID, and trace numbers; amounts, routing and account numbers can never be ignored.
- Readiness counts the newest run per input file, ordered by business date (taken from the filename); the case moves to parity reached, and back, by itself.
- Shadow runs map and write the outbound file in memory and store it; they create a PaymentFile flagged shadow and never reach dispatch, windows or transports.
- Cutover and rollback are bank-realm approvals that are always dual-controlled (transition.cutover.approve; implementation specialists cannot approve). Cutover needs readiness and a published profile; rollback is allowed for 30 days.
- Agents take a bank-pushed mode only when the customer set remote_config_allowed; the mode arrives at the next heartbeat and the agent saves it to its YAML.
- SdkInstallation keeps the SDK version in sdk_version, because "version" is the optimistic-lock column on every entity.
- Mapping as code: the YAML is {profile, version, status, definition}; a push always creates or updates a draft and never publishes.
- API client scopes now include ip.file.upload, ip.file.view, ip.ack.view, mapping.profile.view/edit and settings.sdk.manage, so the SDK, CLI and agent can work.
- The SDK upload endpoint verifies a SHA-512 of the plain file and records expected count and total; control breaks show on the file status.
- Acknowledgement deliveries record downloaded_at, so SDK and agent pulls fetch each file once.
- Uploads are blocked when the content does not fit the name: executables, or binary data in a text-type file.
- FRONTEND_ORIGIN accepts a comma-separated list, so pages hosting the upload widget can be allowed.
- Mock processors treat delay 0 as "at once", because on Windows a new file's mtime can be slightly ahead of time.time().
- The Integrated Payables activity report groups by file, payment type, processor, status, source channel or SEC code, and its summary carries source totals and SEC code volumes.
- The monthly audit export (job audit.monthly_export, or POST /api/ops/audit/monthly-export) writes AUDIT_<yyyymm>.csv: admin changes and auth activity, then a per-user summary section; it is stored for the bank and sent over CD_AUDIT (Connect:Direct node AUDITVAULT).
- The parity explanation rules name case, spacing, zero padding, character rewrites (& to AND and similar; the value may be cut to the legacy field width), truncation and dates. A fix expression is offered only when every example shows the same kind of difference, and a person still applies it on the canvas.
- AI suggestions for parity fixes are offered only when the suggested expression parses; message triage groups backout messages by queue, type and error.
- Every React Flow canvas uses components/flow/Flow.tsx: white nodes with a thin grey border, an icon per node type and a status dot with a label; edges grey, green when complete, red when failed, animated while in flight; elkjs lays out read-only graphs left to right.
- The mapping canvas is a Studio tab. The server compiles and decompiles; "Apply to the profile" replaces the form definition, and the canvas is saved with the draft. Editing on the form drops the stored canvas, so the next canvas view is rebuilt from the definition and the two never disagree.
- Live canvas values compile each node on its own, so one half-typed expression shows its error on that node and the rest keep their values.
- Rules the legacy importer could not translate appear as dashed amber "needs review" Expression nodes. Unconnected nodes are ignored when compiling.
- Canvas undo keeps up to 50 snapshots. Typing into one node within a second counts as one step.
- The explain suggestion links to the canvas with ?focus=<field>&suggest=<expr>; the canvas offers to add it as an Expression node wired to that field and never applies it silently.
- Dashboard widgets "Payables today" (today's non-shadow payment files split into ACH, check, wire and card lanes) and "Acknowledgements" (last 7 days) are client-only and need ip.file.view.
- Vendor profile filename patterns show the next two filenames live, and fixed layouts show a ruler built from a sample line (POST /api/config/preview/filename and /preview/layout; read-only, config.view).
- Onboarding has an optional integrated payables step: ack delivery, file channels, card programs from the bank's templates, and check stock. Lodged card accounts and customer keys are added after approval, so no card number is typed into onboarding.
- Migration 0002 covers the v2 tables. It drops payment_import, which v2 replaced with payment_file; v1 import rows are not carried over, because all data is synthetic.
- Journey numbering follows the v2 spec: the v1 personal-settings test is now test_j11_personal_settings, and the v2 J09 canvas journey is in test_journey_j09.py.

## 2026-12-04 — after first hands-on review

- **Mapping sample on reopen.** A reopened profile re-reads its stored sample (`GET /api/mapping/samples/{id}`), so every column is
  known, not only the six fingerprint headers. Migration profiles take the first example-pair input as their sample.
- **Read-only profiles explain themselves.** Bank-wide profiles show a banner; customers can **Make an editable copy**
  (`POST /api/mapping/profiles/{id}/copy`), which is audited and lands as a draft.
- **Canvas live values for bank staff** use the lookup tables of the company that owns the sample file.
- **Treasury assistant** (`/assistant`, `app/modules/assistant`). Read-only tools, each gated by an entitlement, return widget data
  (KPI, bar, line or table). The AI only plans (chooses tools and arguments) and summarises; numbers always come from the tools.
  Planner output is whitelisted to declared tools and parameters. A rule-based planner covers the same questions without a key.
  Pinned charts store the question (tool, arguments, chart), not the numbers, in the user's preferences and re-run on each visit.
- **Moving to TreasuryHub is a guided journey.** Seven steps derived from real state (credentials, connections, self-tests, stage).
  Downloads are zip files built from `sdk/` with an INSTALL.txt; the agent zip includes an `agent.yaml` for the company. An agent
  configuration builder writes `agent.yaml` from the customer's folders; secrets never go into it.
- **Guides** live in `docs/guides/*.md` with an `audience` (client, bank, both) and are shown in the app under Guides with a small
  markdown renderer that builds React elements only.
- **Demo super users** (`app/seed/superusers.py`): `acme.super` holds every client role and `bank.super` every bank role. They exist
  only in the full demo seed or when added with `python -m app.seed.superusers`, never in the small test seed. One per realm,
  because a login is either bank or client. Maker-checker is unchanged: they cannot approve their own requests.
- **Stale tabs pick up new builds.** `/api/health` reports the served UI build (the hashed entry script). The app shows "A new version
  is ready" when it differs, reloads once on its own if a route is not found or a page chunk from the old build is gone.
- **Validation conditions may use output fields** (`payment_type == 'ach'`, dots as underscores), as the engine evaluates them on the
  output record. The definition check used to reject them, which blocked saving copies of the seeded payables profiles.
- **Seeded bank profiles keep their synthetic sample file**, so the canvas shows live values and copies inherit it.
- New canvas nodes go below the lowest step in the step column and are brought into view, instead of on top of other nodes.
- **Password-only sign-in is a setting** (`MFA_REQUIRED=false`), default on. It skips the second factor and goes through the same
  session, single-session and audit path. Used for the Azure demo and the local test server; never for anything with real data.
- **Seed password is a setting** (`SEED_PASSWORD`), so a public demo does not use the documented `Password1!`.
- **Demo activity** (`app/seed/demo.py`) fills every screen through the real API as the right personas; outside feeds (presented
  checks) go through the operations upload. Steps are recorded in the audit log and skipped on a re-run.
- **Azure**: one Standard_B2ats_v2 Ubuntu VM, SQLite on its disk, uvicorn behind Caddy (automatic HTTPS) on the free
  `*.cloudapp.azure.com` name. SSH limited to the deployer's IP. Scripts in `deploy/azure/`.
- **Azure hosting moved to App Service B1** (Linux, Python 3.12, West US 2): the subscription had no VM quota for small sizes.
  SQLite lives on the persistent `/home` share in rollback-journal mode (`SQLITE_JOURNAL_MODE=DELETE`, WAL needs shared memory the
  share lacks). Seeding runs before uvicorn starts (`app.seed.startup`), so the first request never waits on it.
- **Demo value dates use the next business day**, so the demo payables file is accepted when seeded on a weekend or holiday.
- **Agent mode** for the assistant: with an OpenRouter key the model drives the read-only tools in a loop (up to 5 rounds, 6 widgets).
  Tool results go back with amounts intact (account numbers are already last-four; emails and IBANs masked). Every call still goes through
  the same entitlement check as pinned charts; a failed or missing model falls back to the rule planner. Added `find_transactions` and
  `list_payments`. The API key is read from `backend/.env` only (the root `.env` is an example file).
- **Easy switch** (`/switch`, `app/modules/transition/switch.py`): a no-install route for non-technical customers. Column choices are notes
  for the bank stored on the case, never changes to a mapping; practice runs reuse shadow runs, so nothing is sent.

## Assistant answer format, vault upload, sample files (2026-12-08)
- The assistant now answers with one lead sentence, "- " lines and an optional "Note:" line. The UI renders only paragraphs, lists and **bold** as plain text nodes (never HTML), so model output cannot inject markup.
- File vault accepts uploads: 25 MB per file, 200 MB per vault, program types refused, virus scan, audit entries `vault.upload` and `vault.upload_blocked`.
- Lookup tables can import rows from a CSV in the editor (rows are added for review, saved only on Save).
- `samples/quickstart/` holds working sample files for each feature; `make_samples.py` regenerates them with a future business day.
