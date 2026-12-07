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

# Monthly services and domains digest

On the first weekday of each month at about 7:20am ET this emails "Defense
month: [month]", a seven-minute note on where each military service and each
warfighting domain stood at the end of the month before. It runs alongside the
weekly digests: shorter, organized by service and domain, and weighted toward
what think tanks and analysts argued.

## What it contains

1. The month in one paragraph.
2. The big argument: the one debate that drew the most serious commentary, its
   camps and what it means for money.
3. The services: Army, Navy and Marine Corps, Air Force, Space Force, and the
   Pentagon and Congress. Each gets a one-sentence bottom line, one to three
   items and a "The debate" line naming an analyst and their argument.
4. The domains: air and missile defense, maritime, space, cyber and electronic
   warfare, drones, AI and autonomy, munitions, and supply chain and industrial
   base. A story about what one service decided goes under that service. A
   domain takes what cuts across services or belongs to industry, allies or
   adversaries. Empty sections are left out.
5. Reports worth reading (up to three), with reading times.
6. Next month: dated decisions and deadlines only.
7. Footer: source health, failures, and Claude tokens and cost by stage.

Target length is 1,200 to 1,600 words. Sections, scope notes and limits are in
`config/monthly_profile.yaml`. Style rules are in `config/monthly_style.md`,
which the write step reads and the lint parses for its banned words.

## How a run works

| Stage | What happens | Model |
|---|---|---|
| Collect | 18 RSS feeds paged back through the month (Breaking Defense by service, DefenseScoop, USNI News, Naval News, SpaceNews, War on the Rocks, AEI, Atlantic Council, Mitchell, CIMSEC, MWI), plus 14 search agents, one per section, one for think tanks without feeds and one for next month's calendar | Sonnet for search |
| Triage | Each item gets a section and a 0 to 10 score, and the best 14 per section go forward | Haiku |
| Read | Full text of the top 40 free articles | none |
| Write | One call writes the digest as JSON | Opus |
| Check | Every number, name and date checked against the cited source | Sonnet |
| Lint | Em dashes, semicolons and banned words, then one rewrite pass | Sonnet |

Feeds from Defense News, Army Times, Air & Space Forces Magazine and The War
Zone show only their latest 10 items, so the search agents cover those. A run
should cost about $5 to $8. `data/monthly_state.json` records the month sent,
so a rerun doesn't send twice. If a run fails it emails a two-line note naming
the stage. If the Anthropic or Gmail secrets are missing it stops before
spending anything.

## Running by hand

```
python -m monthly.main --fetch-only --month 2026-11     # check every feed, no Claude calls
python -m monthly.main --dry-run --month 2026-11        # write out/monthly_digest.html
python -m monthly.main --only s_army,bd_land --dry-run  # some sources only
python -m monthly.main --from-json d.json --month 2026-11 --dry-run   # lint and render a prepared digest
```

From GitHub: Actions > Monthly services and domains digest > Run workflow,
with an optional month and a force switch.

Secrets: `ANTHROPIC_API_KEY`, `GMAIL_ADDRESS`, `GMAIL_APP_PASSWORD`, and
optionally `MONTHLY_DIGEST_TO` (comma-separated, defaulting to `DIGEST_TO`, then
`GMAIL_ADDRESS`). Model per stage can be changed with `MONTHLY_TRIAGE_MODEL`,
`MONTHLY_SEARCH_MODEL`, `MONTHLY_WRITE_MODEL` and `MONTHLY_CHECK_MODEL`.
