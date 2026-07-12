# Definition-of-Done gate (docs/DEVELOPMENT.md). Run from repo root:
#   powershell -ExecutionPolicy Bypass -File scripts/gate.ps1
# The pre-commit hook calls this; a non-zero exit blocks the commit.
$ErrorActionPreference = "Stop"
$repo = Split-Path -Parent $PSScriptRoot
Set-Location $repo

& "$repo\.venv\Scripts\python.exe" -m pytest -q
if ($LASTEXITCODE -ne 0) { Write-Host "gate: pytest FAILED"; exit 1 }

& "$repo\.venv\Scripts\python.exe" -m mypy --strict src
if ($LASTEXITCODE -ne 0) { Write-Host "gate: mypy FAILED"; exit 1 }

& "$repo\.venv\Scripts\python.exe" -m ruff check src tests
if ($LASTEXITCODE -ne 0) { Write-Host "gate: ruff FAILED"; exit 1 }

Write-Host "gate: all checks passed"
exit 0
