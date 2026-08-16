#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PY="$ROOT/.venv/bin/python"
[[ -x "$PY" ]] || { echo "Run scripts/setup.sh first."; exit 1; }
echo "Installing OPTIONAL evaluation libraries only. Normal Codegen dependencies are unchanged."
exec "$PY" -m pip install -e "$ROOT[evaluation]"
