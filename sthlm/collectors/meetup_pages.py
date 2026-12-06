"""Meetup events read from Meetup's PUBLIC web pages (group event pages and the public search page).

Meetup closed its internal GraphQL endpoint to anonymous clients (HTTP 403, 2026-11-27), so the GraphQL collector is
disabled. These public pages are allowed by robots.txt and embed their events in the page data. We identify ourselves
honestly, ask politely (1 request/second) and cache every page for about a day.

config:
  groups:   [urlname, ...]     -> https://www.meetup.com/<urlname>/events/
  keywords: [word, ...]        -> https://www.meetup.com/find/?keywords=<word>&location=se--Stockholm&source=EVENTS
  audience: optional hint ("professional") for the groups list
"""
from __future__ import annotations

import json
import logging
import re
from urllib.parse import quote_plus

from ..models import Event
from ..parse import clean_text, parse_dt
from .base import Collector

log = logging.getLogger(__name__)

FIND = "https://www.meetup.com/find/?keywords={kw}&location=se--Stockholm&source=EVENTS"
GROUP = "https://www.meetup.com/{g}/events/"
_NEXT = re.compile(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', re.S)


def apollo_state(html: str) -> dict:
    m = _NEXT.search(html)
    if not m:
        return {}
    try:
        return json.loads(m.group(1))["props"]["pageProps"].get("__APOLLO_STATE__") or {}
    except (KeyError, ValueError):
        return {}


def deref(ap: dict, v):
    """Apollo stores shared objects once and points at them with {"__ref": "Type:id"}."""
    if isinstance(v, dict) and "__ref" in v:
        return ap.get(v["__ref"]) or {}
    return v if isinstance(v, dict) else {}


class MeetupPages(Collector):
    name = "meetup_pages"
    priority = 62

    def fetch(self):
        seen: set[str] = set()
        groups = self.cfg.get("groups", [])
        pages = [(GROUP.format(g=g), self.cfg.get("audience")) for g in groups]
        pages += [(FIND.format(kw=quote_plus(k)), None) for k in self.cfg.get("keywords", [])]
        ok = 0
        for url, hint in pages:
            events = self.store.get_url(url, self.cfg.get("cache_hours", 20)) if self.store else None
            if events is None:
                events = self._read(url, hint)
                if events is None:
                    continue                          # fetch failed: do not cache, try again next run
                if self.store:
                    self.store.put_url(url, events)
            ok += 1
            for ev in events:
                if ev.source_id not in seen and self.in_window(ev.start):
                    seen.add(ev.source_id)
                    yield ev
        if pages and not ok:
            raise RuntimeError("meetup: none of the public pages could be read")

    def _read(self, url: str, hint: str | None) -> list[Event] | None:
        try:
            html = self.http.get(url, delay=self.cfg.get("delay", 1.0)).text
        except Exception as exc:
            log.warning("meetup page %s: %s", url, exc)
            return None
        ap = apollo_state(html)
        out = []
        for key, e in ap.items():
            if key.startswith("Event:"):
                ev = self._to_event(ap, e, hint)
                if ev:
                    out.append(ev)
        return out

    @staticmethod
    def _to_event(ap: dict, e: dict, hint: str | None) -> Event | None:
        title, when = clean_text(e.get("title")), e.get("dateTime")
        if not title or not when or e.get("isOnline") or e.get("eventType") == "ONLINE":
            return None
        if e.get("status") in ("CANCELLED", "CANCELLED_PERM", "DRAFT", "PAST"):
            return None
        start, _ = parse_dt(when)
        end, _ = parse_dt(e.get("endTime"))
        if not start:
            return None
        group, venue = deref(ap, e.get("group")), deref(ap, e.get("venue"))
        fee = e.get("feeSettings")
        amount = (fee or {}).get("amount") if isinstance(fee, dict) else None
        cur = ((fee or {}).get("currency") or "").replace("SEK", "kr") if isinstance(fee, dict) else ""
        free = not fee or amount == 0
        photo = deref(ap, e.get("featuredEventPhoto")).get("highResUrl") or ""
        return Event(
            source="meetup", source_id=str(e.get("id") or e.get("eventUrl")), title=title, start=start, end=end, time_known=True,
            url=e.get("eventUrl") or "", description=clean_text(e.get("description"), 1200),
            venue=clean_text(venue.get("name")), address=", ".join(x for x in (venue.get("address"), venue.get("city")) if x),
            area=venue.get("city") or "Stockholm", lat=venue.get("lat"), lon=venue.get("lon"), image_url=photo,
            is_free=True if free else None, price_text="Free" if free else (f"{amount:g} {cur}".strip() if amount else ""),
            extra={"host": group.get("name", ""), **({"audience_hint": hint} if hint else {})},
        )
