# Gresham House — Competitor Intelligence Monitor

A login-protected web app that continuously watches **Gresham House** and its
competitor universe (Foresight, Octopus, Schroders Greencoat, Impax, Liontrust,
ICG, Triple Point, Downing, Gore Street, Stafford and more) across public news
and RSS sources — then turns the raw flow into **classified signals, urgency
scores, trends, peer comparisons and "what should GH do about it" actions**.

Two layers, one app:

1. **Live intel monitor** (`/`) — refreshed automatically every few hours:
   priority actions ranked by urgency, a filterable live feed, weekly volume
   and share-of-voice trends, an activity heatmap, momentum movers, and a peer
   comparison table.
2. **Strategic analysis** (`/analysis`) — the deep Claude Fable 5 analyst pass
   over curated fundamentals: head-to-heads, segment battlegrounds, ranked
   market-share opportunities.

## What's inside

```
data/companies.json      Curated peer dataset (tickers, AUM, segments, financials)
data/feeds.json          Monitoring config: news queries + RSS feeds per company
data/news.json           Rolling news window (raw items, deduped)
data/signals.json        Classified signals: categories, urgency, implications, trends
data/analysis.json       Latest Claude Fable 5 strategic analysis
src/fetch_news.py        Polls Google News RSS (UK) + configured feeds per company
src/analyze_news.py      Classifies + scores signals; optional Fable 5 exec brief
src/app.py               Flask app: login, monitor UI, JSON API, background refresh
src/fetch_market_data.py Live quotes for the public tickers (Yahoo Finance)
src/run_analysis.py      The Fable 5 strategic-analysis engine
src/build_dashboard.py   Renders dashboard/index.html (the /analysis page)
templates/monitor.html   The monitor UI (self-contained, no build step)
templates/login.html     Login page
.github/workflows/       Scheduled refresh jobs (intel 3x daily, strategy weekly)
render.yaml              One-click deploy of the protected app on Render
```

## Quick start

```bash
pip install -r requirements.txt

make intel          # fetch news feeds -> classify -> data/signals.json
make serve          # http://localhost:8000  (password: gresham-house)
```

Set a real password and enable the AI brief:

```bash
export DASHBOARD_PASSWORD="something-strong"
export ANTHROPIC_API_KEY=sk-ant-...
export ENABLE_AI=1        # background refreshes also regenerate the exec brief
make serve
```

All make targets:

| Target | What it does |
|---|---|
| `make intel` | `news` + `signals`: poll feeds, classify, score, aggregate |
| `make news` | fetch RSS/news only |
| `make signals` | classify only (add `--no-ai` by running the script directly) |
| `make serve` | run the login-protected app |
| `make refresh` | strategic layer: market data → Fable 5 analysis → `/analysis` page |

## How the signal engine works

- **Sources** — per-company Google News RSS (UK edition) queries plus any
  direct RSS/Atom feeds listed in `data/feeds.json`. Feed failures never kill
  a run; they surface as feed-health warnings in the app footer. Social pages
  (LinkedIn/X) are linked per company in `feeds.json` but not scraped — their
  ToS make polling unreliable; the news layer catches the substance.
- **Classification** — rule-based patterns over title+summary into: M&A /
  corporate, fundraising, fund launches, policy & regulation, distribution /
  retail, deals / portfolio, results / NAV / flows, people moves, ESG.
- **Urgency 0–100** — category base score, boosted by deal-size mentions
  (£bn/£m), recency, whether the company is in the core top-10 rival set, peer
  tier, and segment overlap with GH (forestry, BESS, VCTs, public equity,
  housing, sustainable infra).
- **Implications** — every competitor signal gets a "so what for Gresham
  House" line from category templates; with `ANTHROPIC_API_KEY` set, Claude
  Fable 5 (`claude-fable-5`, structured output, server-side refusal fallback)
  writes the executive brief, sharper urgent actions with recommended
  responses, and a watchlist.
- **Aggregates** — weekly volume, share of voice, category-mix heatmap and
  14-day momentum, all recomputed client-side against the active filters.

## Keeping it fresh

- **In-app** — the Flask app refreshes feeds in a background thread every
  `REFRESH_MINUTES` (default 180), and the *Refresh now* button triggers an
  immediate pass.
- **GitHub Actions** — *Refresh intel feeds* runs three times a day (and on
  demand) and commits `data/news.json` + `data/signals.json`; *Refresh
  dashboard* runs the weekly Fable 5 strategic pass. Both need the
  `ANTHROPIC_API_KEY` repository secret for the AI layers; without it the
  rule-based signals still refresh.
- **Render** — `render.yaml` deploys the protected app; every commit (incl.
  the Actions refreshes) auto-deploys. Set `DASHBOARD_PASSWORD` in the Render
  dashboard before sharing the URL.

> **Note on this environment:** the initial `data/news.json` was seeded via
> web search on 2026-08-07 (real headlines, links and dates) because the
> sandbox that built this app cannot reach news domains directly. The first
> `make news` / Actions run from a normal network replaces it with live RSS
> output using the exact same schema.

## Updating the universe

- Add/remove a competitor or update fundamentals: edit `data/companies.json`.
- Change what gets monitored (queries, feeds, top-10 flag): edit
  `data/feeds.json` — `short_name` must match `companies.json`.
- Tune categories/urgency/implication templates: `src/analyze_news.py`
  (`CATEGORY_RULES`, `IMPLICATIONS`).

## Data caveats

- Signals are heuristic classifications of public news; headlines and dates
  come from the source feeds and may lag or double-count syndicated stories.
- Fundamentals in `companies.json` are hand-curated from public filings and
  press (July 2026); AUM bases differ by firm — see per-company notes.
- Gresham House has been privately held (Searchlight Capital) since Dec 2023,
  so GH comparisons use last-reported AUM and its listed vehicles (GRID.L,
  SEC.L) rather than a parent ticker.
- Nothing here is investment advice; it is an internal monitoring aid.
