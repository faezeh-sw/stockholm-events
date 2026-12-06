#!/usr/bin/env bash
# Save data/events.sqlite as the single commit of the orphan "state" branch (no history growth), plus a rolling
# backup branch per weekday (state-backup-1 .. state-backup-7), so one bad run can never destroy everything.
set -euo pipefail

if [ ! -f data/events.sqlite ]; then echo "no database to save"; exit 0; fi
if [ ! -f data/.state_status ]; then
  echo "NOT saving: the state was never restored in this run (the pull step failed), so this database is not trustworthy."
  exit 0
fi

python - <<'PY'
import sqlite3, sys
db = sqlite3.connect("data/events.sqlite")
before = db.execute("select count(*) from events").fetchone()[0]
db.execute("DELETE FROM url_cache WHERE fetched_at < datetime('now','-35 days')")
db.execute("DELETE FROM events WHERE start < datetime('now','-3 days')")
db.commit()
after = db.execute("select count(*) from events").fetchone()[0]
status = open("data/.state_status").read().strip()
if status == "restored" and after == 0:
    sys.exit("REFUSING to save an empty events table over a restored state")
db.execute("VACUUM"); db.close()
print(f"saving state: {after} events (before cleanup {before}), mode={status}")
PY

tmp=$(mktemp -d)
cp data/events.sqlite "$tmp/events.sqlite"
git config user.name "events-bot"
git config user.email "events-bot@users.noreply.github.com"
git checkout --orphan state-new
git rm -rf --cached . >/dev/null 2>&1 || true
cp "$tmp/events.sqlite" ./events.sqlite
git add -f events.sqlite
git commit -m "state $(date -u +%FT%TZ)" >/dev/null
git push -f origin state-new:state
git push -f origin "state-new:state-backup-$(date -u +%u)" || echo "(backup branch push failed; the main state was saved)"
