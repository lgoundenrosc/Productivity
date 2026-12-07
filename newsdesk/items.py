"""The item record every collector produces, plus URL and text helpers."""
import hashlib
import html
import re
from datetime import datetime, timezone
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from . import config

TYPES = ("news", "analysis", "opinion", "report", "podcast", "official", "data")
TRACKING = re.compile(r"^(utm_|fbclid|gclid|mc_cid|mc_eid|cmpid|ref$|ref_|source$|src$|itm_|ncid|cid$|sr_share|taid|mod$|smid)", re.I)


def canonical_url(url):
    p = urlparse((url or "").strip())
    if not p.scheme:
        return url or ""
    host = p.netloc.lower()
    query = urlencode([(k, v) for k, v in parse_qsl(p.query, keep_blank_values=True) if not TRACKING.match(k)])
    path = re.sub(r"/+$", "", p.path) or "/"
    return urlunparse(("https", host, path, "", query, ""))


def item_id(url, part=""):
    """A stable id from the canonical URL, plus `part` for several items on
    one page (the awards in one day's contract announcement)."""
    key = canonical_url(url)
    key = re.sub(r"^https://www\.", "https://", key)
    return hashlib.sha1(f"{key}#{part}".encode() if part else key.encode()).hexdigest()[:16]


def clean(text, limit=None):
    """Plain text from a snippet of HTML or text."""
    text = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", text or "", flags=re.S | re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(text)
    text = re.sub(r"\s+", " ", text).strip()
    if limit and len(text) > limit:
        text = text[:limit].rsplit(" ", 1)[0] + "..."
    return text


def type_from_url(url, default):
    path = urlparse(url or "").path.lower()
    if re.search(r"/(opinion|opinions|op-ed|oped|commentary|voices|perspectives?)/", path):
        return "opinion"
    if re.search(r"/(podcasts?|episodes?)/", path):
        return "podcast"
    if re.search(r"/(analysis|insights?|research)/", path) and default == "news":
        return "analysis"
    if re.search(r"/(reports?|publications?)/|\.pdf$", path) and default in ("news", "analysis"):
        return "report"
    return default


def domain_in(url, domains):
    h = config.host_of(url)
    return any(h == d or h.endswith("." + d) for d in domains or [])


def make(src, title, url, published, dek="", author="", typ=None, paywalled=None, via=""):
    """One item. `published` is an aware datetime."""
    cfg = config.sources()
    typ = type_from_url(url, typ or src.get("type", "news"))
    pw = src.get("paywalled", False) if paywalled is None else paywalled
    item = {
        "id": item_id(url),
        "title": clean(title, 300),
        "url": url.strip(),
        "source": src["name"] if not via else config.outlet_for(url),
        "source_id": src["id"],
        "worker": src.get("worker", ""),
        "published": published.astimezone(timezone.utc).isoformat() if published else "",
        "author": clean(author, 120),
        "dek": clean(dek, 500),
        "type": typ if typ in TYPES else "news",
        "paywalled": pw is True or pw == "true",
        "paywall_partial": pw == "partial",
        "regions": list(src.get("regions") or []),
        "state_media": domain_in(url, cfg.get("state_media_domains")) or bool(src.get("official_prc")),
        "via": via,
    }
    return item


def tag_regions(item, regions_cfg):
    blob = f"{item['title']} {item['dek']}"
    for r in regions_cfg:
        if r["id"] not in item["regions"] and re.search(r["keywords"], blob):
            item["regions"].append(r["id"])
    return item


def in_window(item, start, end, slack_hours=0):
    if not item.get("published"):
        return False
    d = datetime.fromisoformat(item["published"])
    from datetime import timedelta
    return start - timedelta(hours=slack_hours) <= d <= end + timedelta(hours=slack_hours)


def excluded(url):
    return domain_in(url, config.sources().get("excluded_domains"))
