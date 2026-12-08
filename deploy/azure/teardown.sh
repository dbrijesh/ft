#!/usr/bin/env bash
# Deletes everything the deployment created (one resource group). Costs stop once it finishes.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
. "$HERE/.deploy.env"
az group delete -n "$RG" --subscription "$SUBSCRIPTION" --yes   # removes the VM or the App Service plan, whichever exists
