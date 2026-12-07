"""Offline checks for the monthly digest: no network, no Claude calls."""
from datetime import date, datetime, timezone

import yaml
from bs4 import BeautifulSoup

from monthly import collect, lint, main, render

PROFILE = yaml.safe_load(open("config/monthly_profile.yaml"))
SOURCES = yaml.safe_load(open("config/monthly_sources.yaml"))

FEED_PAGE = """<?xml version="1.0"?><rss version="2.0" xmlns:dc="http://purl.org/dc/elements/1.1/">
<channel><title>X</title>
<item><title>Army picks drone vendor</title><link>https://ex.com/a</link>
<pubDate>Mon, 30 Nov 2026 14:00:00 +0000</pubDate><dc:creator>Jane Doe</dc:creator>
<description><![CDATA[<p>The Army chose a vendor.</p> The post Army picks appeared first on X.]]></description></item>
<item><title>Navy frigate update</title><link>https://ex.com/b</link>
<pubDate>Sun, 01 Nov 2026 09:00:00 +0000</pubDate><description>Frigate.</description></item>
<item><title>Old story</title><link>https://ex.com/c</link>
<pubDate>Sat, 31 Oct 2026 23:00:00 +0000</pubDate><description>Old.</description></item>
</channel></rss>"""


class Resp:
    def __init__(self, status, body=b""):
        self.status_code, self.content = status, body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


def test_parse_feed_and_window():
    src = {"name": "Breaking Defense: Land", "sections": ["army"]}
    items = collect.parse_feed(FEED_PAGE.encode(), src)
    assert [i["date"] for i in items] == [date(2026, 11, 30), date(2026, 11, 1), date(2026, 10, 31)]
    assert items[0]["author"] == "Jane Doe" and items[0]["summary"] == "The Army chose a vendor."
    assert items[0]["hint"] == ["army"]


def test_feed_paging_stops_at_window_start():
    calls = []

    def get(url):
        calls.append(url)
        return Resp(200, FEED_PAGE.encode())

    kept, pages = collect.feed_items({"name": "X", "url": "https://ex.com/feed/"},
                                     date(2026, 11, 1), date(2026, 11, 30), get=get)
    assert pages == 1 and calls == ["https://ex.com/feed/"]
    assert [i["title"] for i in kept] == ["Army picks drone vendor", "Navy frigate update"]


def test_feed_paging_follows_pages_and_404():
    pages = {1: FEED_PAGE.replace("2026-10", "x").replace("31 Oct 2026", "15 Nov 2026")}

    def get(url):
        n = int(url.split("paged=")[1]) if "paged=" in url else 1
        return Resp(200, pages[n].encode()) if n in pages else Resp(404)

    kept, n = collect.feed_items({"name": "X", "url": "https://ex.com/feed/"},
                                 date(2026, 11, 1), date(2026, 11, 30), get=get)
    assert n == 1 and len(kept) == 3
    assert collect.page_url("https://ex.com/feed?x=1", 3) == "https://ex.com/feed?x=1&paged=3"


def test_excluded_paywalled_and_dedupe():
    assert collect.excluded("https://www.armyrecognition.com/x", SOURCES)
    assert not collect.excluded("https://breakingdefense.com/x", SOURCES)
    assert collect.paywalled("https://insidedefense.com/daily-news/x", SOURCES)
    a = {"title": "Army picks drone vendor", "url": "https://ex.com/a?utm=1"}
    b = {"title": "Army picks drone vendor!", "url": "https://other.com/z"}
    c = {"title": "Something else", "url": "https://ex.com/a/"}
    assert collect.dedupe([a, b, c]) == [a]


def test_month_window_and_first_weekday():
    assert main.month_window("2026-11") == (date(2026, 11, 1), date(2026, 11, 30))
    assert main.month_window(None, date(2026, 12, 1)) == (date(2026, 11, 1), date(2026, 11, 30))
    assert main.month_window(None, date(2027, 1, 4)) == (date(2026, 12, 1), date(2026, 12, 31))
    assert main.month_window("2028-02") == (date(2028, 2, 1), date(2028, 2, 29))
    assert main.first_weekday(date(2026, 11, 15)) == date(2026, 11, 2)   # Nov 1 2026 is a Sunday
    assert main.first_weekday(date(2026, 12, 9)) == date(2026, 12, 1)


def test_slot_logic(monkeypatch):
    # December 2026 is EST: 12:20 UTC is 7:20 ET, 11:20 UTC is 6:20 ET.
    monkeypatch.setenv("GITHUB_EVENT_SCHEDULE", "20 12 1-3 * *")
    slot = main.scheduled_slot(datetime(2026, 12, 1, 23, 5, tzinfo=timezone.utc))  # started late
    assert slot == datetime(2026, 12, 1, 12, 20, tzinfo=timezone.utc) and main.slot_ok(slot)
    monkeypatch.setenv("GITHUB_EVENT_SCHEDULE", "20 11 1-3 * *")
    assert not main.slot_ok(main.scheduled_slot(datetime(2026, 12, 1, 13, 0, tzinfo=timezone.utc)))
    # November 2026: the first weekday is Monday the 2nd, so the 1st and 3rd stand down.
    monkeypatch.setenv("GITHUB_EVENT_SCHEDULE", "20 12 1-3 * *")
    assert not main.slot_ok(main.scheduled_slot(datetime(2026, 11, 1, 13, 0, tzinfo=timezone.utc)))
    assert main.slot_ok(main.scheduled_slot(datetime(2026, 11, 2, 13, 0, tzinfo=timezone.utc)))
    assert not main.slot_ok(main.scheduled_slot(datetime(2026, 11, 3, 13, 0, tzinfo=timezone.utc)))
    monkeypatch.delenv("GITHUB_EVENT_SCHEDULE")
    assert main.scheduled_slot() is None and main.slot_ok(None)


def test_lint_catches_style_problems():
    rules = lint.load_rules()
    assert "dash" in lint.problems("The Army moved fast — too fast.", rules)
    assert "semicolon" in lint.problems("The Army moved; the Navy did not.", rules)
    assert "word: leverage" in lint.problems("Startups can leverage the award.", rules)
    assert "word: mapping" in lint.problems("They are mapping the market.", rules)
    assert "word: turned" in lint.problems("The Navy turned to drones.", rules)
    assert "phrase: in order to" in lint.problems("They cut it in order to save money.", rules)


def test_lint_allowlist_and_quotes():
    rules = lint.load_rules()
    assert lint.problems("SDA cut the Tracking Layer budget.", rules) == []
    assert lint.problems('Rogers called it "a robust and crucial step".', rules) == []
    assert lint.problems("Army test sites and roadmaps grew.", rules) == []   # no "sit" or "map"
    assert lint.problems("The AFWERX accelerator picked 12 firms.", rules) == []


def digest():
    return {
        "month_paragraph": "Congress cut the request. Startups should watch the CR.",
        "big_argument": {"title": "How much survives.", "argument": "A $1T budget forces cuts.",
                         "camps": "AEI's Todd Harrison models three toplines.",
                         "links": [{"label": "AEI", "url": "https://aei.org/x"}]},
        "sections": [
            {"id": "maritime", "bottom_line": "", "items": [
                {"headline": "Hanwha wins a hull.", "body": "One LSM for $269M.",
                 "links": [{"label": "Korea Times", "url": "https://kt.com/x"}]}],
             "debate": {"text": "", "links": []}},
            {"id": "army", "bottom_line": "The Army is buying software faster.", "items": [
                {"headline": "Gatekeeper opens.", "body": "Vendors submit code to an IL5 pipeline.",
                 "links": [{"label": "DefenseScoop", "url": "https://defensescoop.com/x"}]}],
             "debate": {"text": "Kofman argues mass still matters.",
                        "links": [{"label": "WOTR", "url": "https://warontherocks.com/x"}]}},
            {"id": "space", "bottom_line": "", "items": [], "debate": {"text": "", "links": []}},
        ],
        "reports": [{"title": "Righting the Ship", "org": "Hudson", "authors": "Bryan Clark",
                     "minutes": 60, "why": "The case for a smaller fleet.", "url": "https://hudson.org/x"}],
        "next_month": [{"date": "Dec 11", "what": "The CR expires.", "url": "https://x.com/cr"}],
    }


def test_render_orders_sections_and_skips_empty():
    html = render.build(digest(), PROFILE, "November 2026", (date(2026, 11, 1), date(2026, 11, 30)),
                        render.footer_html([("USNI News", "40 items")], [("bd_air", "HTTP 403")]))
    assert "Defense month: November 2026" in html and "Nov 1 to Nov 30" in html
    assert html.index("The services") < html.index("Army") < html.index("The domains") < html.index("Maritime")
    assert ">Space<" not in html          # empty section left out
    assert "The debate:" in html and "Righting the Ship" in html and "Dec 11" in html
    text = BeautifulSoup(html, "html.parser").get_text(" ")
    assert "HTTP 403" in text and ";" not in text


def test_run_in_headlines_get_a_stop_and_labels_skip_word_count():
    d = digest()
    d["sections"][0]["items"][0]["headline"] = "Hanwha wins a hull"
    html = render.build(d, PROFILE, "November 2026", (date(2026, 11, 1), date(2026, 11, 30)), "")
    assert "<b>Hanwha wins a hull.</b>" in html and "<b>How much survives.</b>" in html
    before = main.word_count(d)
    d["sections"][0]["items"][0]["links"][0]["label"] = "A much longer source label here"
    assert main.word_count(d) == before
    assert lint.problems("Thor Dynamics joined the Accelerated Capability Event.") == []


def test_lint_walks_digest_and_replaces():
    d = digest()
    d["sections"][1]["items"][0]["body"] = "Vendors leverage an IL5 pipeline. It is fast."
    fails = lint.lint(d)
    assert len(fails) == 1 and fails[0][1] == "Vendors leverage an IL5 pipeline."
    lint.replace_sentence(d, fails[0][0], fails[0][1], "Vendors use an IL5 pipeline.")
    assert d["sections"][1]["items"][0]["body"] == "Vendors use an IL5 pipeline. It is fast."
    assert lint.lint(d) == []


def test_select_caps_sections_and_keeps_calendar():
    items = [{"type": "news", "section": "army", "score": 9 - i % 3, "title": str(i)} for i in range(30)]
    items += [{"type": "calendar", "title": "CR expires"},
              {"type": "analysis", "section": "none", "score": 8, "title": "Big essay"},
              {"type": "news", "section": "navy", "score": 2, "title": "low"}]
    keep = main.select(items, PROFILE)
    assert sum(1 for k in keep if k.get("section") == "army") == PROFILE["limits"]["triage_keep_per_section"]
    titles = {k["title"] for k in keep}
    assert "CR expires" in titles and "Big essay" in titles and "low" not in titles


def test_missing_secrets(monkeypatch):
    for k in ("ANTHROPIC_API_KEY", "GMAIL_ADDRESS", "GMAIL_APP_PASSWORD"):
        monkeypatch.setenv(k, "")
    assert main.missing_secrets(dry_run=True) == ["ANTHROPIC_API_KEY"]
    assert main.missing_secrets(dry_run=False) == ["ANTHROPIC_API_KEY", "GMAIL_ADDRESS", "GMAIL_APP_PASSWORD"]


def test_sections_and_sources_line_up():
    ids = {s["id"] for s in PROFILE["services"] + PROFILE["domains"]}
    for src in SOURCES["feeds"] + SOURCES["search"]:
        assert set(src.get("sections", [])) <= ids, src["id"]
    assert set(PROFILE["models"]) == {"triage", "search", "write", "check"}
    assert all(m in PROFILE["prices"] for m in PROFILE["models"].values())
