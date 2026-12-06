# Operations guide

What runs, where things live, and what to do when something looks wrong. Written for coming back after a break.

## What happens automatically

GitHub Actions runs `.github/workflows/daily.yml` **twice a day** (02:17 and 08:43 UTC; GitHub often starts it hours late).
Each run:

1. restores the database from the `state` branch (`scripts/state_pull.sh`),
2. collects events from all sources (`python -m sthlm.cli collect`),
3. prints Telegram diagnostics (`telegram-check`, posts nothing),
4. posts or refreshes the plan for the **coming Monday-Sunday** in both topics (`post weekly`),
5. removes the plans of weeks that have ended (cleanup, only after a successful post),
6. sends a health report to the admin chat,
7. saves the database back to `state` plus a rolling backup (`state-backup-1..7`).

The plan for a week is created once (a new plan notifies members once, with its first message). Later runs edit the same
messages silently when events are added or cancelled.

## Where things are

| What | Where |
|---|---|
| Code, config | `main` branch (`config.yaml` holds sources, group and topic ids) |
| Database (events, translations, which messages were posted) | `state` branch, file `events.sqlite`; backups in `state-backup-1..7` |
| Secrets | GitHub: Settings > Secrets and variables > Actions: `TELEGRAM_BOT_TOKEN`, `TELEGRAM_ADMIN_CHAT_ID`, `ANTHROPIC_API_KEY`, `TICKETMASTER_API_KEY` |
| Local copy of secrets | `.env` in the project folder (never commit it) |
| Telegram group and topics | `config.yaml` > `telegram` (ids are not secret) |

## Run things by hand

GitHub: Actions > events > Run workflow. `post` = `weekly` sends/refreshes the plan; `none` only collects. `dry_run` = print only.

On your PC (from the project folder, with `.env` filled in):

```bash
python -m sthlm.cli collect                 # fetch sources
python -m sthlm.cli post weekly --dry-run   # show the messages, send nothing
python -m sthlm.cli telegram-check          # is Telegram configured correctly? (posts nothing)
python -m sthlm.cli report                  # health summary
python -m pytest -q                         # tests
python tools/audit_system.py <copy-of-state.sqlite>   # full audit, no API calls
```

## Reading the health report (Telegram admin chat)

- "Weekly plan for week of ...: posted in both topics" must be green. A warning means the plan has not been posted.
- Each source line shows its last count. A source at 0 or far below its usual number needs a look.
- "LLM use, last 7 days" shows token use. Compare it with Console > Usage at console.anthropic.com.

## When something is wrong

| Symptom | Likely cause | What to do |
|---|---|---|
| No new posts, run is red | Open the run, the failing step, read the message | Admin chat also gets a "🚫 ..." message with the reason |
| "events could not be translated" | Anthropic credit is empty, or the API is down | Add credit at console.anthropic.com > Billing. The next run posts. |
| `telegram-check` shows FAILED | Wrong/regenerated bot token, bot removed from the group, topic ids changed | Fix the secret or `config.yaml`; run `telegram-check` again |
| A source shows `HTTP 403` | The site blocks automated access | Do not work around it. Drop the source or ask the site for an RSS/iCal feed |
| Run fails at "Restore state" | GitHub was unreachable | Re-run. The run refuses to continue rather than start empty (this protects the state). |
| State lost | Restore the newest `state-backup-N` branch into `state` | `git push -f origin state-backup-N:state` from a clone |
| Group has old posts the bot no longer tracks | Their ids are not in the database | Delete them by hand in Telegram |

## Rules the system follows

- Every event is exactly four lines: title, description, time and place, price and language.
- Professional topic: every event. Fun topic: free events only.
- Events held outside Greater Stockholm, online events and cancelled events are never shown.
- If a large share of events cannot be translated, nothing is posted (a few leftovers are posted as they are).
- Heavy sources (LLM page reading weekly, web discovery every two weeks) are limited to keep credit use low.
- Sites that refuse bots (HTTP 403, e.g. RISE) are left alone; LinkedIn and Facebook are not used.

## Adding or removing a source

- A site with schema.org markup or an iCal feed: add it under `jsonld_pages` / `ics_feeds` in `config.yaml` (free).
- Any other site with a list of events: add it under `llm_pages` (costs a little credit; needs `audience: professional` for the Professional topic; `city: Stockholm` if the page lists several cities).
- Find a site's events page first with `python tools/find_events_page.py https://the-site.se`.
