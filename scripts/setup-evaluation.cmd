@echo off
setlocal
set "ROOT=%~dp0.."
if not exist "%ROOT%\.venv\Scripts\python.exe" (
  echo AstraHeal Codegen environment is missing. Run scripts\setup.cmd first.
  exit /b 1
)
echo Installing OPTIONAL evaluation libraries only. Normal Codegen dependencies are unchanged.
"%ROOT%\.venv\Scripts\python.exe" -m pip install -e "%ROOT%[evaluation]"
exit /b %ERRORLEVEL%
