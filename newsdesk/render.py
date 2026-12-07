"""Step 7, render: the HTML email and leads.csv."""
import csv
import html
import io
import re

from . import config

e_ = html.escape
CONGRESS = [("budget", "Budget and appropriations"), ("ndaa", "The NDAA"), ("said", "Who said what"),
            ("bills", "Bills, hearings and nominations")]
TOPICS = [("money", "Money"), ("buyer", "The buyer"), ("warfare", "Future of warfare"), ("tech", "Technology fronts"),
          ("supply", "Supply chains and the industrial base")]
REGIONS = [("china", "China"), ("indopac", "Indo-Pacific"), ("europe", "Europe and Russia"), ("mideast", "Middle East"),
           ("arctic", "The Arctic"), ("hubs", "US hubs")]
FONT = "font-family:Georgia,serif;font-size:16px;line-height:1.45;color:#111"
H2 = '<h2 style="font-size:20px;border-bottom:1px solid #ddd;padding-bottom:4px;margin:30px 0 10px">{}</h2>'
H3 = '<h3 style="font-size:17px;margin:18px 0 6px">{}</h3>'
SMALL = "font-size:14px;color:#555"
NDAA_SEC = re.compile(r"\b(Sec(?:tion)?\.?\s*)(\d{3,4})\b")


def links(refs, docs):
    out, seen = [], set()
    for d in refs or []:
        doc = docs.get(d)
        if not doc or doc["url"] in seen:
            continue
        seen.add(doc["url"])
        label = e_(doc["source"])
        if doc.get("paywalled"):
            label += " (subscription)"
        if doc.get("state_media"):
            label += " (state media)"
        out.append(f'<a href="{e_(doc["url"])}" style="color:#1a3d6d">{label}</a>')
    return f'<span style="{SMALL}">{", ".join(out)}</span>' if out else ""


def _p(text):
    return e_(text or "").strip()


def _ndaa(text):
    return NDAA_SEC.sub(lambda m: f'<a href="https://ndaa.ai/fy2027/section-{m.group(2)}" style="color:#1a3d6d">'
                                  f'{m.group(1)}{m.group(2)}</a>', text)


def _li(text, refs, docs, lead=""):
    src = links(refs, docs)
    return f'<li style="margin:0 0 8px">{lead}{text}{" " + src if src else ""}</li>'


def build(draft, docs, meta):
    parts = [f'<div style="{FONT};max-width:680px">',
             f'<h1 style="font-size:25px;margin-bottom:4px">{e_(meta["subject"])}</h1>']
    for w in meta.get("warnings", []):
        parts.append(f'<p style="background:#fce8e6;color:#a50e0e;padding:8px 10px;border-radius:6px">{e_(w)}</p>')
    if draft.get("week_paragraph"):
        parts.append(H2.format("The week in one paragraph") + f"<p>{_p(draft['week_paragraph'])}</p>")
    if draft.get("big_ideas"):
        parts.append(H2.format("Big ideas"))
        for b in draft["big_ideas"]:
            parts.append(H3.format(_p(b["title"])) + f"<p>{_p(b['argument'])}</p><p>{_p(b['reactions'])}</p>"
                         + f"<p>{links(b['sources'], docs)}</p>")
    if draft.get("top_stories"):
        parts.append(H2.format("Top stories"))
        for t in draft["top_stories"]:
            pill = ('<span style="background:#fff4e5;color:#7a4f01;font-size:12px;font-weight:600;padding:1px 6px;'
                    'border-radius:8px;margin-right:6px">UPDATE</span>') if t.get("update") else ""
            parts.append(f'<p style="margin:0 0 14px">{pill}<b>{_p(t["headline"])}</b><br>{_p(t["what"])} '
                         f'{_p(t["why"])}<br>{links(t["sources"], docs)}</p>')
    cong = draft.get("congress") or []
    if cong:
        parts.append(H2.format("Congress"))
        for key, name in CONGRESS:
            rows = [c for c in cong if c["subsection"] == key]
            if rows:
                parts.append(H3.format(name) + "<ul style='padding-left:20px'>" + "".join(
                    _li(_ndaa(_p(c["text"])), c["sources"], docs) for c in rows) + "</ul>")
    for key, name in TOPICS:
        rows = [t for t in draft.get("topics") or [] if t["section"] == key]
        if rows:
            parts.append(H2.format(name) + "<ul style='padding-left:20px'>" + "".join(
                _li(_p(t["text"]), t["sources"], docs) for t in rows) + "</ul>")
    regs = draft.get("regions") or []
    if regs:
        parts.append(H2.format("Regions"))
        for key, name in REGIONS:
            rows = [r for r in regs if r["region"] == key]
            if rows:
                parts.append(H3.format(name) + "<ul style='padding-left:20px'>" + "".join(
                    _li(_p(r["text"]), r["sources"], docs) for r in rows) + "</ul>")
    if draft.get("perspectives"):
        parts.append(H2.format("Perspectives") + "<ul style='padding-left:20px'>" + "".join(
            _li(_p(p["text"]), p["sources"], docs, lead=f"<b>{_p(p['author'])}</b>, {_p(p['outlet'])}: ")
            for p in draft["perspectives"]) + "</ul>")
    if draft.get("deal_flow"):
        th = 'style="text-align:left;padding:4px 6px;border-bottom:1px solid #ccc;font-size:14px"'
        td = 'style="padding:4px 6px;border-bottom:1px solid #eee;font-size:14px;vertical-align:top"'
        rows = "".join(f"<tr><td {td}><b>{_p(d['company'])}</b></td><td {td}>{_p(d['what'])}</td><td {td}>{_p(d['stage'])}</td>"
                       f"<td {td}>{_p(d['investors_or_customer'])}</td><td {td}>{links(d['sources'], docs)}</td></tr>"
                       for d in draft["deal_flow"])
        parts.append(H2.format("Deal flow") + f'<table style="border-collapse:collapse;width:100%"><tr><th {th}>Company</th>'
                     f"<th {th}>What happened</th><th {th}>Stage</th><th {th}>Investors or customer</th><th {th}>Link</th></tr>"
                     f'{rows}</table><p style="{SMALL}">The same rows are attached as leads.csv.</p>')
    if draft.get("next_week"):
        parts.append(H2.format("Next week") + "<ul style='padding-left:20px'>" + "".join(
            _li(_p(n["text"]), n["sources"], docs, lead=f"<b>{_p(n['when'])}</b>: ") for n in draft["next_week"]) + "</ul>")
    if draft.get("read_in_full"):
        parts.append(H2.format("Read in full") + "<ul style='padding-left:20px'>" + "".join(
            _li(_p(r["why"]), r["sources"], docs,
                lead=f"<b>{_p(r['title'])}</b> ({_p(r['author'])}, about {r['minutes']} minutes). ")
            for r in draft["read_in_full"]) + "</ul>")
    parts.append(footer(meta))
    parts.append("</div>")
    return "".join(parts)


def footer(meta):
    out = [f'<div style="{SMALL};margin-top:36px;border-top:1px solid #ddd;padding-top:10px">',
           '<h3 style="font-size:15px;margin:6px 0">Source health</h3>']
    th = 'style="text-align:left;padding:2px 6px;border-bottom:1px solid #ccc"'
    td = 'style="padding:2px 6px;border-bottom:1px solid #eee"'
    rows = "".join(f"<tr><td {td}>{e_(w)}</td><td {td}>{s['sources']}</td><td {td}>{s['responded']}</td>"
                   f"<td {td}>{s['items']}</td><td {td}>{s['failed']}</td></tr>" for w, s in meta["health_by_worker"])
    out.append(f'<table style="border-collapse:collapse;font-size:13px"><tr><th {th}>Worker</th><th {th}>Sources</th>'
               f"<th {th}>Responded</th><th {th}>Items this week</th><th {th}>Failed</th></tr>{rows}</table>")
    if meta.get("failures"):
        out.append("<p><b>Failures</b></p><ul>" + "".join(f"<li>{e_(n)}: {e_(m)}</li>" for n, m in meta["failures"]) + "</ul>")
    usage, total = meta["usage"]
    if usage:
        rows = "".join(f"<tr><td {td}>{e_(st)}</td><td {td}>{e_(m)}</td><td {td}>{r['calls']}</td><td {td}>{r['input'] + r['cache_read'] + r['cache_write']:,}</td>"
                       f"<td {td}>{r['output']:,}</td><td {td}>{r['searches']}</td><td {td}>${r['cost']:.2f}</td></tr>"
                       for st, m, r in usage)
        out.append('<h3 style="font-size:15px;margin:14px 0 6px">Token use and cost</h3>'
                   f'<table style="border-collapse:collapse;font-size:13px"><tr><th {th}>Stage</th><th {th}>Model</th>'
                   f"<th {th}>Calls</th><th {th}>Input</th><th {th}>Output</th><th {th}>Searches</th><th {th}>Cost</th></tr>{rows}"
                   f"<tr><td {td}><b>Total</b></td><td {td}></td><td {td}></td><td {td}><b>{total['input'] + total['cache_read'] + total['cache_write']:,}</b></td>"
                   f"<td {td}><b>{total['output']:,}</b></td><td {td}><b>{total['searches']}</b></td>"
                   f"<td {td}><b>${total['cost']:.2f}</b></td></tr></table>"
                   "<p>Estimated at list prices from config/news_profile.yaml.</p>")
    for label, notes in meta.get("notes", []):
        if notes:
            out.append(f"<p><b>{e_(label)}</b></p><ul>" + "".join(f"<li>{e_(n)}</li>" for n in notes) + "</ul>")
    out.append("</div>")
    return "".join(out)


def leads_csv(draft, docs, week):
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["week", "company", "what_happened", "stage", "investors_or_customer", "source", "url"])
    for d in draft.get("deal_flow") or []:
        doc = next((docs.get(r) for r in d.get("sources", []) if docs.get(r)), None)
        w.writerow([week, d["company"], d["what"], d["stage"], d["investors_or_customer"],
                    doc["source"] if doc else "", doc["url"] if doc else ""])
    return buf.getvalue()
