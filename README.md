# DC events tracker

Every Monday at about 7am ET this emails a digest of upcoming DC events worth
attending: think tank panels, defense and space industry events, congressional
hearings, and federal industry days. Claude reads each events page, pulls out
the events, scores each one against `config/profile.yaml`, and groups them by
topic. Every event is labeled IN PERSON, HYBRID, ONLINE ONLY or FORMAT NOT
LISTED. In-person events get a one-point score bonus and are listed first in
each section; online-only events lose a point. Each event has an "Add to calendar" link that opens it prefilled in
Google Calendar; clicking Save adds it.

It runs on GitHub Actions on a schedule (`.github/workflows/weekly-digest.yml`).
Nothing needs approval at run time.

## How a run works

Nine workers run in parallel, each with its own Claude calls so no single
call has to hold every page:

| Worker | Sources | Method |
|---|---|---|
| `think_tanks_defense` | CSIS, CNAS, Hudson, Atlantic Council, AEI, Mitchell, Reagan Institute | page text, Claude extracts |
| `think_tanks_tech_policy` | CSET, SCSP, RAND (DC only), Brookings, Carnegie | page text, Claude extracts |
| `other_orgs` | SpaceNews and DARPA (headless browser), AFCEA, Potomac Officers Club | page text, Claude extracts |
| `networking` | Defense Tech DC, STATION DC and Luma DC calendars, Silicon Nation newsletter, Meetup and Eventbrite searches | happy hours, meetups and VC/investor events |
| `universities` | GWU calendar API, plus a search agent for Georgetown, SAIS, the Bush School in DC, GW, GMU, UMD and UVA startup events | API and Claude web search |
| `military` | Search agent for DIU, CDAO, OSC, AFWERX, SpaceWERX, Army, Navy, Space Force, DTRA and other DoD events | Claude web search |
| `general_search` | Search agent for anything the named sources miss | Claude web search |
| `hill` | Congress.gov committee meetings, filtered to the committees in `config/sources.yaml` | API |
| `industry` | SAM.gov special notices titled "industry day" or "proposers day" | API |

Search agents use Claude's web search and page-fetch tools, then the same
extraction step as the page scrapers. Networking events aimed at affinity
groups, student-only and members-only events are filtered out or scored down.
Each worker then scores its own events. Events seen in an earlier digest are
recorded in `data/seen.json`, which the workflow commits back, so new ones get
a NEW tag. Any source that fails is listed at the bottom of the email.

AUSA, Heritage, FDD, CSBA, Axios and NDIA block automated access with
Cloudflare or Incapsula challenges, so they aren't scraped.

## Setup: secrets

Add these under the repo's Settings > Secrets and variables > Actions >
New repository secret.

| Secret | What it is | Where to get it |
|---|---|---|
| `ANTHROPIC_API_KEY` | Pays for the Claude calls that read pages and score events | console.anthropic.com > API keys (needs a payment method) |
| `CONGRESS_API_KEY` | Free key for the Library of Congress hearing schedule | api.congress.gov/sign-up |
| `SAM_API_KEY` | Free key for federal contracting notices | sam.gov > sign in > Account Details > API Key. Keys for non-government users expire every 90 days |
| `GMAIL_ADDRESS` | The Gmail account the digest is sent from | your address |
| `GMAIL_APP_PASSWORD` | A 16-character password that lets this script send mail as you | myaccount.google.com/apppasswords (needs 2-Step Verification) |
| `DIGEST_TO` | Where the digest goes | defaults to `GMAIL_ADDRESS` |

## Running by hand

```
pip install -r requirements.txt
python -m playwright install chromium
python -m tracker.main --fetch-only          # check every source loads; no Claude calls
python -m tracker.main --dry-run             # write out/digest.html; sends nothing
python -m tracker.main --only hill,industry  # run some workers only
python -m tracker.main --start 2026-11-02 --skip 2026-11-10:2026-11-14  # custom window, skip dates
python -m pytest tests                       # offline tests
```

To trigger a real send from GitHub: Actions > Weekly DC events digest > Run workflow.

## Tuning

- `config/profile.yaml`: interests, what to score up or down, the categories,
  the in-person bonus (`format_bonus`), the score cutoff and how far ahead to look.
- `config/sources.yaml`: sources, worker groups, the committee filter and the
  SAM.gov phrases.
- `TRACKER_MODEL` env var: the Claude model (default `claude-sonnet-5-5`).

# Defense news digest

Every Monday at about 6:30am ET, before the events digest, this emails a
briefing on the past week in defense: what happened, what serious people
are arguing about, and what it means for a pre-seed and seed investor in
national security. It aims for 1,500 to 2,200 words, a 10 to 12 minute read,
with a `leads.csv` of the week's early-stage companies attached.

The code is in `newsdesk/`, the workflow in
`.github/workflows/weekly-news-digest.yml`. It reuses the events tracker's
page fetching, headless Chromium, Congress.gov and SAM.gov helpers, mailer
and two-slot schedule check.

## How a run works

The window runs from the last run's cutoff (`data/news_state.json`) to now:
7 days normally, 14 at most after a missed week.

1. **Collect.** 17 workers run in parallel, one per group in
   `config/news_sources.yaml`. Each source starts on its configured method
   and falls back: RSS, then the page, then headless Chromium, then a search
   agent restricted to the source's domains (one agent per worker). Congress.gov,
   the Federal Register and SAM.gov come through their APIs. Aggregators
   (RealClearDefense, Defense Tech Daily) are followed to the outlet they
   point to. A dead source never stops the run.
2. **Triage.** Headlines and deks go to Claude Haiku 5.5 in batches of 80
   and get a 0 to 10 score against `config/news_profile.yaml`, including its
   geography rules. Items under 6 drop out.
3. **Cluster.** A deterministic pass merges near-duplicate headlines, then
   Claude Sonnet 5.5 groups items into stories, picks the best two or three
   sources (primary documents first), compares each story with
   `data/news_seen.json` (UPDATE or drop), and finds the conversations that
   the week's analysis and opinion pieces are reacting to.
4. **Read.** Full text for the top 36 stories' best free source, the
   primary documents they link to, every Big ideas trigger and two to four
   reactions, every Perspectives and Read in full candidate, and the NDAA
   sections behind Congress items (from ndaa.ai). Paywalled stories go
   forward on headline and dek only. At most 90 fetches.
5. **Write.** One Claude Opus 5.5 call writes the digest as JSON under
   `config/news_style.md`.
6. **Check.** Claude Sonnet 5.5 checks every number, name, dollar figure and
   date against the documents each item cites, and cuts or softens what they
   don't support. A deterministic lint then looks for em dashes, semicolons
   and the banned words and phrases in `config/news_style.md`, and only the
   failing sentences go back for one rewrite.
7. **Send.** The email goes out through the events tracker's mailer, and
   the workflow commits `data/news_seen.json` (hashed fingerprints, nothing
   readable) and `data/news_state.json`. Digests, drafts and leads are never
   committed or uploaded.

If fewer than half the sources returned items, the digest goes out with a
warning at the top. If a run fails, or nothing clears triage, a two-line
email names the stage and the error instead. The footer lists source health
by worker, every failure, token use and estimated cost by stage, and any
name in `config/news_people.yaml` that no longer matches its committee's
page.

## Sources

| Worker | What it covers |
|---|---|
| `trade` | Breaking Defense, Defense News, DefenseScoop, Defense One, The War Zone, USNI News and 24 more defense trade outlets |
| `venture` | Tectonic, Payload, Defense Tech and Acquisition, Crunchbase, TechCrunch, Sifted and investor publications |
| `official` | war.gov releases and daily contracts, DIU, DARPA, OSC, the service innovation offices, SBIR, SAM.gov, the Federal Register, BIS, Treasury, the White House, DOE, USGS, EXIM, DFC |
| `congress` | Congress.gov (bills, CRS reports, hearings), ndaa.ai, HASC, SASC, appropriations, floor schedules, OMB, GAO, CBO, Roll Call, The Hill, Punchbowl |
| `research` | US and international think tanks and their regional programs |
| `perspectives` | War on the Rocks, Foreign Affairs, Lawfare, the war colleges' journals, independent analysts and podcasts |
| `space`, `ai`, `supply` | Space trade press; AI, chips and cyber; minerals, manufacturing and maritime |
| `china`, `indopac`, `europe`, `mideast`, `arctic`, `hubs` | One or two local outlets per country, plus a search of the big think tanks' regional programs |
| `majors` | Reuters, AP, Bloomberg, WSJ, NYT, Washington Post, Semafor and CNBC through a search agent |
| `general_search` | A sweep for anything the named sources missed |

Sites that block automated access (Cloudflare, Akamai or Incapsula, checked
from a cloud runner with plain HTTP and Chromium) start on the search
agent. Each one's reason is in a `note` in `config/news_sources.yaml`.
Army Recognition, Defence Blog, IDRW, EurAsian Times, Bulgarian Military,
Military Watch Magazine and ZeroHedge are never used. State media is cited
only for what a government says.

## Secrets

The digest reuses the events tracker's secrets (`ANTHROPIC_API_KEY`,
`GMAIL_ADDRESS`, `GMAIL_APP_PASSWORD`, `DIGEST_TO`, `CONGRESS_API_KEY`,
`SAM_API_KEY`) and adds one:

| Secret | What it is |
|---|---|
| `NEWS_DIGEST_TO` | Where the defense digest goes, comma-separated. Defaults to `DIGEST_TO`, then `GMAIL_ADDRESS`. Add the partners here. |

Without `SAM_API_KEY` the Next week section loses the solicitations closing
next week; everything else still runs.

## Running by hand

```
python -m newsdesk.main --fetch-only         # every source, no Claude calls; writes out/news_health.md
python -m newsdesk.main --dry-run --days 7   # writes out/news_digest.html and out/leads.csv; sends nothing
python -m newsdesk.main --preview            # emails it with [Preview] in the subject; records nothing
python -m newsdesk.main --only trade,congress --dry-run
python -m pytest tests                       # offline tests for both digests
```

From GitHub: Actions > Weekly defense news digest > Run workflow. Preview is
on by default, so a manual run doesn't move the window or mark stories as
sent. Uncheck it for a real send. Scheduled runs only fire from the default
branch.

## Tuning

- `config/news_profile.yaml`: the reader, boost, penalize and geography
  text, triage cutoffs, fetch and search caps, models and prices, and the
  style lint's allowlist.
- `config/news_sources.yaml`: sources, methods, feeds, filters and notes.
- `config/news_people.yaml`: who holds each role. The 120th Congress is
  seated on 2027-01-03, so update the committee rows then.
- `config/news_calendar.yaml`: recurring events and publications. Add each
  year's dates as they're announced.
- `config/news_style.md`: the style guide, passed verbatim to the write and
  rewrite steps. The lint reads its banned words and phrases from it.
- Models: `NEWS_MODEL_TRIAGE` (default `claude-haiku-5-5`),
  `NEWS_MODEL_CLUSTER`, `NEWS_MODEL_SEARCH`, `NEWS_MODEL_CHECK` and
  `NEWS_MODEL_REWRITE` (default `claude-sonnet-5-5`), and `NEWS_MODEL_WRITE`
  (default `claude-opus-5-5`).
