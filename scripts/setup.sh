#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
echo "============================================================"
echo "AstraHeal Codegen v1.4.14 - ONE TIME SETUP"
echo "============================================================"
command -v python3 >/dev/null || { echo "ERROR: Python 3.11-3.13 is required."; exit 1; }
command -v npm >/dev/null || { echo "ERROR: Node.js/npm is required."; exit 1; }
[[ -x .venv/bin/python ]] || python3 -m venv .venv
.venv/bin/python -m pip install --disable-pip-version-check -e .
command -v codex >/dev/null || npm install -g @openai/codex
if ! codex login status >/dev/null 2>&1; then codex login; fi
.venv/bin/python -m astra_cli.cli configure-mcp --headless
.venv/bin/python -m playwright install chromium
(cd generated-playwright && npm install --no-audit --no-fund && npm dedupe --no-audit --no-fund)
echo "SETUP COMPLETE"
echo './scripts/configure.sh --framework "/path/repo" --base-url "https://qa-app"'
echo 'For login-required apps add: --capture-auth'
echo './scripts/generate.sh --framework "/path/repo" --source "/path/tests.xlsx" --feature login'
