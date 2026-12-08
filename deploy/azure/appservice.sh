#!/usr/bin/env bash
# Deploys TreasuryHub to Azure App Service (Linux, B1, about US$13 a month) at https://<name>.azurewebsites.net (free HTTPS).
# Run from Git Bash with the Azure CLI signed in:   bash deploy/azure/appservice.sh
# Re-running deploys the current code to the same app; the data in /home/data is kept.
set -euo pipefail
export MSYS_NO_PATHCONV=1
HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$HERE/../.." && pwd)"
STATE="$HERE/.deploy.env"          # names and generated secrets; never commit this file
[ -f "$STATE" ] && . "$STATE"

SUBSCRIPTION="${SUBSCRIPTION:-$(az account show --query id -o tsv)}"
RG="${RG:-treasuryhub-rg}"
LOCATION="${LOCATION:-eastus}"
DNS_LABEL="${DNS_LABEL:-treasuryhub-$(openssl rand -hex 3)}"
APP="${APP:-$DNS_LABEL}"
PLAN="${PLAN:-treasuryhub-plan}"
PLAN_LOCATION="${PLAN_LOCATION:-westus2}"   # B1 quota: eastus, eastus2 and centralus had none for this subscription
SECRET_KEY="${SECRET_KEY:-$(openssl rand -hex 32)}"
DEMO_PASSWORD="${DEMO_PASSWORD:-Demo-$(openssl rand -hex 4)-$(openssl rand -hex 4)!}"
HOST="$APP.azurewebsites.net"
PY="${PY:-$ROOT/backend/.venv/Scripts/python}"; [ -x "$PY" ] || PY=python3

grep -q '^APP=' "$STATE" 2>/dev/null || cat >> "$STATE" <<STATE
APP=$APP
PLAN=$PLAN
STATE
for k in SUBSCRIPTION RG LOCATION DNS_LABEL SECRET_KEY; do grep -q "^$k=" "$STATE" || echo "$k=${!k}" >> "$STATE"; done
grep -q '^DEMO_PASSWORD=' "$STATE" || echo "DEMO_PASSWORD='$DEMO_PASSWORD'" >> "$STATE"
chmod 600 "$STATE"

az account set --subscription "$SUBSCRIPTION"
az group show -n "$RG" >/dev/null 2>&1 || az group create -n "$RG" -l "$LOCATION" --tags app=treasuryhub purpose=synthetic-demo -o none
az appservice plan show -g "$RG" -n "$PLAN" >/dev/null 2>&1 || {
  echo "Creating App Service plan $PLAN (Linux B1) in $PLAN_LOCATION"
  az appservice plan create -g "$RG" -n "$PLAN" -l "$PLAN_LOCATION" --is-linux --sku B1 --tags app=treasuryhub -o none
}
az webapp show -g "$RG" -n "$APP" >/dev/null 2>&1 || {
  echo "Creating web app $APP"
  az webapp create -g "$RG" -p "$PLAN" -n "$APP" --runtime "PYTHON:3.12" --tags app=treasuryhub -o none
}

echo "Configuring settings"
az webapp config appsettings set -g "$RG" -n "$APP" -o none --settings \
  ENV=prod DATA_DIR=/home/data SQLITE_JOURNAL_MODE=DELETE SECRET_KEY="$SECRET_KEY" MFA_REQUIRED=false SEED_PASSWORD="$DEMO_PASSWORD" \
  FRONTEND_ORIGIN="https://$HOST" API_BASE_URL="https://$HOST" SCM_DO_BUILD_DURING_DEPLOYMENT=true \
  WEBSITES_ENABLE_APP_SERVICE_STORAGE=true WEBSITES_CONTAINER_START_TIME_LIMIT=1800 WEBSITES_PORT=8000
# optional AI: the key from backend/.env goes to an app setting (stored encrypted by Azure; never in the code package)
AIKEY="$(grep -m1 '^OPENROUTER_API_KEY=.\+' "$ROOT/backend/.env" 2>/dev/null | cut -d= -f2- | tr -d ' ' || true)"
[ -n "$AIKEY" ] && az webapp config appsettings set -g "$RG" -n "$APP" -o none --settings OPENROUTER_API_KEY="$AIKEY" OPENROUTER_MODEL=anthropic/claude-sonnet-5.5
# one process: the job scheduler runs inside it. Seeding and demo activity run before the server starts (skipped once done).
az webapp config set -g "$RG" -n "$APP" -o none --always-on true --http20-enabled true --min-tls-version 1.2 --ftps-state Disabled \
  --startup-file "cd backend && python -m app.seed.startup && exec python -m uvicorn app.main:app --host 0.0.0.0 --port 8000 --proxy-headers --forwarded-allow-ips='*'"
az webapp update -g "$RG" -n "$APP" --https-only true -o none

echo "Building the web app"
(cd "$ROOT/frontend" && npm run build >/dev/null 2>&1)

echo "Packing the code"
ZIP="$(mktemp -d)/treasuryhub.zip"
winpath() { command -v cygpath >/dev/null && cygpath -m "$1" || echo "$1"; }
"$PY" - "$(winpath "$ROOT")" "$(winpath "$ZIP")" <<'PYZIP'
import sys, zipfile
from pathlib import Path
root, out = Path(sys.argv[1]), sys.argv[2]
parts = ["backend/app", "backend/migrations", "backend/mockcore", "backend/mocks", "backend/alembic.ini", "backend/requirements.txt",
         "frontend/dist", "samples", "sdk", "docs", "README.md"]
with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
    z.writestr("requirements.txt", "-r backend/requirements.txt\n")
    for part in parts:
        p = root / part
        for f in ([p] if p.is_file() else sorted(p.rglob("*"))):
            if f.is_file() and "__pycache__" not in f.parts and f.suffix != ".pyc":
                z.write(f, f.relative_to(root).as_posix())
PYZIP

echo "Uploading (the server builds the Python environment; this takes a few minutes)"
az webapp deploy -g "$RG" -n "$APP" --src-path "$(winpath "$ZIP")" --type zip --track-status false -o none
rm -f "$ZIP"

echo "Waiting for the first start (seeding takes a few minutes the first time)"
for i in $(seq 1 120); do
  if curl -sf "https://$HOST/api/health" >/dev/null; then break; fi
  sleep 15
done
curl -sf "https://$HOST/api/health" && echo
echo
echo "Open https://$HOST"
echo "Sign in as acme.super or bank.super (or any other demo user) with password: $DEMO_PASSWORD"
