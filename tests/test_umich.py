"""U-M Happening, kept to the museum programs a family would go to."""

from scraper.sources import umich


def row(title, event_type, sponsors, building="", description=""):
    return {
        "combined_title": title,
        "date_start": "2026-12-05",
        "time_start": "14:00:00",
        "has_end_time": 1,
        "date_end": "2026-12-05",
        "time_end": "15:00:00",
        "sponsors": [{"group_id": str(i), "group_name": name}
                     for i, name in enumerate(sponsors)],
        "tags": [],
        "building_name": building,
        "description": description,
        "permalink": "https://events.umich.edu/event/1",
        "event_type": event_type,
    }


def kept_titles(rows):
    events = umich.parse_payload(rows)
    return {e.title for e in events if umich.is_for_families(e)}


ROWS = [
    row("T.REX", "Film Screening",
        ["Planetarium & Dome Theater at the Museum of Natural History"],
        "Museum of Natural History"),
    row("Scientist Spotlight", "Fair / Festival", ["Museum of Natural History"],
        "Museum of Natural History"),
    row("Read and Look | Strong Stuff: Herakles and His Labors", "Other",
        ["Kelsey Museum of Archaeology", "Kelsey Museum of Archaeology Family Programs"],
        "Kelsey Museum of Archaeology"),
    row("UMMA Family Day", "Workshop", ["University of Michigan Museum of Art (UMMA)"],
        "Museum of Art", "Art making for kids and their grown-ups."),
    row("Special Exhibition | Ancient Abstractions", "Exhibition",
        ["Kelsey Museum of Archaeology"], "Kelsey Museum of Archaeology"),
    row("Notion in Ionia: An International Symposium", "Conference / Symposium",
        ["Kelsey Museum of Archaeology"], "Kelsey Museum of Archaeology"),
    row("Sunday Drop-In Tour | Reading Ancient Coins", "Tours",
        ["Kelsey Museum of Archaeology Tours"], "Kelsey Museum of Archaeology",
        "Join a docent for a closer look at select coins."),
    row("Museum Store Sale", "Other", ["Museum of Natural History"],
        "Museum of Natural History"),
    row("Saturday Morning Physics", "Presentation", ["Department of Physics"],
        "Weiser Hall"),
    row("Dinosaur Lecture", "Lecture / Discussion", ["Museum of Natural History"],
        "Museum of Natural History"),
]


def test_planetarium_and_natural_history_programs_are_kept():
    assert {"T.REX", "Scientist Spotlight"} <= kept_titles(ROWS)


def test_a_museum_family_program_is_kept():
    assert "Read and Look | Strong Stuff: Herakles and His Labors" in kept_titles(ROWS)


def test_other_museum_events_must_say_they_are_for_kids():
    kept = kept_titles(ROWS)
    assert "UMMA Family Day" in kept
    assert "Sunday Drop-In Tour | Reading Ancient Coins" not in kept


def test_adult_formats_are_dropped_even_at_natural_history():
    kept = kept_titles(ROWS)
    assert "Dinosaur Lecture" not in kept
    assert "Special Exhibition | Ancient Abstractions" not in kept
    assert "Notion in Ionia: An International Symposium" not in kept


def test_the_store_sale_is_not_an_outing():
    assert "Museum Store Sale" not in kept_titles(ROWS)


def test_sponsor_names_are_read_from_the_api_objects():
    events = umich.parse_payload(ROWS)
    trex = next(e for e in events if e.title == "T.REX")
    assert "Planetarium & Dome Theater at the Museum of Natural History" in trex.categories
    assert not any("group_id" in c for c in trex.categories)


def test_events_outside_the_museums_are_dropped():
    assert "Saturday Morning Physics" not in kept_titles(ROWS)
