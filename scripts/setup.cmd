@echo off
setlocal
set "ROOT=%~dp0.."
cd /d "%ROOT%"

echo ============================================================
echo AstraHeal Codegen v1.4.14 - ONE TIME SETUP
echo ============================================================
echo This single command installs/configures Python, Codex CLI,
echo Playwright MCP and browser runtimes. Do not run separate setup commands.
echo.

where python >nul 2>nul || (echo ERROR: Python 3.11-3.13 is required. & exit /b 1)
where npm >nul 2>nul || (echo ERROR: Node.js/npm is required. & exit /b 1)

if not exist ".venv\Scripts\python.exe" (
  echo [1/5] Creating Python environment...
  python -m venv .venv || exit /b 1
) else (
  echo [1/5] Python environment already exists.
)

echo [2/5] Installing Codegen Python dependencies...
.venv\Scripts\python.exe -m pip install --disable-pip-version-check -e . || exit /b 1

echo [3/5] Preparing Codex CLI and login...
where codex >nul 2>nul || npm install -g @openai/codex || exit /b 1
codex login status >nul 2>nul
if errorlevel 1 (
  echo Codex login is required once. Complete the browser login that opens.
  codex login || exit /b 1
)

echo [4/5] Configuring Playwright MCP for autonomous HEADLESS generation...
.venv\Scripts\python.exe -m astra_cli.cli configure-mcp --headless || exit /b 1

echo [5/5] Installing Playwright browsers and bundled validation runtime...
.venv\Scripts\python.exe -m playwright install chromium || exit /b 1
pushd generated-playwright
npm install --no-audit --no-fund || (popd & exit /b 1)
npm dedupe --no-audit --no-fund || (popd & exit /b 1)
popd

echo.
echo ============================================================
echo SETUP COMPLETE
echo Next: configure the target framework once:
echo scripts\configure.cmd --framework "C:\path\to\repo" --base-url "https://qa-app"
echo For login-required apps add: --capture-auth
echo Then generate with:
echo scripts\generate.cmd --framework "C:\path\to\repo" --source "C:\path\to\tests.xlsx" --feature login
echo ============================================================
endlocal
