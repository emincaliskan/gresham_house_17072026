# Gresham House — Competitor Analysis Dashboard & Pitch Screener

An on-demand competitor-intelligence dashboard **and startup pitch screener**
for **Gresham House**, the UK specialist alternative asset manager (forestry &
natural capital, new energy / battery storage, private equity & VCTs, public
equity, real assets and sustainable infrastructure).

Every refresh runs a deep analyst pass over the peer universe using
**Claude Fable 5** (`claude-fable-5`, Anthropic's most capable model) and
rebuilds a self-contained HTML dashboard comparing Gresham House against
larger and smaller competitors, with market-share opportunities ranked and
scored.

## What's inside

```
data/companies.json             Curated peer dataset (tickers, AUM, segments, financials)
data/market_data.json           Latest fetched market quotes (optional, refreshed per run)
data/analysis.json              Latest Claude Fable 5 analyst output
data/gresham_house_policy.json  Encoded GH screening policy (mandate, exclusions, hurdles)
data/market_trends.json         Per-segment market-trend + exit-multiple assumptions
src/fetch_market_data.py        Pulls live quotes for the public tickers (Yahoo Finance)
src/run_analysis.py             The Fable 5 competitor-analysis engine
src/build_dashboard.py          Renders dashboard/index.html from data + analysis
src/extract_pitch.py            Pitch text extraction (.pptx / .pdf)
src/analyze_pitch.py            Fable 5 pitch screen + heuristic fallback + CLI
src/roi_engine.py               Deterministic bear/base/bull MOIC & IRR scenarios
src/pitch_app.py                Flask web app: upload a pitch, get the screen report
templates/pitch_*.html          Pitch Screener UI
tests/test_pitch_screener.py    Smoke tests (run without an API key)
dashboard/index.html            The dashboard (self-contained, open in any browser)
.github/workflows/              Manual + weekly refresh via GitHub Actions
```

## Pitch Screener

Upload a startup pitch document (`.pptx` or `.pdf`) and get an investment
screen for Gresham House:

1. **Extraction** — deck text is pulled out per slide/page
   (`python-pptx` / `pypdf`).
2. **Analysis** — **Claude Fable 5** (same API conventions as the dashboard
   engine: structured output, streaming, server-side fallback to
   `claude-opus-4-8`) extracts company facts and financials, checks the pitch
   against `data/gresham_house_policy.json` (mandate segments, geography,
   stage, ticket size, sustainability requirements, hard exclusions, red
   flags) and assesses portfolio/competitive fit against
   `data/companies.json`.
3. **ROI** — a deterministic engine (`src/roi_engine.py`) prices the round
   under bear/base/bull scenarios using the per-segment market-trend
   assumptions in `data/market_trends.json` (CAGR, exit multiples, dilution),
   producing MOIC and IRR plus a probability-weighted expected outcome tested
   against the GH growth-equity hurdle (3.0x / 25% IRR).
4. **Verdict** — pursue / monitor / decline. Hard policy exclusions force a
   decline; a "pursue" that misses the ROI hurdle is downgraded to monitor.
   Every default applied to a missing input is listed on the report.

```bash
make pitch-app                      # web UI on http://localhost:5000
make screen DECK=path/to/deck.pptx  # headless JSON report
make test                           # smoke tests (no API key needed)
```

Without `ANTHROPIC_API_KEY` the app runs in a clearly-labelled **heuristic
mode** (keyword exclusion screen + regex financials) so the ROI engine and UI
still work; set the key for the full Fable 5 analysis. Uploaded decks and
generated reports are stored under `data/pitch_uploads/` and
`data/pitch_reports/` (both gitignored).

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

The repo ships a `render.yaml` Blueprint defining **two services**:

- `gresham-house-competitor-dashboard` — Static Site serving `dashboard/`.
- `gresham-house-pitch-screener` — Python Web Service (gunicorn) running the
  Pitch Screener app.

One-time setup:

1. Go to [dashboard.render.com](https://dashboard.render.com) → **New** →
   **Blueprint**, connect your GitHub account and pick this repository.
2. Render reads `render.yaml` and creates both services. For the Pitch
   Screener it prompts for three environment variables:
   - `ANTHROPIC_API_KEY` — required for the full Claude Fable 5 analysis
     (without it the app runs in heuristic mode);
   - `PITCH_APP_USER` / `PITCH_APP_PASS` — set both to put the app behind
     HTTP basic auth (recommended: every upload spends API credit, so don't
     leave it open to anyone with the URL).
3. Click **Apply**. Each service gets a public `*.onrender.com` URL — the
   screener's will be `https://gresham-house-pitch-screener.onrender.com`
   (exact name shown in the service page; custom domains supported).

Notes for the screener service: uploads and generated reports live on the
instance's ephemeral disk, so they reset on redeploy (fine for screening;
download the JSON if you need to keep it), and the free plan spins down when
idle — the first request after a quiet spell takes ~30s to wake.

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
