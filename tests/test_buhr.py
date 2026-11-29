"""The Buhr Park ice arena parser reads a schedule written in words."""

import os
from datetime import date

from scraper.sources import buhr

FIXTURE = os.path.join(os.path.dirname(__file__), "fixtures", "buhr_ice_arena.html")

# A Sunday, so the week's occurrences land on predictable dates.
TODAY = date(2026, 11, 29)


def load():
    with open(FIXTURE, "r", encoding="utf-8") as fh:
        return buhr.parse(fh.read(), today=TODAY)


def starts_for(events, title):
    return sorted(e.start for e in events if e.title == title)


def test_open_skate_reads_both_sessions_on_a_two_session_day():
    events = load()
    mondays = [e for e in load() if e.title == "Open Skate"
               and e.start[:10] == "2026-11-30"]
    times = sorted(e.start[11:16] for e in mondays)
    assert times == ["12:00", "15:30"]


def test_noon_becomes_twelve_not_midnight():
    events = load()
    first_sunday = next(e for e in events if e.title == "Open Skate"
                        and e.start[:10] == "2026-12-06")
    # Sunday open skate is 3:15-5:30 p.m., not a noon start.
    assert first_sunday.start[11:16] == "15:15"
    assert first_sunday.end[11:16] == "17:30"


def test_meridian_carries_from_the_end_of_the_range():
    events = load()
    friday = next(e for e in events if e.title == "Open Skate"
                  and e.start[:10] == "2026-12-04" and e.start[11:16] == "19:00")
    assert friday.end[11:16] == "20:45"


def test_sticks_and_pucks_parsed_with_en_dash_times():
    events = load()
    saturday = next(e for e in events if e.title == "Sticks & Pucks"
                    and e.start[:10] == "2026-12-05")
    assert saturday.start[11:16] == "13:30"
    assert saturday.end[11:16] == "14:30"


def test_only_all_ages_drop_in_hockey_is_kept():
    events = load()
    titles = {e.title for e in events if e.title.startswith("Drop-in Hockey")}
    assert titles == {"Drop-in Hockey (All Ages)"}


def test_skipping_an_adult_session_keeps_the_next_one_on_the_line():
    events = load()
    thursdays = {e.start[11:16] for e in events
                 if e.title == "Drop-in Hockey (All Ages)"
                 and e.start[:10] == "2026-12-03"}
    assert thursdays == {"22:15"}


def test_starting_date_is_read_in_the_season_year():
    season = buhr.Season(date(2026, 11, 29), date(2027, 3, 31), 2026)
    assert buhr.starting_date("10:30-11:30 a.m. starting 12/3", season) == date(2026, 12, 3)
    assert buhr.starting_date("9-10 p.m. starting 1/5", season) == date(2027, 1, 5)


def test_themed_skates_are_dated_and_not_double_counted():
    events = load()
    themed = [e for e in events if e.title.startswith("Friday Night Themed Skate:")]
    # Six themed entries in the themed tab, read once, not also from the prose.
    assert len(themed) == 6
    disney = next(e for e in themed if "Disney" in e.title)
    assert disney.start == "2026-12-04T19:00:00-05:00"
    assert disney.end == "2026-12-04T20:45:00-05:00"


def test_spring_themed_skate_lands_in_the_second_year_of_the_season():
    events = load()
    rock = next(e for e in events if "Rock the rink" in e.title)
    # Daylight time starts March 14, 2027, so March 12 is still standard time.
    assert rock.start == "2027-03-12T19:00:00-05:00"


def test_after_the_last_themed_skate_weekly_sessions_keep_running():
    with open(FIXTURE, "r", encoding="utf-8") as fh:
        events = buhr.parse(fh.read(), today=date(2027, 3, 20))
    weekly = [e for e in events if e.title == "Open Skate"]
    assert weekly, "weekly sessions vanished once the themed list was past"
    assert max(e.start[:10] for e in weekly) <= "2027-03-31"


def test_a_stale_list_a_year_later_is_not_redated_into_next_winter():
    with open(FIXTURE, "r", encoding="utf-8") as fh:
        events = buhr.parse(fh.read(), today=date(2027, 11, 28))
    themed = [e for e in events if e.title.startswith("Friday Night Themed Skate:")]
    assert all(e.start[:4] in ("2026", "2027") and e.start[:10] < "2027-11-28"
               for e in themed)
    assert any(e.title == "Open Skate" for e in events)


def test_out_of_season_projects_nothing_and_does_not_fail():
    with open(FIXTURE, "r", encoding="utf-8") as fh:
        events = buhr.parse(fh.read(), today=date(2027, 7, 1))
    assert not [e for e in events if e.title == "Open Skate"]


def test_in_season_a_page_with_no_schedule_is_reported_as_broken():
    try:
        buhr.parse("<html><body><p>Page moved</p></body></html>",
                   today=date(2026, 12, 1))
    except buhr.ScheduleNotFound:
        return
    raise AssertionError("expected ScheduleNotFound for a redesigned page")


def test_every_event_carries_venue_source_and_price():
    for event in load():
        assert event.venue == "Buhr Park Ice Arena"
        assert event.source == "a2_buhr_ice"
        assert event.cost == "paid"
        assert event.price
        assert event.url.endswith("buhr-ice-arena-and-pool/")
