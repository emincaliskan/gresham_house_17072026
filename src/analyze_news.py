#!/usr/bin/env python3
"""Turn raw news (data/news.json) into competitive signals (data/signals.json).

Two layers:

1. Rule-based (always runs, no API key needed): every item is classified into a
   signal category, scored 0-100 for urgency, and given a "so what for Gresham
   House" implication from category templates. Aggregates are computed for the
   dashboard: weekly volume, share of voice, category mix per company, movers,
   and a ranked urgent-actions list.

2. Claude Fable 5 enrichment (optional, when ANTHROPIC_API_KEY is set): the top
   recent signals + the curated universe go to claude-fable-5 for an executive
   brief, sharper urgent actions with recommended responses, and a watchlist.
   Same API conventions as run_analysis.py (structured output, server-side
   refusal fallback, streaming).
"""

import json
import os
import re
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"

MODEL = "claude-fable-5"
FALLBACK_MODEL = "claude-opus-4-8"

# --- Classification -----------------------------------------------------------

# (key, label, base urgency, compiled patterns). First match wins, so order
# matters: corporate events before generic deal chatter.
CATEGORY_RULES = [
    ("ma_corporate", "M&A / corporate", 70, [
        r"\bacqui(?:re|res|red|sition)s?\b", r"\bmerg(?:er|es|ed)\b", r"\btakeover\b",
        r"\btake[- ]private\b", r"\bstrategic review\b", r"\bwind[- ]?down\b",
        r"\bdivest", r"\bsells? (?:its |the )?(?:stake|division|business|unit)\b",
        r"\bjoint venture\b", r"\bbid(?:ding war)?\b(?!.*\bcontract\b)", r"\bbuy[- ]?out\b",
    ]),
    ("fundraising", "Fundraising", 65, [
        r"\brais(?:e|es|ed|ing)\b(?![^.]{0,25}\b(?:dividend|target|concern|guidance|forecast)s?\b)"
        r"(?=[^.]{0,60}(?:[£$€]|\bcapital\b|\bfund\b|\bbn\b|\bbillion\b|\bmillion\b|\bmn?\b))",
        r"\bfundrais", r"\b(?:first|final) clos(?:e|ing)\b",
        r"\boversubscribed\b", r"\bsubscription\b", r"\bcapital raise\b",
        r"\bcloses? (?:its |the )?fund\b", r"\btop[- ]?up offer\b", r"\bnew (?:share )?offer\b",
    ]),
    ("fund_launch", "Fund / product launch", 62, [
        r"\blaunch(?:es|ed|ing)?\b", r"\bnew fund\b", r"\bnew (?:investment )?trust\b",
        r"\bnew strategy\b", r"\bunveils?\b", r"\bfirst[- ]of[- ]its[- ]kind\b",
        r"\bLTAF\b", r"\bsemi[- ]liquid\b", r"\bevergreen fund\b",
    ]),
    ("policy_regulation", "Policy / regulation", 60, [
        r"\bFCA\b", r"\bHMRC\b", r"\btax relief\b", r"\bVCT (?:relief|rules|legislation)\b",
        r"\b(?:autumn|spring) budget\b", r"\bbudget 20\d\d\b", r"\bregulat(?:or|ion|ory)",
        r"\bconsultation\b", r"\blegislation\b",
        r"\bstamp duty\b", r"\bISA reform\b", r"\bBritish ISA\b", r"\bMansion House\b",
    ]),
    ("distribution_retail", "Distribution / retail", 55, [
        r"\bplatform\b", r"\bIFA s?\b", r"\bretail investors?\b", r"\bwealth manager\b",
        r"\badviser s?\b", r"\bdistribution (?:deal|partnership|agreement)\b",
        r"\bminimum investment\b", r"\bdemocratis",
    ]),
    ("deals_investments", "Deals / portfolio", 48, [
        r"\binvests? in\b", r"\binvestment in\b", r"\bexits?\b", r"\bportfolio company\b",
        r"\bbacks\b", r"\bfunding round\b", r"\bseries [a-e]\b", r"\bacquires? (?:a )?\d",
        r"\bMWh?\b", r"\bplanning (?:approval|permission|consent)\b", r"\benergis",
        r"\bcommission(?:ed|ing)\b", r"\bforest(?:ry)? (?:deal|purchase|estate)\b",
        r"\bcompletes? (?:the )?(?:purchase|sale|acquisition) of\b",
    ]),
    ("results_nav", "Results / NAV / flows", 42, [
        r"\bNAV\b", r"\bnet asset value\b", r"\bresults\b", r"\binterim\b",
        r"\bannual report\b", r"\b(?:full|half)[- ]year\b", r"\bdividend\b",
        r"\btrading update\b", r"\bAUM\b", r"\b(?:in|out)flows?\b", r"\bquarterly\b",
        r"\bfactsheet\b", r"\bshare buyback\b", r"\bdiscount\b",
    ]),
    ("people", "People moves", 38, [
        r"\bappoint(?:s|ed|ment)?\b", r"\bhir(?:es|ed|ing)\b", r"\bjoins? (?:as|from)\b",
        r"\bsteps? down\b", r"\bresign", r"\bpromot(?:es|ed|ion)\b", r"\bnames? new\b",
        r"\bdeparts?\b", r"\bnew (?:CEO|CIO|COO|CFO|chair|head of)\b",
    ]),
    ("esg_report", "ESG / research", 32, [
        r"\bESG\b", r"\bsustainability report\b", r"\bnet[- ]zero\b", r"\bcarbon\b",
        r"\bbiodiversity\b", r"\bimpact report\b", r"\bnatural capital\b(?!.*\bfund\b)",
        r"\bwhite ?paper\b", r"\bresearch report\b",
    ]),
]
CATEGORY_LABELS = {k: label for k, label, _, _ in CATEGORY_RULES} | {"other": "Other"}
COMPILED = [(key, base, [re.compile(p, re.I) for p in pats]) for key, _, base, pats in CATEGORY_RULES]

MONEY_BN = re.compile(r"[£$€]\s?(\d+(?:\.\d+)?)\s?(?:bn|billion)", re.I)
MONEY_M = re.compile(r"[£$€]\s?(\d+(?:\.\d+)?)\s?(?:m\b|mn\b|million)", re.I)

# "So what for Gresham House" templates per category. {company} and {segments}
# are filled per item; kept deliberately direct - this is an internal tool.
IMPLICATIONS = {
    "ma_corporate": "{company} is reshaping its platform. Corporate moves change who GH fights in {segments} - reassess the head-to-head and whether an asset, team or mandate is now in play for GH.",
    "fundraising": "{company} is competing for the same capital pool in {segments}. Check GH fundraise timing and pipeline overlap; consider accelerating a raise or sharpening differentiation before allocators commit.",
    "fund_launch": "{company} is opening a new front in {segments}. Evaluate whether GH needs a matching product, a faster follow, or a deliberate counter-position on track record and fees.",
    "policy_regulation": "Policy/regulatory development touching GH markets. Model the impact on GH products (VCT reliefs, renewables support, housing policy) and brief distribution before competitors set the narrative.",
    "distribution_retail": "{company} is pushing on distribution. Retail/wholesale shelf space is zero-sum - review GH platform coverage and IFA engagement in the affected channel.",
    "deals_investments": "{company} deployed capital in {segments}. Track pricing and asset quality - it moves entry multiples for GH pipeline deals in the same segment.",
    "results_nav": "Disclosure event at {company}. Mine it for flows, fees, margins and outlook language - direct read-across for GH's own {segments} positioning and client conversations.",
    "people": "Team change at {company}. Senior moves signal strategy shifts and create hiring or client-capture windows for GH in {segments}.",
    "esg_report": "{company} is investing in the sustainability narrative. Benchmark GH's own reporting and thought-leadership cadence in {segments}.",
    "other": "Monitor - no direct playbook, but {company} activity in {segments} can shift sentiment with shared allocators.",
}


def classify(text: str) -> tuple[str, int]:
    for key, base, patterns in COMPILED:
        if any(p.search(text) for p in patterns):
            return key, base
    return "other", 22


def magnitude_boost(text: str) -> int:
    if MONEY_BN.search(text):
        return 15
    m = MONEY_M.search(text)
    if m:
        return 8 if float(m.group(1)) >= 100 else 4
    return 0


def recency_boost(age_days: float) -> int:
    if age_days <= 2:
        return 10
    if age_days <= 7:
        return 5
    if age_days <= 30:
        return 0
    if age_days <= 60:
        return -15
    return -25


def week_start(dt: datetime) -> str:
    monday = dt.date() - timedelta(days=dt.weekday())
    return monday.isoformat()


def build_signals(news: dict, universe: dict, feeds_cfg: dict) -> dict:
    now = datetime.now(timezone.utc)
    companies = {c["short_name"]: c for c in universe["companies"]}
    gh = next(c for c in companies.values() if c.get("is_gresham"))
    gh_segments = set(gh["segments"])
    seg_labels = {s["key"]: s["label"] for s in universe["segments"]}
    core = {c["short_name"] for c in feeds_cfg["companies"] if c.get("core")}

    items = []
    for raw in news.get("items", []):
        company = companies.get(raw["company"])
        if company is None:
            continue
        text = f"{raw['title']} {raw.get('summary', '')}"
        category, base = classify(text)
        published = datetime.fromisoformat(raw["published"])
        age_days = (now - published).total_seconds() / 86400

        overlap = sorted(set(company["segments"]) & gh_segments)
        is_gh = bool(company.get("is_gresham"))
        urgency = base + magnitude_boost(text) + recency_boost(age_days)
        if not is_gh:
            urgency += 10 if raw["company"] in core else 0
            urgency += 5 if len(overlap) >= 2 else 0
            urgency += 5 if company.get("tier") == "peer" else 0
        urgency = max(0, min(100, urgency))

        seg_text = ", ".join(seg_labels[s] for s in overlap) if overlap else "adjacent markets"
        implication = None if is_gh else IMPLICATIONS[category].format(company=raw["company"], segments=seg_text)

        items.append({
            **raw,
            "category": category,
            "category_label": CATEGORY_LABELS[category],
            "urgency": urgency,
            "is_gresham": is_gh,
            "tier": company.get("tier"),
            "core": raw["company"] in core,
            "overlap_segments": overlap,
            "implication": implication,
        })

    items.sort(key=lambda x: x["published"], reverse=True)

    # --- Aggregates ---
    d30 = now - timedelta(days=30)
    d14, d28 = now - timedelta(days=14), now - timedelta(days=28)
    weekly = defaultdict(int)
    weekly_by_company = defaultdict(lambda: defaultdict(int))
    share_30d = defaultdict(int)
    category_mix = defaultdict(lambda: defaultdict(int))
    movers = defaultdict(lambda: [0, 0])  # company -> [last 14d, prior 14d]

    for it in items:
        published = datetime.fromisoformat(it["published"])
        wk = week_start(published)
        weekly[wk] += 1
        weekly_by_company[it["company"]][wk] += 1
        category_mix[it["company"]][it["category"]] += 1
        if published >= d30:
            share_30d[it["company"]] += 1
        if published >= d14:
            movers[it["company"]][0] += 1
        elif published >= d28:
            movers[it["company"]][1] += 1

    mover_rows = [
        {"company": c, "last14": v[0], "prior14": v[1], "delta": v[0] - v[1]}
        for c, v in movers.items()
    ]
    mover_rows.sort(key=lambda r: r["delta"], reverse=True)

    urgent = sorted(
        (
            it for it in items
            if not it["is_gresham"] and it["urgency"] >= 60
            and (now - datetime.fromisoformat(it["published"])).days <= 21
        ),
        key=lambda x: (-x["urgency"], x["published"]),
    )[:12]

    return {
        "generated_at": now.isoformat(timespec="seconds"),
        "source_fetched_at": news.get("fetched_at"),
        "item_count": len(items),
        "items": items,
        "aggregates": {
            "weekly_total": sorted(weekly.items()),
            "weekly_by_company": {c: sorted(w.items()) for c, w in weekly_by_company.items()},
            "share_of_voice_30d": sorted(share_30d.items(), key=lambda kv: kv[1], reverse=True),
            "category_mix": {c: dict(m) for c, m in category_mix.items()},
            "movers": mover_rows,
            "category_labels": CATEGORY_LABELS,
        },
        "urgent_actions": urgent,
    }


# --- Optional Claude Fable 5 enrichment --------------------------------------

AI_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["executive_brief", "trend_read", "urgent_actions", "watchlist"],
    "properties": {
        "executive_brief": {"type": "string", "description": "2-3 paragraphs: what actually matters in this news cycle for Gresham House, written for the GH strategy team."},
        "trend_read": {"type": "string", "description": "1 paragraph on the direction of travel across the peer set (flows, products, consolidation, policy)."},
        "urgent_actions": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["headline", "competitor", "why_it_matters", "recommended_response", "urgency"],
                "properties": {
                    "headline": {"type": "string"},
                    "competitor": {"type": "string"},
                    "why_it_matters": {"type": "string"},
                    "recommended_response": {"type": "string", "description": "Concrete first move for GH, with an owner-shaped verb (brief X, model Y, call Z)."},
                    "urgency": {"type": "string", "enum": ["act_now", "this_month", "monitor"]},
                },
            },
        },
        "watchlist": {"type": "array", "items": {"type": "string"}, "description": "Things not urgent yet but worth a standing watch."},
    },
}


def enrich_with_claude(signals: dict, universe: dict) -> dict | None:
    if not os.environ.get("ANTHROPIC_API_KEY") and not os.environ.get("ANTHROPIC_AUTH_TOKEN"):
        print("No ANTHROPIC_API_KEY set - skipping Fable 5 enrichment (rule-based signals still written).")
        return None

    import anthropic

    top = [
        {k: it[k] for k in ("company", "title", "source", "published", "category_label", "urgency", "summary")}
        for it in signals["items"][:80]
    ]
    prompt = (
        "You advise Gresham House (UK specialist alternative asset manager: forestry/natural capital, "
        "BESS/new energy, VCTs/private equity, public equity, housing, sustainable infrastructure) on "
        "competitive intelligence. Below are the last weeks of classified news signals for GH and its "
        "competitor universe, plus curated fundamentals. Produce the daily intelligence brief. Anchor every "
        "claim to a signal or fundamental in the input; do not invent events.\n\n"
        f"Today: {datetime.now(timezone.utc).date().isoformat()}\n\n"
        "## Recent signals (newest first)\n" + json.dumps(top, indent=1) +
        "\n\n## Peer fundamentals\n" + json.dumps(universe, indent=1)
    )

    client = anthropic.Anthropic()
    print(f"Running Fable 5 intelligence brief ({MODEL}, fallback {FALLBACK_MODEL}) ...")
    with client.beta.messages.stream(
        model=MODEL,
        max_tokens=16000,
        betas=["server-side-fallback-2026-06-01"],
        fallbacks=[{"model": FALLBACK_MODEL}],
        output_config={"effort": "high", "format": {"type": "json_schema", "schema": AI_SCHEMA}},
        messages=[{"role": "user", "content": prompt}],
    ) as stream:
        response = stream.get_final_message()

    if response.stop_reason in ("refusal", "max_tokens"):
        print(f"Fable 5 enrichment failed ({response.stop_reason}); keeping rule-based output.", file=sys.stderr)
        return None

    brief = json.loads(next(b.text for b in response.content if b.type == "text"))
    brief["_meta"] = {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "model_requested": MODEL,
        "model_served": response.model,
    }
    return brief


def main() -> int:
    news_path = DATA / "news.json"
    if not news_path.exists():
        print("ERROR: data/news.json missing - run src/fetch_news.py first.", file=sys.stderr)
        return 1

    news = json.loads(news_path.read_text())
    universe = json.loads((DATA / "companies.json").read_text())
    feeds_cfg = json.loads((DATA / "feeds.json").read_text())

    signals = build_signals(news, universe, feeds_cfg)

    out = DATA / "signals.json"
    previous_ai = None
    if out.exists():
        try:
            previous_ai = json.loads(out.read_text()).get("ai")
        except json.JSONDecodeError:
            pass

    if "--no-ai" in sys.argv:
        signals["ai"] = previous_ai
    else:
        signals["ai"] = enrich_with_claude(signals, universe) or previous_ai

    out.write_text(json.dumps(signals, indent=2) + "\n")
    print(
        f"Wrote {out}: {signals['item_count']} signals, "
        f"{len(signals['urgent_actions'])} urgent, AI brief: {'yes' if signals.get('ai') else 'no'}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
