#!/usr/bin/env python3
"""Screen a startup pitch document against Gresham House policy and portfolio.

Pipeline (also used by the web app in src/pitch_app.py):

  extract_pitch.extract_text()  ->  deck text
  analyze_*()                   ->  structured screen (facts, policy, portfolio fit)
  roi_engine.compute_roi()      ->  deterministic bear/base/bull MOIC & IRR
  combine into a final report with a verdict

The screen runs on Claude Fable 5 (claude-fable-5) with the same deliberate API
choices as src/run_analysis.py: no `thinking` parameter (always on for Fable 5),
server-side refusal fallback to claude-opus-4-8, structured output enforced via
output_config.format, and streaming with get_final_message(). When no API key is
present the app degrades to a clearly-labelled keyword heuristic so the
deterministic ROI maths and exclusion screening still work.

CLI: python3 src/analyze_pitch.py <deck.pptx|deck.pdf> [out.json]
"""

from __future__ import annotations

import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from extract_pitch import extract_text
from roi_engine import compute_roi, hurdle_check, load_trends

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"

MODEL = "claude-fable-5"
FALLBACK_MODEL = "claude-opus-4-8"

SEGMENT_KEYS = ["forestry", "new_energy", "sus_infra", "real_assets", "pe_vct", "public_equity", "none"]

SYSTEM_PROMPT = """\
You are the investment-screening analyst for Gresham House, the UK specialist
alternative asset manager (forestry & natural capital, new energy / battery
storage, sustainable infrastructure, real assets & housing, private equity &
VCTs, public equity). You triage inbound startup pitch documents.

Standards:
- Extract only what the document supports; never invent figures. Where you
  normalise currency to GBP, say so in extraction_notes (use ~USD 0.78, EUR 0.85).
- Judge the pitch against the supplied Gresham House policy JSON: mandate
  segments and appetite, geography, stage, ticket size, sustainability
  requirements, hard exclusions, cautionary flags and red flags. Cite evidence
  (slide/page) for every exclusion or red flag you trigger.
- Assess portfolio fit against the supplied Gresham House portfolio and peer
  universe: real synergies with existing GH platforms (GRID/BESS, Molpus/
  forestry, SUSI/energy-transition infra, housing, VCTs), conflicts with
  existing holdings, and which competitors would likely contest the deal.
- Be sceptical of hockey-stick projections; prefer contracted or historical
  numbers over forecasts when filling the financial fields.
- financials fields are for the ROI engine: report the CURRENT annual revenue
  (or null if pre-revenue), the amount being raised, and valuation, all in GBP
  millions; growth_rate is an annual fraction (0.4 = 40%/yr) based on credible
  historical or contracted growth, not aspirational forecasts.
"""

OUTPUT_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "company", "financials", "segment_fit", "policy_check",
        "portfolio_fit", "strengths", "risks", "recommendation",
    ],
    "properties": {
        "company": {
            "type": "object",
            "additionalProperties": False,
            "required": ["name", "one_liner", "sector_description", "hq_location", "stage"],
            "properties": {
                "name": {"type": "string"},
                "one_liner": {"type": "string"},
                "sector_description": {"type": "string"},
                "hq_location": {"type": "string", "description": "Location as stated, or 'not stated'."},
                "stage": {"type": "string", "description": "e.g. pre-seed, seed, Series A, growth, profitable SME."},
            },
        },
        "financials": {
            "type": "object",
            "additionalProperties": False,
            "required": [
                "raise_gbp_m", "pre_money_gbp_m", "post_money_gbp_m",
                "revenue_gbp_m", "growth_rate", "extraction_notes",
            ],
            "properties": {
                "raise_gbp_m": {"type": ["number", "null"], "description": "Amount being raised, GBP millions."},
                "pre_money_gbp_m": {"type": ["number", "null"]},
                "post_money_gbp_m": {"type": ["number", "null"]},
                "revenue_gbp_m": {"type": ["number", "null"], "description": "Current annual revenue/ARR, GBP millions; null if pre-revenue."},
                "growth_rate": {"type": ["number", "null"], "description": "Credible annual revenue growth as a fraction."},
                "extraction_notes": {"type": "string", "description": "Where each figure came from, currency conversions, and what was ignored as aspirational."},
            },
        },
        "segment_fit": {
            "type": "object",
            "additionalProperties": False,
            "required": ["primary_segment", "rationale"],
            "properties": {
                "primary_segment": {"type": "string", "enum": SEGMENT_KEYS},
                "rationale": {"type": "string"},
            },
        },
        "policy_check": {
            "type": "object",
            "additionalProperties": False,
            "required": ["overall", "exclusions_triggered", "checks"],
            "properties": {
                "overall": {"type": "string", "enum": ["pass", "caution", "fail"]},
                "exclusions_triggered": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["key", "label", "evidence"],
                        "properties": {
                            "key": {"type": "string"},
                            "label": {"type": "string"},
                            "evidence": {"type": "string"},
                        },
                    },
                },
                "checks": {
                    "type": "array",
                    "description": "One entry per policy dimension: mandate segment, geography, stage, ticket size, sustainability, red flags.",
                    "items": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["name", "result", "rationale"],
                        "properties": {
                            "name": {"type": "string"},
                            "result": {"type": "string", "enum": ["pass", "caution", "fail", "unclear"]},
                            "rationale": {"type": "string"},
                        },
                    },
                },
            },
        },
        "portfolio_fit": {
            "type": "object",
            "additionalProperties": False,
            "required": ["synergies", "conflicts", "competitor_overlap"],
            "properties": {
                "synergies": {"type": "array", "items": {"type": "string"}},
                "conflicts": {"type": "array", "items": {"type": "string"}},
                "competitor_overlap": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["competitor", "note"],
                        "properties": {
                            "competitor": {"type": "string"},
                            "note": {"type": "string"},
                        },
                    },
                },
            },
        },
        "strengths": {"type": "array", "items": {"type": "string"}},
        "risks": {"type": "array", "items": {"type": "string"}},
        "recommendation": {
            "type": "object",
            "additionalProperties": False,
            "required": ["verdict", "summary", "confidence"],
            "properties": {
                "verdict": {"type": "string", "enum": ["pursue", "monitor", "decline"]},
                "summary": {"type": "string"},
                "confidence": {"type": "string", "enum": ["low", "medium", "high"]},
            },
        },
    },
}


def load_reference_data() -> tuple[dict, dict, dict]:
    policy = json.loads((DATA / "gresham_house_policy.json").read_text())
    companies = json.loads((DATA / "companies.json").read_text())
    trends = load_trends()
    return policy, companies, trends


def api_key_available() -> bool:
    return bool(os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"))


# ---------------------------------------------------------------------------
# Claude Fable 5 analysis
# ---------------------------------------------------------------------------

def analyze_with_fable(deck_text: str, policy: dict, companies: dict, trends: dict) -> dict:
    import anthropic

    client = anthropic.Anthropic()
    user_prompt = "\n".join([
        "Screen the startup pitch document below for Gresham House. Today's date: "
        + datetime.now(timezone.utc).date().isoformat() + ".",
        "\n## Gresham House screening policy\n", json.dumps(policy, indent=2),
        "\n## Gresham House portfolio and peer universe\n", json.dumps(companies, indent=2),
        "\n## Segment market-trend assumptions (context only; ROI is computed separately)\n",
        json.dumps(trends, indent=2),
        "\n## Pitch document (extracted text)\n", deck_text,
    ])

    with client.beta.messages.stream(
        model=MODEL,
        max_tokens=32000,
        betas=["server-side-fallback-2026-06-01"],
        fallbacks=[{"model": FALLBACK_MODEL}],
        system=SYSTEM_PROMPT,
        output_config={
            "effort": "high",
            "format": {"type": "json_schema", "schema": OUTPUT_SCHEMA},
        },
        messages=[{"role": "user", "content": user_prompt}],
    ) as stream:
        response = stream.get_final_message()

    if response.stop_reason == "refusal":
        raise RuntimeError(f"Analysis was refused by the whole model chain ({getattr(response, 'stop_details', None)}).")
    if response.stop_reason == "max_tokens":
        raise RuntimeError("Analysis output truncated at max_tokens.")

    fallback_ran = any(
        getattr(entry, "type", None) == "fallback_message"
        for entry in (response.usage.iterations or [])
    ) if getattr(response.usage, "iterations", None) else False

    analysis = json.loads(next(b.text for b in response.content if b.type == "text"))
    analysis["engine"] = {
        "mode": "fable5",
        "model_requested": MODEL,
        "model_served": response.model,
        "fallback_used": fallback_ran,
        "output_tokens": response.usage.output_tokens,
    }
    return analysis


# ---------------------------------------------------------------------------
# Heuristic fallback (no API key): keyword screen + regex financials.
# ---------------------------------------------------------------------------

SEGMENT_KEYWORDS = {
    "forestry": ["forestry", "timber", "woodland", "afforestation", "carbon credit", "natural capital", "biodiversity", "reforestation"],
    "new_energy": ["battery", "bess", "energy storage", "grid", "renewable", "solar", "wind", "ev charging", "energy trading", "flexibility market"],
    "sus_infra": ["infrastructure", "vertical farm", "waste", "recycling", "decarboni", "heat pump", "district heating", "data centre", "fibre", "circular economy", "hydrogen"],
    "real_assets": ["housing", "real estate", "property", "build-to-rent", "shared ownership", "affordable homes", "residential"],
    "pe_vct": ["saas", "b2b software", "software platform", "healthcare services", "marketplace", "subscription revenue", "enterprise software"],
    "public_equity": ["ipo", "listed", "public markets", "aim market"],
}

_MULTIPLIERS = {"k": 0.001, "m": 1.0, "million": 1.0, "mm": 1.0, "bn": 1000.0, "billion": 1000.0, "b": 1000.0}
_CCY_TO_GBP = {"£": 1.0, "gbp": 1.0, "$": 0.78, "usd": 0.78, "€": 0.85, "eur": 0.85}
_MONEY_RE = re.compile(
    r"(£|\$|€|GBP|USD|EUR)\s?([\d][\d,.]*)\s*(bn|billion|million|mm|m|k|b)?\b",
    re.IGNORECASE,
)


def _find_money(text: str, context_words: list[str], window: int = 160) -> float | None:
    """Find the monetary amount (GBP millions) nearest to any context word."""
    lowered = text.lower()
    monies = []
    for money in _MONEY_RE.finditer(text):
        ccy, amount, unit = money.groups()
        try:
            value = float(amount.replace(",", ""))
        except ValueError:
            continue
        value *= _MULTIPLIERS.get((unit or "m").lower(), 1.0)
        value *= _CCY_TO_GBP.get(ccy.lower(), 1.0)
        monies.append((money.start(), money.end(), value))
    if not monies:
        return None

    for word in context_words:
        best: tuple[int, float] | None = None  # (distance, value)
        for m in re.finditer(re.escape(word), lowered):
            for start, end, value in monies:
                # gap between the money span and the context-word span
                distance = max(m.start() - end, start - m.end(), 0)
                if distance <= window and (best is None or distance < best[0]):
                    best = (distance, value)
        if best is not None:
            return best[1]
    return None


def analyze_heuristic(deck_text: str, policy: dict, companies: dict) -> dict:
    lowered = deck_text.lower()

    # Segment scoring by keyword hits
    scores = {
        key: sum(lowered.count(kw) for kw in kws)
        for key, kws in SEGMENT_KEYWORDS.items()
    }
    primary = max(scores, key=scores.get) if any(scores.values()) else "none"

    # Exclusion scan straight from the policy file
    exclusions = []
    for rule in policy["exclusions"]["hard"]:
        hits = [kw for kw in rule["keywords"] if kw.lower() in lowered]
        if hits:
            exclusions.append({
                "key": rule["key"],
                "label": rule["label"],
                "evidence": "Keyword match: " + ", ".join(hits),
            })
    cautions = []
    for rule in policy["exclusions"]["cautionary"]:
        hits = [kw for kw in rule["keywords"] if kw.lower() in lowered]
        if hits:
            cautions.append({
                "name": f"Cautionary flag: {rule['label']}",
                "result": "caution",
                "rationale": "Keyword match: " + ", ".join(hits),
            })

    financials = {
        "raise_gbp_m": _find_money(deck_text, ["raising", "raise of", "seeking", "investment of", "funding round", "the round", "ask:"]),
        "pre_money_gbp_m": _find_money(deck_text, ["pre-money"]),
        "post_money_gbp_m": _find_money(deck_text, ["post-money"]),
        "revenue_gbp_m": _find_money(deck_text, ["arr", "annual recurring revenue", "revenue", "turnover"]),
        "growth_rate": _find_growth(deck_text),
        "extraction_notes": "Heuristic regex extraction (no ANTHROPIC_API_KEY set). Figures may be misattributed; verify against the document.",
    }
    if financials["post_money_gbp_m"] is None:
        financials["post_money_gbp_m"] = _find_money(deck_text, ["valuation", "valued at"])

    appetite = next(
        (s["appetite"] for s in policy["mandate"]["focus_segments"] if s["key"] == primary),
        None,
    )
    segment_check = {
        "name": "Mandate segment fit",
        "result": "pass" if appetite in ("core", "selective") else ("caution" if appetite else "fail"),
        "rationale": (
            f"Keyword match to segment '{primary}' (appetite: {appetite})."
            if appetite else "No match to any Gresham House focus segment."
        ),
    }
    overall = "fail" if exclusions else ("caution" if cautions or segment_check["result"] != "pass" else "pass")

    # Direct peers and smaller specialists contest deals more often than mega-caps
    tier_rank = {"peer": 0, "smaller": 1, "larger": 2}
    peers = sorted(
        (
            c for c in companies["companies"]
            if not c.get("is_gresham") and primary in c.get("segments", [])
        ),
        key=lambda c: tier_rank.get(c["tier"], 3),
    )
    peers = [
        {"competitor": c["short_name"], "note": f"Active in {primary} (tier: {c['tier']})."}
        for c in peers
    ][:8]

    return {
        "engine": {"mode": "heuristic", "model_requested": None, "model_served": None,
                   "fallback_used": False, "output_tokens": 0},
        "company": {
            "name": _guess_company_name(deck_text),
            "one_liner": "Not extracted (heuristic mode).",
            "sector_description": f"Best keyword match: {primary}",
            "hq_location": "not stated",
            "stage": "unknown",
        },
        "financials": financials,
        "segment_fit": {
            "primary_segment": primary,
            "rationale": f"Keyword scoring: {scores}",
        },
        "policy_check": {
            "overall": overall,
            "exclusions_triggered": exclusions,
            "checks": [segment_check] + cautions,
        },
        "portfolio_fit": {
            "synergies": [],
            "conflicts": [],
            "competitor_overlap": peers,
        },
        "strengths": [],
        "risks": ["Heuristic screen only - set ANTHROPIC_API_KEY for the full Claude Fable 5 analysis."],
        "recommendation": {
            "verdict": "decline" if exclusions else "monitor",
            "summary": (
                "Hard exclusion triggered by keyword scan." if exclusions else
                "Heuristic screen found no hard exclusions; a full Fable 5 review is required before any recommendation."
            ),
            "confidence": "low",
        },
    }


def _find_growth(text: str) -> float | None:
    m = re.search(r"(\d{1,3}(?:\.\d+)?)\s?%\s*(?:yoy|y/y|annual|growth|cagr)", text, re.IGNORECASE)
    if not m:
        m = re.search(r"growing\s+(?:at\s+)?(\d{1,3}(?:\.\d+)?)\s?%", text, re.IGNORECASE)
    if m:
        return float(m.group(1)) / 100.0
    return None


def _guess_company_name(text: str) -> str:
    for line in text.splitlines():
        line = line.strip()
        if line and not line.startswith("==="):
            return line[:80]
    return "Unknown"


# ---------------------------------------------------------------------------
# Orchestrator
# ---------------------------------------------------------------------------

def screen_document(path: str | Path) -> dict:
    """Full pipeline: extract -> analyze -> ROI -> combined report dict."""
    policy, companies, trends = load_reference_data()
    deck_text = extract_text(path)

    if api_key_available():
        analysis = analyze_with_fable(deck_text, policy, companies, trends)
    else:
        analysis = analyze_heuristic(deck_text, policy, companies)

    segment = analysis["segment_fit"]["primary_segment"]
    roi = compute_roi(
        analysis["financials"],
        segment if segment != "none" else "generic",
        trends,
    )
    hurdle = hurdle_check(roi, policy)

    verdict = analysis["recommendation"]["verdict"]
    verdict_notes: list[str] = []
    if analysis["policy_check"]["overall"] == "fail":
        if verdict != "decline":
            verdict_notes.append("Downgraded to decline: hard policy exclusion triggered.")
        verdict = "decline"
    elif verdict == "pursue" and not hurdle["meets_hurdle"]:
        verdict = "monitor"
        verdict_notes.append(
            f"Downgraded to monitor: probability-weighted ROI (MOIC {hurdle['expected_moic']}x, "
            f"IRR {hurdle['expected_irr']:.0%}) is below the Gresham House growth-equity hurdle "
            f"({hurdle['target_moic']}x / {hurdle['target_irr']:.0%})."
        )

    return {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "source_file": Path(path).name,
        "analysis": analysis,
        "roi": roi,
        "hurdle": hurdle,
        "final_verdict": verdict,
        "verdict_notes": verdict_notes,
    }


def main() -> int:
    if len(sys.argv) < 2:
        print("usage: analyze_pitch.py <deck.pptx|deck.pdf> [out.json]", file=sys.stderr)
        return 1
    report = screen_document(sys.argv[1])
    payload = json.dumps(report, indent=2)
    if len(sys.argv) > 2:
        Path(sys.argv[2]).write_text(payload + "\n")
        print(f"Wrote {sys.argv[2]} (verdict: {report['final_verdict']})")
    else:
        print(payload)
    return 0


if __name__ == "__main__":
    sys.exit(main())
