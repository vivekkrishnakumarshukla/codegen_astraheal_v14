@echo off
setlocal
set "ROOT=%~dp0.."
if exist "%ROOT%\.venv\Scripts\python.exe" (
  "%ROOT%\.venv\Scripts\python.exe" -m astra_eval.cli %*
) else (
  python -m astra_eval.cli %*
)
exit /b %ERRORLEVEL%
