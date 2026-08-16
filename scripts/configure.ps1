$Root = Resolve-Path (Join-Path $PSScriptRoot '..')
Set-Location $Root
$Python = Join-Path $Root '.venv\Scripts\python.exe'
if (-not (Test-Path $Python)) { Write-Error 'Run .\scripts\setup.ps1 first.'; exit 1 }
& $Python -m astra_cli.cli configure @args
exit $LASTEXITCODE
