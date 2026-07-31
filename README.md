# Gresham House — Competitor Analysis Dashboard

An on-demand competitor-intelligence dashboard for **Gresham House**, the UK
specialist alternative asset manager (forestry & natural capital, new energy /
battery storage, private equity & VCTs, public equity, real assets and
sustainable infrastructure).

Every refresh runs a deep analyst pass over the peer universe using
**Claude Fable 5** (`claude-fable-5`, Anthropic's most capable model) and
rebuilds a self-contained HTML dashboard comparing Gresham House against
larger and smaller competitors, with market-share opportunities ranked and
scored.

## What's inside

```
data/companies.json      Curated peer dataset (tickers, AUM, segments, financials)
data/market_data.json    Latest fetched market quotes (optional, refreshed per run)
data/analysis.json       Latest Claude Fable 5 analyst output
src/fetch_market_data.py Pulls live quotes for the public tickers (Yahoo Finance)
src/run_analysis.py      The Fable 5 analysis engine
src/build_dashboard.py   Renders dashboard/index.html from data + analysis
dashboard/index.html     The dashboard (self-contained, open in any browser)
.github/workflows/       Manual + weekly refresh via GitHub Actions
```

## Quick start

```bash
pip install -r requirements.txt
export ANTHROPIC_API_KEY=sk-ant-...   # your key

make refresh        # fetch market data → run Fable 5 analysis → rebuild dashboard
open dashboard/index.html
```

Individual steps:

```bash
make fetch          # market data only (no API key needed)
make analyze        # Claude Fable 5 analysis only
make build          # rebuild the HTML from whatever is in data/
```

## Refreshing "any time I want"

Three ways:

1. **Locally** — `make refresh` whenever you like.
2. **GitHub Actions (manual)** — the *Refresh dashboard* workflow has a
   `workflow_dispatch` trigger: go to Actions → Refresh dashboard → Run
   workflow. Requires the `ANTHROPIC_API_KEY` repository secret.
3. **GitHub Actions (scheduled)** — the same workflow also runs weekly
   (Monday 06:30 UTC) so the dashboard never goes stale.

Each run commits the refreshed `data/` and `dashboard/index.html` back to the
branch it ran on.

## The analysis engine

`src/run_analysis.py` calls the Claude API with:

- **Model:** `claude-fable-5` — always, as requested. Thinking is always on
  for Fable 5 (no `thinking` parameter is sent), with `effort: high`.
- **Refusal fallback:** the server-side fallback to `claude-opus-4-8`
  (`server-side-fallback-2026-06-01` beta) is enabled by default, so a
  safety-classifier false positive never kills a refresh. Remove
  `--no-fallback` guard in the script if you want to disable it.
- **Structured output:** a JSON schema is enforced via
  `output_config.format`, so the dashboard build never has to parse
  free-form prose.
- **Streaming** with `get_final_message()` to avoid HTTP timeouts on long
  analyst passes.

The prompt makes the model act as a sector-specialist investment banker:
per-competitor head-to-heads, positioning, and a ranked list of market-share
opportunities with sizing, rationale, difficulty and time horizon.

## Updating the peer universe

Edit `data/companies.json` — add/remove a competitor or update fundamentals
(AUM, revenue, segments), then `make refresh`. The analysis always reasons
over whatever is in that file, so the dashboard evolves with your inputs.

## Publishing on Render

The repo ships a `render.yaml` Blueprint. One-time setup:

1. Go to [dashboard.render.com](https://dashboard.render.com) → **New** →
   **Blueprint**, connect your GitHub account and pick this repository.
2. Render reads `render.yaml` and creates a **Static Site** that builds with
   `python3 src/build_dashboard.py` and publishes the `dashboard/` folder.
3. Click **Apply**. You get a public `*.onrender.com` URL (custom domains
   supported in the site's Settings).

After that, every push to the branch — including the automated commits from
the *Refresh dashboard* GitHub Actions workflow — redeploys the site
automatically. So the full loop is: Actions runs Claude Fable 5 weekly (or on
demand) → commits refreshed data → Render redeploys within a minute or two.
Static sites are free on Render.

**Access control:** a Render static site is public to anyone with the URL.
This dashboard contains competitive strategy analysis, so if that matters,
either keep the URL private, or deploy it as a small authenticated web
service instead (e.g. swap the static site for a Python service running
`python -m http.server`-style serving behind basic auth) — happy to wire
that up if you want it.

## Data caveats

- Fundamentals in `companies.json` are hand-curated from public filings and
  press as of the date stamped in the file; verify before external use.
- Gresham House itself has been privately held (Searchlight Capital) since
  Dec 2023, so "market" comparisons for GH use last-reported AUM and the
  listed vehicles it manages (e.g. GRID.L, SEC.L) rather than a parent ticker.
- `data/analysis.json` in the repo is a seed so the dashboard renders out of
  the box; run `make refresh` to replace it with a live Fable 5 pass.
