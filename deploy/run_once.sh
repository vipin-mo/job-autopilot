#!/usr/bin/env bash
# One unattended pass: discover new jobs, then apply to the approved queue.
# Safe to run from cron and from run_loop.sh at once: discover and run each
# take a lock (runs/apply.lock), so an overlapping pass just logs "skipping".
# Works on macOS and Linux.
set -euo pipefail
umask 077  # run.log, screenshots and saved sessions are private to you
cd "$(dirname "$0")/.."
mkdir -p runs
exec >>runs/run.log 2>&1
ts() { date '+%Y-%m-%dT%H:%M:%S%z'; }   # macOS (BSD) date has no -I
echo "=== $(ts) start"
# your résumé folder must still match profile/resume_src/MANIFEST.json
if ! .venv/bin/python scripts/check_resume_src.py; then
    echo "WARNING: résumé source check failed; stopping this pass"
    echo "=== $(ts) stopped"
    exit 1
fi
.venv/bin/python -m job_scout.runner.discover || echo "discover failed; applying to existing queue"
.venv/bin/python -m job_scout.runner.run
.venv/bin/python job_scout/auto_apply.py status | head -1
echo "=== $(ts) done"
