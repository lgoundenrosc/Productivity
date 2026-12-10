"""Offline checks for the defense news digest: no network, no Claude calls."""
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import pytest

from newsdesk import apis, check, cluster, collect, config, items, lint, llm, main, net, read, render, store

FIX = Path(__file__).parent / "fixtures" / "newsdesk"
START = datetime(2026, 11, 30, 11, 0, tzinfo=timezone.utc)
END = datetime(2026, 12, 7, 11, 0, tzinfo=timezone.utc)


def ctx(fetch_only=True):
    return collect.Ctx(START, END, fetch_only=fetch_only)


def fake_fetch(mapping):
    def fetch(url, browser=False, timeout=30):
        body = mapping[url]
        data = body if isinstance(body, bytes) else body.encode()
        return net.Page(url, 200, data, data.decode(), "application/xml")
    return fetch


def it(title, url, day=3, score=7, dek="", source="Breaking Defense", typ="news", **kw):
    src = {"id": source.lower().replace(" ", "_"), "name": source, "type": typ}
    out = items.make(src, title, url, datetime(2026, 12, day, 15, tzinfo=timezone.utc), dek=dek)
    out.update(score=score, **kw)
    return out


# ---------- Collect ----------

def test_rss_parsing_window_and_filter(monkeypatch):
    src = {"id": "ex", "name": "Example Defense", "worker": "trade", "method": "rss", "paywalled": "partial",
           "feeds": ["https://example-defense.com/feed/", "https://thinktank.org/feed.atom"],
           "filter": "army|navy|drone|taiwan"}
    monkeypatch.setattr(net, "fetch", fake_fetch({
        "https://example-defense.com/feed/": (FIX / "feed.rss").read_bytes(),
        "https://thinktank.org/feed.atom": (FIX / "feed.atom").read_bytes()}))
    used, found, notes = collect.collect_source(src, ctx())
    titles = sorted(i["title"] for i in found)
    assert used == "rss" and not notes
    assert titles == ["Army awards Anduril $250M OTA for counter-drone interceptors",
                      "Navy picks shipyard for new frigate repairs", "Taiwan's drone industry needs a buyer"]
    army = next(i for i in found if i["title"].startswith("Army"))
    assert army["author"] == "Jane Reporter" and army["dek"] == "The Army's program office picked Anduril for a production deal."
    assert army["published"].startswith("2026-12-03T14:00") and army["paywall_partial"] and not army["paywalled"]
    assert army["id"] == items.item_id("https://example-defense.com/2026/12/03/army-anduril-ota")  # utm dropped
    taiwan = next(i for i in found if "Taiwan" in i["title"])
    assert taiwan["type"] == "analysis"  # from the /analysis/ path


def test_rss_failure_falls_back_to_page(monkeypatch):
    src = {"id": "ex", "name": "Example", "worker": "official", "method": "rss", "type": "official",
           "feeds": ["https://agency.example.mil/rss"], "url": "https://agency.example.mil/news"}

    def fetch(url, browser=False, timeout=30):
        if url.endswith("/rss"):
            raise net.FetchError("HTTP 403")
        html = (FIX / "listing.html").read_text()
        return net.Page(url, 200, html.encode(), html, "text/html")

    monkeypatch.setattr(net, "fetch", fetch)
    used, found, notes = collect.collect_source(src, ctx())
    assert used == "page" and "HTTP 403" in notes[0]
    assert {i["title"] for i in found} == {"Agency awards prototype deal to a robotics startup",
                                           "Director speaks at the Reagan National Defense Forum"}


def test_listing_page_dates():
    found = collect.listing_items((FIX / "listing.html").read_text(), "https://agency.example.mil/news")
    by = {f["title"]: f["published"].date().isoformat() for f in found}
    assert by["Agency awards prototype deal to a robotics startup"] == "2026-12-02"
    assert by["Director speaks at the Reagan National Defense Forum"] == "2026-12-05"
    assert by["An older release from early November about something"] == "2026-11-02"  # date from the URL
    assert not any("undated" in t.lower() or "without any date" in t for t in by)  # shared block: no guessing
    assert not any("leadership" in t or "Privacy" in t or "tagged" in t for t in by)


def test_aggregator_links_go_to_the_original_outlet(monkeypatch):
    src = {"id": "agg", "name": "Aggregator", "worker": "perspectives", "method": "rss", "discovery_only": True,
           "feeds": ["https://aggregator.example/index.xml"]}
    monkeypatch.setattr(net, "fetch", fake_fetch({"https://aggregator.example/index.xml": (FIX / "aggregator.rss").read_bytes()}))
    _, found, _ = collect.collect_source(src, ctx())
    by = {i["url"]: i for i in found}
    assert set(by) == {"https://www.defensenews.com/industry/2026/12/06/global-arms-industry-revenue/",
                       "https://breakingdefense.com/2026/12/space-force-awards-tracking-contract/"}
    assert by["https://www.defensenews.com/industry/2026/12/06/global-arms-industry-revenue/"]["source"] == "Defense News"
    assert by["https://breakingdefense.com/2026/12/space-force-awards-tracking-contract/"]["via"] == "Aggregator"


def test_excluded_and_state_media_domains():
    assert items.excluded("https://www.armyrecognition.com/news/x")
    src = {"id": "s", "name": "Search", "type": "news"}
    gt = items.make(src, "PLA drills near Taiwan", "https://www.globaltimes.cn/page/1.shtml", END)
    assert gt["state_media"]


def test_worker_contains_failures(monkeypatch):
    monkeypatch.setattr(collect, "collect_source", mock.Mock(side_effect=[
        ("rss", [it("A", "https://a.com/1")], []), (None, [], ["rss: HTTP 500", "page: HTTP 500"])]))
    srcs = [{"id": "a", "name": "A", "method": "rss"}, {"id": "b", "name": "B", "method": "rss"}]
    found, health = collect.run_worker("trade", srcs, ctx())
    assert len(found) == 1
    assert [h["status"] for h in health] == ["ok", "failed"] and "HTTP 500" in health[1]["detail"]


def test_search_sources_skipped_in_fetch_only():
    health = []
    out = collect._search("majors", [({"id": "reuters", "name": "Reuters", "method": "search", "worker": "majors"}, [])],
                          ctx(fetch_only=True), health)
    assert out == [] and health[0]["status"] == "search (skipped)"


def test_parse_contracts():
    src = {"id": "war_contracts", "name": "war.gov contracts", "type": "official"}
    awards = apis.parse_contracts((FIX / "contracts.txt").read_text(), "https://www.war.gov/News/Contracts/Contract/Article/1/",
                                  END, src)
    titles = [a["title"] for a in awards]
    assert titles == ["Anduril Industries Inc.: $100M Army other transaction award",
                      "Shipyard Holdings LLC: $1.2B Navy contract"]
    assert all(a["contract"] for a in awards) and len({a["id"] for a in awards}) == 2


def test_robots_disallow(monkeypatch):
    from urllib.robotparser import RobotFileParser
    rp = RobotFileParser()
    rp.parse(["User-agent: *", "Disallow: /feed/"])
    monkeypatch.setitem(net._robots, "https://blocked.example", rp)
    with pytest.raises(net.FetchError, match="robots"):
        net.fetch("https://blocked.example/feed/")


# ---------- Search agents ----------

def test_search_agent_resumes_after_pause_and_parses(monkeypatch):
    rows = [{"title": "Reuters: Pentagon signs rare earth offtake", "url": "https://www.reuters.com/markets/x-2026-12-04/",
             "source": "Reuters", "published": "2026-12-04", "dek": "A price floor.", "type": "news", "paywalled": False},
            {"title": "Too old", "url": "https://www.reuters.com/old", "published": "2026-10-01"},
            {"title": "No date", "url": "https://www.reuters.com/nodate"}]
    text = "Here is what I found:\n" + "\n".join(json.dumps(r) for r in rows)
    paused = mock.Mock(stop_reason="pause_turn", content=[], container=mock.Mock(id="cont_1"),
                       usage=mock.Mock(input_tokens=10, output_tokens=5, cache_read_input_tokens=0,
                                       cache_creation_input_tokens=0, server_tool_use=None), model="claude-sonnet-5-5")
    done = mock.Mock(stop_reason="end_turn", content=[mock.Mock(type="text", text=text)], container=None,
                     usage=paused.usage, model="claude-sonnet-5-5")
    fake = mock.Mock()
    fake.beta.messages.create.side_effect = [paused, done]
    monkeypatch.setattr(llm, "client", lambda: fake)
    srcs = [{"id": "reuters", "name": "Reuters", "url": "https://www.reuters.com/business/aerospace-defense/", "worker": "majors"}]
    found, counts = llm.search_sources("majors", srcs, ctx(fetch_only=False))
    assert [f["title"] for f in found] == ["Reuters: Pentagon signs rare earth offtake"] and counts == {"reuters": 1}
    second = fake.beta.messages.create.call_args_list[1].kwargs
    assert second["messages"][-1]["role"] == "assistant" and second["container"] == "cont_1"
    tools = {t["name"]: t for t in second["tools"]}
    assert tools["web_search"]["allowed_domains"] == ["reuters.com"] and tools["web_search"]["type"] == "web_search_20260318"
    assert second["fallbacks"] == "default"


def test_haiku_gets_no_server_fallback(monkeypatch):
    fake = mock.Mock()
    fake.beta.messages.create.return_value = mock.Mock(stop_reason="end_turn", model="claude-haiku-5-5",
                                                       content=[mock.Mock(type="text", text='{"scores": []}')],
                                                       usage=mock.Mock(input_tokens=1, output_tokens=1, server_tool_use=None,
                                                                       cache_read_input_tokens=0, cache_creation_input_tokens=0))
    monkeypatch.setattr(llm, "client", lambda: fake)
    llm.json_call("triage", "x", {"type": "object"})
    assert "fallbacks" not in fake.beta.messages.create.call_args.kwargs


# ---------- Cluster and seen store ----------

def test_precluster_near_duplicates():
    a = it("Army awards Anduril $250M OTA for counter-drone interceptors", "https://a.com/1", score=8)
    b = it("Anduril wins $250 million Army deal for counter-drone interceptors", "https://b.com/2", day=4, score=7)
    c = it("Army picks Anduril for $250M counter-drone interceptor production", "https://c.com/3", day=4, score=6)
    d = it("Shield AI raises $240M Series F led by a16z", "https://d.com/4", score=8)
    e = it("Army awards Anduril $250M OTA for counter-drone interceptors", "https://e.com/5", day=28, score=5)
    e["published"] = "2026-11-01T12:00:00+00:00"  # same headline a month earlier is a different story
    groups = cluster.precluster([a, b, c, d, e])
    sets = sorted(sorted(i["url"][8:9] for i in g) for g in groups)
    assert sets == [["a", "b", "c"], ["d"], ["e"]]
    assert groups[0][0]["url"] in ("https://a.com/1", "https://d.com/4")  # highest score first


def test_seen_store_match_and_prune(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "SEEN", tmp_path / "news_seen.json")
    seen = store.load_seen()
    fps = store.fingerprint("Army awards Anduril $250M OTA for counter-drone interceptors")
    store.record(seen, fps, ["https://a.com/1?utm_source=x"], "2026-11-30")
    store.record(seen, store.fingerprint("Old story about Saronic boats"), ["https://old.com/1"], "2026-06-01")
    store.save_seen(seen, datetime(2026, 12, 7).date())
    seen = store.load_seen()
    assert len(seen["stories"]) == 1 and "https://a.com" not in (tmp_path / "news_seen.json").read_text()
    assert store.match(seen, [], ["https://a.com/1"]) == "2026-11-30"
    again = store.fingerprint("Anduril's $250M Army OTA for counter-drone interceptors draws protest")
    assert store.match(seen, again, []) == "2026-11-30"
    assert store.match(seen, store.fingerprint("Shield AI raises $240M Series F"), []) is None


def test_state_and_window(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "STATE", tmp_path / "news_state.json")
    now = datetime(2026, 12, 7, 11, 5, tzinfo=timezone.utc)
    assert store.window(now, store.load_state()) == (now - timedelta(days=7), now)
    store.save_state(now - timedelta(days=9), "Defense week: Nov 23 to Nov 29")
    assert store.window(now, store.load_state())[0] == now - timedelta(days=9)
    store.save_state(now - timedelta(days=30), "x")
    assert store.window(now, store.load_state())[0] == now - timedelta(days=14)
    store.save_state(now - timedelta(hours=2), "x")
    assert store.window(now, store.load_state())[0] == now - timedelta(days=1)
    assert store.window(now, {}, days=3)[0] == now - timedelta(days=3)


def test_window_label_and_slot(monkeypatch):
    assert main.window_label(START, END) == "Nov 30 to Dec 6"
    monkeypatch.setenv("GITHUB_EVENT_SCHEDULE", "5 11 * * 1")
    with mock.patch("tracker.main.datetime") as dt:
        dt.now.return_value = datetime(2026, 12, 7, 11, 20, tzinfo=timezone.utc)  # EST: the 11:05 UTC slot is 6:05
        assert main.intended_slot_ok()


def test_calendar_note():
    note = main.calendar_note(datetime(2026, 12, 1, tzinfo=timezone.utc), datetime(2026, 12, 6, 23, tzinfo=timezone.utc))
    assert "takeaways: Reagan National Defense Forum (Dec 4 to Dec 5, 2026)" in note
    assert "preview it: Zhuhai Airshow" in note
    assert "Pentagon China Military Power Report" in note


# ---------- Style lint ----------

@pytest.mark.parametrize("text,problem", [
    ("The Army will leverage startups.", "leverage"),
    ("The Navy turned to startups.", "turn"),
    ("Officials validated the design.", "validate"),
    ("Funding rose — sharply.", "em dash"),
    ("Funding rose; budgets fell.", "semicolon"),
    ("In order to win, the Army bought drones.", "in order to"),
    ("The deal isn't about money, it's about access.", "rejects one framing"),
    ("The award serves as a signal.", "use 'is' or 'has'"),
    ("Shield AI raised $240M, underscoring the demand.", "'-ing' tail"),
])
def test_lint_flags(text, problem):
    found = lint.lint_text(text)
    assert found and any(problem in p for p in found[0][1]), found


@pytest.mark.parametrize("text", [
    "SDA awarded $1.2B for the Transport Layer and the Tracking Layer.",
    "The Integrated Battle Command System passed a flight test.",
    "A flag officer briefed the committee.",
    "AFWERX picked 12 firms for its accelerator.",
    'The chair called it "a crucial step" in the hearing.',
    "Golden Dome's office released the plan, and Dynamic Targeting Cell staff briefed it.",
])
def test_lint_allows_names_quotes_and_allowlist(text):
    assert lint.lint_text(text) == []


def test_banned_words_come_from_style_guide():
    labels = {label for label, _ in lint.rules()[0]}
    assert {"crucial", "turn", "map", "mapping", "sit", "sits", "holds", "non-negotiable"} <= labels


# ---------- Check, render ----------

def sample():
    docs = read.Docs()
    d1 = docs.add(it("Army awards Anduril OTA", "https://breakingdefense.com/x", dek="A $99.5M OTA."), "Full text here.", "full")
    d2 = docs.add(it("Contracts for Dec. 3", "https://www.war.gov/News/Contracts/1", source="war.gov contracts", typ="official"))
    d3 = docs.add(it("Inside story", "https://insidedefense.com/y", source="Inside Defense", paywalled=True))
    draft = {
        "week_paragraph": "The Army put production money behind counter-drone startups.",
        "big_ideas": [{"title": "What Reagan Forum taught", "argument": "Mass matters.", "reactions": "Hawks agree.", "sources": [d1]}],
        "top_stories": [{"headline": "Army gives Anduril a $99.5M production OTA", "what": "The Army signed it.",
                         "why": "A production path exists.", "update": True, "sources": [d2, d1]}],
        "congress": [{"subsection": "ndaa", "text": "Conferees kept Sec. 1234 on drones.", "sources": [d3]}],
        "topics": [{"section": "money", "text": "Shield AI raised $240M.", "sources": [d1]}],
        "regions": [],
        "perspectives": [{"author": "Mick Ryan", "outlet": "Futura Doctrina", "text": "Mass beats exquisite.", "sources": [d1]}],
        "deal_flow": [{"company": "Anduril", "what": "$99.5M OTA", "stage": "Growth", "investors_or_customer": "Army",
                       "sources": [d2]}],
        "next_week": [{"when": "Dec 11", "text": "The CR expires.", "sources": [d3]}],
        "read_in_full": [],
    }
    return draft, docs


def test_render_sections_links_and_csv():
    draft, docs = sample()
    meta = {"subject": "Defense week: Nov 30 to Dec 6", "warnings": ["Only 100 of 292 sources returned items."],
            "health_by_worker": [("trade", {"sources": 30, "responded": 29, "items": 400, "failed": 1})],
            "failures": [("GovConWire", "HTTP 403")],
            "usage": ([("write", "claude-opus-5-5", dict(calls=1, input=100000, output=8000, cache_read=0, cache_write=0,
                                                         searches=0, fetches=0, cost=0.56, priced=True))],
                      dict(input=100000, output=8000, cache_read=0, cache_write=0, searches=0, cost=0.56)),
            "notes": [("Name check", ["SASC chair: check"])]}
    html = render.build(draft, docs, meta)
    for section in ["The week in one paragraph", "Big ideas", "Top stories", "Congress", "The NDAA", "Money",
                    "Perspectives", "Deal flow", "Next week", "Source health", "Token use and cost"]:
        assert section in html, section
    assert "Regions" not in html and "Read in full" not in html and "Budget and appropriations" not in html
    top = html.split("Top stories")[1].split("Congress")[0]
    assert top.index("war.gov contracts") < top.index(">Breaking Defense<")  # primary document first
    assert "Inside Defense (subscription)" in html and "UPDATE" in html and "Only 100 of 292" in html
    assert 'href="https://ndaa.ai/fy2027/section-1234"' in html and "$0.56" in html and "GovConWire" in html
    csv_text = render.leads_csv(draft, docs, "Nov 30 to Dec 6")
    assert csv_text.splitlines()[1] == "Nov 30 to Dec 6,Anduril,$99.5M OTA,Growth,Army,war.gov contracts,https://www.war.gov/News/Contracts/1"


def test_fact_check_applies_fixes(monkeypatch):
    draft, docs = sample()
    monkeypatch.setattr(llm, "json_call", lambda *a, **k: {"fixes": [
        {"field": "top_stories.0.what", "action": "rewrite", "new_text": "The Army signed it, Breaking Defense reports.", "problem": "x"},
        {"field": "topics.0.text", "action": "drop_item", "new_text": "", "problem": "no source says $240M"},
        {"field": "nonsense.9.text", "action": "rewrite", "new_text": "ignored", "problem": "unknown field"}]})
    notes = check.fact_check(draft, docs)
    assert draft["top_stories"][0]["what"] == "The Army signed it, Breaking Defense reports."
    assert draft["topics"] == [] and len(notes) == 2


def test_style_pass_rewrites_only_failing_sentences(monkeypatch):
    draft, docs = sample()
    draft["week_paragraph"] = "The Army put money behind drones. This is a pivotal moment; startups win."
    calls = []

    def fake(stage, prompt, schema, **kw):
        calls.append((stage, prompt, kw))
        return {"sentences": [{"n": 0, "text": "Startups won production money."}]}

    monkeypatch.setattr(llm, "json_call", fake)
    flagged, left = check.style_pass(draft)
    assert flagged == 1 and left == []
    assert draft["week_paragraph"] == "The Army put money behind drones. Startups won production money."
    assert calls[0][0] == "rewrite" and calls[0][2]["system"] == config.style()
    assert "The Army put money behind drones." not in calls[0][1]


def test_failure_email_names_the_stage(monkeypatch):
    sent = []
    monkeypatch.setattr(main.collect, "run_all", mock.Mock(side_effect=RuntimeError("boom")))
    monkeypatch.setattr(main, "intended_slot_ok", lambda: True)
    monkeypatch.setattr(main, "people_check", lambda *a: [])
    monkeypatch.setattr(main.store, "load_state", lambda: {})
    monkeypatch.setattr("tracker.mailer.send", lambda subject, body, **kw: sent.append((subject, body)))
    assert main.main([]) == 1
    assert sent and "collect" in sent[0][0] and "boom" in sent[0][1]


def test_empty_triage_never_sends_a_digest(monkeypatch):
    sent = []
    monkeypatch.setattr(main.collect, "run_all", lambda ctx, only: ([it("A", "https://a.com/1")],
                                                                    [{"worker": "trade", "items": 1, "status": "ok"}]))
    monkeypatch.setattr(main.triage, "run", lambda found: ([], [], []))
    monkeypatch.setattr(main, "intended_slot_ok", lambda: True)
    monkeypatch.setattr(main, "people_check", lambda *a: [])
    monkeypatch.setattr(main.store, "load_state", lambda: {})
    monkeypatch.setattr("tracker.mailer.send", lambda subject, body, **kw: sent.append(subject))
    assert main.main([]) == 1
    assert sent == ["Defense week: digest failed at the triage stage"]


def test_configs_are_consistent():
    srcs = config.all_sources()
    assert len({s["id"] for s in srcs}) == len(srcs)
    for s in srcs:
        assert s["method"] in collect.CHAIN, s["id"]
        if s["method"] == "rss":
            assert s.get("feeds"), s["id"]
        if s["method"] in ("page", "browser"):
            assert s.get("url"), s["id"]
    excluded = config.sources()["excluded_domains"]
    assert not [s for s in srcs if items.domain_in(s.get("url", ""), excluded)]
    for stage in config.STAGES:
        assert config.model(stage).startswith("claude-")
    assert all(r.get("name") and r.get("role") for r in config.people()["roles"])


def test_lint_does_not_read_sites_as_sit():
    assert lint.lint_text("Eighteen states nominated about three dozen sites.") == []
    assert lint.lint_text("The fund sits on cash.")


def test_bot_check_pages_are_not_full_text(monkeypatch):
    captcha = "<html><body><p>Your request has been flagged as potentially automated. Please complete the CAPTCHA below and click Request Access to continue reading this page.</p></body></html>"
    monkeypatch.setattr(net, "fetch", lambda url, browser=False, timeout=30: net.Page(url, 200, captcha.encode(), captcha, "text/html"))
    docs = read.Docs()
    did = read.Reader(docs, set()).read(it("Profit policy", "https://www.federalregister.gov/d/1", source="Federal Register"), 5000)
    assert docs.get(did)["kind"] == "dek"


def test_aggregator_skips_search_engine_links():
    src = {"id": "agg", "name": "Aggregator", "type": "news"}
    agg = it("Issue", "https://buttondown.com/x/issue", dek="")
    agg["_html"] = '<p><a href="https://www.google.com/search?q=General+Atomics">General Atomics news on Google</a></p>'
    assert collect.expand_links(agg, src) == []
