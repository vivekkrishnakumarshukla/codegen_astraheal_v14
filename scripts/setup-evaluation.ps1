$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$Python = Join-Path $Root ".venv\Scripts\python.exe"
if (-not (Test-Path $Python)) { throw "Run scripts\setup.cmd first." }
Write-Host "Installing OPTIONAL evaluation libraries only. Normal Codegen dependencies are unchanged."
& $Python -m pip install -e "$Root[evaluation]"
exit $LASTEXITCODE
