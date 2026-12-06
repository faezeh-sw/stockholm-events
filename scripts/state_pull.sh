#!/usr/bin/env bash
# Restore data/events.sqlite from the "state" branch.
#
# The state branch is the project's memory (events, translations, and which Telegram messages were posted).
# A transient network error must NEVER be mistaken for "no state yet": that once wiped everything (2026-11-12).
# Only git's "ref not found" answer (exit code 2) means a first run; any other failure aborts the job.
set -uo pipefail
mkdir -p data
rm -f data/.state_status

rc=1
for attempt in 1 2 3 4; do
  git ls-remote --exit-code --heads origin state >/dev/null 2>&1
  rc=$?
  if [ "$rc" = "0" ] || [ "$rc" = "2" ]; then break; fi
  echo "git ls-remote failed (exit $rc), attempt $attempt/4; retrying in $((attempt * 8))s"
  sleep $((attempt * 8))
done

if [ "$rc" = "0" ]; then
  git fetch --depth=1 origin state || { echo "ERROR: fetching the state branch failed; not continuing" >&2; exit 1; }
  git show FETCH_HEAD:events.sqlite > data/events.sqlite || { echo "ERROR: state branch has no events.sqlite" >&2; exit 1; }
  python - <<'PY' || { echo "ERROR: restored database is unreadable" >&2; exit 1; }
import sqlite3
db = sqlite3.connect("data/events.sqlite")
n = db.execute("select count(*) from events").fetchone()[0]
print(f"state restored: {n} events, {db.execute('select count(*) from posts').fetchone()[0]} recorded posts")
PY
  echo "restored" > data/.state_status
elif [ "$rc" = "2" ]; then
  echo "no state branch exists yet: starting fresh (this should only ever happen on the very first run)"
  echo "fresh" > data/.state_status
else
  echo "ERROR: the remote could not be reached (git ls-remote exit $rc). Refusing to start from an empty state." >&2
  exit 1
fi
