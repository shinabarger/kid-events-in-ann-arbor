"""Communico library calendars, read from their public JSON endpoint."""

import json
import os
from datetime import date
from urllib.parse import unquote

from scraper.sources import communico

FIXTURE = os.path.join(os.path.dirname(__file__), "fixtures", "communico_chelsea.json")

SITE = {
    "key": "chelsea_library",
    "name": "Chelsea District Library",
    "base": "https://chelseadistrictlibrary.libnet.info",
    "city": "Chelsea",
    "days": 60,
}


def load():
    with open(FIXTURE, "r", encoding="utf-8") as fh:
        return communico.parse(json.load(fh), SITE)


def by_title(events, title):
    return next(e for e in events if e.title == title)


def test_feed_url_asks_for_the_configured_window():
    url = communico.feed_url(SITE, today=date(2026, 11, 29))
    assert url.startswith("https://chelseadistrictlibrary.libnet.info/eeventcaldata?event_type=0&req=")
    request = json.loads(unquote(url.split("req=", 1)[1]))
    assert request["date"] == "2026-11-29"
    assert request["days"] == 60


def test_adult_only_events_are_left_out():
    titles = {e.title for e in load()}
    assert not any("Mobile CDL" in t for t in titles)


def test_cancelled_sessions_are_left_out():
    walk_ins = [e for e in load() if e.title == "Ingenuity Engine Walk-In Hours"]
    assert [e.start[:10] for e in walk_ins] == ["2026-11-30"]


def test_age_groups_become_an_age_range():
    events = load()
    assert by_title(events, "Babytime").audience_raw == "Ages 0-5"
    assert by_title(events, "That Thursday Thing: Wrapping Paper Making and Marbling").audience_raw == "Ages 12-18"


def test_families_with_teens_uses_the_stated_teen_range():
    wreath = by_title(load(), "Be Ingenious Workshop: Create a Winter Wreath")
    assert wreath.audience_raw == "Ages 12-18"
    assert wreath.registration is True


def test_all_ages_is_passed_on_for_kidfilter_to_judge():
    walk_in = by_title(load(), "Ingenuity Engine Walk-In Hours")
    assert walk_in.audience_raw == "All ages"


def test_times_get_the_eastern_offset():
    babytime = by_title(load(), "Babytime")
    assert babytime.start == "2026-12-01T10:30:00-05:00"
    assert babytime.end == "2026-12-01T11:15:00-05:00"


def test_escaped_commas_stay_inside_one_tag():
    walk_in = by_title(load(), "Ingenuity Engine Walk-In Hours")
    assert walk_in.categories == ["Crafts and DIY", "Music, Arts, & History"]


def test_every_event_links_to_its_own_page_and_is_free():
    for event in load():
        assert event.url.startswith("https://chelseadistrictlibrary.libnet.info/event/")
        assert event.cost == "free"
        assert event.venue == "Chelsea District Library"
        assert event.source == "chelsea_library"
