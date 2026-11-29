"""University of Michigan events (Happening @ Michigan).

This one is easy: events.umich.edu publishes JSON. The feed is the whole
university though, so only the museums are kept, and even the museums run far
more lectures and symposiums than family programs. So:

- Natural History, its planetarium, and anything a museum files under its
  family programs are kept as they are. Those are built for kids.
- Everything else from a museum has to pass kidfilter on its own words, which
  is how "UMMA Family Day" gets in and a curator's lecture does not.
- Exhibitions, lectures, symposiums and the like never make it, whoever runs
  them. An exhibition is listed every day it is open, which is not an event.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from .. import http, kidfilter
from ..models import Event
from ..tz import EASTERN, eastern_offset

BASE = "https://events.umich.edu"
SOURCE = "umich"
SOURCE_NAME = "U-M Happening"

DAYS_AHEAD = 60

# Programming built for children, kept without further questions.
KID_PROGRAM_SPONSORS = (
    "museum of natural history",
    "planetarium",
    "family programs",
)

# Formats that are for grown-ups, or not an outing at all, whoever runs them.
ADULT_FORMATS = {
    "Exhibition",
    "Lecture / Discussion",
    "Conference / Symposium",
    "Livestream / Virtual",
    "Presentation",
    "Well-being",
    "Workshop / Seminar",
    "Meeting",
}

# Listings a museum posts that are shopping, not an outing.
NOT_AN_OUTING = ("store sale", "museum store")

# The museums whose other events are judged by kidfilter.
FAMILY_SPONSORS = (
    "museum of natural history",
    "museum of art",
    "matthaei",
    "nichols arboretum",
    "planetarium",
    "kelsey museum",
    "detroit observatory",
)


def _iso(date_str: str, time_str: str) -> str:
    try:
        dt = datetime.strptime(f"{date_str} {time_str}", "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return ""
    offset = eastern_offset(dt)
    return dt.strftime("%Y-%m-%dT%H:%M:%S") + offset


def parse_payload(payload) -> list:
    """The API returns a dict keyed by occurrence id, sometimes a list."""
    rows = payload.values() if isinstance(payload, dict) else payload
    events = []

    for row in rows:
        if not isinstance(row, dict):
            continue
        title = row.get("combined_title") or row.get("event_title") or ""
        start = _iso(row.get("date_start", ""), row.get("time_start", "00:00:00"))
        if not title or not start:
            continue

        end = ""
        if row.get("has_end_time"):
            end = _iso(row.get("date_end", ""), row.get("time_end", "00:00:00"))

        sponsors = row.get("sponsors") or []
        if isinstance(sponsors, dict):
            sponsors = list(sponsors.values())
        sponsors = [name for name in map(sponsor_name, sponsors) if name]

        tags = row.get("tags") or []
        if isinstance(tags, dict):
            tags = list(tags.values())

        venue = " ".join(
            part for part in [row.get("building_name", ""), row.get("room", "")] if part
        ).strip()

        cost_text = str(row.get("cost") or "")

        events.append(
            Event(
                title=title,
                start=start,
                end=end or None,
                all_day=row.get("time_start") == "00:00:00" and not row.get("has_end_time"),
                description=(row.get("description") or "")[:1500],
                url=(row.get("permalink") or "").replace("http://", "https://"),
                venue=venue or row.get("location_name", ""),
                city="Ann Arbor",
                image=row.get("image_url", "") or "",
                price=cost_text,
                categories=[str(t) for t in tags] + [row.get("event_type", "")],
                source=SOURCE,
                source_name=SOURCE_NAME,
            )
        )
        events[-1].categories = [c for c in events[-1].categories if c]
        events[-1].categories.extend(sponsors)

    return events


def sponsor_name(sponsor) -> str:
    """The API sends {"group_id": ..., "group_name": ...}; keep only the name."""
    if isinstance(sponsor, dict):
        return str(sponsor.get("group_name") or "")
    return str(sponsor)


def is_family_sponsored(event) -> bool:
    blob = " ".join(event.categories).lower() + " " + event.venue.lower()
    return any(s in blob for s in FAMILY_SPONSORS)


def fetch(days: int = DAYS_AHEAD) -> list:
    events = []
    today = datetime.now(EASTERN).date()
    for offset in range(days):
        day = today + timedelta(days=offset)
        try:
            payload = http.get_json(f"{BASE}/day/{day.isoformat()}/json")
        except Exception:  # noqa: BLE001
            continue
        events.extend(parse_payload(payload))
    return [event for event in events if is_for_families(event)]


def is_for_families(event) -> bool:
    """A museum program a parent would take a child to. See the module notes."""
    if ADULT_FORMATS.intersection(event.categories):
        return False
    if any(phrase in event.title.lower() for phrase in NOT_AN_OUTING):
        return False
    if is_kid_program(event):
        return True
    if is_family_sponsored(event):
        keep, _ = kidfilter.verdict(event)
        return keep
    return False


def is_kid_program(event) -> bool:
    blob = " ".join(event.categories).lower()
    return any(sponsor in blob for sponsor in KID_PROGRAM_SPONSORS)
