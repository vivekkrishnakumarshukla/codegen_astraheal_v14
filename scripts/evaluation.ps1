$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$Python = Join-Path $Root ".venv\Scripts\python.exe"
if (Test-Path $Python) {
  & $Python -m astra_eval.cli @args
} else {
  python -m astra_eval.cli @args
}
exit $LASTEXITCODE
