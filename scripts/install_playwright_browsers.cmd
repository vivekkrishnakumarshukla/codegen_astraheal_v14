@echo off
set "ROOT=%~dp0.."
cd /d "%ROOT%"
if exist ".venv\Scripts\python.exe" (set "PY=.venv\Scripts\python.exe") else (set "PY=python")
%PY% -m playwright install chromium firefox webkit
exit /b %ERRORLEVEL%
