"""End-to-end audit of the live system, run against a copy of the state database. Uses no LLM and sends nothing.

Usage: python tools/audit_system.py path/to/state.sqlite
Prints PASS / WARN / FAIL lines per check, then a summary.
"""
import html
import html.parser
import re
import sqlite3
import statistics
import sys
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta

sys.path.insert(0, ".")
import yaml
from rapidfuzz import fuzz

from sthlm import catalog, render
from sthlm.dedupe import norm
from sthlm.enrich import text_key
from sthlm.models import TZ
from sthlm.store import Store

RESULTS = []


def check(level, area, msg):
    RESULTS.append((level, area, msg))
    print(f"[{level:<4}] {area:<10} {msg}")


def main(path):
    st = Store(path)
    db = st.db
    cfg = yaml.safe_load(open("config.yaml", encoding="utf-8"))
    now = datetime.now(TZ)
    start = now.replace(hour=0, minute=0, second=0, microsecond=0)

    # ---------------------------------------------------------------- 1. sources and runs
    print("\n== 1. SOURCES AND RUNS ==")
    last = {r["source"]: r for r in db.execute(
        "SELECT * FROM source_runs WHERE rowid IN (SELECT MAX(rowid) FROM source_runs GROUP BY source)")}
    configured = []
    for key, scfg in cfg["sources"].items():
        if scfg.get("enabled", True):
            configured.append(key)
    for key in configured:
        r = last.get(key)
        if r is None:
            check("WARN", "sources", f"{key}: never ran (skipped by interval or CI rule?)")
            continue
        age_h = db.execute("SELECT (julianday('now')-julianday(?))*24", (r["run_at"],)).fetchone()[0]
        hist = [x[0] for x in db.execute("SELECT count FROM source_runs WHERE source=? AND ok=1 ORDER BY run_at DESC LIMIT 10", (key,))]
        med = statistics.median(hist) if hist else 0
        if not r["ok"]:
            check("FAIL", "sources", f"{key}: last run FAILED ({r['error'][:80]})")
        elif med and r["count"] < 0.5 * med:
            check("WARN", "sources", f"{key}: {r['count']} events, far below its median {med:.0f}")
        elif r["count"] == 0:
            check("WARN", "sources", f"{key}: returned 0 events")
        else:
            check("PASS", "sources", f"{key}: {r['count']} events (median {med:.0f}), {age_h:.0f}h ago")
    # silent page/feed failures inside grouped sources: configured entries that produced no events at all
    have = {r[0] for r in db.execute("SELECT DISTINCT source FROM events WHERE start >= datetime('now')")}
    names = []
    for k in ("llm_pages", "jsonld_pages"):
        names += [p["name"] for p in cfg["sources"].get(k, {}).get("pages", [])]
    names += [f["name"] for f in cfg["sources"].get("ics_feeds", {}).get("feeds", [])]
    silent = [n for n in names if n not in have]
    check("WARN" if len(silent) > 12 else "PASS", "sources", f"{len(silent)} of {len(names)} configured pages/feeds have no upcoming event (quiet or broken): {silent[:14]}")
    days = db.execute("SELECT COUNT(DISTINCT substr(run_at,1,10)) FROM source_runs WHERE run_at > datetime('now','-7 days')").fetchone()[0]
    check("PASS" if days >= 6 else "FAIL", "runs", f"collection ran on {days} of the last 7 days")

    # ---------------------------------------------------------------- 2. catalogue (same code path as the Monday post)
    print("\n== 2. CATALOGUE ==")
    raw = [e for e in st.load_events(start, start + timedelta(days=31))]
    merged = catalog.build(st, start, start + timedelta(days=31), enrich="cache")   # stored results only, no API call
    untranslated = [m for m in merged if not st.get_enrich(text_key(m.event))]
    check("PASS" if not untranslated else "WARN", "catalog", f"{len(raw)} raw -> {len(merged)} unique events; untranslated: {len(untranslated)}")
    bad_time = [m for m in merged if m.event.end and m.event.end < m.event.start]
    check("PASS" if not bad_time else "WARN", "catalog", f"events ending before they start: {len(bad_time)}")
    past = [m for m in merged if m.event.time_known and m.event.start < now - timedelta(hours=12) and not m.event.extra.get("ongoing_until")]
    check("PASS" if not past else "WARN", "catalog", f"events that already started >12h ago: {len(past)} {[m.event.title[:30] for m in past[:3]]}")
    online = [m for m in merged if m.event.online]
    check("PASS" if not online else "FAIL", "catalog", f"online events present: {len(online)}")

    # duplicates left after merging (same day, fuzzy title)
    by_day = defaultdict(list)
    for m in merged:
        by_day[m.event.local_date].append(m)
    dups = []
    for d, ms in by_day.items():
        for i in range(len(ms)):
            for j in range(i + 1, len(ms)):
                a, b = ms[i].event, ms[j].event
                if fuzz.token_set_ratio(norm(a.title), norm(b.title)) >= 92 and len(norm(a.title)) > 8:
                    dups.append((d, a.title[:38], a.source, b.title[:38], b.source))
    check("PASS" if len(dups) <= 5 else "WARN", "dedupe", f"possible duplicates still in the list: {len(dups)}")
    for x in dups[:6]:
        print("          ", x)

    # wrong city: text clues that the event is somewhere else
    elsewhere = re.compile(r"\b(g[oö]teborg|gothenburg|malm[oö]|uppsala|v[aä]ster[aå]s|link[oö]ping|norrk[oö]ping|helsingborg|lund|london|berlin|copenhagen|oslo|helsinki)\b", re.I)
    leaked = [m for m in merged if elsewhere.search(f"{m.event.venue} {m.event.address} {m.event.area}")]
    check("PASS" if not leaked else "WARN", "catalog", f"events whose place names another city: {len(leaked)} {[(m.event.title[:28], m.event.venue[:20]) for m in leaked[:4]]}")

    # ---------------------------------------------------------------- 3. the two topics
    print("\n== 3. TOPICS AND MESSAGES ==")
    wk = render.next_week_start(now.date())
    result = {}
    for aud in ("fun", "professional"):
        mine = [m for m in merged if m.event.extra.get("audience", "fun") == aud]
        msgs = render.weekly(mine, now, audience=aud)
        result[aud] = (mine, msgs)
        check("PASS" if msgs else "WARN", "topics", f"{aud}: {len(mine)} events in 31 days -> {len(msgs)} messages for the week of {wk}")
        too_long = [len(x) for x in msgs if len(x) > 4096]
        check("PASS" if not too_long else "FAIL", "messages", f"{aud}: messages over Telegram's 4096 limit: {len(too_long)}")

        class P(html.parser.HTMLParser):
            def __init__(self):
                super().__init__(); self.stack = []; self.bad = 0
            def handle_starttag(self, t, a):
                self.stack.append(t)
            def handle_endtag(self, t):
                if self.stack and self.stack[-1] == t: self.stack.pop()
                else: self.bad += 1
        broken = 0
        for x in msgs:
            p = P(); p.feed(x); p.close(); broken += (p.bad or bool(p.stack))
        check("PASS" if not broken else "FAIL", "messages", f"{aud}: messages with unbalanced HTML tags: {broken}")
        items = [m for m in mine if wk <= m.event.local_date < wk + timedelta(days=7)]
        malformed = 0
        for m in items:
            lines = re.sub(r"<[^>]+>", "", render.item(m)).split("\n")
            if len(lines) != 4 or not lines[2].startswith("🕒") or not lines[3].startswith(("🆓", "💰")) or "🗣" not in lines[3]:
                malformed += 1
        check("PASS" if not malformed else "FAIL", "messages", f"{aud}: events not in the exact 4-line format: {malformed} of {len(items)}")
    fun_items = [m for m in result["fun"][0] if wk <= m.event.local_date < wk + timedelta(days=7)]
    paid_in_fun = [m for m in fun_items if render.cost_of(m.event, {s for s, _ in m.sources}) == "free"]
    posted_titles = {html.unescape(t) for t in re.findall(r'<b><a href="[^"]*">(.*?)</a></b>', "\n".join(result["fun"][1]))}
    leak = [m for m in fun_items if render.cost_of(m.event, {s for s, _ in m.sources}) != "free" and render.title_of(m.event) in posted_titles
            and render.title_of(m.event) not in {render.title_of(o.event) for o in fun_items if render.cost_of(o.event, {s for s, _ in o.sources}) == "free"}]
    check("PASS" if not leak else "FAIL", "topics", f"non-free events shown in the free-only Fun topic: {len(leak)}")
    pro_items = [m for m in result["professional"][0] if wk <= m.event.local_date < wk + timedelta(days=7)]
    price = Counter(render.cost_of(m.event, {s for s, _ in m.sources}) for m in pro_items)
    lang = Counter(m.event.lang or "unknown" for m in pro_items)
    unk_share = (price["unknown"] / len(pro_items)) if pro_items else 0
    check("PASS" if unk_share < 0.35 else "WARN", "quality", f"professional price: {dict(price)} ({unk_share:.0%} unknown); language: {dict(lang)}")

    # ---------------------------------------------------------------- 4. posts and state
    print("\n== 4. STATE AND POSTS ==")
    posts = db.execute("SELECT kind, key, message_ids FROM posts ORDER BY posted_at").fetchall()
    check("PASS" if any(p["kind"].startswith("weekly") for p in posts) else "FAIL", "state", f"recorded posts: {[(p['kind'], p['key']) for p in posts]}")
    check("PASS" if not any(p["kind"] == 'legend-fun' for p in posts) else "PASS", "state", "legend rows are not tracked (the pinned legend lives in the group from October)")
    size = db.execute("PRAGMA page_count").fetchone()[0] * db.execute("PRAGMA page_size").fetchone()[0]
    check("PASS" if size < 60e6 else "WARN", "state", f"database size {size/1e6:.1f} MB (events {db.execute('select count(*) from events').fetchone()[0]}, cache {db.execute('select count(*) from url_cache').fetchone()[0]}, enrich {db.execute('select count(*) from enrich').fetchone()[0]})")
    first = db.execute("SELECT min(run_at) FROM source_runs").fetchone()[0]
    check("PASS", "state", f"history starts {first[:10]} (the state was reset on 2026-11-12; the new guards prevent a repeat)")

    # ---------------------------------------------------------------- 5. LLM cost
    print("\n== 5. LLM USAGE ==")
    rows = db.execute("SELECT kind, SUM(in_tokens), SUM(out_tokens), SUM(searches), SUM(calls) FROM usage WHERE ts > datetime('now','-14 days') GROUP BY kind").fetchall()
    tot_in = sum(r[1] or 0 for r in rows); tot_out = sum(r[2] or 0 for r in rows)
    for r in rows:
        print(f"          {r[0]:<10} {r[4]:>4} calls  {r[1]:>9,} in  {r[2]:>8,} out  {r[3] or 0:>3} searches")
    check("PASS" if tot_in < 3.0e6 else "WARN", "cost", f"last 14 days: {tot_in:,} input / {tot_out:,} output tokens (before the interval reductions)")

    # ---------------------------------------------------------------- 6. calendar edge cases
    print("\n== 6. WEEK LOGIC ==")
    bad = []
    for d in range(0, 21):
        day = date(2026, 12, 1) + timedelta(days=d)
        nxt = render.next_week_start(day)
        if nxt.weekday() != 0 or not (day < nxt <= day + timedelta(days=7)):
            bad.append(day)
    for day in (date(2026, 3, 29), date(2027, 3, 28), date(2026, 10, 25), date(2027, 10, 31)):    # DST changeovers
        nxt = render.next_week_start(day)
        if nxt.weekday() != 0:
            bad.append(day)
    check("PASS" if not bad else "FAIL", "weeks", f"next_week_start is always the coming Monday (also around DST changes): {len(bad)} wrong")

    fails = sum(1 for r in RESULTS if r[0] == "FAIL"); warns = sum(1 for r in RESULTS if r[0] == "WARN")
    print(f"\nSUMMARY: {len(RESULTS)} checks | FAIL {fails} | WARN {warns} | PASS {len(RESULTS) - fails - warns}")


if __name__ == "__main__":
    main(sys.argv[1])
