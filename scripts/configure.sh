#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
if [[ ! -x .venv/bin/python ]]; then echo "ERROR: Run ./scripts/setup.sh first." >&2; exit 1; fi
exec .venv/bin/python -m astra_cli.cli configure "$@"
