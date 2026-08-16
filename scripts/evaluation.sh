#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PY="$ROOT/.venv/bin/python"
if [[ -x "$PY" ]]; then
  exec "$PY" -m astra_eval.cli "$@"
fi
exec python3 -m astra_eval.cli "$@"
