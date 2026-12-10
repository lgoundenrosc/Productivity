"""Step 4, read. Full text for the top stories' best free sources, the
primary documents behind them, every Big ideas trigger and reaction, every
Perspectives and Read in full candidate, and the NDAA sections behind
Congress items. Paywalled stories stay on headline and dek."""
import io
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from . import config, items, net

BOT_WALL = re.compile(r"CAPTCHA|flagged as potentially automated|verify you are human|security verification|"
                      r"Access Denied|enable JavaScript and cookies", re.I)
PAYWALL = re.compile(r"subscribe to (continue|read)|subscribers only|to continue reading|already a subscriber|"
                     r"this (article|content) is (only )?(for|available to) (paid )?subscribers|sign in to read|"
                     r"create a free account to continue|unlock this article", re.I)
NDAA_SEC = re.compile(r"\b(?:sec(?:tion)?\.?|§)\s*(\d{3,4})\b", re.I)
BOILERPLATE = re.compile(r"\(Opens in new window\)|^(Share|Copied|Advertisement|Sign up|Subscribe|Related:|Read more|"
                         r"Click here|Follow us|Listen to this|Get the latest|Copyright|All rights reserved)", re.I)
DROP = ["script", "style", "noscript", "svg", "nav", "header", "footer", "aside", "form", "iframe", "button",
        "figure", "select"]


class Docs:
    """Numbered documents (D1, D2, ...) that the writer cites and the
    checker verifies against."""

    def __init__(self):
        self.docs, self.by_url, self.lock, self.n = {}, {}, threading.Lock(), 0

    def add(self, it, text="", kind="dek"):
        key = it["id"] if it.get("contract") else items.canonical_url(it["url"])
        with self.lock:
            if key in self.by_url:
                d = self.docs[self.by_url[key]]
                if text and len(text) > len(d["text"]):
                    d.update(text=text, kind=kind)
                return d["id"]
            self.n += 1
            did = f"D{self.n}"
            self.docs[did] = {"id": did, "url": it["url"], "source": it["source"], "title": it["title"],
                              "published": it.get("published", "")[:10], "type": it.get("type", "news"),
                              "paywalled": it.get("paywalled", False), "state_media": it.get("state_media", False),
                              "author": it.get("author", ""), "dek": it.get("dek", ""), "text": text, "kind": kind}
            self.by_url[key] = did
            return did

    def get(self, did):
        return self.docs.get(did)

    def drop(self, did):
        with self.lock:
            self.docs.pop(did, None)
            self.by_url = {k: v for k, v in self.by_url.items() if v != did}


def article_text(html, url):
    """Main body text and the links inside it."""
    soup = BeautifulSoup(html, "lxml")
    for t in soup(DROP):
        t.decompose()
    cands = soup.select("article, [itemprop=articleBody], main, .entry-content, .article-body, .article__body, "
                        ".post-content, .story-body, #content, .content")
    best = max(cands, key=lambda n: sum(len(p.get_text()) for p in n.find_all("p")), default=None) or soup
    paras = [p.get_text(" ", strip=True) for p in best.find_all(["p", "li", "h2", "h3", "blockquote"])]
    text = "\n".join(p for p in paras if len(p) > 30 and not BOILERPLATE.search(p))
    if len(text.split()) < 150:
        text = "\n".join(p.get_text(" ", strip=True) for p in soup.find_all("p") if len(p.get_text()) > 30)
    links = [urljoin(url, a["href"]) for a in best.find_all("a", href=True)]
    return text, links


def pdf_text(content, pages=15):
    from pypdf import PdfReader
    reader = PdfReader(io.BytesIO(content))
    return "\n".join((p.extract_text() or "") for p in reader.pages[:pages])


class Reader:
    def __init__(self, docs, blocked_sources):
        self.docs = docs
        self.blocked = blocked_sources
        self.budget = config.limit("max_article_fetches")
        self.used = 0
        self.lock = threading.Lock()
        self.failures = []
        self.links = {}

    def _take(self):
        with self.lock:
            if self.used >= self.budget:
                return False
            self.used += 1
            return True

    def read(self, it, chars):
        """Fetch and register one item. Returns its doc id."""
        if it.get("paywalled") or it.get("source_id") in self.blocked or it.get("contract"):
            return self.docs.add(it)
        if not self._take():
            return self.docs.add(it)
        try:
            page = net.fetch(it["url"])
            if "pdf" in page.ctype or it["url"].lower().endswith(".pdf"):
                text, links = pdf_text(page.content), []
            else:
                text, links = article_text(page.text, page.url)
            if BOT_WALL.search(text[:2000]) and len(text.split()) < 600:
                raise net.FetchError("the site served a bot check instead of the article")
            if PAYWALL.search(text[:3000]) and len(text.split()) < 400 or len(text.split()) < 60:
                it = dict(it, paywalled=it.get("paywall_partial") or it.get("paywalled"))
                return self.docs.add(it)
            self.links[it["url"]] = links
            return self.docs.add(it, text[:chars], kind="full")
        except Exception as exc:
            self.failures.append((it["source"], f"full text: {exc}"[:160]))
            return self.docs.add(it)

    def primary_link(self, it):
        doms = config.profile()["primary_domains"]
        own = config.host_of(it["url"])
        for link in self.links.get(it["url"], []):
            h = config.host_of(link)
            if h and h != own and any(h == d or h.endswith(d if d.startswith(".") else "." + d) for d in doms):
                if not re.search(r"/(about|contact|privacy|search|subscribe)", link):
                    return link
        return None


def run(stories, convs, persp, rif, blocked_sources):
    prof = config.profile()
    lim = prof["limits"]
    docs = Docs()
    r = Reader(docs, blocked_sources)
    must, ranked = [], []
    for c in convs:
        if c["trigger_item"]:
            must.append((c["trigger_item"], lim["report_chars"], c, "trigger"))
        for it in [x for x in c["reactions"] if not x.get("paywalled")][:4]:
            must.append((it, lim["report_chars"], c, "reaction"))
    for it in persp + rif:
        must.append((it, lim["report_chars"], None, None))
    n_top = prof["cluster"]["read_top_stories"]
    for rank, s in enumerate(stories):
        free = [b for b in s["best"] if not b.get("paywalled") and b.get("source_id") not in blocked_sources]
        primary = next((it for it in s["items"] if it["type"] in ("official", "data")), None)
        if rank < n_top or s["section"] == "congress":
            target = free[0] if free else s["best"][0]
            (must if s["section"] == "congress" else ranked).append((target, lim["article_chars"], s, "best"))
            if primary and primary is not target:
                must.append((primary, lim["article_chars"], s, "primary"))

    def go(job):
        it, chars, owner, role = job
        did = r.read(it, chars)
        if owner is not None:
            owner.setdefault("docs", [])
            if did not in owner["docs"]:
                owner["docs"].append(did)
        return job, did

    with ThreadPoolExecutor(8) as pool:
        done = list(pool.map(go, must + ranked))
    # Primary documents linked from the articles we read
    extra = []
    for (it, chars, owner, role), did in done:
        if role in ("best", "trigger") and owner is not None:
            link = r.primary_link(it)
            if link:
                src = {"id": "primary", "name": config.outlet_for(link), "type": "official"}
                extra.append((items.make(src, f"Primary document linked from {it['source']}", link, None), owner))
    # NDAA sections named in Congress items
    for s in stories:
        if s["section"] != "congress":
            continue
        blob = " ".join(it["title"] + " " + it["dek"] for it in s["items"])
        if "NDAA" in blob or "defense authorization" in blob.lower():
            for sec in list(dict.fromkeys(NDAA_SEC.findall(blob)))[:3]:
                src = {"id": "ndaa_ai", "name": "ndaa.ai", "type": "data"}
                extra.append((items.make(src, f"FY2027 NDAA section {sec}", f"https://ndaa.ai/fy2027/section-{sec}", None), s))
    fresh, seen_urls = [], set(docs.by_url)
    for it, owner in extra:
        key = items.canonical_url(it["url"])
        if key not in seen_urls:
            seen_urls.add(key)
            fresh.append((it, owner))
    extra = fresh
    with ThreadPoolExecutor(6) as pool:
        for (it, owner), did in zip(extra, pool.map(lambda e: r.read(e[0], lim["article_chars"]), extra)):
            if docs.get(did)["kind"] == "full":
                owner.setdefault("docs", []).insert(0, did)
            else:
                docs.drop(did)
    # Every other item in a story is still citable on its headline and dek
    for s in stories:
        s.setdefault("docs", [])
        for it in s["best"] + s["items"]:
            did = docs.add(it)
            if did not in s["docs"]:
                s["docs"].append(did)
    for c in convs:
        c.setdefault("docs", [])
        for it in ([c["trigger_item"]] if c["trigger_item"] else []) + c["reactions"]:
            did = docs.add(it)
            if did not in c["docs"]:
                c["docs"].append(did)
    return docs, r.used, r.failures
