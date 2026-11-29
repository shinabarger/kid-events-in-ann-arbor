"""Daily pipeline: pull every source, normalize, dedupe, write the site data.

    python -m scraper.run                 full run
    python -m scraper.run --only aadl     one source, for debugging
    python -m scraper.run --offline       reuse the disk cache, no network

One source failing never kills the run. It gets logged and reported in the
build summary on the site so I can see when something has gone stale.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import traceback
from datetime import datetime, timedelta, timezone

import yaml

from . import classify, courtesy, geo, icsbuild, kidfilter, notevents, seo, venuegate
from .dedupe import dedupe
from .models import AGE_BANDS, AGE_BAND_LABELS, ZONE_LABELS
from .sources import (aadl, annarborwithkids, bluesky, buhr, cityspark, generic,
                      manual, observer, recurring, umich)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# The repo root is the published site. The scraper's own settings live in
# config/ so they do not collide with the site's data/ folder.
CONFIG_DIR = os.path.join(ROOT, "config")
SITE_DIR = ROOT

HORIZON_DAYS = 120
KEEP_PAST_DAYS = 1


def load_sites() -> list:
    with open(os.path.join(CONFIG_DIR, "sources.yaml"), "r", encoding="utf-8") as fh:
        payload = yaml.safe_load(fh) or {}
    return [s for s in payload.get("sites", []) if s.get("enabled", True)]


def mixed_sources() -> set:
    """Sources that publish for everybody, so every event has to be judged."""
    from_yaml = {site["key"] for site in load_sites() if site.get("audience") == "mixed"}
    # Hardcoded sources that are also general calendars.
    from_yaml.add("cityspark_a2family")
    return from_yaml


# The footer shows this text in a tooltip on the public site, so it must not
# carry anything about the machine that produced it. The full traceback still
# goes to stderr, where only the Actions log sees it.
_URL_RE = re.compile(r"(https?://[A-Za-z0-9.-]+)(?:[/?#][^\s]*)?")
_PATH_RE = re.compile(r"(?:[A-Za-z]:)?[/\\][\w.$~+-]+(?:[/\\][\w.$~+-]+)+")


def scrub_error(exc: Exception) -> str:
    """A one line reason with absolute paths taken out."""
    text = f"{type(exc).__name__}: {exc}"
    # Cut URLs back to the host first, so the path rule below does not chew
    # them into something unreadable.
    text = _URL_RE.sub(lambda m: m.group(1), text)
    text = _PATH_RE.sub(lambda m: m.group(0).rsplit("/", 1)[-1].rsplit("\\", 1)[-1], text)
    return " ".join(text.split())[:200]


def collect(only: str | None = None) -> tuple:
    """Returns (events, report). The report is what the site shows as status."""
    events = []
    report = []

    def run(key, name, fn):
        if only and only != key:
            return
        started = datetime.now(timezone.utc)
        try:
            batch = fn()
            events.extend(batch)
            report.append({"key": key, "name": name, "count": len(batch), "ok": True,
                           "error": "", "seconds": round((datetime.now(timezone.utc) - started).total_seconds(), 1)})
            print(f"  {name}: {len(batch)}", file=sys.stderr)
        except Exception as exc:  # noqa: BLE001 - a dead source must not stop the run
            report.append({"key": key, "name": name, "count": 0, "ok": False,
                           "error": scrub_error(exc), "seconds": 0})
            print(f"  {name}: FAILED {exc}", file=sys.stderr)
            traceback.print_exc(file=sys.stderr)

    run("manual", "Added by hand", manual.fetch)
    for series in recurring.load_series():
        run(series["key"], series["name"],
            (lambda s: lambda: recurring.fetch_series(s, days=HORIZON_DAYS))(series))
    run("aadl", "Ann Arbor District Library", aadl.fetch)
    run("aawk", "Ann Arbor with Kids", annarborwithkids.fetch)
    run("a2observer_kids", "Ann Arbor Observer Kids Calendar", observer.fetch)
    run("cityspark_a2family", "Ann Arbor Family", cityspark.fetch)
    run("ypsi_library", "Ypsilanti District Library", bluesky.fetch)
    run(buhr.SOURCE, buhr.SOURCE_NAME, buhr.fetch)
    run(umich.SOURCE, umich.SOURCE_NAME, umich.fetch)

    for site in load_sites():
        run(site["key"], site["name"], (lambda s: lambda: generic.fetch(s))(site))

    events = defer_projections(events)
    return events, report


def defer_projections(events: list) -> list:
    """Drop a projected occurrence where the real calendar already covers it.

    A rule is a guess about a month nobody has published yet. Where the
    organizer has actually posted a month, their page wins, even when the two
    disagree, because a rule going stale is exactly the failure this is here
    to avoid.
    """
    by_source = {}
    for event in events:
        if event.start:
            by_source.setdefault(event.source, []).append(event.start[:10])

    windows = {}
    for series in recurring.load_series():
        target = series.get("defer_to")
        days = by_source.get(target) if target else None
        if days:
            windows[series["key"]] = (min(days), max(days))

    if not windows:
        return events

    from .dedupe import normalize_title

    published = {}
    for event in events:
        published.setdefault(event.source, set()).add(
            ((event.start or "")[:10], normalize_title(event.title))
        )

    defer_target = {s["key"]: s.get("defer_to")
                    for s in recurring.load_series() if s.get("defer_to")}

    kept, superseded, drifted = [], 0, []
    for event in events:
        window = windows.get(event.source)
        if window and window[0] <= (event.start or "")[:10] <= window[1]:
            superseded += 1
            key = ((event.start or "")[:10], normalize_title(event.title))
            if key not in published.get(defer_target[event.source], set()):
                drifted.append(event)
            continue
        kept.append(event)

    if superseded:
        print(f"  Projections superseded by a published calendar: {superseded}",
              file=sys.stderr)
    if drifted:
        # The rule said this would happen and their own calendar does not show
        # it. Either they skipped a week or the rule in config/recurring.yaml has
        # gone stale, and both are worth a human looking.
        print(f"  Rules that no longer match the published calendar: {len(drifted)}",
              file=sys.stderr)
        for event in drifted[:6]:
            print(f"    check config/recurring.yaml: {event.title} on "
                  f"{event.start[:10]} is not on their page", file=sys.stderr)
    return kept


# Sources that only ever cover Washtenaw County. If one of these gives us an
# event with no venue at all, it is still local, so do not bury it under
# "farther out" where every location filter hides it.
LOCAL_SOURCES = {
    "manual", "aadl", "aawk", "a2family", "a2observer", "a2observer_kids",
    "destination_a2",
    "reced", "a2_parks_rec", "washtenaw_parks", "ypsi_library", "chelsea_library",
    "cityspark_a2family",
    "mamas_network", "mamas_network_repeat",
    "saline_library", "dexter_library", "a2sf",
    "discover_science",
}


def normalize(events: list) -> list:
    """Fill in geography and the filter fields, then drop the junk."""
    cleaned = []
    horizon = (datetime.now(timezone.utc) + timedelta(days=HORIZON_DAYS)).isoformat()
    floor = (datetime.now(timezone.utc) - timedelta(days=KEEP_PAST_DAYS)).isoformat()

    for event in events:
        if not event.title or not event.start:
            continue
        if event.start < floor[:19] or event.start > horizon:
            continue

        event.title = " ".join(event.title.split())[:180]
        geo.locate(event)
        classify.enrich(event)

        # Hard cap: nothing more than 39 drive minutes from downtown,
        # regardless of source. Toledo and Detroit are not local.
        if event.drive_minutes is not None and event.drive_minutes > 39:
            continue

        if event.zone == "outside" and event.lat is None and event.source in LOCAL_SOURCES:
            event.zone = "county"
            event.washtenaw = True

        # Whether you could get here on TheRide. Has to come after locate,
        # because it reads the zone and the drive time it works out.
        event.bus = geo.reachable_by_bus(event)

        if not event.updated:
            event.updated = datetime.now(timezone.utc).isoformat(timespec="seconds")
        cleaned.append(event)

    return cleaned


# How many separate days a listing has to appear on before it counts as a
# standing fixture rather than an event. "Kids Eat Free" is on every single
# day; a storytime that runs four Tuesdays is not the same kind of thing.
RECURRING_THRESHOLD = 5


def flag_midnight(events: list) -> tuple:
    """Nothing for a three year old starts at midnight.

    A start of exactly 00:00:00 with no end is a source that published a date
    and kept the time somewhere the adapter did not look. Whichever adapter it
    came from, "All day" is a far better answer than a confident 12am, so the
    last word on it lives here rather than in each parser.
    """
    touched = []
    for event in events:
        if event.all_day or not event.start:
            continue
        if not event.start[11:19] == "00:00:00":
            continue
        if event.end and event.end != event.start:
            continue          # a real overnight thing, leave it alone
        event.all_day = True
        event.end = None
        touched.append(event)
    return events, touched


def mark_recurring(events: list) -> list:
    """Flag the listings that repeat, so the site can offer to hide them.

    Only all-day repeats get hidden by the filter. A weekly storytime with a
    real start time is still worth putting on your calendar.
    """
    from .dedupe import normalize_title

    groups = {}
    for event in events:
        key = (event.source, normalize_title(event.title), normalize_title(event.venue))
        groups.setdefault(key, set()).add((event.start or "")[:10])

    for event in events:
        key = (event.source, normalize_title(event.title), normalize_title(event.venue))
        days = len(groups.get(key, ()))
        event.repeat_count = days
        event.recurring = days >= RECURRING_THRESHOLD

    return events


# A link that lands on a source's listing page is not an event link. It makes
# someone click twice and then hunt for the row they already had. If an adapter
# could only manage the listing URL, it moves to source_url, and the card says
# it goes to the source's calendar rather than pretending it is the event.
LISTING_URLS = {
    "https://aadl.org/events",
    "https://annarborwithkids.com/events/",
    "https://annarborobserver.com/kids-calendar/",
    "https://annarborobserver.com/events/",
    "https://www.annarbor.org/events/",
    "https://discoverscienceandnature.org/",
    "https://discoverscienceandnature.org/events/",
    "https://discoverscienceandnature.org/calendars",
    "https://www.metroparks.com/",
    "https://www.metroparks.com/events/",
    "https://www.washtenaw.org/",
    "https://www.washtenaw.org/parks-and-recreation-events",
    "https://www.washtenaw.org/special-events",
    "https://reced.a2schools.org/",
    "https://www.a2gov.org/",
    "https://www.annarborfamily.com/events/",
    "https://annarborfamily.com/Calendar/",
    "https://www.ypsilibrary.org/events/",
}


def is_listing_url(url: str) -> bool:
    """True when the URL is a calendar index rather than one event."""
    if not url:
        return False
    normalized = url.rstrip("/") + "/"
    if normalized in {u.rstrip("/") + "/" for u in LISTING_URLS}:
        return True
    # A bare domain, or a domain plus one generic section, is not an event.
    tail = re.sub(r"^https?://[^/]+", "", url).strip("/")
    return tail in ("", "events", "calendar", "event", "kids-calendar", "events/list")


def hand_written_sources() -> set:
    """Sources where somebody chose the URL on purpose.

    The listing rule exists because a scraped event that fell back to a
    calendar index makes you click twice and then hunt. A hand entered link is
    a different thing: for a series that publishes a schedule rather than a
    page per session, the schedule page is the event page, and it is the only
    place to check whether this week is on.
    """
    return {"manual"} | {s["key"] for s in recurring.load_series()}


# Calendars for sources that are not in sources.yaml. Used only when an event
# came back with no link at all, so every card still has somewhere to go.
SOURCE_HOMES = {
    "aadl": "https://aadl.org/events",
    "aawk": "https://annarborwithkids.com/events/",
    "a2observer_kids": "https://annarborobserver.com/kids-calendar/",
    "cityspark_a2family": "https://www.annarborfamily.com/events/",
    "ypsi_library": "https://www.ypsilibrary.org/events/",
    "a2_parks_rec": "https://www.a2gov.org/Pages/Calendar.aspx",
    "a2_buhr_ice": "https://www.a2gov.org/parks-and-recreation/parks-and-places/buhr-ice-arena-and-pool/",
    "umich": "https://events.umich.edu/",
    "saline_library": "https://salinelibrary.org/events/",
}


def source_homes() -> dict:
    homes = dict(SOURCE_HOMES)
    for site in load_sites():
        listings = site.get("listings") or []
        home = (site.get("url") or site.get("calendar_page")
                or (listings[0] if listings else "") or site.get("base") or "")
        if home:
            homes.setdefault(site["key"], home)
    for series in recurring.load_series():
        if series.get("url"):
            homes.setdefault(series["key"], series["url"])
    return homes


def drop_listing_links(events: list, keep: set | None = None) -> list:
    keep = hand_written_sources() if keep is None else keep
    homes = source_homes()
    for event in events:
        if event.source not in keep and is_listing_url(event.url):
            event.source_url = event.url
            event.url = ""
        if not event.url and not event.source_url:
            event.source_url = homes.get(event.source, "")
    return events


def build_payload(events: list, report: list) -> dict:
    rows = [e.to_dict() for e in events]

    # Two different numbers, and the gap between them is the interesting part.
    # "count" is what the source handed over. "kept" is what survived dedupe,
    # the kid filter, the venue gate and the horizon. A source with a healthy
    # count and a kept of nought is not broken, it is being out-ranked by a
    # copy of the same event somewhere else.
    published = {}
    for row in rows:
        key = row.get("source")
        published[key] = published.get(key, 0) + 1
    report = [dict(entry, kept=published.get(entry["key"], 0)) for entry in report]

    # Merge sources that share a display name into one row. The a2family
    # JSON-LD crawl and the cityspark_a2family API pull are separate fetches
    # of the same calendar, so the about page should show one "Ann Arbor
    # Family" line with their totals combined.
    merged = []
    seen_names = {}
    for entry in report:
        name = entry["name"]
        if name in seen_names:
            prev = seen_names[name]
            prev["count"] += entry["count"]
            prev["kept"] += entry["kept"]
            prev["ok"] = prev["ok"] and entry["ok"]
            if entry.get("error"):
                prev["error"] = (prev.get("error") or "") + "; " + entry["error"] if prev.get("error") else entry["error"]
        else:
            row = dict(entry)
            seen_names[name] = row
            merged.append(row)
    report = merged

    return {
        "generated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        # Always present, so the page never has to guess from a missing key.
        "sample": False,
        "count": len(rows),
        "horizon_days": HORIZON_DAYS,
        "age_bands": [{"key": k, "label": AGE_BAND_LABELS[k], "range": list(v)}
                      for k, v in AGE_BANDS.items()],
        "zones": [{"key": k, "label": v} for k, v in ZONE_LABELS.items()],
        "sources": report,
        "events": rows,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--only", help="run a single source by key")
    parser.add_argument("--offline", action="store_true", help="use the cache only")
    parser.add_argument("--out", default=SITE_DIR)
    args = parser.parse_args()

    if args.offline:
        os.environ["SCRAPE_OFFLINE"] = "1"

    print("Collecting...", file=sys.stderr)
    raw, report = collect(args.only)
    print(f"Raw: {len(raw)}", file=sys.stderr)

    events = normalize(raw)
    print(f"After filtering: {len(events)}", file=sys.stderr)

    events = dedupe(events)
    print(f"After dedupe: {len(events)}", file=sys.stderr)

    events, not_really = notevents.apply(events)
    if not_really:
        print(f"Dropped as not an event: {len(not_really)}", file=sys.stderr)
        for reason in sorted({e.drop_reason for e in not_really}):
            same = [e for e in not_really if e.drop_reason == reason]
            print(f"    {len(same)}x {same[0].title[:44]}  ({reason})", file=sys.stderr)

    events, not_for_kids = kidfilter.filter_mixed(events, mixed_sources())
    print(f"Dropped as not for children: {len(not_for_kids)}", file=sys.stderr)
    for event in not_for_kids[:8]:
        print(f"    {event.source}: {event.title[:56]}  ({event.drop_reason})",
              file=sys.stderr)

    # After kidfilter on purpose. The whole point is to catch what a kid
    # calendar's blanket age tags vouched for.
    events, wrong_room = venuegate.apply(events)
    if wrong_room:
        print(f"Dropped at adult venues: {len(wrong_room)}", file=sys.stderr)
        for event in wrong_room[:8]:
            print(f"    {event.venue}: {event.title[:56]}", file=sys.stderr)

    events = courtesy.apply(events)
    print(f"After the opt-out list and excerpt trim: {len(events)}", file=sys.stderr)

    events, midnight = flag_midnight(events)
    if midnight:
        print(f"Midnight starts turned into all day: {len(midnight)}", file=sys.stderr)
        for event in midnight[:8]:
            print(f"    {event.source}: {event.title[:56]}", file=sys.stderr)

    events = mark_recurring(events)
    events = drop_listing_links(events)
    without_link = sum(1 for e in events if not e.url)
    if without_link:
        print(f"Events with no specific page to link to: {without_link}", file=sys.stderr)
    nowhere = [e for e in events if not e.url and not e.source_url]
    if nowhere:
        print(f"Events with no link at all: {len(nowhere)}", file=sys.stderr)
        for event in nowhere[:8]:
            print(f"    {event.source}: {event.title[:56]}", file=sys.stderr)
    repeats = sum(1 for e in events if e.recurring and e.all_day)
    print(f"All day repeats flagged: {repeats}", file=sys.stderr)

    payload = build_payload(events, report)

    data_dir = os.path.join(args.out, "data")
    os.makedirs(data_dir, exist_ok=True)
    with open(os.path.join(data_dir, "events.json"), "w", encoding="utf-8") as fh:
        json.dump(payload, fh, indent=1, ensure_ascii=False)

    seo.write_sitemap(args.out, payload["generated"])

    feeds = icsbuild.write_feeds(payload["events"], os.path.join(args.out, "feeds"))
    with open(os.path.join(data_dir, "feeds.json"), "w", encoding="utf-8") as fh:
        json.dump({"generated": payload["generated"], "feeds": feeds}, fh, indent=1)

    print(f"Wrote {len(payload['events'])} events and {len(feeds)} calendar feeds",
          file=sys.stderr)

    failed = [r["name"] for r in report if not r["ok"]]
    if failed:
        print(f"Sources that failed this run: {', '.join(failed)}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
