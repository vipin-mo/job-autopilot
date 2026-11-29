#!/usr/bin/env bash
# Continuous mode: one pass every RUNNER_LOOP_HOURS (default 2). Passes reuse
# the saved Workday session and never type a password (RUNNER_NO_PASSWORD=1);
# schedule deploy/run_once.sh from cron for a daily pass that signs in.
# Start: nohup deploy/run_loop.sh >/dev/null 2>&1 &
# Stop:  kill "$(cat runs/loop.pid)"    (also stops a pass in progress)
# Works on macOS and Linux (no setsid needed).
umask 077
cd "$(dirname "$0")/.."
mkdir -p runs
echo $$ > runs/loop.pid
export RUNNER_NO_PASSWORD=1
ts() { date '+%Y-%m-%dT%H:%M:%S%z'; }
set -m   # each background job gets its own process group, so stop() can end a whole pass
child=
stop() {
  [ -n "$child" ] && kill -TERM -- "-$child" 2>/dev/null
  rm -f runs/loop.pid
  echo "=== $(ts) loop stopped" >> runs/run.log
  exit 0
}
trap stop TERM INT
while true; do
  deploy/run_once.sh & child=$!
  wait "$child" || echo "=== $(ts) run_once exited $?" >> runs/run.log
  sleep $(( ${RUNNER_LOOP_HOURS:-2} * 3600 )) & child=$!
  wait "$child"
  child=
done
