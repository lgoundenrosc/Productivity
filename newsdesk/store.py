"""data/news_seen.json (hashed fingerprints of stories already sent) and
data/news_state.json (where the last run's window ended). Both are
committed by the workflow; nothing in them is readable text."""
import hashlib
import json
import re
from datetime import datetime, timedelta, timezone
from itertools import combinations

from . import config

SEEN = config.DATA / "news_seen.json"
STATE = config.DATA / "news_state.json"
STOP = set("""a an the of for to in on at by with from and or but as is are was were be been being has have had
it its this that these those after over into amid new says said say will would could may might can about than
more most up out off how why what who when where week weeks year years first last report reports news update
plans plan set sets gets get makes make takes take inside under amid against between""".split())


def tokens(text):
    """Distinctive words: names, numbers and long words, in order."""
    text = re.sub(r"\$\s?(\d+(?:\.\d+)?)\s*(?:-| )?(m|mn|million|b|bn|billion)\b",
                  lambda m: f"${m.group(1)}{m.group(2)[0].lower()}", text or "", flags=re.I)
    out = []
    for w in re.findall(r"\$?[A-Za-z0-9][A-Za-z0-9.\-']*", text):
        w = w.strip(".-'")
        lw = w.lower()
        if lw in STOP or len(lw) < 3:
            continue
        if w[0].isupper() or any(c.isdigit() for c in w) or len(lw) >= 6:
            lw = lw[:-1] if lw.endswith("s") and len(lw) > 4 else lw
            if lw not in out:
                out.append(lw)
    return out


def fingerprint(text, n=8):
    """Hashed pairs of the first n distinctive words."""
    toks = tokens(text)[:n]
    return sorted({hashlib.sha1(f"{a}|{b}".encode()).hexdigest()[:8] for a, b in combinations(sorted(toks), 2)})


def url_key(url):
    from .items import item_id
    return item_id(url)


def load_seen():
    try:
        return json.loads(SEEN.read_text())
    except FileNotFoundError:
        return {"stories": [], "urls": {}}


def match(seen, fps, urls, min_shared=3):
    """The date a matching story ran, or None."""
    for u in urls:
        d = seen["urls"].get(url_key(u))
        if d:
            return d
    fps = set(fps)
    best = None
    for rec in seen["stories"]:
        if len(fps & set(rec["k"])) >= min_shared:
            best = max(best or "", rec["d"])
    return best


def record(seen, fps, urls, day):
    seen["stories"].append({"k": list(fps), "d": day})
    for u in urls:
        seen["urls"][url_key(u)] = day


def save_seen(seen, today, keep_days=120):
    cutoff = (today - timedelta(days=keep_days)).isoformat()
    seen = {"stories": [r for r in seen["stories"] if r["d"] >= cutoff],
            "urls": {k: v for k, v in seen["urls"].items() if v >= cutoff}}
    SEEN.parent.mkdir(exist_ok=True)
    SEEN.write_text(json.dumps(seen, separators=(",", ":"), sort_keys=True) + "\n")


def load_state():
    try:
        return json.loads(STATE.read_text())
    except FileNotFoundError:
        return {}


def save_state(cutoff, subject):
    STATE.parent.mkdir(exist_ok=True)
    STATE.write_text(json.dumps({"last_cutoff": cutoff.isoformat(), "last_subject": subject}, indent=1) + "\n")


def window(now, state, days=None):
    """From the last run's cutoff to now: 7 days by default, never more
    than 14, never less than one."""
    w = config.profile()["window"]
    if days:
        return now - timedelta(days=days), now
    last = state.get("last_cutoff")
    if not last:
        return now - timedelta(days=w["default_days"]), now
    start = datetime.fromisoformat(last)
    start = max(start, now - timedelta(days=w["max_days"]))
    start = min(start, now - timedelta(days=1))
    return start, now
