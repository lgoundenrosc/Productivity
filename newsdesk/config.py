"""Paths, config files and per-stage model names."""
import os
import re
from functools import lru_cache
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
CONFIG = ROOT / "config"
DATA = ROOT / "data"
OUT = ROOT / "out"

STAGES = ("triage", "cluster", "search", "write", "check", "rewrite")


@lru_cache(maxsize=None)
def load(name):
    return yaml.safe_load((CONFIG / name).read_text())


def profile():
    return load("news_profile.yaml")


def sources():
    return load("news_sources.yaml")


def people():
    return load("news_people.yaml")


def calendar():
    return load("news_calendar.yaml")


@lru_cache(maxsize=None)
def style():
    """The style guide, passed verbatim to the write and rewrite steps."""
    return (CONFIG / "news_style.md").read_text()


def model(stage):
    """NEWS_MODEL_<STAGE> overrides the default in news_profile.yaml."""
    return os.environ.get(f"NEWS_MODEL_{stage.upper()}") or profile()["models"][stage]


def limit(key):
    return profile()["limits"][key]


def all_sources():
    """Every source with its worker name attached."""
    out = []
    for worker, srcs in sources()["workers"].items():
        for s in srcs:
            out.append(dict(s, worker=worker))
    return out


def host_of(url):
    m = re.match(r"https?://([^/]+)", url or "")
    host = (m.group(1) if m else "").lower().split(":")[0]
    return host[4:] if host.startswith("www.") else host


@lru_cache(maxsize=None)
def outlet_names():
    """host -> outlet name, from every configured source, so links found in
    aggregators and search results are credited to the right outlet."""
    names = {}
    for s in all_sources():
        for u in [s.get("url", "")] + list(s.get("feeds") or []):
            h = host_of(u)
            if h and h not in names and not s.get("discovery_only"):
                names[h] = re.sub(r"\s*\(.*?\)$", "", s["name"])
        for d in s.get("domains") or []:
            names.setdefault(d, re.sub(r"\s*\(.*?\)$", "", s["name"]))
    names.update({"war.gov": "war.gov", "defense.gov": "war.gov", "congress.gov": "Congress.gov",
                  "federalregister.gov": "Federal Register", "ndaa.ai": "ndaa.ai", "sam.gov": "SAM.gov"})
    return names


def outlet_for(url):
    h = host_of(url)
    names = outlet_names()
    while h:
        if h in names:
            return names[h]
        if "." not in h:
            break
        h = h.split(".", 1)[1]
    return host_of(url)
