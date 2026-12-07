"""Renders the digest JSON as an email-safe HTML page."""
import html

e_ = html.escape
FONT = "font-family:Georgia,serif;font-size:16px;line-height:1.45;color:#111"
GREY = "color:#666;font-size:13px"


def _links(links):
    parts = [f'<a href="{e_(l["url"])}" style="color:#1a3d6d">{e_(l["label"] or "source")}</a>'
             for l in links or [] if l.get("url")]
    return f' <span style="{GREY}">{" · ".join(parts)}</span>' if parts else ""


def _lead(text):
    """A bold run-in headline, closed with a period so it doesn't run into the body."""
    text = text.strip()
    return f"<b>{e_(text if text[-1:] in '.?!\"' else text + '.')}</b>"


def _h2(text):
    return (f'<h2 style="font-size:20px;border-bottom:2px solid #1a3d6d;padding-bottom:4px;'
            f'margin:30px 0 10px 0">{e_(text)}</h2>')


def _section(sec, name):
    out = [f'<h3 style="font-size:17px;margin:22px 0 6px 0;color:#1a3d6d">{e_(name)}</h3>']
    if sec.get("bottom_line"):
        out.append(f'<p style="margin:0 0 8px 0"><b>{e_(sec["bottom_line"])}</b></p>')
    for it in sec.get("items", []):
        out.append(f'<p style="margin:0 0 8px 0">{_lead(it["headline"])} '
                   f'{e_(it["body"])}{_links(it.get("links"))}</p>')
    debate = sec.get("debate") or {}
    if debate.get("text"):
        out.append(f'<p style="margin:0 0 8px 0;padding-left:10px;border-left:3px solid #c9a227">'
                   f'<i>The debate:</i> {e_(debate["text"])}{_links(debate.get("links"))}</p>')
    return "".join(out)


def build(d, profile, month_label, window, footer=None):
    """d is the digest JSON from the write step (or a hand-built one)."""
    start, end = window
    names = {s["id"]: s["name"] for s in profile["services"] + profile["domains"]}
    by_id = {s["id"]: s for s in d.get("sections", [])}
    minutes = profile["length"]["reading_minutes"]
    parts = [f'<div style="{FONT};max-width:680px">',
             f'<h1 style="font-size:26px;margin-bottom:2px">Defense month: {e_(month_label)}</h1>',
             f'<p style="{GREY};margin-top:0">The services and the warfighting domains, '
             f'{start:%b} {start.day} to {end:%b} {end.day}. About {minutes} minutes.</p>',
             f'<p>{e_(d["month_paragraph"])}</p>']

    big = d.get("big_argument") or {}
    if big.get("argument"):
        parts += [_h2("The big argument"),
                  f'<p style="margin:0 0 8px 0">{_lead(big["title"])} {e_(big["argument"])}</p>',
                  f'<p style="margin:0 0 8px 0">{e_(big["camps"])}{_links(big.get("links"))}</p>']

    for group, specs in (("The services", profile["services"]), ("The domains", profile["domains"])):
        secs = [by_id[s["id"]] for s in specs if s["id"] in by_id and (
            by_id[s["id"]].get("items") or (by_id[s["id"]].get("debate") or {}).get("text"))]
        if secs:
            parts.append(_h2(group))
            parts += [_section(s, names[s["id"]]) for s in secs]

    if d.get("reports"):
        parts.append(_h2("Reports worth reading"))
        for r in d["reports"]:
            who = ", ".join(filter(None, [r.get("authors"), r.get("org")]))
            mins = f", about {r['minutes']} minutes" if r.get("minutes") else ""
            parts.append(f'<p style="margin:0 0 8px 0"><a href="{e_(r["url"])}" style="color:#1a3d6d">'
                         f'<b>{e_(r["title"])}</b></a> <span style="{GREY}">{e_(who)}{mins}</span><br>'
                         f'{e_(r["why"])}</p>')

    if d.get("next_month"):
        parts.append(_h2("Next month"))
        rows = "".join(
            f'<tr><td style="padding:3px 12px 3px 0;vertical-align:top;white-space:nowrap"><b>{e_(x["date"])}</b></td>'
            f'<td style="padding:3px 0">{e_(x["what"])}'
            + (f' <a href="{e_(x["url"])}" style="{GREY}">source</a>' if x.get("url") else "")
            + "</td></tr>" for x in d["next_month"])
        parts.append(f'<table style="{FONT};border-collapse:collapse">{rows}</table>')

    if footer:
        parts.append(f'<div style="{GREY};margin-top:32px;border-top:1px solid #ddd;padding-top:8px">{footer}</div>')
    parts.append("</div>")
    return "".join(parts)


def footer_html(health, failures, cost_rows=None, cost_total=None, warnings=()):
    """Source health, failures and Claude cost by stage."""
    out = []
    for w in warnings:
        out.append(f'<p style="color:#a50e0e"><b>{e_(w)}</b></p>')
    if health:
        out.append("<p><b>Sources.</b> " + e_(" · ".join(f"{n}: {c}" for n, c in health)) + "</p>")
    if failures:
        out.append("<p><b>Failed.</b> " + e_(" · ".join(f"{n} ({m})" for n, m in failures)) + "</p>")
    if cost_rows:
        rows = " · ".join(f"{s} ({m}): {i:,} in, {o:,} out" + (f", {n} searches" if n else "")
                         + f", ${c:.2f}" for s, m, i, o, n, c in cost_rows)
        out.append(f"<p><b>Claude use.</b> {e_(rows)}. Total about ${cost_total:.2f}.</p>")
    return "".join(out)
