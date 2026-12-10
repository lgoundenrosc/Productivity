"""Step 1, collect. One worker per source group. RSS first, then the page,
then headless Chromium, then a search agent. No Claude calls except the
search agents."""
import json
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from urllib.parse import urljoin, urlparse

import feedparser
from bs4 import BeautifulSoup

from . import apis, config, dates, items, llm, net

CHAIN = {"rss": ["rss", "page", "browser", "search"], "page": ["page", "browser", "search"],
         "browser": ["browser", "search"], "search": ["search"], "api": ["api"]}
SKIP_PATH = re.compile(r"/(tags?|categor(y|ies)|topics?|authors?|people|experts?|staff|page/\d+|search|subscribe|login|"
                       r"sign-?in|register|events?|about|contact|privacy|terms|careers|jobs|donate|newsletters?|"
                       r"programs?|projects?|regions?|issues?)(/|$)", re.I)
UNDATED = "undated"


class Ctx:
    """What every worker needs to know about this run."""

    def __init__(self, start, end, fetch_only=False, calendar_note="", people_note=""):
        self.start, self.end = start, end
        self.fetch_only = fetch_only
        self.calendar_note = calendar_note
        self.prof = config.profile()


# ---------- RSS ----------

def _entry_item(e, src, feed_url):
    link = e.get("feedburner_origlink") or e.get("link") or ""
    published = dates.from_struct(e.get("published_parsed") or e.get("updated_parsed"))
    if not link or not e.get("title"):
        return None
    if not published:
        return UNDATED
    summary = e.get("summary", "")
    tags = " ".join(t.get("term", "") for t in e.get("tags", []) or [])
    link = urljoin(feed_url, link)
    if src.get("discovery_only"):
        orig = e.get("originallink") or ""
        if orig.startswith("http") and config.host_of(orig) != config.host_of(link):
            it = items.make(src, e.title, orig, published, dek=summary, via=src["name"])
        elif orig.startswith("http"):
            it = items.make(src, e.title, orig, published, dek=summary, author=e.get("author", ""), typ="opinion")
        else:
            it = items.make(src, e.title, link, published, dek=summary)
            it["_aggregator"] = True
            it["_html"] = (e.get("content") or [{}])[0].get("value") or summary
    else:
        it = items.make(src, e.title, link, published, dek=summary, author=e.get("author", ""))
    it["_blob"] = f"{tags} {items.clean(summary, 600)}"
    return it


def rss_items(src, ctx):
    found, errors, ok = [], [], 0
    for f in src.get("feeds") or []:
        try:
            page = net.fetch(f)
            parsed = feedparser.parse(page.content)
            if not parsed.entries:
                raise net.FetchError("feed has no entries")
            ok += 1
            for e in parsed.entries:
                it = _entry_item(e, src, f)
                if it and it != UNDATED:
                    found.append(it)
        except Exception as exc:
            errors.append(f"{f}: {exc}"[:160])
    if not ok:
        raise net.FetchError("; ".join(errors) or "no feeds configured")
    return found, errors


# ---------- Listing pages ----------

def _same_site(h, base):
    return h == base or h.endswith("." + base) or base.endswith("." + h)


def _jsonld(soup):
    out = []

    def walk(o):
        if isinstance(o, list):
            for v in o:
                walk(v)
        elif isinstance(o, dict):
            t = o.get("@type")
            t = t if isinstance(t, list) else [t]
            if any(x in ("NewsArticle", "Article", "BlogPosting", "Report", "ScholarlyArticle", "AnalysisNewsArticle") for x in t):
                url, title = o.get("url") or o.get("mainEntityOfPage"), o.get("headline") or o.get("name")
                if isinstance(url, dict):
                    url = url.get("@id")
                if url and title and o.get("datePublished"):
                    out.append({"title": title, "url": url, "published": dates.parse(o["datePublished"]),
                                "dek": o.get("description", "")})
            for v in o.values():
                walk(v)

    for s in soup.find_all("script", type="application/ld+json"):
        try:
            walk(json.loads(s.string or ""))
        except (ValueError, TypeError):
            continue
    return [x for x in out if x["published"]]


def listing_items(html, base_url):
    """Article links with dates from a news or publications listing page.
    A date comes from the URL, a <time> tag or date text in the link's own
    card, never from a block shared with other article links."""
    soup = BeautifulSoup(html, "lxml")
    found = {x["url"]: x for x in _jsonld(soup)}
    for tag in soup(["script", "style", "noscript", "svg", "form", "iframe", "button", "select", "nav", "footer"]):
        tag.decompose()
    base = config.host_of(base_url)
    for a in soup.find_all("a", href=True):
        href = urljoin(base_url, a["href"]).split("#")[0]
        if not href.startswith("http") or href in found or href.rstrip("/") == base_url.rstrip("/"):
            continue
        path = urlparse(href).path
        if not _same_site(config.host_of(href), base) or len(path.strip("/")) < 6 or SKIP_PATH.search(path):
            continue
        heading = a.find(["h1", "h2", "h3", "h4", "h5"])
        title = (heading or a).get_text(" ", strip=True)
        if not 20 <= len(title) <= 250:
            continue
        when = dates.from_url(href)
        card = a
        if not when and heading:  # the link wraps a whole card
            t = a.find("time")
            when = dates.parse(t.get("datetime") or t.get_text(" ", strip=True)) if t else dates.parse(a.get_text(" ", strip=True))
        for _ in range(5):
            if when:
                break
            parent = card.parent
            if parent is None or parent.name in ("body", "html", "[document]"):
                break
            links = {x["href"] for x in parent.find_all("a", href=True) if len(x.get_text(strip=True)) >= 20}
            if len(links) > 2:
                break
            card = parent
            t = card.find("time")
            when = dates.parse(t.get("datetime") or t.get_text(" ", strip=True)) if t else None
            when = when or dates.parse(card.get_text(" ", strip=True))
        if not when:
            continue
        dek = card.get_text(" ", strip=True).replace(title, "", 1) if card is not a else ""
        found[href] = {"title": title, "url": href, "published": when, "dek": dek[:400]}
    return list(found.values())


def page_items(src, ctx, browser=False):
    url = src.get("url") or ""
    page = net.fetch(url, browser=browser)
    found = listing_items(page.text, page.url)
    if not found:
        raise net.FetchError("page loaded but no dated article links were found")
    return [items.make(src, f["title"], f["url"], f["published"], dek=f["dek"]) for f in found], []


# ---------- Aggregators ----------

def expand_links(it, src):
    """Links inside an aggregator's entry, credited to the outlet they
    point to. The aggregator's own item is dropped."""
    soup = BeautifulSoup(it.get("_html") or "", "lxml")
    own = config.host_of(it["url"])
    out = []
    for a in soup.find_all("a", href=True):
        href, text = a["href"], a.get_text(" ", strip=True)
        h = config.host_of(href)
        if not href.startswith("http") or len(text) < 15 or not h or _same_site(h, own):
            continue
        if re.search(r"(buttondown|substack|twitter|x\.com|linkedin|facebook|youtube|mailto|unsubscribe|"
                     r"google\.com|bing\.com|t\.co/|bit\.ly)", href):
            continue
        parent = a.find_parent(["p", "li"]) or a
        sub = items.make(src, text, href, datetime.fromisoformat(it["published"]),
                         dek=parent.get_text(" ", strip=True), via=src["name"])
        out.append(sub)
    return out


# ---------- One source ----------

def finalize(found, src, ctx):
    """Window, exclusions and the source's own filter."""
    keep = []
    flt = re.compile(src["filter"], re.I) if src.get("filter") else None
    for it in found:
        if it.get("_aggregator"):
            continue
        if items.excluded(it["url"]) or not (it.get("next_week") or items.in_window(it, ctx.start, ctx.end)):
            continue
        if flt and not flt.search(f"{it['title']} {it['dek']} {it.get('_blob', '')}"):
            continue
        for k in ("_blob", "_html", "_aggregator"):
            it.pop(k, None)
        keep.append(it)
    return keep


def collect_source(src, ctx):
    """Returns (method used, items or None when the search agent must take
    it, notes)."""
    if src.get("method") == "api":
        try:
            return "api", finalize(apis.run(src, ctx), src, ctx), []
        except Exception as exc:
            return None, [], [f"api: {type(exc).__name__}: {exc}"[:200]]
    notes = []
    for m in CHAIN[src.get("method", "rss")]:
        if m == "search":
            return "search", None, notes
        if m in ("page", "browser") and not src.get("url"):
            if not src.get("feeds"):
                continue
            src = dict(src, url="https://{}/".format(urlparse(src["feeds"][0]).netloc))
        try:
            if m == "rss":
                found, errs = rss_items(src, ctx)
            else:
                found, errs = page_items(src, ctx, browser=m == "browser")
            if src.get("discovery_only"):
                found = [sub for it in found if items.in_window(it, ctx.start, ctx.end)
                         for sub in (expand_links(it, src) if it.get("_aggregator") else [it])]
            notes += [f"{m}: {e}" for e in errs]
            return m, finalize(found, src, ctx), notes
        except Exception as exc:
            notes.append(f"{m}: {exc}"[:200])
    return None, [], notes


# ---------- Workers ----------

def _health(src, used, n, notes, status=None):
    if status is None:
        if used is None:
            status = "failed"
        elif used == "skipped":
            status = "skipped"
        else:
            status = "ok" if n else "no new items"
            if used != src.get("method"):
                status = "fallback" if n else "fallback, no new items"
    return {"worker": src["worker"], "id": src["id"], "name": src["name"], "method": src.get("method"),
            "used": used or "-", "items": n, "status": status, "detail": "; ".join(notes)[:300]}


def run_worker(name, srcs, ctx):
    """Returns (items, health rows). Every failure stays inside the worker."""
    srcs = [dict(s, worker=name) for s in srcs]
    results = []
    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(lambda s: (s, *collect_source(s, ctx)), srcs))
    found, health, pending = [], [], []
    for src, used, its, notes in results:
        if used == "search":
            pending.append((src, notes))
            continue
        if src.get("handler") == "contracts" and its is not None:
            its, extra = apis.contracts(its, src, ctx)
            if extra:
                pending.append((dict(src, contract_urls=extra), notes))
                notes = notes + [f"war.gov refused {len(extra)} daily announcement pages; the search agent reads them"]
        found += its or []
        health.append(_health(src, used, len(its or []), notes))
    if pending:
        found += _search(name, pending, ctx, health)
    return found, health


def _search(worker, pending, ctx, health):
    if ctx.fetch_only:
        for src, notes in pending:
            if src.get("contract_urls"):
                continue
            health.append(_health(src, "skipped", 0, notes + ["search agent needs ANTHROPIC_API_KEY; skipped in --fetch-only"],
                                  status="search (skipped)"))
        return []
    try:
        got, by_src = llm.search_sources(worker, [s for s, _ in pending], ctx)
    except Exception as exc:
        for src, notes in pending:
            health.append(_health(src, None, 0, notes + [f"search: {type(exc).__name__}: {exc}"[:200]]))
        return []
    for src, notes in pending:
        n = by_src.get(src["id"], 0)
        if src.get("contract_urls"):
            row = next((h for h in health if h["id"] == src["id"]), None)
            if row:
                row.update(items=row["items"] + n, used="rss + search", status="ok" if row["items"] + n else "no new items")
        else:
            health.append(_health(src, "search", n, notes))
    return [it for it in got if not items.excluded(it["url"])]


def run_all(ctx, only=None):
    workers = config.sources()["workers"]
    names = [w for w in workers if not only or w in only]
    with ThreadPoolExecutor(len(names) or 1) as pool:
        results = list(pool.map(lambda w: run_worker(w, workers[w], ctx), names))
    all_items, health, seen = [], [], set()
    for its, h in results:
        health += h
        for it in its:
            if it["id"] in seen:
                continue
            seen.add(it["id"])
            all_items.append(items.tag_regions(it, ctx.prof["regions"]))
    return all_items, health
