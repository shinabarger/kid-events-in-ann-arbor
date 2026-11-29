"""Buhr Park Outdoor Ice Arena, whose schedule lives on the page, not a feed.

The City of Ann Arbor set up a Trumba calendar for Buhr
(trumba.com/calendars/ice-skatinghockey-buhr-park) and never put a single event
in it. So the only honest source for public skating times is the facility page:

    https://www.a2gov.org/parks-and-recreation/parks-and-places/buhr-ice-arena-and-pool/

The page states each session as a weekly rule inside a tab:

    Open Skate      Sunday: 3:15-5:30 p.m.
    Sticks & Pucks  Friday: 3:00-5 p.m.
    Drop-in Hockey  Monday: 9-10 p.m. (All Ages)

and lists the Friday night themed skates by date under a season heading
("2026/2027 Themed Skate Schedule"). We read the rules and project them forward,
the same bargain recurring.py makes: a rule survives a redesign, costs the city
nothing, and links back to the page so a stale time is one click from the truth.

Built to keep running season after season without edits:

- Years come from the page's own season heading, so last winter's list left up
  in October is read as last winter, not re-dated into a phantom next winter.
- Weekly sessions only project inside the ice season (November through March)
  and stop at the last upcoming themed skate, or the end of March.
- In season, a page that yields no schedule raises, so the site footer shows the
  source as failed instead of quietly going empty after a redesign.
"""

from __future__ import annotations

import re
import sys
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from bs4 import BeautifulSoup

from .. import http
from ..models import Event
from ..tz import EASTERN, as_eastern

URL = (
    "https://www.a2gov.org/parks-and-recreation/parks-and-places/"
    "buhr-ice-arena-and-pool/"
)

# "Buhr Park" is what geo.locate keys on to fill the address and coordinates,
# so the venue string has to carry those two words.
VENUE = "Buhr Park Ice Arena"
SOURCE = "a2_buhr_ice"
SOURCE_NAME = "Buhr Park Ice Arena"

PROJECTION_DAYS = 120

# Buhr is an outdoor rink: open from November, closed by the end of March.
ICE_SEASON_MONTHS = (11, 12, 1, 2, 3)
LAST_DAY_OF_SEASON = (3, 31)

# Fall months belong to the first year of a "2026/2027" season, the rest to
# the second.
FIRST_FALL_MONTH = 9

THEMED_SKATE_START = (19, 0)   # Friday themed skates run 7-8:45 p.m.
THEMED_SKATE_END = (20, 45)

WEEKDAYS = {
    "monday": 0, "tuesday": 1, "wednesday": 2, "thursday": 3,
    "friday": 4, "saturday": 5, "sunday": 6,
}

MONTHS = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "sept": 9, "oct": 10, "nov": 11, "dec": 12,
    "january": 1, "february": 2, "march": 3, "april": 4, "june": 6,
    "july": 7, "august": 8, "september": 9, "october": 10,
    "november": 11, "december": 12,
}

# What each kind of session says about itself. The page gives the days and
# times; everything a card needs beyond that is the same every week, so it
# lives here rather than being scraped out of prose that changes wording.
SESSIONS = {
    "open_skate": {
        "title": "Open Skate",
        "audience": "All ages",
        "price": "$5-$6, skate rental $3",
        "categories": ["Ice Skating"],
        "description": "Drop-in open skate at Buhr Park's covered outdoor rink. "
                       "Skate rentals are available first come, first served.",
    },
    "sticks_and_pucks": {
        "title": "Sticks & Pucks",
        "audience": "All ages and skill levels",
        "price": "$7-$8",
        "categories": ["Ice Skating", "Hockey"],
        "description": "Drop-in stick and puck ice time, open to all ages and "
                       "skill levels. Skates, a stick, and a helmet are "
                       "required. Parents may join their child on the ice.",
    },
    "drop_in_hockey": {
        "title": "Drop-in Hockey",
        "audience": "",   # the page labels each session (All Ages, Women's...)
        "price": "$7-$8, goalies free",
        "categories": ["Hockey"],
        "description": "Drop-in hockey at Buhr Park. Full equipment is required. "
                       "Sign in at the front desk 30 minutes before; no booking "
                       "ahead.",
    },
}

THEMED_SKATE = {
    "title": "Friday Night Themed Skate",
    "audience": "All ages",
    "price": "$5-$6, skate rental $3",
    "categories": ["Ice Skating"],
    "description": "Themed Friday night open skate with music. Dress to match "
                   "the theme. Regular open skate admission and rental apply.",
}

# "Sunday: 3:15-5:30 p.m." — the weekday that opens a schedule line.
WEEKDAY_LINE = re.compile(
    r"^\s*(sunday|monday|tuesday|wednesday|thursday|friday|saturday)\b\s*:",
    re.I,
)

# A clock time, with or without its own am/pm: "noon", "3:15", "7 p.m.".
_CLOCK = r"(noon|midnight|\d{1,2}(?::\d{2})?\s*(?:a\.?m\.?|p\.?m\.?)?)"
TIME_RANGE = re.compile(_CLOCK + r"\s*(?:-|–|—|to)\s*" + _CLOCK, re.I)

# The label a hockey session carries: "(All Ages)", "(Women's)".
SESSION_LABEL = re.compile(r"\(([^)]+)\)")

# Hockey sessions the page labels for grown-ups only. A kids calendar skips them.
ADULT_SESSION_LABELS = ("past masters", "men's", "women's")

# "starting 12/3" delays one session to a date partway through the season.
STARTING_ON = re.compile(r"starting\s+(\d{1,2})/(\d{1,2})", re.I)

# "Dec. 4: Disney night" — a dated themed skate.
THEMED_LINE = re.compile(r"^\s*([A-Za-z]+)\.?\s+(\d{1,2})\s*:\s*(.+)$")

# "2026/2027 Themed Skate Schedule" — the season the themed list belongs to.
SEASON_HEADING = re.compile(r"(20\d\d)\s*[/-]\s*(?:20)?\d\d\s*themed", re.I)


class ScheduleNotFound(RuntimeError):
    """In season, but the page no longer reads as a schedule. Likely a redesign."""


@dataclass(frozen=True)
class Season:
    """The stretch of days to project into, and the fall year that anchors it."""
    start: date
    end: date
    fall_year: int

    def year_for(self, month: int) -> int:
        return self.fall_year if month >= FIRST_FALL_MONTH else self.fall_year + 1


def fetch() -> list:
    return parse(http.get(URL))


def parse(html: str, today: date | None = None) -> list:
    """Every skating session the page advertises, as dated events."""
    today = today or datetime.now(EASTERN).date()
    soup = BeautifulSoup(html, "html.parser")

    fall_year = listed_fall_year(soup, today)
    themed = themed_skates(soup, fall_year)
    season = season_ahead(today, fall_year, upcoming_dates(themed, today))

    weekly = weekly_sessions(soup, season) if season else []
    if is_ice_season(today) and not weekly:
        raise ScheduleNotFound(f"no weekly skate schedule found on {URL}")
    return weekly + themed


# --- the season -----------------------------------------------------------

def listed_fall_year(soup: BeautifulSoup, today: date) -> int:
    """The season the page says it is showing, or the current one if unsaid."""
    current = current_fall_year(today)
    match = SEASON_HEADING.search(soup.get_text(" ", strip=True))
    if not match:
        return current
    listed = int(match.group(1))
    if listed < current:
        print(f"  buhr: page still shows the {listed}/{listed + 1} season, "
              f"check {URL}", file=sys.stderr)
    return listed


def current_fall_year(today: date) -> int:
    """The fall that the ice season in progress, or coming up next, began in."""
    if today.month >= FIRST_FALL_MONTH:
        return today.year
    return today.year - 1


def is_ice_season(day: date) -> bool:
    return day.month in ICE_SEASON_MONTHS


def season_ahead(today: date, fall_year: int, upcoming: list) -> Season | None:
    """How far ahead weekly sessions can honestly be projected, if at all.

    The last upcoming themed skate is the city's own word on how long the ice
    runs. Without one, in season, we run to the end of March. Out of season,
    the rink is closed and nothing is projected.
    """
    horizon = today + timedelta(days=PROJECTION_DAYS)
    if upcoming:
        return Season(today, min(max(upcoming), horizon), fall_year)
    if is_ice_season(today):
        close = date(current_fall_year(today) + 1, *LAST_DAY_OF_SEASON)
        return Season(today, min(close, horizon), current_fall_year(today))
    return None


def upcoming_dates(events: list, today: date) -> list:
    days = [datetime.fromisoformat(event.start).date() for event in events]
    return [day for day in days if day >= today]


# --- weekly sessions ------------------------------------------------------

def weekly_sessions(soup: BeautifulSoup, season: Season) -> list:
    events = []
    for panel in soup.select("div.tab-pane"):
        kind = session_kind(panel)
        if not kind:
            continue
        for line in schedule_lines(panel):
            events.extend(sessions_from_line(line, kind, season))
    return events


def session_kind(panel) -> str | None:
    """Which kind of session a tab is about, read from its own copy."""
    text = panel.get_text(" ", strip=True).lower()
    if "drop-in hockey" in text or "drop in hockey" in text:
        return "drop_in_hockey"
    if "sticks and pucks" in text or "sticks & pucks" in text:
        return "sticks_and_pucks"
    if "open skate" in text:
        return "open_skate"
    return None


def schedule_lines(panel) -> list:
    """The list items that state a weekday and time, ignoring the rules list."""
    return [li.get_text(" ", strip=True)
            for li in panel.find_all("li")
            if WEEKDAY_LINE.match(li.get_text(" ", strip=True))]


def sessions_from_line(line: str, kind: str, season: Season) -> list:
    """Expand one "Weekday: time & time (label)" line into dated events."""
    match = WEEKDAY_LINE.match(line)
    weekday = WEEKDAYS[match.group(1).lower()]
    remainder = line[match.end():]

    labels = SESSION_LABEL.findall(remainder)
    deferred = starting_date(remainder, season)

    events = []
    for index, (begin, finish) in enumerate(time_ranges(remainder)):
        label = labels[index].strip() if index < len(labels) else ""
        if is_adult_session(label):
            continue
        # Only the first session on a line carries a "starting" date.
        first_day = max(season.start, deferred) if index == 0 else season.start
        for day in weekly_occurrences(weekday, first_day, season.end):
            events.append(session_event(kind, label, day, begin, finish))
    return events


def is_adult_session(label: str) -> bool:
    """True for "(Men's)", "(Women’s)", "(Past Masters)", curly quotes and all."""
    return label.lower().replace("’", "'") in ADULT_SESSION_LABELS


def starting_date(text: str, season: Season) -> date:
    """The "starting 12/3" on a line, read in the season's own year."""
    match = STARTING_ON.search(text)
    if not match:
        return season.start
    month, day = int(match.group(1)), int(match.group(2))
    return date(season.year_for(month), month, day)


def weekly_occurrences(weekday: int, start: date, end: date) -> list:
    days = []
    day = start + timedelta(days=(weekday - start.weekday()) % 7)
    while day <= end:
        days.append(day)
        day += timedelta(days=7)
    return days


def session_event(kind: str, label: str, day: date,
                  begin: tuple, finish: tuple) -> Event:
    spec = SESSIONS[kind]
    title = spec["title"]
    if kind == "drop_in_hockey" and label:
        title = f"{title} ({label})"
    return make_event(title, spec, label or spec["audience"], day, begin, finish)


# --- themed skates --------------------------------------------------------

def themed_skates(soup: BeautifulSoup, fall_year: int) -> list:
    panel = themed_panel(soup)
    if not panel:
        return []
    events = []
    for li in panel.find_all("li"):
        event = themed_event(li.get_text(" ", strip=True), fall_year)
        if event:
            events.append(event)
    return events


def themed_panel(soup: BeautifulSoup):
    """The tab that lists themed skates as dated items, not as prose."""
    for panel in soup.select("div.tab-pane"):
        if "themed skate" not in panel.get_text(" ", strip=True).lower():
            continue
        if any(THEMED_LINE.match(li.get_text(" ", strip=True))
               for li in panel.find_all("li")):
            return panel
    return None


def themed_event(line: str, fall_year: int) -> Event | None:
    match = THEMED_LINE.match(line)
    if not match:
        return None
    month = MONTHS.get(match.group(1).lower().rstrip("."))
    if not month:
        return None

    year = fall_year if month >= FIRST_FALL_MONTH else fall_year + 1
    day = date(year, month, int(match.group(2)))
    title = f"{THEMED_SKATE['title']}: {match.group(3).strip()}"
    return make_event(title, THEMED_SKATE, THEMED_SKATE["audience"], day,
                      THEMED_SKATE_START, THEMED_SKATE_END)


# --- reading clock times --------------------------------------------------

def time_ranges(text: str) -> list:
    """Every "7-8:45 p.m." in a line, as ((start_h, start_m), (end_h, end_m))."""
    return [resolve_range(match.group(1), match.group(2))
            for match in TIME_RANGE.finditer(text)]


def resolve_range(start_token: str, end_token: str) -> tuple:
    start_h, start_m, start_ampm = read_clock(start_token)
    end_h, end_m, end_ampm = read_clock(end_token)
    # The end states am or pm; the start borrows it when it said neither.
    end_ampm = end_ampm or ("pm" if end_h < 12 else "am")
    start_ampm = start_ampm or end_ampm
    return (to_24_hour(start_h, start_m, start_ampm),
            to_24_hour(end_h, end_m, end_ampm))


def read_clock(token: str) -> tuple:
    """"3:15 p.m." -> (3, 15, "pm"). "noon" -> (12, 0, "pm")."""
    token = token.strip().lower()
    if token.startswith("noon"):
        return 12, 0, "pm"
    if token.startswith("midnight"):
        return 0, 0, "am"
    match = re.match(r"(\d{1,2})(?::(\d{2}))?\s*(a\.?m\.?|p\.?m\.?)?", token)
    hour = int(match.group(1))
    minute = int(match.group(2) or 0)
    suffix = (match.group(3) or "").replace(".", "")
    ampm = "pm" if suffix.startswith("p") else ("am" if suffix.startswith("a") else None)
    return hour, minute, ampm


def to_24_hour(hour: int, minute: int, ampm: str) -> tuple:
    if ampm == "pm" and hour != 12:
        hour += 12
    if ampm == "am" and hour == 12:
        hour = 0
    return hour, minute


# --- building the record --------------------------------------------------

def make_event(title: str, spec: dict, audience: str, day: date,
               begin: tuple, finish: tuple) -> Event:
    return Event(
        title=title,
        start=wall_clock(day, begin),
        end=wall_clock(day, finish),
        description=spec["description"],
        url=URL,
        venue=VENUE,
        audience_raw=audience,
        setting="outdoor",
        cost="paid",
        price=spec["price"],
        registration=False,
        categories=list(spec["categories"]),
        source=SOURCE,
        source_name=SOURCE_NAME,
    )


def wall_clock(day: date, clock: tuple) -> str:
    """An Ann Arbor wall clock time on a day, with the right DST offset."""
    hour, minute = clock
    return as_eastern(f"{day.isoformat()}T{hour:02d}:{minute:02d}:00")
