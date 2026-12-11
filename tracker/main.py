"""Weekly DC events digest.

    python -m tracker.main --dry-run      # build out/digest.html, send nothing
    python -m tracker.main --fetch-only   # check every source loads, no Claude calls
    python -m tracker.main                # full run: email the digest, update data/seen.json

Without an API key, a Claude Code session does the Claude steps itself:

    python -m tracker.main --prepare runs/2026-12-14 --start 2026-12-14
    (the session reads runs/.../BRIEF.md and writes runs/.../out/*.json)
    python -m tracker.main --build runs/2026-12-14     # checks coverage, writes out/digest.html
    python -m tracker.main --record runs/2026-12-14    # after the email goes out
"""
import argparse
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml

from . import digest, fetch, gov, harvest, llm, store

ROOT = Path(__file__).resolve().parent.parent
ET = ZoneInfo("America/New_York")
PAGE_GROUPS = ["think_tanks_defense", "think_tanks_tech_policy", "other_orgs", "networking",
               "universities", "military", "general_search"]
TRAVEL_TYPES = ("conference", "industry_day")


def read_source(src, today, until):
    """Page text for one source. Sources with an `event_link` pattern also
    return a checklist of the events their listing shows in the window, and
    notes on anything that kept that checklist from being complete."""
    if not src.get("event_link"):
        return fetch.source_text(src, today, until), None, []
    browser = src.get("fetch") == "browser"
    html = fetch.source_html(src)
    cands, notes = harvest.checklist(src, html, today, until,
                                     lambda u: fetch.get_html(u, browser=browser))
    return fetch.page_text(html, src["url"]), cands, notes


def recheck(src, cands, found, today, until, networking):
    """A second look, from its own page, at each listed event that the
    extraction of the listing left out."""
    extra, notes = [], []
    for c in harvest.uncovered(cands, found):
        try:
            html = fetch.get_html(c["url"], browser=src.get("fetch") == "browser")
            text = fetch.page_text(html, c["url"])[:20000]
            extra += llm.extract_events(src["name"], text, today, until,
                                        src.get("dc_only", False), networking)
        except Exception as exc:
            notes.append(f"could not recheck listed event '{c['title'][:60]}' ({type(exc).__name__})")
    return extra, notes


def scrape_group(sources, today, until, fetch_only, networking=False):
    """One worker: each page gets its own extraction call."""
    events, failures = [], []
    for src in sources:
        try:
            if fetch_only and src.get("fetch") == "search":
                print(f"  {src['name']}: search agent (needs ANTHROPIC_API_KEY; skipped)")
                continue
            text, cands, notes = read_source(src, today, until)
            failures += [(src["name"], n) for n in notes]
            if fetch_only:
                listed = f", {len(cands)} listed events in the window" if cands is not None else ""
                print(f"  {src['name']}: {len(text):,} chars of text{listed}")
                continue
            found = llm.extract_events(src["name"], text, today, until,
                                       src.get("dc_only", False), networking)
            if cands:
                extra, notes = recheck(src, cands, found, today, until, networking)
                found += extra
                failures += [(src["name"], n) for n in notes]
            if not found and cands is None:
                failures.append((src["name"], "page loaded but no upcoming events were found"))
            for e in found:
                if e.get("date") and today.isoformat() <= e["date"] <= until.isoformat():
                    events.append({**e, "kind": "event", "source": src["name"]})
        except Exception as exc:
            failures.append((src["name"], f"{type(exc).__name__}: {exc}"[:200]))
    return events, failures


def gov_worker(kind, cfg, today, until, fetch_only):
    try:
        if kind == "hill":
            evs = gov.hearings(today, today + timedelta(days=21), cfg["hill_committees"])
        else:
            if not os.environ.get("SAM_API_KEY"):
                return [], [("SAM.gov", "SAM_API_KEY not set")]
            evs = gov.industry_days(today, cfg["sam_phrases"])
        if fetch_only:
            print(f"  {kind}: {len(evs)} items")
            return [], []
        return evs, []
    except Exception as exc:
        name = "Congress.gov" if kind == "hill" else "SAM.gov"
        return [], [(name, f"{type(exc).__name__}: {exc}"[:200])]


def run_worker(name, cfg, profile, today, until, fetch_only):
    if name in PAGE_GROUPS:
        events, failures = scrape_group(cfg[name], today, until, fetch_only,
                                        networking=name == "networking")
    else:
        events, failures = gov_worker(name, cfg, today, until, fetch_only)
    if events and not fetch_only:
        try:
            llm.score_events(events, profile)
        except Exception as exc:
            failures.append((f"Scoring ({name})", f"{type(exc).__name__}: {exc}"[:200]))
    return events, failures


def place(e, today, local_until, bonus):
    """Applies the DC bonus and decides whether an event stays in the digest.
    Local events are kept for three weeks; conferences and industry days, and
    anything outside DC, only if they are worth planning or traveling for."""
    if e["kind"] != "event":
        return True
    fmt, dc = e.get("format", "unknown"), e.get("dc_area", True)
    if e.get("worker") == "networking" or e.get("event_type") == "networking":
        if not dc and fmt != "virtual":
            return False  # an out-of-town happy hour; online ones stay, ranked lower
    travel_type = e.get("event_type") in TRAVEL_TYPES
    if not dc and fmt != "virtual" and not travel_type:
        return False  # an out-of-town talk or happy hour
    if date.fromisoformat(e["date"]) > local_until and not travel_type:
        return False
    if fmt == "virtual":
        delta = bonus.get("online_only", 0)
    elif dc and fmt == "in-person":
        delta = bonus.get("dc_in_person", 0)
    elif dc and fmt == "hybrid":
        delta = bonus.get("dc_hybrid", 0)
    else:
        delta = 0
    if "score" in e:
        e["score"] = max(1, min(10, e["score"] + delta))
    return True


def skipped(e, skips):
    d = date.fromisoformat(e["date"])
    return any(a <= d <= b for a, b in skips)


def intended_slot_ok():
    """The workflow fires at 10:50 and 11:50 UTC on Mondays. Only the run
    scheduled for 6:50 ET goes ahead, so the email lands near 7:00 in both
    EDT and EST, even when GitHub starts the job late."""
    cron = os.environ.get("GITHUB_EVENT_SCHEDULE")
    if not cron:
        return True
    minute, hour = (int(x) for x in cron.split()[:2])
    now = datetime.now(timezone.utc)
    slot = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if slot > now:
        slot -= timedelta(days=1)
    return slot.astimezone(ET).hour == 6


def load_config():
    cfg = yaml.safe_load((ROOT / "config/sources.yaml").read_text())
    profile = yaml.safe_load((ROOT / "config/profile.yaml").read_text())
    covered = sorted({src["name"] for g in PAGE_GROUPS for src in cfg.get(g, [])
                      if src.get("fetch") != "search"})
    for src in cfg.get("general_search", []):
        src["focus"] = src["focus"].replace("{covered}", ", ".join(covered))
    return cfg, profile


def assemble(results, profile, today, skips):
    """Merges (worker, events) pairs into the digest: drops co-hosted
    duplicates, marks NEW, applies the window and the location bonus.
    Returns the events kept and the seen-store they were checked against."""
    local_until = today + timedelta(days=profile["lookahead_days"])
    seen = store.load()
    events, ids = [], set()
    for worker, evs in results:
        for e in evs:
            e["worker"] = worker
            eid = store.event_id(e)
            if eid in ids:
                continue  # co-hosted event listed by two sources
            ids.add(eid)
            e["is_new"] = eid not in seen
            events.append(e)
    bonus = profile.get("location_bonus", {})
    events = [e for e in events if place(e, today, local_until, bonus) and not skipped(e, skips)]
    return events, seen


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="write out/digest.html instead of emailing")
    ap.add_argument("--fetch-only", action="store_true", help="load sources without calling Claude")
    ap.add_argument("--only", help="comma-separated worker names, e.g. hill,other_orgs")
    ap.add_argument("--start", help="first day of the digest window (YYYY-MM-DD); default today")
    ap.add_argument("--skip", action="append", default=[],
                    help="leave out events in a date range, FROM:TO (YYYY-MM-DD), repeatable")
    ap.add_argument("--prepare", metavar="DIR", help="session run: fetch everything into DIR, no Claude calls")
    ap.add_argument("--build", metavar="DIR", help="session run: check coverage and build the digest from DIR")
    ap.add_argument("--record", metavar="DIR", help="session run: record DIR's digest events as sent")
    ap.add_argument("--allow-gaps", action="store_true",
                    help="with --build, list unchecked events as failures instead of stopping")
    args = ap.parse_args()

    if not intended_slot_ok():
        print("Not the 7am ET slot this week (daylight saving offset); exiting.")
        return 0

    cfg, profile = load_config()
    today = date.fromisoformat(args.start) if args.start else datetime.now(ET).date()
    skips = [tuple(date.fromisoformat(d) for d in r.split(":")) for r in args.skip]
    until = today + timedelta(days=profile["travel_lookahead_days"])

    if args.prepare or args.build or args.record:
        from . import session
        if args.prepare:
            return session.prepare(Path(args.prepare), cfg, profile, today)
        if args.build:
            return session.build(Path(args.build), profile, skips, args.allow_gaps)
        return session.record(Path(args.record))

    workers = PAGE_GROUPS + ["hill", "industry"]
    if args.only:
        workers = [w for w in workers if w in args.only.split(",")]
    with ThreadPoolExecutor(len(workers)) as pool:
        results = list(pool.map(
            lambda w: run_worker(w, cfg, profile, today, until, args.fetch_only), workers))
    failures = [f for _, fails in results for f in fails]
    if args.fetch_only:
        for name, msg in failures:
            print(f"  FAILED {name}: {msg}")
        return 0

    events, seen = assemble([(w, evs) for w, (evs, _) in zip(workers, results)], profile, today, skips)
    body = digest.build(events, profile, today, failures)
    if args.dry_run:
        out = ROOT / "out" / "digest.html"
        out.parent.mkdir(exist_ok=True)
        out.write_text(body)
        print(f"Wrote {out} ({len(events)} events, {len(failures)} failures)")
        return 0

    from . import mailer
    mailer.send(f"DC events: week of {today:%b} {today.day}", body)
    for e in events:
        seen.setdefault(store.event_id(e), today.isoformat())
    store.save(seen, today)
    print(f"Sent digest with {len(events)} events; {len(failures)} failures")
    return 0


if __name__ == "__main__":
    sys.exit(main())
