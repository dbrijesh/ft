# TreasuryHub

A treasury management platform for a bank and its business clients: balances and reporting, payments (ACH, wires, book, instant, check, card) with maker-checker approvals, positive pay, secure file transfer, a file mapping studio with a visual canvas, and the bank's back office (onboarding, operations, configuration, audit).

Version 2 adds integrated payables: one customer file is split by payment type and routed to mock processors over Connect:Direct, MQ, SFTP and folder transports, with a file journey diagram, processor acknowledgements returned to the customer, operations monitors, and a transition kit for moving customers off a legacy platform (shadow runs, parity diffs, dual-approved cutover and rollback). SDKs for Python and TypeScript, a CLI, a folder-watching agent and an upload widget are in `sdk/`.

TreasuryHub is not the system of record; every processor is a mock behind a real interface.

All data is synthetic. Do not load real account numbers, routing numbers or personal data.

## Run it

Needs Python 3.12+ and Node 20+. No Docker; the database is a SQLite file under `data/`.

```bash
make setup     # first time: venv, pip and npm installs, Playwright browser, UI build
make run       # build the UI and serve everything on http://localhost:8000
```

On Windows without make:

```powershell
powershell -File dev.ps1 setup
powershell -File dev.ps1 run
```

For UI work with hot reload use `make dev` (or `dev.ps1 dev`) and open http://localhost:5173.

The first start seeds a bank, 20 client companies, 200 users, 1,000 accounts, 30 business days of balances and transactions (about 50,000) and 5,000 payments. It takes a little while the first time. `make seed-reset` deletes `data/` so the next start seeds again.

## Sign in

Every seeded user has the password `Password1!`. The MFA code for any seeded user is at `http://localhost:8000/api/dev/totp/<login>` (dev only).

| Login | Who | Good for |
| --- | --- | --- |
| acme.admin, acme.admin2 | Client administrators | Users, roles, limits, company profile, user approvals |
| acme.maker, acme.maker2 | Payment makers | Create payments, imports, templates, beneficiaries, positive pay |
| acme.approver, acme.approver2 | Payment approvers | Approvals, positive pay decisions |
| acme.reporter | Reporting user | Balances, transactions, reports, report builder |
| acme.files | File transfer user | Send and receive files, mapping studio, lookups |
| acme.it | Client IT integrator | API clients, agent and SDK installations, channel keys, Moving to TreasuryHub |
| rm1, rm2 | Relationship managers | Companies, onboarding, view as a company, announcements |
| ops1, ops2 | Operations analysts | File loads, jobs, audit, outbound files, message and transport monitors, wire end of day, unmatched acknowledgements |
| impl1, impl2 | Implementation specialists | Migration cockpit, shadow runs, parity rules, cutover and rollback requests |
| bankadmin1, bankadmin2 | Bank administrators | Bank configuration, payables routing, bank-wide mapping profiles, cutover approval |
| secofficer1 | Security officer | Tokens, undeliverable addresses, user lookup |
| auditor1 | Auditor | Read-only audit, file loads and configuration |
| **acme.super** | Demo super user (Acme) | Every client role: payments, approvals, reporting, files, mapping, admin, IT, assistant |
| **bank.super** | Demo super user (bank) | Every bank role: companies, operations, configuration, security, audit, migrations |

Two users are needed for anything that goes through approval: the maker cannot approve their own work. This also applies to the super users: approve what acme.super submits as acme.approver (or acme.admin2), and what bank.super submits as bankadmin2. A login is either a bank user or a company user, so there is one super user per side. They are added by the full demo seed, or to an existing database with `python -m app.seed.superusers` (from `backend`).

## Configuration

Copy `.env.example` to `backend/.env`. Everything has a local default. Notable settings:

- `OPENROUTER_API_KEY`: turns on AI suggestions (mapping, triage, ask a question). Without it the app uses rules and hides AI controls.
- `CLAMD_HOST` and `CLAMD_PORT`: virus scanning with ClamAV when it is running; otherwise a stub that blocks only the EICAR test file.
- `RUN_MOCKCORE`: a simulated bank core that acknowledges, rejects or returns files written to `data/outbound/`.

## Tests

```bash
make test      # backend pytest (units and the spec's journeys J01 to J11), frontend typecheck and vitest
make test-sdk  # the Python SDK, CLI and agent against an in-process server
make build     # the browser tests use the built UI
make e2e       # Playwright: every page per role, detail pages, and end-to-end journeys in a real browser
```

Journey tests: J01 to J08 in `test_journeys_a.py`, `test_journeys_b.py`, `test_journeys_v2.py` and `test_journeys_c.py`; J09 visual mapping in `test_journey_j09.py`; J10 customer transition in `test_journey_j10.py`; J11 personal settings in `test_journeys_c.py`.

`make e2e` starts its own server on port 8010 with data in `data_e2e/` and a higher login rate limit, because the suite signs in many times a minute. To test an app that is already running, set `E2E_BASE_URL`.

## Deploy to Azure (synthetic demo)

`bash deploy/azure/appservice.sh` (Git Bash, Azure CLI signed in) deploys to Azure App Service, Linux B1 (about US$13 a month),
at `https://<name>.azurewebsites.net` with free HTTPS. Re-run it to ship new code; the data in `/home/data` is kept.

- Settings: `ENV=prod` (no dev endpoints), `MFA_REQUIRED=false` (password only), `SQLITE_JOURNAL_MODE=DELETE` (the `/home` share does
  not support WAL), and a generated `SEED_PASSWORD` for every seeded user. Names and secrets are kept in `deploy/azure/.deploy.env`.
  Never commit it.
- On each start `python -m app.seed.startup` creates tables, seeds when empty and adds the demo activity (skipped once done), then
  uvicorn starts as one process with Always On, so the job scheduler keeps running.
- The plan is in West US 2: this subscription had no B1 quota in East US, East US 2 or Central US.
- `deploy/azure/deploy.sh` is the alternative for a single VM with Caddy (needs Basv2 vCPU quota).
- `bash deploy/azure/teardown.sh` deletes the resource group and stops all charges.

Password-only sign-in locally: start the server with `MFA_REQUIRED=false`.

## AI key, agent mode and Easy switch

- Put `OPENROUTER_API_KEY=...` in **`backend/.env`** (the app reads that file; the root `.env` is only an example). Restart the server.
  With a key the treasury assistant runs in **agent mode** (it calls the read-only tools in a loop and explains what it looked up), and
  Easy switch explains results in plain words. Without a key both fall back to rule-based wording.
- **Easy switch** (`/switch`, in Payments & Transfers) is the no-install way to move: five plain steps for non-technical customers.
  **Moving to TreasuryHub** (`/moving`) stays the technical route. Both feed the same migration case.
- `docs/guides/capabilities.md` explains every capability in plain words (also shown in the app under Guides).

## Guides and the treasury assistant

Step-by-step guides are in `docs/guides/` and inside the app under **Dashboard → Guides**:

- *Moving to TreasuryHub* (customers): the seven-step journey, the agent, the SDKs and the command line tool.
- *Migration runbook* (bank implementation): cockpit, canvas review, shadow runs, cutover and rollback.
- *Treasury assistant*: ask questions in plain words, get charts, pin them to the dashboard.

The treasury assistant (**Dashboard → Treasury assistant**) works without an AI key (rule-based planner). Set
`OPENROUTER_API_KEY` to let the AI plan and summarise; figures always come from TreasuryHub's own data.

## SDKs and agent

```bash
pip install -e sdk/python -e sdk/cli -e sdk/agent   # treasuryhub_sdk, the thub CLI, treasuryhub-agent
thub login --base-url http://localhost:8000 --client-id <id> --secret-file secret.txt
thub send payables.csv --wait
treasuryhub-agent --config sdk/agent/agent.example.yaml
```

Create the client ID and secret under My Settings, API clients and devices (sign in as `acme.it`). See `sdk/README.md` for the TypeScript SDK and the upload widget.

## Layout

```
backend/
  app/core/        settings, database, security, errors, request context
  app/platform/    auth, entitlements, approvals, audit chain, notifications, storage, scheduler, catalog
  app/modules/     reporting, payments, payables, acks, channels, positivepay, sft, mapping, transition, admin_company,
                   bank_config, operations, settings, home, ai
  app/formats/     NACHA, ISO 20022, BAI2, positive pay and source readers
  app/seed/        synthetic data generator and the sample files builder
  migrations/      Alembic migrations
  mockcore/        simulated bank core (dev only)
  tests/           pytest units and journeys
frontend/
  src/app/         shell, navigation, routes, guards, error boundary
  src/components/  UI kit (layout, forms, tables, overlays, charts) and the shared React Flow canvas style
  src/features/    one folder per area, matching the backend modules
  src/bank/        bank back-office pages
  tests/e2e/       Playwright tests
sdk/               Python SDK, CLI, agent, TypeScript SDK, upload widget
samples/           sample client files, mapping profiles, expected outputs and legacy example pairs
docs/              SPEC.md, DESIGN.md, DECISIONS.md
```

API docs are at http://localhost:8000/api/docs while the app runs.

## Sample files

`samples/quickstart/` has small working files and plain instructions for Send a payment file, Easy switch, Moving to TreasuryHub, Secure file transfer, lookup tables and the file vault. Run `python samples/quickstart/make_samples.py` to refresh the dates. Menu descriptions are in `docs/MENU.md`.
