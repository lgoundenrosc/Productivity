"""Collects a month of items: RSS feeds paged back through the window, then
one search agent per section. Feeds need no Claude calls."""
import re
from datetime import date, datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup

from tracker.fetch import UA, get_html, page_text


def _parse_date(text):
    text = (text or "").strip()
    if not text:
        return None
    try:
        return parsedate_to_datetime(text).astimezone(timezone.utc).date()
    except Exception:
        pass
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).date()
    except Exception:
        return None


def _clean(html_text, limit=600):
    text = BeautifulSoup(html_text or "", "html.parser").get_text(" ", strip=True)
    text = re.sub(r"\s+", " ", text)
    text = re.sub(r"The post .{0,200} appeared first on .{0,80}\.?$", "", text)
    return text[:limit].strip()


def parse_feed(xml, source):
    """Items from one RSS or Atom page: title, url, date, author, dek."""
    soup = BeautifulSoup(xml, "xml")
    items = []
    for node in soup.find_all(["item", "entry"]):
        link = node.find("link")
        url = (link.get("href") or link.text).strip() if link else ""
        when = node.find(["pubDate", "published", "updated", "dc:date"])
        author = node.find(["dc:creator", "author"])
        dek = node.find(["description", "summary", "content:encoded", "content"])
        title = node.find("title")
        items.append({
            "title": _clean(title.text if title else "", 300),
            "url": url,
            "date": _parse_date(when.text if when else ""),
            "author": _clean(author.text if author else "", 120),
            "summary": _clean(dek.text if dek else ""),
            "source": source["name"],
            "type": "analysis" if source.get("kind") == "analysis" else "news",
            "paywalled": bool(source.get("paywalled", False)),
            "hint": source.get("sections", []),
        })
    return items


def page_url(url, n):
    if n == 1:
        return url
    return url + ("&" if "?" in url else "?") + f"paged={n}"


def feed_items(source, start, end, max_pages=12, get=None):
    """Pages back through a WordPress feed until it passes the window start.
    Returns the items dated inside [start, end] and the pages read."""
    get = get or (lambda u: requests.get(u, headers={"User-Agent": UA}, timeout=30))
    kept, pages = [], 0
    for n in range(1, max_pages + 1):
        r = get(page_url(source["url"], n))
        if r.status_code == 404 and n > 1:
            break  # ran off the end of the feed
        r.raise_for_status()
        pages = n
        items = parse_feed(r.content, source)
        if not items:
            break
        dated = [i for i in items if i["date"]]
        kept += [i for i in dated if start <= i["date"] <= end]
        if dated and min(i["date"] for i in dated) < start:
            break
    return kept, pages


def excluded(url, cfg):
    host = urlparse(url).netloc.lower().removeprefix("www.")
    return any(host == d or host.endswith("." + d) for d in cfg.get("excluded_domains", []))


def paywalled(url, cfg):
    u = url.lower()
    return any(d in u for d in cfg.get("paywalled_domains", []))


def dedupe(items):
    """Drops repeats of the same URL, and the same headline from two feeds."""
    seen, out = set(), []
    for it in items:
        key_url = re.sub(r"[?#].*$", "", it["url"]).rstrip("/").lower()
        key_title = re.sub(r"\W+", " ", it["title"].lower()).strip()
        if key_url in seen or (key_title and key_title in seen):
            continue
        seen |= {key_url, key_title}
        out.append(it)
    return out


def article_text(html):
    """The paragraphs of an article page, without menus and link lists."""
    soup = BeautifulSoup(html, "html.parser")
    root = soup.find("article") or soup.find("main") or soup.body or soup
    paras = [p.get_text(" ", strip=True) for p in root.find_all("p")]
    text = "\n".join(p for p in paras if len(p) > 40)
    return text or page_text(html, "")


def full_text(item, limit):
    """The free text of one article, for the write and check steps."""
    return article_text(get_html(item["url"]))[:limit]


def as_date(value):
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None
