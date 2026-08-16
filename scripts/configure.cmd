@echo off
setlocal
set "ROOT=%~dp0.."
cd /d "%ROOT%"
if exist ".venv\Scripts\python.exe" (set "PY=.venv\Scripts\python.exe") else (echo ERROR: Run scripts\setup.cmd first. & exit /b 1)
%PY% -m astra_cli.cli configure %*
exit /b %ERRORLEVEL%
