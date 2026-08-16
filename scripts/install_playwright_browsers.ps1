$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot; Set-Location $Root
$Py = Join-Path $Root ".venv\Scripts\python.exe"
if (-not (Test-Path $Py)) { $Py = "python" }
& $Py -m playwright install chromium firefox webkit
exit $LASTEXITCODE
