"""Raw events in the DB -> clean, merged, enriched list ready to render."""
from __future__ import annotations

import logging
import re

from .dedupe import Merged, merge
from .enrich import make_enricher
from .geo import in_stockholm, label_area
from .models import Event
from .registry import priorities

log = logging.getLogger(__name__)

# Commercial, permanently recurring tourist products: not worth a daily slot, shown in their own section.
TOURIST = re.compile(r"pub crawl|scavenger hunt|escape game|walking tour|guided tour|sightseeing|archipelago cruise|"
                     r"stockholm: .*(tour|cruise|entry)|nightlife tour|club crawl|bar crawl|city tour|bus tour|boat tour|ghost walk|segway", re.I)


# Sources that are institutions, chambers, universities, big venues and the city guide: a well-known organiser.
REPUTABLE = {"visitstockholm", "ticketmaster", "stockholmlive", "konserthuset", "dramaten", "skansen", "bonniers",
             "kth_calendar", "sse_site", "scilifelab", "handelskammare", "amcham", "swisscham", "sbr_business_events",
             "kistasciencecity", "stockholmsmassan", "kistamassan", "su_kalender", "su_career", "norrsken"}


def keep(ev: Event) -> bool:
    return not ev.online and in_stockholm(ev) and bool(ev.title.strip())


class EnrichmentIncomplete(RuntimeError):
    pass


LAST_UNRESOLVED = 0      # events the last build could not translate (posted with their original text)


def build(store, since, until, enrich: bool = True, strict: bool = False) -> list[Merged]:
    events = [e for e in store.load_events(since, until) if keep(e)]
    for e in events:
        label_area(e)
        if re.search(r"inställt|inställd|cancell?ed|avbokad", e.title, re.I):
            e.cancelled = True
        if TOURIST.search(e.title):
            e.extra["tourist"] = True
    merged = merge(events, priorities())
    log.info("catalog: %d raw -> %d unique", len(events), len(merged))
    if enrich == "cache":
        from .enrich import CacheOnlyEnricher
        CacheOnlyEnricher().enrich([m.event for m in merged], store)
    elif enrich:
        enricher = make_enricher()
        enricher.enrich([m.event for m in merged], store)
        global LAST_UNRESOLVED
        bad = getattr(enricher, "unresolved", 0)
        LAST_UNRESOLVED = bad
        # A few leftovers are posted as they are (and reported). A large share means the API is down or out of credit:
        # then the whole post would look broken, so stop and alert instead.
        limit = max(10, int(0.03 * len(merged)))
        if strict and (not hasattr(enricher, "unresolved") or bad > limit):
            raise EnrichmentIncomplete(
                f"{bad} of {len(merged)} events could not be translated/classified: "
                f"{getattr(enricher, 'last_error', 'no ANTHROPIC_API_KEY')}")
    else:
        from .enrich import RuleEnricher
        RuleEnricher().enrich([m.event for m in merged], store)
    merged = [m for m in merged if not m.event.extra.get("skip")]
    for m in merged:
        if m.event.extra.get("audience_hint"):          # organisers we know are professional/career
            m.event.extra["audience"] = m.event.extra["audience_hint"]
        m.event.extra["n_sources"] = len({s for s, _ in m.sources})
        bonus = 0.0
        if m.event.extra.get("curated"):
            bonus += 1.5                                   # picked by the city's official guide
        if {s for s, _ in m.sources} & REPUTABLE:
            bonus += 1.0                                   # published by a well-known institution or venue
        m.event.extra["score"] = min(10, m.event.extra.get("score", 3) + bonus)
        if m.event.extra["n_sources"] > 1:
            m.event.extra["score"] = min(10, m.event.extra.get("score", 3) + 0.7)
        if m.event.extra.get("tourist"):
            m.event.extra["score"] = min(m.event.extra.get("score", 3), 2)
    return merged
