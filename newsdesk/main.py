"""Weekly defense news digest.

    python -m newsdesk.main --fetch-only   # check every source loads; no Claude calls; writes out/news_health.md
    python -m newsdesk.main --dry-run      # build out/news_digest.html and out/leads.csv; sends nothing
    python -m newsdesk.main --preview      # email it with [Preview] in the subject; records nothing
    python -m newsdesk.main                # full run: email, then update data/news_seen.json and data/news_state.json
"""
import argparse
import html
import os
import sys
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone

from tracker.main import intended_slot_ok

from . import check, cluster, collect, config, llm, net, read, render, store, triage, write
from .dates import ET


class EmptyDigest(RuntimeError):
    pass


def window_label(start, end):
    s, e = start.astimezone(ET), end.astimezone(ET)
    e = (e - timedelta(days=1)).date() if e.hour < 12 else e.date()
    return f"{s:%b} {s.day} to {e:%b} {e.day}"


def calendar_note(start, end):
    """Events that happened in the window and ones coming next week."""
    happened, coming, maybe = [], [], []
    nxt = end + timedelta(days=7)
    for ev in config.calendar()["events"]:
        cadence = ev.get("cadence", "annual")
        for year in {start.year, nxt.year}:
            if cadence == "even_years" and year % 2 or cadence == "odd_years" and not year % 2:
                continue
            span = (ev.get("dates") or {}).get(year)
            if span:
                a, b = (d if isinstance(d, date) else date.fromisoformat(str(d)) for d in span)
                label = f"{ev['name']} ({a:%b} {a.day} to {b:%b} {b.day}, {b.year})"
                if a <= end.date() and b >= start.date():
                    happened.append(label)
                elif end.date() < a <= nxt.date():
                    coming.append(label)
            elif {start.month, nxt.month} & set(ev.get("months", [])):
                note = f": {ev['note']}" if ev.get("note") else ""
                maybe.append(f"{ev['name']} (usually {', '.join(date(2000, m, 1).strftime('%B') for m in ev['months'])}{note})")
    lines = []
    if happened:
        lines.append("Happened during the week, so look for takeaways: " + "; ".join(happened) + ".")
    if coming:
        lines.append("Coming next week, so preview it: " + "; ".join(coming) + ".")
    if maybe:
        lines.append("Usually around now, dates not confirmed for this year (confirm, and preview or report "
                     "takeaways if it falls in the window or next week): " + "; ".join(sorted(set(maybe))) + ".")
    return "\n".join(lines)


def people_check(ctx, use_agent):
    """Looks for each listed name on its committee's own page, then asks a
    search agent about the executive branch roles."""
    notes, pages = [], {}
    roles = config.people()["roles"]
    for r in roles:
        url = r.get("check_url")
        if not url:
            continue
        if url not in pages:
            try:
                pages[url] = net.fetch(url).text
            except Exception as exc:
                pages[url] = None
                notes.append(f"Couldn't load {url} to check names ({exc})"[:200])
        text = pages[url]
        if text is not None and r["name"].split()[-1].lower() not in text.lower():
            notes.append(f"{r['role']}: {r['name']} is not on {url}; check config/news_people.yaml")
    if use_agent:
        try:
            execs = [r for r in roles if not r.get("party")]
            for row in llm.people_agent(execs, ctx):
                notes.append(f"{row.get('role')}: listed {row.get('listed')}, now {row.get('current')}. "
                             f"{row.get('note', '')} {row.get('url', '')}".strip())
        except Exception as exc:
            notes.append(f"Executive branch name check failed: {type(exc).__name__}: {exc}"[:200])
    return notes


def health_summary(health):
    by = {}
    for h in health:
        s = by.setdefault(h["worker"], {"sources": 0, "responded": 0, "items": 0, "failed": 0})
        s["sources"] += 1
        s["items"] += h["items"]
        if h["status"] == "failed":
            s["failed"] += 1
        elif "skipped" not in h["status"]:
            s["responded"] += 1
    return list(by.items())


def health_markdown(health):
    rows = ["| Source | Worker | Method | Used | Items in window | Status | Detail |", "|---|---|---|---|---|---|---|"]
    for h in sorted(health, key=lambda h: (h["worker"], h["name"])):
        detail = h["detail"].replace("|", "/")[:140]
        rows.append(f"| {h['name']} | {h['worker']} | {h['method']} | {h['used']} | {h['items']} | {h['status']} | {detail} |")
    return "\n".join(rows)


def recipients():
    return os.environ.get("NEWS_DIGEST_TO") or os.environ.get("DIGEST_TO") or os.environ.get("GMAIL_ADDRESS")


def send_failure(stage, exc):
    from tracker import mailer
    body = (f"<p>The weekly defense digest failed at the {html.escape(stage)} stage: "
            f"{html.escape(type(exc).__name__)}: {html.escape(str(exc)[:300])}</p>"
            "<p>No digest went out this week. The Weekly defense news digest run in GitHub Actions has the log.</p>")
    try:
        mailer.send(f"Defense week: digest failed at the {stage} stage", body, to=recipients())
    except Exception:
        traceback.print_exc()


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="write out/news_digest.html and out/leads.csv; send nothing")
    ap.add_argument("--fetch-only", action="store_true", help="load every source; no Claude calls")
    ap.add_argument("--preview", action="store_true", help="email with [Preview] in the subject; record nothing")
    ap.add_argument("--only", help="comma-separated worker names, e.g. trade,congress")
    ap.add_argument("--days", type=int, help="window length in days, ignoring data/news_state.json")
    args = ap.parse_args(argv)

    if not (args.dry_run or args.fetch_only or args.preview) and not intended_slot_ok():
        print("Not the 6am ET slot this week (daylight saving offset); exiting.")
        return 0

    t0 = time.time()
    now = datetime.now(timezone.utc)
    start, end = store.window(now, store.load_state(), args.days)
    label = window_label(start, end)
    subject = ("[Preview] " if args.preview else "") + f"Defense week: {label}"
    print(f"Window {start:%Y-%m-%d %H:%M} to {end:%Y-%m-%d %H:%M} UTC ({label})")
    stage = "collect"
    try:
        cal = calendar_note(start, end)
        ctx = collect.Ctx(start, end, fetch_only=args.fetch_only, calendar_note=cal)
        only = set(args.only.split(",")) if args.only else None
        with ThreadPoolExecutor(1) as side:
            people = side.submit(people_check, ctx, not args.fetch_only) if not only or "people" in only else None
            found, health = collect.run_all(ctx, only)
            people_notes = people.result() if people else []
        summary = health_summary(health)
        with_items = sum(1 for h in health if h["items"])
        total_src = len(health)
        print(f"Collected {len(found)} items from {with_items} of {total_src} sources in {time.time() - t0:.0f}s")
        if args.fetch_only:
            config.OUT.mkdir(exist_ok=True)
            md = health_markdown(health)
            (config.OUT / "news_health.md").write_text(md + "\n\nPeople check:\n" + "\n".join(f"- {n}" for n in people_notes) + "\n")
            print(md)
            for n in people_notes:
                print("PEOPLE:", n)
            return 0
        if not found:
            raise EmptyDigest("no source returned any items")
        warnings = []
        if with_items < total_src / 2:
            warnings.append(f"Only {with_items} of {total_src} sources returned items this week, so coverage is thinner "
                            "than usual. The footer lists the failures.")

        stage = "triage"
        kept, pool, failures = triage.run(found)
        print(f"Triage kept {len(kept)} of {len(found)}; {len(pool)} commentary pieces in the pool")
        if not kept:
            raise EmptyDigest("no story cleared triage")

        stage = "cluster"
        seen = store.load_seen()
        stories, convs, persp, rif = cluster.run(kept, pool, seen)
        print(f"{len(stories)} stories, {len(convs)} conversations")
        if not stories:
            raise EmptyDigest("clustering found no new stories")

        stage = "read"
        blocked = {s["id"] for s in config.all_sources() if s.get("method") == "search"}
        docs, fetched, read_fail = read.run(stories, convs, persp, rif, blocked)
        print(f"Read {fetched} pages; {len(docs.docs)} documents")
        next_items = sorted((it for it in found if it.get("next_week")), key=lambda it: it.get("deadline", ""))[:40]

        stage = "write"
        meta = {"window_label": label, "calendar_note": cal}
        draft, plen = write.run(stories, convs, persp, rif, next_items, docs, meta)
        if not draft.get("top_stories"):
            raise EmptyDigest("the writer returned no top stories")

        stage = "check"
        fixes = check.fact_check(draft, docs)
        n_style, left = check.style_pass(draft)
        words = check.word_count(draft)
        print(f"Fact check changed {len(fixes)} fields; style lint flagged {n_style} sentences, {len(left)} still fail; {words} words")

        stage = "render"
        failures += [(h["name"], h["detail"] or "failed") for h in health if h["status"] == "failed"]
        if read_fail:
            failures.append(("Full-text reads", f"{len(read_fail)} pages could not be read, for example "
                                                f"{read_fail[0][0]}: {read_fail[0][1]}"))
        usage = llm.USAGE.table()
        meta.update(subject=subject.replace("[Preview] ", ""), warnings=warnings, health_by_worker=summary,
                    failures=failures, usage=usage, notes=[
                        ("Name check (config/news_people.yaml)", people_notes),
                        ("Fact check changes", fixes[:12] + ([f"and {len(fixes) - 12} more"] if len(fixes) > 12 else [])),
                        ("Style lint, still failing after one rewrite", [f"{s} ({'; '.join(p)})" for _, s, p in left]),
                        ("Run", [f"{len(found)} items from {with_items} of {total_src} sources, {len(kept)} cleared triage, "
                                 f"{len(stories)} stories, {fetched} full-text reads, {words:,} words, "
                                 f"{(time.time() - t0) / 60:.0f} minutes"]),
                    ])
        body = render.build(draft, docs, meta)
        leads = render.leads_csv(draft, docs, label)
        _, total = usage
        print(f"Tokens: {total['input'] + total['cache_read'] + total['cache_write']:,} in, {total['output']:,} out, "
              f"{total['searches']} searches; about ${total['cost']:.2f}")
        for st, model, r in usage[0]:
            print(f"  {st:8} {model:20} calls={r['calls']:3} in={r['input'] + r['cache_read'] + r['cache_write']:>9,} "
                  f"out={r['output']:>8,} searches={r['searches']:3} ${r['cost']:.2f}")
        if args.dry_run:
            config.OUT.mkdir(exist_ok=True)
            (config.OUT / "news_digest.html").write_text(body)
            (config.OUT / "leads.csv").write_text(leads)
            print(f"Wrote {config.OUT / 'news_digest.html'} and leads.csv")
            return 0

        stage = "send"
        from tracker import mailer
        mailer.send(subject, body, to=recipients(), attachments=[("leads.csv", leads.encode(), "text/csv")])
        print(f"Sent {subject!r} to {recipients()}")
        if not args.preview:
            cited = set(check.all_refs(draft))
            today = end.astimezone(ET).date()
            for s in stories:
                if cited & set(s.get("docs", [])):
                    store.record(seen, s["fps"], [it["url"] for it in s["items"]], today.isoformat())
            store.save_seen(seen, today)
            store.save_state(end, subject)
        return 0
    except Exception as exc:
        traceback.print_exc()
        if not (args.dry_run or args.fetch_only):
            send_failure(stage, exc)
        return 1


if __name__ == "__main__":
    sys.exit(main())
