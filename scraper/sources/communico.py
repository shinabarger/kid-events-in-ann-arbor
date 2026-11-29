"""Communico (libnet.info) library calendars.

Chelsea District Library moved its events to Communico, which is what a lot of
Michigan libraries run. The calendar page is a script that asks one public JSON
endpoint for every event in a date range:

    https://<library>.libnet.info/eeventcaldata?event_type=0&req={...}

So we ask the same question, once per run, and get structured rows back: real
start and end times, a link to each event's page, and the library's own age
groups. No HTML to scrape.

Two Communico habits worth knowing:

- A cancelled session stays in the feed with `changed` set to "1". A moved one
  gets "3", and the new time shows up as its own row. Both are skipped.
- Age groups are the library's labels ("Babies to Preschool", "Youth"), which
  classify.py cannot read. They are translated into a plain age range here so
  the rest of the pipeline treats them like any other stated ages.
"""

from __future__ import annotations

import html
import json
from datetime import datetime
from urllib.parse import quote

from .. import http
from ..models import Event
from ..tz import EASTERN, as_eastern

DEFAULT_DAYS = 60

# "1" is cancelled. "3" is moved, and the new time arrives as its own row.
CANCELLED_OR_MOVED = ("1", "3")

# The age span each Communico group stands for.
AGE_GROUP_SPANS = {
    "babies to preschool": (0, 5),
    "youth": (5, 12),
    "teens": (12, 18),
}

# Groups that welcome children without stating an age.
OPEN_TO_KIDS_GROUPS = ("families", "all ages")


def harvest(site: dict) -> list:
    rows = http.get_json(feed_url(site))
    return parse(rows, site)


def feed_url(site: dict, today=None) -> str:
    today = today or datetime.now(EASTERN).date()
    request = {
        "private": False,
        "date": today.isoformat(),
        "days": site.get("days", DEFAULT_DAYS),
        "locations": [],
        "ages": [],
        "types": [],
    }
    query = quote(json.dumps(request, separators=(",", ":")))
    return f"{site['base'].rstrip('/')}/eeventcaldata?event_type=0&req={query}"


def parse(rows: list, site: dict) -> list:
    events = []
    for row in rows or []:
        if not is_listable(row):
            continue
        audience = audience_text(row.get("agesArray") or [])
        if audience is None:
            continue
        events.append(to_event(row, audience, site))
    return events


def is_listable(row: dict) -> bool:
    if str(row.get("private_event") or "0") != "0":
        return False
    if str(row.get("changed")) in CANCELLED_OR_MOVED:
        return False
    return bool(row.get("title") and row.get("event_start"))


def audience_text(groups: list) -> str | None:
    """The library's age groups as text classify.py reads, or None for adults.

    "Babies to Preschool" + "Youth" becomes "Ages 0-12". "All Ages" stays as is
    and kidfilter judges it on the copy. Adults alone is not for a kids calendar.
    """
    labels = [str(group).strip().lower() for group in groups]
    spans = [AGE_GROUP_SPANS[label] for label in labels if label in AGE_GROUP_SPANS]
    if spans:
        youngest = min(low for low, _ in spans)
        oldest = max(high for _, high in spans)
        return f"Ages {youngest}-{oldest}"
    if any(label in OPEN_TO_KIDS_GROUPS for label in labels):
        return "All ages"
    return None


def to_event(row: dict, audience: str, site: dict) -> Event:
    return Event(
        title=full_title(row),
        start=as_eastern(row["event_start"]),
        end=as_eastern(row.get("event_end")) or None,
        description=clean_text(row.get("description")),
        url=row.get("url") or "",
        venue=row.get("venue_name") or row.get("location") or site.get("venue", ""),
        city=site.get("city", ""),
        audience_raw=audience,
        cost="free" if str(row.get("registration_cost") or "0") == "0" else "paid",
        registration=needs_registration(row),
        categories=categories(row),
        source=site["key"],
        source_name=site["name"],
    )


def full_title(row: dict) -> str:
    """"That Thursday Thing" plus its subtitle, which is what is on this week."""
    title = clean_text(row.get("title"))
    subtitle = clean_text(row.get("sub_title"))
    return f"{title}: {subtitle}" if subtitle else title


def needs_registration(row: dict) -> bool:
    return str(row.get("allow_reg") or "0") == "1" or bool(row.get("reg_url"))


def categories(row: dict) -> list:
    """Split on real commas first; "&#44;" is a comma inside one tag's name."""
    raw = str(row.get("tags") or "")
    return [clean_text(tag) for tag in raw.split(",") if clean_text(tag)]


def clean_text(value) -> str:
    """Communico escapes commas inside tags as "&#44;"; undo that and trim."""
    return " ".join(html.unescape(str(value or "")).split())
