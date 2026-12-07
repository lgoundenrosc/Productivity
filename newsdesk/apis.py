"""Structured sources: Congress.gov, the Federal Register, SAM.gov and the
daily war.gov contract announcements."""
import os
import re
from datetime import datetime, timedelta, timezone

import requests
from bs4 import BeautifulSoup

from tracker import gov

from . import config, dates, items, net

CONGRESS_KEEP = re.compile(
    r"defen[cs]e|armed forces|military|national defense authorization|appropriations|continuing appropriations|"
    r"drone|unmanned|critical mineral|rare earth|export control|outbound investment|China|Chinese|CCP|semiconductor|"
    r"shipbuild|maritime|space|hypersonic|acquisition|procurement|small business innovation|SBIR|STTR|AUKUS|Taiwan|"
    r"Ukraine|Israel|Golden Dome|missile|NATO|Department of War|Pentagon|nuclear|artificial intelligence|"
    r"defense production act|industrial base|munition|cyber|intelligence", re.I)
FR_DROP = re.compile(r"Privacy Act|Information Collection|Submission for OMB|Sunshine Act|Board of Visitors|"
                     r"Advisory Committee|Advisory Board|Meeting|TRICARE|Restricted Area|Danger Zone|Freedom of Information|"
                     r"Paperwork Reduction|Temporary Denial|Denial of Export Privileges|Renewing Temporary|Harmonized Tariff", re.I)
FR_AGENCIES = ["defense-department", "defense-acquisition-regulations-system", "industry-and-security-bureau",
               "state-department", "treasury-department", "foreign-assets-control-office",
               "trade-representative-office-of-united-states", "energy-department", "geological-survey",
               "executive-office-of-the-president"]
FR_ALWAYS = {"defense-acquisition-regulations-system", "industry-and-security-bureau"}
HILL_COMMITTEES = ["Armed Services", "Appropriations", "Strategic Competition", "Foreign Affairs", "Foreign Relations",
                   "Commerce, Science", "Small Business"]
SAM_OFFICES = re.compile(r"DEFENSE ADVANCED RESEARCH|DEFENSE INNOVATION UNIT|AIR FORCE RESEARCH|AFRL|AFWERX|SPACEWERX|"
                         r"OFFICE OF NAVAL RESEARCH|NAVAL RESEARCH|ARMY RESEARCH|DEVCOM|ARMY APPLICATIONS|"
                         r"SPACE DEVELOPMENT AGENCY|SPACE SYSTEMS COMMAND|MISSILE DEFENSE|SPECIAL OPERATIONS COMMAND|"
                         r"DEFENSE THREAT REDUCTION|CHIEF DIGITAL AND ARTIFICIAL|STRATEGIC CAPABILITIES", re.I)
BILL_PATHS = {"HR": "house-bill", "S": "senate-bill", "HJRES": "house-joint-resolution", "SJRES": "senate-joint-resolution",
              "HRES": "house-resolution", "SRES": "senate-resolution", "HCONRES": "house-concurrent-resolution",
              "SCONRES": "senate-concurrent-resolution"}
SRC = lambda name, typ="official", sid=None: {"id": sid or name.lower().replace(" ", "_"), "name": name, "type": typ}


def run(src, ctx):
    return {"congress": congress, "federal_register": federal_register, "sam": sam}[src["api"]](src, ctx)


def _noon(day):
    return datetime.fromisoformat(day[:10]).replace(hour=12, tzinfo=dates.ET)


def _ordinal(n):
    return f"{n}{'th' if 10 <= n % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


# ---------- Congress.gov ----------

def congress(src, ctx):
    key = os.environ.get("CONGRESS_API_KEY", "")
    num = gov._congress_number(ctx.end.date())
    out = []
    since, until = ctx.start.strftime("%Y-%m-%dT%H:%M:%SZ"), ctx.end.strftime("%Y-%m-%dT%H:%M:%SZ")
    url, params, pages = f"{gov.CONGRESS_API}/bill/{num}", {
        "format": "json", "limit": 250, "fromDateTime": since, "toDateTime": until, "sort": "updateDate+desc"}, 0
    bills = dict(src, **SRC("Congress.gov", sid=src["id"]))
    while url and pages < 10:
        r = requests.get(url, params=params, headers=gov._auth(key), timeout=60)
        r.raise_for_status()
        data = r.json()
        for b in data.get("bills", []):
            act = b.get("latestAction") or {}
            day = act.get("actionDate", "")
            if not day or day < ctx.start.date().isoformat() or not CONGRESS_KEEP.search(b.get("title", "")):
                continue
            path = BILL_PATHS.get(b.get("type", "").upper(), "bill")
            link = f"https://www.congress.gov/bill/{_ordinal(num)}-congress/{path}/{b.get('number')}"
            label = f"{b.get('type')} {b.get('number')}"
            out.append(items.make(bills, f"{label}: {b.get('title', '')}", link, _noon(day), dek=act.get("text", "")))
        url, params, pages = data.get("pagination", {}).get("next"), {}, pages + 1
    # CRS reports
    r = requests.get(f"{gov.CONGRESS_API}/crsreport", params={"format": "json", "limit": 250, "fromDateTime": since,
                     "toDateTime": until}, headers=gov._auth(key), timeout=60)
    r.raise_for_status()
    crs = dict(src, **SRC("CRS", "report", src["id"]))
    for c in r.json().get("CRSReports", []):
        if CONGRESS_KEEP.search(c.get("title", "")):
            out.append(items.make(crs, c["title"], f"https://www.congress.gov/crs-product/{c['id']}",
                                  dates.parse(c.get("publishDate")) or _noon(c.get("updateDate", "")),
                                  dek=f"{c.get('contentType', 'Report')} {c['id']}"))
    # Hearings and markups, past week and next week
    hear = dict(src, **SRC("Congress.gov hearings", sid=src["id"]))
    for h in gov.hearings(ctx.start.date(), (ctx.end + timedelta(days=7)).date(), HILL_COMMITTEES):
        when = _noon(h["date"])
        witnesses = ", ".join(h.get("speakers") or [])
        it = items.make(hear, f"{h['source']}: {h['title']}", h["url"], when,
                        dek=f"{h.get('summary', '')}. Witnesses: {witnesses}" if witnesses else h.get("summary", ""))
        if when > ctx.end:
            it.update(next_week=True, deadline=h["date"][:10])
        out.append(it)
    return out


# ---------- Federal Register ----------

def federal_register(src, ctx):
    fields = ["title", "html_url", "publication_date", "type", "agencies", "effective_on", "abstract", "document_number"]
    nxt_end = (ctx.end + timedelta(days=8)).date().isoformat()
    queries = [
        [("conditions[publication_date][gte]", ctx.start.date().isoformat()),
         ("conditions[publication_date][lte]", ctx.end.date().isoformat())],
        [("conditions[effective_date][gte]", ctx.end.date().isoformat()),
         ("conditions[effective_date][lte]", nxt_end), ("conditions[type][]", "RULE")],
    ]
    keep = re.compile(config.sources()["filters"]["defense"], re.I)
    out, seen = [], set()
    fr = dict(src, **SRC("Federal Register", sid=src["id"]))
    for q in queries:
        params = q + [("conditions[agencies][]", a) for a in FR_AGENCIES] + [("fields[]", f) for f in fields] + [("per_page", "200")]
        r = requests.get("https://www.federalregister.gov/api/v1/documents.json", params=params, timeout=60)
        r.raise_for_status()
        for d in r.json().get("results", []):
            if d["document_number"] in seen:
                continue
            seen.add(d["document_number"])
            slugs = {a.get("slug") for a in d.get("agencies", [])}
            blob = f"{d['title']} {d.get('abstract') or ''}"
            if FR_DROP.search(d["title"]) or not (slugs & FR_ALWAYS or keep.search(blob)):
                continue
            agency = next((a.get("name") for a in d.get("agencies", []) if a.get("name")), "")
            it = items.make(fr, d["title"], d["html_url"], _noon(d["publication_date"]),
                            dek=f"{d.get('type', '')} from {agency}. {d.get('abstract') or ''}")
            eff = d.get("effective_on")
            if eff and ctx.end.date().isoformat() < eff <= nxt_end:
                it.update(next_week=True, deadline=eff, dek=f"Takes effect {eff}. " + it["dek"])
            out.append(it)
    return out


# ---------- SAM.gov ----------

def sam(src, ctx):
    key = os.environ.get("SAM_API_KEY")
    if not key:
        raise net.FetchError("SAM_API_KEY not set")
    fmt = "%m/%d/%Y"
    lo, hi = ctx.end, ctx.end + timedelta(days=8)
    r = requests.get(gov.SAM_API, timeout=90, params={
        "api_key": key, "limit": 1000, "deptname": "DEPT OF DEFENSE",
        "postedFrom": (ctx.end - timedelta(days=180)).strftime(fmt), "postedTo": ctx.end.strftime(fmt),
        "rdlfrom": lo.strftime(fmt), "rdlto": hi.strftime(fmt)})
    r.raise_for_status()
    out, s = [], dict(src, **SRC("SAM.gov", sid=src["id"]))
    for o in r.json().get("opportunitiesData", []):
        office = o.get("fullParentPathName", "")
        if not SAM_OFFICES.search(office):
            continue
        due = (o.get("responseDeadLine") or "")[:10]
        it = items.make(s, o.get("title", ""), o.get("uiLink", ""), _noon(o.get("postedDate") or ctx.end.date().isoformat()),
                        dek=f"{o.get('type', 'Notice')} from {office.replace('.', ' / ')}; responses due {due}")
        it.update(next_week=True, deadline=due)
        out.append(it)
    return out[:60]


# ---------- war.gov daily contracts ----------

MONEY = re.compile(r"\$([\d,]+(?:\.\d+)?)")
BRANCH = re.compile(r"^(ARMY|NAVY|AIR FORCE|SPACE FORCE|MARINE CORPS|DEFENSE [A-Z ]+|MISSILE DEFENSE AGENCY|"
                    r"U\.S\. [A-Z ]+COMMAND|WASHINGTON HEADQUARTERS SERVICES|[A-Z][A-Z .&-]{4,60})$")


def parse_contracts(text, url, published, src):
    """Awards from one day's announcement that a seed investor should see:
    non-traditional vendors, OTAs, or $100M+ in a priority category."""
    rules = config.profile()["contracts"]
    nontrad = re.compile(r"\b(" + rules["nontraditional"] + r")\b", re.I)
    priority = re.compile(rules["priority"], re.I)
    branch, out = "", []
    for para in [p.strip() for p in re.split(r"\n\s*\n|\n(?=[A-Z][^\n]{0,80},)", text) if p.strip()]:
        if BRANCH.match(para) and len(para) < 70:
            branch = para.title()
            continue
        m = MONEY.search(para)
        if not m or " award" not in para and "contract" not in para:
            continue
        value = float(m.group(1).replace(",", ""))
        company = para.split(",")[0].strip()
        ota = re.search(r"other transaction|\bOTA\b", para, re.I)
        named = nontrad.search(para)
        big = value >= rules["min_priority_value"] and priority.search(para)
        if not (ota or named or big):
            continue
        amount = f"${value / 1e9:.1f}B" if value >= 1e9 else f"${value / 1e6:.0f}M" if value >= 1e6 else f"${value:,.0f}"
        kind = "other transaction award" if ota else "contract"
        title = f"{company}: {amount} {branch + ' ' if branch else ''}{kind}"
        it = items.make(src, title, url, published, dek=items.clean(para, 700), typ="official")
        it["id"] = items.item_id(url, f"{company}-{value}")
        it["contract"] = True
        out.append(it)
    return out


def contracts(day_items, src, ctx):
    """Reads each daily announcement in the window. Returns (awards, pages
    the search agent has to read because war.gov refused us)."""
    awards, unread = [], []
    src = dict(src, name="war.gov contracts")
    for it in day_items:
        text = None
        for browser in (False, True):
            try:
                page = net.fetch(it["url"], browser=browser)
                soup = BeautifulSoup(page.text, "lxml")
                body = soup.find(class_=re.compile("body|content", re.I)) or soup
                text = "\n\n".join(p.get_text(" ", strip=True) for p in body.find_all("p"))
                break
            except net.FetchError:
                continue
        if text:
            awards += parse_contracts(text, it["url"], datetime.fromisoformat(it["published"]), src)
        else:
            unread.append(it["url"])
    return awards, unread
