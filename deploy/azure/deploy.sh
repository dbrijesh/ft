#!/usr/bin/env bash
# Deploys TreasuryHub to one small Azure VM with a free cloudapp.azure.com name and HTTPS (Caddy).
# Run from Git Bash or any shell with the Azure CLI signed in:   bash deploy/azure/deploy.sh
# Re-running updates the code on the same VM and keeps its data.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$HERE/../.." && pwd)"
STATE="$HERE/.deploy.env"          # names, DNS label and generated secrets; never commit this file
[ -f "$STATE" ] && . "$STATE"

SUBSCRIPTION="${SUBSCRIPTION:-$(az account show --query id -o tsv)}"
RG="${RG:-treasuryhub-rg}"
LOCATION="${LOCATION:-eastus}"
VM="${VM:-treasuryhub-vm}"
SIZE="${SIZE:-Standard_B2ats_v2}"
DNS_LABEL="${DNS_LABEL:-treasuryhub-$(openssl rand -hex 3)}"
ADMIN="${ADMIN:-azureuser}"
KEY="${KEY:-$HOME/.ssh/treasuryhub_azure}"
SECRET_KEY="${SECRET_KEY:-$(openssl rand -hex 32)}"
DEMO_PASSWORD="${DEMO_PASSWORD:-Demo-$(openssl rand -hex 4)-$(openssl rand -hex 4)!}"
FQDN="$DNS_LABEL.$LOCATION.cloudapp.azure.com"

cat > "$STATE" <<STATE
SUBSCRIPTION=$SUBSCRIPTION
RG=$RG
LOCATION=$LOCATION
VM=$VM
SIZE=$SIZE
DNS_LABEL=$DNS_LABEL
ADMIN=$ADMIN
KEY=$KEY
SECRET_KEY=$SECRET_KEY
DEMO_PASSWORD='$DEMO_PASSWORD'
STATE
chmod 600 "$STATE"

az account set --subscription "$SUBSCRIPTION"
[ -f "$KEY" ] || ssh-keygen -t ed25519 -N "" -C treasuryhub-azure -f "$KEY" >/dev/null
MYIP="$(curl -s https://api.ipify.org)"

if ! az vm show -g "$RG" -n "$VM" >/dev/null 2>&1; then
  # the size needs vCPU quota in its family; stop early with a plain message instead of a long Azure error
  FAMILY="${FAMILY:-standardBasv2Family}"
  LIMIT="$(az vm list-usage --location "$LOCATION" --query "[?name.value=='$FAMILY'].limit | [0]" -o tsv)"
  USED="$(az vm list-usage --location "$LOCATION" --query "[?name.value=='$FAMILY'].currentValue | [0]" -o tsv)"
  if [ -z "$LIMIT" ] || [ $(( ${LIMIT:-0} - ${USED:-0} )) -lt 2 ]; then
    echo "Not enough $FAMILY vCPU quota in $LOCATION (limit ${LIMIT:-0}, used ${USED:-0}, need 2)."
    echo "Request it in the Azure portal: Quotas > Compute > $LOCATION > 'Standard Basv2 Family vCPUs' > new limit 2."
    exit 1
  fi
  echo "Creating resource group $RG and VM $VM ($SIZE) in $LOCATION"
  az group create -n "$RG" -l "$LOCATION" --tags app=treasuryhub purpose=synthetic-demo -o none
  az vm create -g "$RG" -n "$VM" --image Canonical:ubuntu-24_04-lts:server:latest --size "$SIZE" --admin-username "$ADMIN" --ssh-key-values "$KEY.pub" \
    --public-ip-sku Standard --public-ip-address-dns-name "$DNS_LABEL" --storage-sku StandardSSD_LRS --os-disk-size-gb 30 \
    --nsg-rule NONE --tags app=treasuryhub -o none
  NSG="$(az network nsg list -g "$RG" --query "[0].name" -o tsv)"
  az network nsg rule create -g "$RG" --nsg-name "$NSG" -n allow-ssh-from-deployer --priority 1000 --access Allow --protocol Tcp \
    --destination-port-ranges 22 --source-address-prefixes "$MYIP/32" -o none
  az network nsg rule create -g "$RG" --nsg-name "$NSG" -n allow-web --priority 1010 --access Allow --protocol Tcp \
    --destination-port-ranges 80 443 --source-address-prefixes Internet -o none
else
  NSG="$(az network nsg list -g "$RG" --query "[0].name" -o tsv)"
  az network nsg rule update -g "$RG" --nsg-name "$NSG" -n allow-ssh-from-deployer --source-address-prefixes "$MYIP/32" -o none
fi
IP="$(az vm show -d -g "$RG" -n "$VM" --query publicIps -o tsv)"
echo "VM public IP $IP, address https://$FQDN"

echo "Building the web app"
(cd "$ROOT/frontend" && npm run build >/dev/null)

echo "Packing the code"
TGZ="$(mktemp -d)/treasuryhub.tgz"
tar -C "$ROOT" -czf "$TGZ" --exclude='__pycache__' --exclude='*.pyc' --exclude='.venv' --exclude='*.egg-info' \
  backend/app backend/migrations backend/mockcore backend/mocks backend/alembic.ini backend/requirements.txt \
  frontend/dist samples sdk docs README.md

ENVF="$(mktemp)"
cat > "$ENVF" <<ENVV
ENV=prod
DATA_DIR=/var/lib/treasuryhub
SECRET_KEY=$SECRET_KEY
MFA_REQUIRED=false
SEED_PASSWORD=$DEMO_PASSWORD
FRONTEND_ORIGIN=https://$FQDN
API_BASE_URL=https://$FQDN
ENVV

SSH="ssh -i $KEY -o StrictHostKeyChecking=accept-new -o ConnectTimeout=20"
for i in $(seq 1 30); do $SSH "$ADMIN@$IP" true 2>/dev/null && break; sleep 5; done
scp -i "$KEY" -o StrictHostKeyChecking=accept-new "$TGZ" "$ENVF" "$HERE/vm-setup.sh" "$ADMIN@$IP:/tmp/" >/dev/null
$SSH "$ADMIN@$IP" "mv /tmp/$(basename "$ENVF") /tmp/treasuryhub.env && sudo bash /tmp/vm-setup.sh $FQDN"
rm -f "$ENVF" "$TGZ"

echo
echo "Open https://$FQDN"
echo "Sign in as acme.super or bank.super (or any other demo user) with password: $DEMO_PASSWORD"
