#!/usr/bin/env bash
# Build data/sponsors.json from the H-1B files in data/sponsor_raw/ (see README
# "H-1B sponsor history"). Rebuild every quarter when DOL publishes new data.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PY="$ROOT/.venv/bin/python"
[ -x "$PY" ] || PY=python3
exec "$PY" "$ROOT/job_scout/sponsors/build_db.py" "$@"
