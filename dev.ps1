<#
TreasuryHub helper for Windows (PowerShell 5.1+). Same targets as the Makefile.
  powershell -File dev.ps1 setup     # first time
  powershell -File dev.ps1 run       # build the UI and serve everything on http://localhost:8000
  powershell -File dev.ps1 dev       # backend with reload (:8000) and Vite (:5173)
  powershell -File dev.ps1 test      # backend and frontend tests
  powershell -File dev.ps1 e2e       # browser tests (starts its own server on :8010)
  powershell -File dev.ps1 sdk       # install the Python SDK, thub CLI and agent (editable)
  powershell -File dev.ps1 test-sdk | migrate | seed-reset | samples
Set $env:PORT to use another port.
#>
param([Parameter(Position = 0)][string]$Target = "run")
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$Py = Join-Path $Root "backend\.venv\Scripts\python.exe"
$Port = if ($env:PORT) { $env:PORT } else { "8000" }

function Invoke-In([string]$Dir, [scriptblock]$Block) {
  Push-Location (Join-Path $Root $Dir)
  try { & $Block; if ($LASTEXITCODE -and $LASTEXITCODE -ne 0) { throw "Command failed with exit code $LASTEXITCODE" } }
  finally { Pop-Location }
}
function Build-Ui { Invoke-In "frontend" { npm run build } }

switch ($Target) {
  "setup" {
    Invoke-In "backend" { python -m venv .venv }
    Invoke-In "backend" { & $Py -m pip install -r requirements.txt }
    Invoke-In "frontend" { npm install }
    Invoke-In "frontend" { npx playwright install chromium }
    Build-Ui
  }
  "run" {
    Build-Ui
    Write-Host "TreasuryHub on http://localhost:$Port  (sign in as acme.admin / Password1!; MFA codes at /api/dev/totp/<login>)"
    Invoke-In "backend" { & $Py -m uvicorn app.main:app --port $Port }
  }
  "dev" {
    $backend = Start-Process -PassThru -NoNewWindow -FilePath $Py -ArgumentList "-m", "uvicorn", "app.main:app", "--reload", "--port", "8000" -WorkingDirectory (Join-Path $Root "backend")
    try { Invoke-In "frontend" { npm run dev } } finally { Stop-Process -Id $backend.Id -ErrorAction SilentlyContinue }
  }
  "build" { Build-Ui }
  "test" {
    Invoke-In "backend" { & $Py -m pytest -q }
    Invoke-In "frontend" { npm run typecheck }
    Invoke-In "frontend" { npm test }
  }
  "e2e" { Invoke-In "frontend" { npx playwright test } }   # starts its own server on :8010 with data in data_e2e
  "migrate" { Invoke-In "backend" { & $Py -m alembic upgrade head } }
  "seed-reset" { Remove-Item -Recurse -Force (Join-Path $Root "data") -ErrorAction SilentlyContinue; Write-Host "Local data removed. The next start seeds fresh synthetic data." }
  "samples" { Invoke-In "backend" { & $Py -m app.seed.samples }; Invoke-In "backend" { & $Py -m app.seed.legacy } }
  "sdk" { Invoke-In "." { & $Py -m pip install -e sdk/python -e sdk/cli -e sdk/agent } }
  "test-sdk" { Invoke-In "backend" { & $Py -m pytest -q tests/test_sdk.py } }
  default { Write-Error "Unknown target '$Target'. Use setup, run, dev, build, test, test-sdk, sdk, e2e, migrate, seed-reset or samples." }
}
