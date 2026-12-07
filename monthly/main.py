"""Monthly digest on the military services and warfighting domains.

    python -m monthly.main --fetch-only               # check every feed; no Claude calls
    python -m monthly.main --dry-run                  # write out/monthly_digest.html; send nothing
    python -m monthly.main --month 2026-11 --dry-run  # a given month
    python -m monthly.main                            # full run: email it, update data/monthly_state.json
    python -m monthly.main --from-json d.json --month 2026-11 --dry-run   # lint and render a prepared digest
"""
import argparse
import json
import os
import sys
import traceback
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml

from . import collect, lint, render

ROOT = Path(__file__).resolve().parent.parent
ET = ZoneInfo("America/New_York")
STATE = ROOT / "data" / "monthly_state.json"
OUT = ROOT / "out"


# ---------- schedule and window ----------

def first_weekday(d):
    first = d.replace(day=1)
    while first.weekday() >= 5:
        first += timedelta(days=1)
    return first


def scheduled_slot(now=None):
    """The time the cron that started this run was meant to fire. GitHub can
    start scheduled jobs hours late, so take the latest matching time of day
    at or before now."""
    cron = os.environ.get("GITHUB_EVENT_SCHEDULE")
    if not cron:
        return None
    minute, hour = (int(x) for x in cron.split()[:2])
    now = now or datetime.now(timezone.utc)
    slot = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if slot > now:
        slot -= timedelta(days=1)
    return slot


def slot_ok(slot):
    """Two cron times a day on days 1 to 3 (UTC 11:20 and 12:20) cover EDT and
    EST. Only the one at 7:20 ET on the month's first weekday goes ahead."""
    if slot is None:
        return True
    et = slot.astimezone(ET)
    return et.hour == 7 and et.date() == first_weekday(et.date())


def month_window(month=None, today=None):
    """(start, end) of the given YYYY-MM, or of the month before today."""
    if month:
        start = date.fromisoformat(f"{month}-01")
    else:
        today = today or datetime.now(ET).date()
        start = (today.replace(day=1) - timedelta(days=1)).replace(day=1)
    end = (start.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
    return start, end


def load_state():
    try:
        return json.loads(STATE.read_text())
    except FileNotFoundError:
        return {}


def save_state(month_key):
    STATE.parent.mkdir(exist_ok=True)
    STATE.write_text(json.dumps({"last_sent_month": month_key,
                                 "sent_at": datetime.now(timezone.utc).isoformat(timespec="seconds")},
                                indent=1) + "\n")


def missing_secrets(dry_run):
    need = [] if os.environ.get("ANTHROPIC_API_KEY") else ["ANTHROPIC_API_KEY"]
    if not dry_run:
        need += [k for k in ("GMAIL_ADDRESS", "GMAIL_APP_PASSWORD") if not os.environ.get(k)]
    return need


# ---------- stages ----------

def run_feeds(cfg, window, limits, only):
    start, end = window
    feeds = [f for f in cfg["feeds"] if not only or f["id"] in only or "feeds" in only]
    health, failures, items = [], [], []

    def one(f):
        try:
            got, pages = collect.feed_items(f, start, end, f.get("max_pages", limits["feed_max_pages"]))
            return f, got, pages, None
        except Exception as exc:
            return f, [], 0, f"{type(exc).__name__}: {exc}"[:160]

    with ThreadPoolExecutor(8) as pool:
        for f, got, pages, err in pool.map(one, feeds):
            if err:
                failures.append((f["name"], err))
            else:
                health.append((f["name"], f"{len(got)} items, {pages} pages"))
                if not got:
                    failures.append((f["name"], "no items in the window"))
            items += got
    return items, health, failures


def run_search(cfg, profile, window, only):
    from . import llm
    agents = [a for a in cfg["search"] if not only or a["id"] in only or "search" in only]
    health, failures, items = [], [], []

    def one(a):
        try:
            text = llm.search_text(a["focus"], window, profile)
            got = llm.extract_items(text, window, profile, a["id"])
            for it in got:
                it["hint"] = a.get("sections", [])
                if a.get("kind") == "calendar":
                    it["type"] = "calendar"
            return a, got, None
        except Exception as exc:
            return a, [], f"{type(exc).__name__}: {exc}"[:160]

    with ThreadPoolExecutor(6) as pool:
        for a, got, err in pool.map(one, agents):
            if err:
                failures.append((a["id"], err))
            else:
                health.append((a["id"], f"{len(got)} items"))
            items += got
    return items, health, failures


def clean(items, cfg, window):
    start, end = window
    out = []
    for it in items:
        it["date"] = collect.as_date(it.get("date"))
        if not it.get("url", "").startswith("http") or collect.excluded(it["url"], cfg):
            continue
        if it.get("type") != "calendar" and not (it["date"] and start <= it["date"] <= end):
            continue
        it["paywalled"] = bool(it.get("paywalled")) or collect.paywalled(it["url"], cfg)
        it["date"] = it["date"].isoformat() if it["date"] else ""
        out.append(it)
    return collect.dedupe(out)


def select(items, profile):
    """The candidates the write step sees: the best items per section, the
    best analysis, and every calendar item."""
    lim = profile["limits"]
    keep, per, analysis = [], {}, 0
    ranked = sorted(items, key=lambda i: -i.get("score", 0))
    for it in ranked:
        if it["type"] == "calendar":
            keep.append(it)
            continue
        if it.get("score", 0) < lim["min_triage_score"]:
            continue
        if it["type"] in ("analysis", "report") and it.get("section") in (None, "none"):
            if analysis < lim.get("analysis_keep", 20):
                analysis += 1
                keep.append(it)  # feeds the big argument and reports sections
            continue
        if it.get("section") in (None, "none"):
            continue
        n = per.get(it["section"], 0)
        if n < lim["triage_keep_per_section"]:
            per[it["section"]] = n + 1
            keep.append(it)
    return keep


def read_full_text(cands, profile):
    lim = profile["limits"]
    todo = [c for c in sorted(cands, key=lambda i: -i.get("score", 0))
            if not c["paywalled"] and c["type"] != "calendar"][:lim["full_text_fetches"]]

    def one(c):
        try:
            c["full_text"] = collect.full_text(c, lim["full_text_chars"])
        except Exception:
            pass  # the summary stands in

    with ThreadPoolExecutor(8) as pool:
        list(pool.map(one, todo))


def polish(d, profile, style, use_claude):
    """Lint, then one rewrite pass for the failing sentences. Returns what is
    still failing."""
    rules = lint.load_rules()
    fails = lint.lint(d, rules)
    if fails and use_claude:
        from . import llm
        fixes = llm.rewrite_sentences(fails, style, profile)
        for path, sentence, _ in fails:
            if sentence in fixes:
                lint.replace_sentence(d, path, sentence, fixes[sentence])
        fails = lint.lint(d, rules)
    return fails


def word_count(d):
    """Words of prose, leaving out link labels, which are mostly source names."""
    return sum(len(t.split()) for path, t in lint.walk_text(d) if path[-1] != "label")


# ---------- main ----------

def run(args, progress):
    profile = yaml.safe_load((ROOT / "config/monthly_profile.yaml").read_text())
    cfg = yaml.safe_load((ROOT / "config/monthly_sources.yaml").read_text())
    style = (ROOT / "config/monthly_style.md").read_text()

    slot = None if args.month or args.from_json else scheduled_slot()
    if not slot_ok(slot):
        print("Not the first weekday of the month at 7:20 ET; exiting.")
        return 0
    today = slot.astimezone(ET).date() if slot else None
    window = month_window(args.month, today)
    month_key, month_label = f"{window[0]:%Y-%m}", f"{window[0]:%B %Y}"
    only = set(args.only.split(",")) if args.only else set()
    print(f"Window {window[0]} to {window[1]} ({month_label})")

    if not (args.dry_run or args.fetch_only or args.force) and load_state().get("last_sent_month") == month_key:
        print(f"The {month_label} digest was already sent; exiting.")
        return 0

    if args.from_json:
        d = json.loads(Path(args.from_json).read_text())
        progress["stage"] = "lint"
        left = polish(d, profile, style, use_claude=False)
        for path, sentence, probs in left:
            print(f"  STYLE {'/'.join(map(str, path))}: {', '.join(probs)}: {sentence}")
        footer = render.footer_html([], [], warnings=[args.note] if args.note else [])
        return finish(d, profile, month_key, month_label, window, footer, args, word_count(d))

    if not args.fetch_only:
        need = missing_secrets(args.dry_run)
        if need:
            raise SystemExit(f"Missing secrets: {', '.join(need)}. Add them under Settings > "
                             "Secrets and variables > Actions; see README.")

    progress["stage"] = "collect"
    items, health, failures = run_feeds(cfg, window, profile["limits"], only)
    if args.fetch_only:
        for name, h in health:
            print(f"  {name}: {h}")
        for name, msg in failures:
            print(f"  FAILED {name}: {msg}")
        return 0
    s_items, s_health, s_fail = run_search(cfg, profile, window, only)
    items, health, failures = items + s_items, health + s_health, failures + s_fail
    items = clean(items, cfg, window)
    total_sources = len(cfg["feeds"]) + len(cfg["search"])
    warnings = []
    if len(health) < total_sources / 2:
        warnings.append(f"Only {len(health)} of {total_sources} sources returned items this month.")
    if not items:
        raise RuntimeError("no items collected from any source")

    from . import llm
    progress["stage"] = "triage"
    sections = profile["services"] + profile["domains"]
    llm.triage([i for i in items if i["type"] != "calendar"], profile, sections)
    cands = select(items, profile)
    print(f"{len(items)} items collected, {len(cands)} candidates")

    progress["stage"] = "read"
    read_full_text(cands, profile)

    progress["stage"] = "write"
    d = llm.write_digest(cands, profile, style, window, month_label)
    progress["stage"] = "check"
    d = llm.check_digest(d, cands, profile, [s["id"] for s in sections])
    progress["stage"] = "lint"
    left = polish(d, profile, style, use_claude=True)
    if left:
        print(f"  {len(left)} sentences still fail the style lint")

    rows, total = llm.cost_lines(profile)
    footer = render.footer_html(health, failures, rows, total, warnings)
    return finish(d, profile, month_key, month_label, window, footer, args, word_count(d))


def finish(d, profile, month_key, month_label, window, footer, args, words):
    body = render.build(d, profile, month_label, window, footer)
    subject = f"Defense month: {month_label}"
    if args.dry_run:
        OUT.mkdir(exist_ok=True)
        (OUT / "monthly_digest.html").write_text(body)
        (OUT / "monthly_digest.json").write_text(json.dumps(d, indent=1))
        print(f"Wrote {OUT / 'monthly_digest.html'} ({words} words). Subject: {subject}")
        return 0
    from . import mail
    mail.send(subject, body)
    save_state(month_key)
    print(f"Sent '{subject}' ({words} words)")
    return 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="write out/monthly_digest.html instead of emailing")
    ap.add_argument("--fetch-only", action="store_true", help="load the feeds without calling Claude")
    ap.add_argument("--only", help="comma-separated feed or search agent ids, or 'feeds' or 'search'")
    ap.add_argument("--month", help="the month to cover, YYYY-MM; default the month before today")
    ap.add_argument("--force", action="store_true", help="send even if this month was already sent")
    ap.add_argument("--from-json", help="lint and render a prepared digest JSON instead of collecting")
    ap.add_argument("--note", help="with --from-json, a line for the footer")
    args = ap.parse_args()
    progress = {"stage": "setup"}
    try:
        return run(args, progress)
    except SystemExit:
        raise
    except Exception as exc:
        traceback.print_exc()
        if not args.dry_run and os.environ.get("GMAIL_ADDRESS") and os.environ.get("GMAIL_APP_PASSWORD"):
            try:
                from . import mail
                mail.send("Defense month: run failed", "",
                          f"The monthly digest failed at the {progress['stage']} stage.\n"
                          f"{type(exc).__name__}: {str(exc)[:300]}")
            except Exception:
                traceback.print_exc()
        return 1


if __name__ == "__main__":
    sys.exit(main())
