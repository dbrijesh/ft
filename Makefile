# TreasuryHub: one-command local run with SQLite. No Docker needed.
# On Windows without make, use: powershell -File dev.ps1 <target>

PY      := backend/.venv/bin/python
ifeq ($(OS),Windows_NT)
PY      := backend/.venv/Scripts/python
endif
PORT    ?= 8000

.PHONY: setup run dev backend frontend build test test-backend test-frontend test-sdk sdk e2e migrate seed-reset samples clean

setup:            ## create the venv, install Python and Node dependencies, build the UI
	python -m venv backend/.venv
	$(PY) -m pip install -r backend/requirements.txt
	cd frontend && npm install
	cd frontend && npx playwright install chromium
	$(MAKE) build

run: build        ## one command: build the UI and serve everything on http://localhost:$(PORT)
	cd backend && ../$(PY) -m uvicorn app.main:app --port $(PORT)

dev:              ## backend with reload on :8000 and Vite on :5173 (open http://localhost:5173)
	cd backend && ../$(PY) -m uvicorn app.main:app --reload --port 8000 & cd frontend && npm run dev

build:
	cd frontend && npm run build

test: test-backend test-frontend   ## unit and journey tests (no browser)

test-backend:
	cd backend && ../$(PY) -m pytest -q

test-frontend:
	cd frontend && npm run typecheck && npm test

sdk:              ## install the Python SDK, the thub CLI and the agent into the backend venv (editable)
	$(PY) -m pip install -e sdk/python -e sdk/cli -e sdk/agent

test-sdk:         ## SDK, CLI and agent tests against an in-process server
	cd backend && ../$(PY) -m pytest -q tests/test_sdk.py

e2e:              ## browser tests; starts its own server on :8010 with data in data_e2e/ (needs a UI build)
	cd frontend && npx playwright test

migrate:          ## apply database migrations
	cd backend && ../$(PY) -m alembic upgrade head

seed-reset:       ## delete local data; the next start seeds fresh synthetic data
	rm -rf data

samples:          ## regenerate sample files, expected outputs and the legacy example pairs
	cd backend && ../$(PY) -m app.seed.samples && ../$(PY) -m app.seed.legacy

clean:
	rm -rf frontend/dist frontend/test-results backend/.pytest_cache
