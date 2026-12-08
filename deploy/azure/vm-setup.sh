#!/usr/bin/env bash
# Runs on the VM as root. Installs or updates TreasuryHub from /tmp/treasuryhub.tgz and /tmp/treasuryhub.env.
set -euo pipefail
APP=/opt/treasuryhub
DATA=/var/lib/treasuryhub
FQDN="$1"

# 2 GB swap: the B2ats_v2 size has 1 GiB of memory
if ! swapon --show | grep -q /swapfile; then
  fallocate -l 2G /swapfile && chmod 600 /swapfile && mkswap /swapfile >/dev/null && swapon /swapfile
  echo '/swapfile none swap sw 0 0' >> /etc/fstab
fi

if ! command -v caddy >/dev/null || ! python3 -m venv --help >/dev/null 2>&1; then
  apt-get update -y -q
  DEBIAN_FRONTEND=noninteractive apt-get install -y -q python3-venv python3-pip caddy
fi

id treasuryhub >/dev/null 2>&1 || useradd --system --home "$APP" --shell /usr/sbin/nologin treasuryhub
mkdir -p "$APP" "$DATA"
systemctl stop treasuryhub 2>/dev/null || true
# replace the code, keep the data directory and the virtual environment
find "$APP" -mindepth 1 -maxdepth 1 ! -name venv -exec rm -rf {} +
tar -xzf /tmp/treasuryhub.tgz -C "$APP"
[ -x "$APP/venv/bin/python" ] || python3 -m venv "$APP/venv"
"$APP/venv/bin/pip" install -q --upgrade pip
"$APP/venv/bin/pip" install -q -r "$APP/backend/requirements.txt"

install -m 600 -o root -g root /tmp/treasuryhub.env /etc/treasuryhub.env
rm -f /tmp/treasuryhub.env
chown -R treasuryhub:treasuryhub "$APP" "$DATA"

cat > /etc/systemd/system/treasuryhub.service <<UNIT
[Unit]
Description=TreasuryHub (synthetic demo)
After=network-online.target

[Service]
User=treasuryhub
WorkingDirectory=$APP/backend
EnvironmentFile=/etc/treasuryhub.env
ExecStart=$APP/venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000 --proxy-headers --forwarded-allow-ips=127.0.0.1
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
UNIT

cat > /etc/caddy/Caddyfile <<CADDY
$FQDN {
  encode gzip
  reverse_proxy 127.0.0.1:8000
}
CADDY

systemctl daemon-reload
systemctl enable --now treasuryhub
systemctl restart caddy

# first start creates and seeds the database (about a minute on this size)
for i in $(seq 1 180); do
  curl -sf http://127.0.0.1:8000/api/health >/dev/null && break
  sleep 2
done
curl -sf http://127.0.0.1:8000/api/health

# demo activity for every screen (skips steps already done)
cd "$APP/backend"
sudo -u treasuryhub bash -c "set -a; . /etc/treasuryhub.env; set +a; $APP/venv/bin/python -m app.seed.demo" 2>&1 | grep -E "done|skipped" || true
echo "TreasuryHub is running at https://$FQDN"
