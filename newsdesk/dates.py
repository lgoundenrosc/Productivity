"""Find publication dates in listing pages, URLs and feed entries."""
import re
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}
MON = r"(Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|June?|July?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)"
ISO = re.compile(r"\b(20\d\d)-(\d\d)-(\d\d)(?:[T ](\d\d):(\d\d)(?::(\d\d))?(?:\.\d+)?(Z|[+-]\d\d:?\d\d)?)?")
MDY = re.compile(MON + r"\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(20\d\d)\b", re.I)
DMY = re.compile(r"\b(\d{1,2})\s+" + MON + r"\.?,?\s+(20\d\d)\b", re.I)
NUM = re.compile(r"\b(\d{1,2})/(\d{1,2})/(20\d\d)\b")
URL_DATE = re.compile(r"/(20\d\d)[/-](\d\d)[/-](\d\d)(?:/|-|\b)")


def _mk(y, m, d, hh=12, mm=0, tz=None):
    try:
        dt = datetime(int(y), int(m), int(d), int(hh), int(mm))
    except ValueError:
        return None
    if tz in (None, ""):
        return dt.replace(tzinfo=ET)
    if tz == "Z":
        return dt.replace(tzinfo=timezone.utc)
    sign = 1 if tz[0] == "+" else -1
    tz = tz[1:].replace(":", "")
    from datetime import timedelta
    return dt.replace(tzinfo=timezone(sign * timedelta(hours=int(tz[:2]), minutes=int(tz[2:4] or 0))))


def parse(text):
    """The first date in `text`, as an aware datetime (noon ET when no time
    is given), or None."""
    if not text:
        return None
    text = str(text)
    found = []
    m = ISO.search(text)
    if m:
        y, mo, d, hh, mi, _, tz = m.groups()
        found.append((m.start(), _mk(y, mo, d, hh or 12, mi or 0, tz if hh else None)))
    m = MDY.search(text)
    if m:
        found.append((m.start(), _mk(m.group(3), MONTHS[m.group(1)[:3].lower()], m.group(2))))
    m = DMY.search(text)
    if m:
        found.append((m.start(), _mk(m.group(3), MONTHS[m.group(2)[:3].lower()], m.group(1))))
    m = NUM.search(text)
    if m:
        found.append((m.start(), _mk(m.group(3), m.group(1), m.group(2))))
    found = [f for f in found if f[1]]
    return min(found, key=lambda f: f[0])[1] if found else None


def from_url(url):
    m = URL_DATE.search(url or "")
    return _mk(*m.groups()) if m else None


def from_struct(t):
    """feedparser's time.struct_time (UTC) to an aware datetime."""
    return datetime(*t[:6], tzinfo=timezone.utc) if t else None
