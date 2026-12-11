"""Offline checks for the listing checklist and the coverage check."""
import json
from datetime import date

import pytest
import yaml

from tracker import harvest, main, session, store

TODAY, UNTIL = date(2026, 12, 14), date(2027, 4, 13)
PROFILE = yaml.safe_load(open("config/profile.yaml"))
PAT = r"^https://example\.org/events/[a-z0-9-]+$"


@pytest.mark.parametrize("text,want", [
    ("December 14, 2026 • 11:00 am", "2026-12-14"),
    ("DECEMBER 15 2026 Event", "2026-12-15"),           # Carnegie, Brookings
    ("Wed, 16 Dec 2026 13:00", "2026-12-16"),            # Potomac Institute
    ("Event — January 11, 2027", "2027-01-11"),          # CSIS search listing
    ("Thursday, December 17th at 10:30", "2026-12-17"),  # no year: the coming one
    ("2027-02-16T10:00:00", "2027-02-16"),
    ("you may 5 times", None),
    ("decisions 12 and 13", None),
])
def test_find_date(text, want):
    d = harvest.find_date(text, TODAY)
    assert (d.isoformat() if d else None) == want


LISTING = """
<nav><a href="/events/alpha">Alpha</a><a href="/events/beta">Beta</a> December 1, 2026</nav>
<article><h3><a href="/events/alpha">Drones and the industrial base</a></h3>
  <p>December 15, 2026 • 10:00 am</p></article>
<div class="card"><div>December</div><div>16</div><div>2026</div>
  <h2>Space acquisition reform</h2><a href="/events/beta">Learn More</a></div>
<div class="card"><h2>Undated forum</h2><a href="/events/gamma">Register</a></div>
<a href="/events?page=2">Next</a>
"""


def test_links_on_page_reads_cards():
    got = {c["url"].rsplit("/", 1)[1]: c for c in harvest.links_on_page(LISTING, "https://example.org/events", PAT, TODAY)}
    assert got["alpha"]["date"] == "2026-12-15"            # the nav's date belongs to two links
    assert got["alpha"]["title"] == "Drones and the industrial base"
    assert got["beta"]["date"] == "2026-12-16" and got["beta"]["title"] == "Space acquisition reform"
    assert got["gamma"]["date"] == "" and got["gamma"]["title"] == "Undated forum"


def test_checklist_follows_pages_and_dates_undated_events():
    pages = {
        "https://example.org/events?page=2": '<article><a href="/events/delta">Delta talk</a> Jan 5, 2027</article>',
        "https://example.org/events/gamma":
            '<script type="application/ld+json">{"@type": "Event", "startDate": "2026-12-18T15:00:00"}</script>',
    }
    cl, notes = harvest.checklist({"url": "https://example.org/events", "event_link": PAT},
                                  LISTING, TODAY, UNTIL, pages.__getitem__)
    assert {c["url"].rsplit("/", 1)[1]: c["date"] for c in cl} == {
        "alpha": "2026-12-15", "beta": "2026-12-16", "gamma": "2026-12-18", "delta": "2027-01-05"}
    assert notes == []


def test_checklist_reports_a_truncated_listing():
    html = '<article><a href="/events/a">A talk</a> December 15, 2026</article><p>1 - 10 of 14 results</p>'
    _, notes = harvest.checklist({"url": "https://example.org/events", "event_link": PAT},
                                 html, TODAY, UNTIL, lambda u: "")
    assert notes and "10 of 14" in notes[0]


def test_uncovered_matches_url_title_or_skip():
    cands = [{"url": "https://www.example.org/events/a/", "title": "A", "date": "2026-12-15"},
             {"url": "https://example.org/events/b", "title": "Space acquisition reform panel", "date": "2026-12-16"},
             {"url": "https://example.org/events/c", "title": "C", "date": "2026-12-17"},
             {"url": "https://example.org/events/d", "title": "D", "date": "2026-12-18"}]
    events = [{"url": "http://example.org/events/a?utm=x", "title": "x", "date": "2026-12-15"},
              {"url": "https://register.example.com/b", "title": "Space Acquisition Reform", "date": "2026-12-17"}]
    left = harvest.uncovered(cands, events, [{"url": "https://example.org/events/c", "reason": "affinity"}])
    assert [c["url"] for c in left] == ["https://example.org/events/d"]


def test_scrape_group_rechecks_missed_events(monkeypatch):
    src = {"id": "x", "name": "Example", "url": "https://example.org/events", "event_link": PAT}
    cands = [{"url": "https://example.org/events/a", "title": "A talk", "date": "2026-12-15"},
             {"url": "https://example.org/events/b", "title": "B forum", "date": "2026-12-16"}]
    monkeypatch.setattr(main, "read_source", lambda s, t, u: ("listing text", cands, []))
    monkeypatch.setattr(main.fetch, "get_html", lambda u, browser=False: f"<p>{u}</p>")

    def extract(name, text, today, until, dc_only=False, networking=False):
        if text == "listing text":  # the listing pass misses B
            return [{"title": "A talk", "date": "2026-12-15", "url": "https://example.org/events/a"}]
        assert text.endswith("/events/b")
        return [{"title": "B forum", "date": "2026-12-16", "url": "https://example.org/events/b"}]

    monkeypatch.setattr(main.llm, "extract_events", extract)
    events, failures = main.scrape_group([src], TODAY, UNTIL, fetch_only=False)
    assert sorted(e["title"] for e in events) == ["A talk", "B forum"] and failures == []


def _run_dir(tmp_path):
    d = tmp_path / "run"
    (d / "pages").mkdir(parents=True)
    (d / "out").mkdir()
    (d / "manifest.json").write_text(json.dumps({
        "start": "2026-12-14", "local_until": "2027-01-04", "until": "2027-04-13",
        "sources": [{"id": "csis", "name": "CSIS", "group": "think_tanks_defense", "checklist": 2,
                     "networking": False, "dc_only": False}]}))
    (d / "failures.json").write_text("[]")
    (d / "pages" / "csis.checklist.json").write_text(json.dumps([
        {"url": "https://www.csis.org/events/drones", "title": "Drones", "date": "2026-12-15"},
        {"url": "https://www.csis.org/events/fishing", "title": "Fishing", "date": "2026-12-16"}]))
    (d / "out" / "think_tanks.json").write_text(json.dumps([{
        "title": "Drones", "date": "2026-12-15", "url": "https://www.csis.org/events/drones",
        "source": "CSIS", "format": "in-person", "dc_area": True, "event_type": "talk",
        "category": "robotics", "score": 7, "reason": "DIU speaker."}]))
    return d


def test_build_stops_on_unaccounted_events_then_records(tmp_path, monkeypatch, capsys):
    d = _run_dir(tmp_path)
    monkeypatch.setattr(session, "ROOT", tmp_path)
    monkeypatch.setattr(store, "PATH", tmp_path / "seen.json")
    assert session.build(d, PROFILE, [], allow_gaps=False) == 2
    assert "Fishing" in capsys.readouterr().out
    (d / "out" / "think_tanks.skipped.json").write_text(json.dumps(
        [{"url": "https://www.csis.org/events/fishing", "reason": "no tech angle, scored out"}]))
    assert session.build(d, PROFILE, [], allow_gaps=False) == 0
    assert "Drones" in (tmp_path / "out" / "digest.html").read_text()
    assert session.record(d) == 0
    assert len(json.loads((tmp_path / "seen.json").read_text())) == 1
