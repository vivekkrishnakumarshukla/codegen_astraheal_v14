$ErrorActionPreference = 'Stop'
$Root = Resolve-Path (Join-Path $PSScriptRoot '..')
Set-Location $Root
Write-Host '============================================================'
Write-Host 'AstraHeal Codegen v1.4.14 - ONE TIME SETUP'
Write-Host '============================================================'
if (-not (Get-Command python -ErrorAction SilentlyContinue)) { throw 'Python 3.11-3.13 is required.' }
if (-not (Get-Command npm -ErrorAction SilentlyContinue)) { throw 'Node.js/npm is required.' }
if (-not (Test-Path '.venv\Scripts\python.exe')) { python -m venv .venv }
& .\.venv\Scripts\python.exe -m pip install --disable-pip-version-check -e .
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
if (-not (Get-Command codex -ErrorAction SilentlyContinue)) { npm install -g @openai/codex; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE } }
codex login status *> $null
if ($LASTEXITCODE -ne 0) { codex login; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE } }
& .\.venv\Scripts\python.exe -m astra_cli.cli configure-mcp --headless
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
& .\.venv\Scripts\python.exe -m playwright install chromium
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
Push-Location generated-playwright
npm install --no-audit --no-fund
if ($LASTEXITCODE -eq 0) { npm dedupe --no-audit --no-fund }
$npmExit = $LASTEXITCODE
Pop-Location
if ($npmExit -ne 0) { exit $npmExit }
Write-Host 'SETUP COMPLETE'
Write-Host 'Next: .\scripts\configure.ps1 --framework "C:\path\repo" --base-url "https://qa-app"'
Write-Host 'For login-required apps add: --capture-auth'
Write-Host 'Then: .\scripts\generate.ps1 --framework "C:\path\repo" --source "C:\path\tests.xlsx" --feature login'
