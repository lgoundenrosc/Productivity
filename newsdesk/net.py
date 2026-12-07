"""Polite HTTP: robots.txt, a per-host delay, and the events tracker's
headless Chromium for sites that need a browser."""
import threading
import time
from dataclasses import dataclass
from urllib.parse import urlparse
from urllib.robotparser import RobotFileParser

import requests

from tracker.fetch import UA, get_html

from . import config


class FetchError(Exception):
    pass


@dataclass
class Page:
    url: str
    status: int
    content: bytes
    text: str
    ctype: str


_lock = threading.Lock()
_next_slot = {}
_robots = {}


def _host(url):
    return urlparse(url).netloc.lower()


def _robots_for(url):
    """RFC 9309: a 4xx robots.txt means no restrictions; a server or network
    error means stay away."""
    p = urlparse(url)
    key = f"{p.scheme}://{p.netloc}"
    if key in _robots:
        return _robots[key]
    rp = RobotFileParser()
    try:
        r = requests.get(f"{key}/robots.txt", headers={"User-Agent": UA}, timeout=15)
        if r.status_code == 200:
            rp.parse(r.text.splitlines())
        elif 400 <= r.status_code < 500:
            rp.allow_all = True
        else:
            rp.disallow_all = True
    except requests.RequestException:
        rp.disallow_all = True
    _robots[key] = rp
    return rp


def allowed(url):
    return _robots_for(url).can_fetch("*", url)


def _wait_turn(url):
    rp = _robots_for(url)
    delay = config.limit("per_host_delay_seconds")
    try:
        delay = max(delay, min(float(rp.crawl_delay("*") or 0), 10))
    except (TypeError, ValueError):
        pass
    host = _host(url)
    with _lock:
        now = time.monotonic()
        slot = max(now, _next_slot.get(host, 0))
        _next_slot[host] = slot + delay
    if slot > now:
        time.sleep(slot - now)


def fetch(url, browser=False, timeout=30):
    """Fetch one URL. Raises FetchError when robots.txt disallows it or the
    site refuses."""
    if not url.startswith("http"):
        raise FetchError(f"not a web address: {url}")
    if not allowed(url):
        raise FetchError("robots.txt disallows it")
    _wait_turn(url)
    if browser:
        try:
            html = get_html(url, browser=True)
        except Exception as exc:
            raise FetchError(f"browser: {type(exc).__name__}: {str(exc)[:120]}") from exc
        return Page(url, 200, html.encode(), html, "text/html")
    try:
        r = requests.get(url, headers={"User-Agent": UA, "Accept": "*/*"}, timeout=timeout)
    except requests.RequestException as exc:
        raise FetchError(f"{type(exc).__name__}: {str(exc)[:120]}") from exc
    if r.status_code >= 400:
        raise FetchError(f"HTTP {r.status_code}")
    if r.encoding and r.encoding.lower() == "iso-8859-1":
        r.encoding = r.apparent_encoding
    return Page(r.url, r.status_code, r.content, r.text, r.headers.get("content-type", ""))
