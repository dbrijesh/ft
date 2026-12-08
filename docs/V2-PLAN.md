# v2 build plan (gap from v1)

v1 snapshot: `G:\FileExpress\treasuryhub-v1-snapshot`. v2 spec: `docs/SPEC.md` (v1 spec kept as `docs/SPEC-v1.md`).
Approach: evolve the v1 code in place. Tick items as they land.

## Phase 1: Foundation deltas
- [x] Audit hash SHA-512
- [x] PGP service (pgpy): bank key, encrypt/sign/decrypt/verify; `pgp_key` table; round-trip test
- [x] MessageTransport: SQLite queue (put/get/correlation/reply_to/backout)
- [x] One active session per user; landing on My History by default
- [x] MFA by hardware token serial and SMS (simulated); /dev/mail viewer
- [x] Calendar windows: processor windows, 33-day rule

## Phase 2: Bank configuration and onboarding
- [x] Config tables: processor, transport, processing_window, vendor_profile, fixed_layout, pgp_key, card program templates
- [x] Dependency protection on config changes
- [x] Routing diagram (React Flow), vendor filename preview, layout ruler, transport "send test"
- [x] Company IP settings in onboarding: ack delivery, channels, card programs from templates, check stock (lodged accounts and keys after approval)

## Phase 3: Mocks and transports
- [x] transports/: folder_drop, connect_direct_sim, mq_sim, sftp_client_sim, rest_webhook, email/sms/fax sim
- [x] mocks/: ACH processor, check processor, wire host, card gateway (VISA, BORA), Payer Direct Hub, core, legacy platform (app/seed/legacy.py)

## Phase 4: Formats, mapping engine, canvas
- [x] formats: x12 (820/997/824), fixed_layout engine (check issue A03, check print, HIF wire, positive pay), BORA CSV, PDH CSV
- [x] canonical_payment v2 fields (record_indicator, card, check, wire.obi, remittance)
- [x] compile_graph / decompile (lossless round trip) + live values API (/api/mapping/canvas/*)
- [x] Canvas UI (React Flow + elkjs): live values, success rates, suggestions, focus, table view sync, undo; diff on the Versions tab. Expressions use a plain editor, not Monaco

## Phase 5: Integrated payables and acknowledgements
- [x] payment_file intake path, validations per type, split by type/mode, processor connectors (intake channels in phase 6), validations per type, split by type/mode, processor connectors
- [x] outbound_file + filename isolation and 400-day uniqueness, windows, NULL file, file ID modifier
- [x] Wires over MQ (FTREQ/FTRINF/FTRREP), backout, end-of-day board
- [x] Cards (VISA 820 lodged, BORA CSV no card number), checks (issue + print + status)
- [x] Ack ingest (997/824/CSV/NACHA return/check status/settlement), matching, unmatched queue, customer routing
- [x] File journey graph, Payment Activity v2 (Processing tab), dashboard payables flow and acknowledgements widgets

## Phase 6: Channels
- [x] channel_endpoint, API upload, SFTP endpoint (asyncssh), FTP-with-PGP, plain FTP refused, CD inbound (J06 passes)

## Phase 7: Transition kit
- [x] Models, importers, inference, shadow runs, comparator, parity rules, readiness
- [x] Migration cockpit API, cutover/rollback (dual control), customer "Moving to TreasuryHub" API (screens: see Frontend)
- [x] sdk/python, sdk/typescript, sdk/cli (thub), sdk/agent (3 modes), sdk/widget, mapping as YAML

## Phase 8: Reporting, positive pay, settings, operations
- [x] Sunrise report, IP activity report; message monitor, transport monitor, wire EOD, unmatched acks; settings PGP keys and SDK installations (APIs); monthly audit export

## Phase 9: AI
- [x] Parity diff explanation; ops triage on messages; fallbacks

## Tests
- [x] Unit tests per spec list; journeys J01–J11 (frontend: vitest for the canvas helpers; Playwright smoke covers the v2 pages)

## Notes
- Frontend v2 screens: payables files and journey, acknowledgements and preferences, routing, ops monitors (outbound, messages, transports, wire end of day, unmatched acks), migration cockpit, case, shadow-run diff with explain, Moving to TreasuryHub, Studio canvas, SDK installations and channel keys.
- APIs done for ops screens: /api/ops/outbound, /messages, /transports (+test), /wire-eod, /unmatched-acks; /api/payables/routing, /acks, /ack-preferences.
- Journeys passing in tests/test_journeys_v2.py: J03, J04 (hours + stall/EOD), J05, J06 (channels), J08; J10 in tests/test_journey_j10.py; SDK, CLI and agent in tests/test_sdk.py; phases 8 and 9 in tests/test_phase8.py and tests/test_phase9_ai.py. 121 backend tests green.
- Backend suite green after phase 1-5 backend work (73 tests). Test helper `tests/pipeline.py::settle()` drives dispatch, windows, mocks, wire replies and ack ingest.
