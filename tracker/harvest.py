"""A checklist of the events each listing page shows, built without Claude.

Claude reads each events page and lists the events it finds, and it can skip
one. So for sources with an `event_link` pattern this module also pulls every
event link off the page, with the date printed on its card, and
`uncovered()` names any listed event in the window that the extraction left
out. Those get a second look from their own page.
"""
import json
import re
from datetime import date, timedelta
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}
_MON = (r"\b(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?"
        r"|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\.?")
_DATE_RES = [
    # December 14, 2026 / Dec. 14 2026 / DECEMBER 14 2026 / December 17th
    ("mdy", re.compile(_MON + r"\s+(\d{1,2})(?:st|nd|rd|th)?\b(?:,?\s+(20\d\d))?", re.I)),
    # 16 Dec 2026 / 09 November 2026
    ("dmy", re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)?\s+" + _MON + r",?\s+(20\d\d)", re.I)),
    # 2026-12-14
    ("iso", re.compile(r"\b(20\d\d)-(\d\d)-(\d\d)(?!\d)")),
    # 16.12.2026
    ("dots", re.compile(r"\b(\d{1,2})\.(\d{1,2})\.(20\d\d)\b")),
]
GENERIC_LABELS = {"learn more", "read more", "register", "register now", "rsvp", "details", "more",
                  "view event", "event details", "event", "next up", "watch", "watch live", "join"}
NEXT_LABELS = {"next", "next page", "next ›", "next »", "›", "»", "older events", "more events"}
RESULTS_RE = re.compile(r"\b(\d+)\s*[-–]\s*(\d+)\s+of\s+(\d+)\s+results?", re.I)


def find_date(text, today):
    """The first date written in `text`, or None. A date with no year is
    taken to be the next one on or after 60 days before `today`."""
    best = None
    for kind, rx in _DATE_RES:
        for m in rx.finditer(text):
            try:
                if kind == "mdy":
                    mon, day, year = MONTHS[m.group(1).lower()[:3]], int(m.group(2)), m.group(3)
                    if year:
                        d = date(int(year), mon, day)
                    elif not m.group(1)[0].isupper():
                        continue  # "you may 5 times" is no date
                    else:
                        d = date(today.year, mon, day)
                        if d < today - timedelta(days=60):
                            d = date(today.year + 1, mon, day)
                elif kind == "dmy":
                    d = date(int(m.group(3)), MONTHS[m.group(2).lower()[:3]], int(m.group(1)))
                elif kind == "iso":
                    d = date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
                else:
                    d = date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
            except (ValueError, KeyError):
                continue
            if best is None or m.start() < best[0]:
                best = (m.start(), d)
            break  # only the first match of each kind can be the earliest
    return best[1] if best else None


def norm_url(url):
    """Compare event URLs without scheme, www, query, fragment or trailing slash."""
    p = urlparse(url or "")
    return (p.netloc.lower().removeprefix("www.") + p.path.rstrip("/")).lower()


def _words(title):
    return {w for w in re.findall(r"[a-z0-9]+", (title or "").lower()) if len(w) > 3}


def same_title(a, b):
    wa, wb = _words(a), _words(b)
    return bool(wa and wb) and len(wa & wb) / min(len(wa), len(wb)) >= 0.6


def links_on_page(html, base_url, pattern, today):
    """Every event link on a listing page: url, title and the date on its
    card. The card is the nearest enclosing element that shows a date and
    links to no other event."""
    soup = BeautifulSoup(html, "html.parser")
    rx = re.compile(pattern)

    def event_url(a):
        u = urljoin(base_url, a["href"]).split("#")[0]
        return u if rx.search(u) else None

    found = {}
    for a in soup.find_all("a", href=True):
        url = event_url(a)
        if not url:
            continue
        key = norm_url(url)
        c = found.setdefault(key, {"url": url, "title": "", "date": "", "card": ""})
        label = a.get_text(" ", strip=True)
        if label.lower() not in GENERIC_LABELS and len(label) > len(c["title"]):
            c["title"] = label
        if c["date"] and c["title"]:
            continue
        node, card = a, None
        for _ in range(8):
            node = node.parent
            if node is None or node.name in ("body", "html", "[document]"):
                break
            others = {norm_url(u) for u in (event_url(x) for x in node.find_all("a", href=True)) if u}
            if len(others) > 1:
                break
            card = node
            d = find_date(node.get_text(" ", strip=True), today)
            if d:
                c["date"] = c["date"] or d.isoformat()
                break
        if card is not None and not c["card"]:
            c["card"] = card.get_text(" ", strip=True)[:300]
        if card is not None:  # a card's heading beats a short menu label
            head = card.find(["h1", "h2", "h3", "h4", "h5"])
            text = head.get_text(" ", strip=True) if head else ""
            if len(text) > len(c["title"]):
                c["title"] = text[:150]
            elif not c["title"]:
                c["title"] = card.get_text(" ", strip=True)[:150]
    return list(found.values())


def next_page(html, base_url):
    """The listing's next-page link, if it has one."""
    soup = BeautifulSoup(html, "html.parser")
    host = urlparse(base_url).netloc
    for a in soup.find_all("a", href=True):
        rel = a.get("rel") or []
        label = a.get_text(" ", strip=True).lower()
        if "next" in rel or label in NEXT_LABELS or label.startswith("next page"):
            u = urljoin(base_url, a["href"]).split("#")[0]
            if urlparse(u).netloc == host and u.rstrip("/") != base_url.split("#")[0].rstrip("/"):
                return u
    return None


def page_date(html, today):
    """An event page's start date: schema.org Event data, then a <time>
    element, then the first date in the page's main text."""
    soup = BeautifulSoup(html, "html.parser")
    for sc in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(sc.string or "")
        except ValueError:
            continue
        items = data if isinstance(data, list) else data.get("@graph", [data]) if isinstance(data, dict) else []
        for it in items:
            if isinstance(it, dict) and "Event" in str(it.get("@type")) and it.get("startDate"):
                d = find_date(it["startDate"][:10], today)
                if d:
                    return d
    for t in soup.find_all("time"):
        d = find_date(t.get("datetime", "") or t.get_text(" ", strip=True), today)
        if d:
            return d
    for tag in soup(["script", "style", "noscript", "nav", "header", "footer", "form"]):
        tag.decompose()
    main = soup.find("main") or soup.find("article") or soup.body or soup
    return find_date(main.get_text(" ", strip=True)[:4000], today)


def in_window(c, today, until):
    """Listed events that need accounting for: dated in the window, or undated."""
    return not c["date"] or today.isoformat() <= c["date"] <= until.isoformat()


def checklist(src, html, today, until, get_html, max_pages=3, max_lookups=25):
    """The listed events in the window for one source, plus notes on
    anything that kept the list from being complete. `get_html(url)` loads
    further listing pages and the pages of undated events."""
    pattern, url = src["event_link"], src["url"]
    notes, cands, seen = [], [], set()
    for page in range(max_pages):
        on_page = links_on_page(html, url, pattern, today)
        for c in on_page:
            if norm_url(c["url"]) not in seen:
                seen.add(norm_url(c["url"]))
                cands.append(c)
        m = RESULTS_RE.search(BeautifulSoup(html, "html.parser").get_text(" ", strip=True))
        more = bool(m) and int(m.group(2)) < int(m.group(3))
        # A list sorted soonest first may go on into the window on the next
        # page; one sorted newest first (an archive) ends in the past.
        dated = [c["date"] for c in on_page if c["date"]]
        nxt = next_page(html, url)
        wants_more = more or bool(dated and today.isoformat() <= dated[-1] <= until.isoformat())
        if not nxt or not wants_more:
            if more and not nxt:
                notes.append(f"listing shows {m.group(2)} of {m.group(3)} results and has no next-page link")
            break
        try:
            url, html = nxt, get_html(nxt)
        except Exception as exc:
            notes.append(f"could not load the next listing page ({type(exc).__name__}); events past page {page + 1} unchecked")
            break
    lookups = 0
    for c in cands:
        if c["date"]:
            continue
        if lookups >= max_lookups:
            notes.append(f"{sum(1 for x in cands if not x['date'])} listed events have no date on the page; only {max_lookups} were checked")
            break
        lookups += 1
        try:
            d = page_date(get_html(c["url"]), today)
        except Exception:
            d = None
        c["date"] = d.isoformat() if d else ""
    if src.get("checklist_skip"):  # e.g. the Reagan Foundation's Simi Valley events
        drop = re.compile(src["checklist_skip"], re.I)
        cands = [c for c in cands if not drop.search(c["title"] + " " + c["card"])]
    return [c for c in cands if in_window(c, today, until)], notes


def uncovered(cands, events, skipped=()):
    """Checklist entries matching no extracted event (by URL, or by title
    within a day) and no skipped entry (by URL)."""
    urls = {norm_url(e.get("url", "")) for e in events} | {norm_url(s.get("url", "")) for s in skipped}
    out = []
    for c in cands:
        if norm_url(c["url"]) in urls:
            continue
        if any(same_title(c["title"], e.get("title", "")) and (
                not c["date"] or not e.get("date") or
                abs((date.fromisoformat(c["date"]) - date.fromisoformat(e["date"])).days) <= 1)
               for e in events):
            continue
        out.append(c)
    return out
