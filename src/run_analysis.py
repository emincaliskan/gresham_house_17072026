#!/usr/bin/env python3
"""Run the competitor analysis with Claude Fable 5 (claude-fable-5).

Reads data/companies.json (+ data/market_data.json if present), sends the full
universe to Claude Fable 5 acting as a sector-specialist investment banker, and
writes the structured result to data/analysis.json.

Notes on the API call (deliberate choices):
- model is always claude-fable-5, per the project requirement.
- No `thinking` parameter is sent: thinking is always on for Fable 5 and any
  explicit configuration is rejected.
- Server-side refusal fallback to claude-opus-4-8 is enabled by default
  (beta `server-side-fallback-2026-06-01`) so a safety-classifier false
  positive on financial/security-adjacent text cannot kill a refresh.
- Structured output is enforced with output_config.format (JSON schema), so
  downstream code never parses free-form prose.
- Streaming + get_final_message() avoids HTTP timeouts on long analyst passes.
"""

import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"

MODEL = "claude-fable-5"
FALLBACK_MODEL = "claude-opus-4-8"

SYSTEM_PROMPT = """\
You are a managing director in the Financial Institutions Group of a top-tier
investment bank, specialising in asset and wealth management. Your coverage
focus is UK/European specialist and alternative asset managers. You are
advising Gresham House plc (portfolio company of Searchlight Capital Partners)
on competitive positioning and market-share capture.

Standards for this work:
- Be rigorous and specific. Quantify wherever the input data allows; when you
  estimate beyond the data, label the estimate and state the basis.
- Compare like with like: fee-earning AUM vs AUM, adjusted vs statutory
  profit. Flag where the input data mixes bases.
- Think in segments, not just headline AUM: forestry/natural capital, battery
  storage/new energy, VCTs/private equity, public equity, real assets/housing,
  sustainable infrastructure. Market share is won segment by segment.
- Distinguish structural advantages (permanent capital, vertical integration,
  origination platforms, distribution channels) from cyclical ones.
- Opportunities must be actionable: a thesis, the competitive gap it exploits,
  an honest difficulty rating and realistic first moves. No generic
  consultancy filler.
"""

OUTPUT_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "executive_summary",
        "gresham_house_position",
        "competitor_assessments",
        "segment_battlegrounds",
        "opportunities",
        "threats",
        "recommended_actions",
    ],
    "properties": {
        "executive_summary": {
            "type": "string",
            "description": "3-5 paragraph investment-banker summary of Gresham House's competitive position and the single biggest share-capture levers.",
        },
        "gresham_house_position": {
            "type": "object",
            "additionalProperties": False,
            "required": ["overall_assessment", "scale_context", "key_strengths", "key_vulnerabilities"],
            "properties": {
                "overall_assessment": {"type": "string"},
                "scale_context": {"type": "string", "description": "Where GH sits on scale vs the peer set and what that implies."},
                "key_strengths": {"type": "array", "items": {"type": "string"}},
                "key_vulnerabilities": {"type": "array", "items": {"type": "string"}},
            },
        },
        "competitor_assessments": {
            "type": "array",
            "description": "One entry per competitor in the input universe (exclude Gresham House itself).",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": [
                    "name",
                    "tier",
                    "overlap_score",
                    "threat_level",
                    "momentum",
                    "head_to_head",
                    "gresham_advantages",
                    "competitor_advantages",
                ],
                "properties": {
                    "name": {"type": "string"},
                    "tier": {"type": "string", "enum": ["larger", "peer", "smaller"]},
                    "overlap_score": {
                        "type": "integer",
                        "description": "0-10 business overlap with Gresham House (10 = near-identical segment footprint).",
                    },
                    "threat_level": {"type": "string", "enum": ["low", "medium", "high"]},
                    "momentum": {"type": "string", "enum": ["improving", "stable", "deteriorating"]},
                    "head_to_head": {"type": "string", "description": "2-4 sentence direct comparison against Gresham House."},
                    "gresham_advantages": {"type": "array", "items": {"type": "string"}},
                    "competitor_advantages": {"type": "array", "items": {"type": "string"}},
                },
            },
        },
        "segment_battlegrounds": {
            "type": "array",
            "description": "Per operating segment: who Gresham House actually fights, and the state of play.",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["segment", "state_of_play", "main_rivals", "gh_share_position"],
                "properties": {
                    "segment": {"type": "string"},
                    "state_of_play": {"type": "string"},
                    "main_rivals": {"type": "array", "items": {"type": "string"}},
                    "gh_share_position": {
                        "type": "string",
                        "enum": ["leader", "top-3", "challenger", "niche", "subscale"],
                    },
                },
            },
        },
        "opportunities": {
            "type": "array",
            "description": "Ranked market-share capture opportunities, most attractive first.",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": [
                    "title",
                    "segment",
                    "thesis",
                    "competitive_gap",
                    "market_size_estimate",
                    "difficulty",
                    "time_horizon",
                    "priority",
                    "first_moves",
                ],
                "properties": {
                    "title": {"type": "string"},
                    "segment": {"type": "string"},
                    "thesis": {"type": "string"},
                    "competitive_gap": {"type": "string", "description": "Which competitor weakness or whitespace this exploits."},
                    "market_size_estimate": {"type": "string", "description": "Sizing with basis, e.g. '~GBP 2bn UK BESS secondary market (est., based on ...)'."},
                    "difficulty": {"type": "string", "enum": ["low", "medium", "high"]},
                    "time_horizon": {"type": "string", "enum": ["0-12m", "1-3y", "3-5y"]},
                    "priority": {"type": "integer", "description": "1 = highest priority."},
                    "first_moves": {"type": "array", "items": {"type": "string"}},
                },
            },
        },
        "threats": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["title", "description", "severity"],
                "properties": {
                    "title": {"type": "string"},
                    "description": {"type": "string"},
                    "severity": {"type": "string", "enum": ["low", "medium", "high"]},
                },
            },
        },
        "recommended_actions": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Board-ready action list, ordered.",
        },
    },
}


def load_inputs() -> tuple[dict, dict | None]:
    universe = json.loads((DATA / "companies.json").read_text())
    market_path = DATA / "market_data.json"
    market = json.loads(market_path.read_text()) if market_path.exists() else None
    return universe, market


def build_user_prompt(universe: dict, market: dict | None) -> str:
    parts = [
        "Run a full competitor analysis for Gresham House against the peer "
        "universe below. Cover every competitor in the data. Today's date: "
        + datetime.now(timezone.utc).date().isoformat()
        + ".",
        "\n## Peer universe (curated fundamentals)\n",
        json.dumps(universe, indent=2),
    ]
    if market and market.get("quotes"):
        parts += [
            "\n## Latest market quotes (fetched "
            + market.get("fetched_at", "unknown")
            + ")\n",
            json.dumps(market["quotes"], indent=2),
        ]
    else:
        parts.append(
            "\n(No live market quotes available for this run - rely on the "
            "curated fundamentals and state where staleness matters.)"
        )
    return "".join(parts)


def main() -> int:
    if not os.environ.get("ANTHROPIC_API_KEY") and not os.environ.get("ANTHROPIC_AUTH_TOKEN"):
        print(
            "ERROR: set ANTHROPIC_API_KEY (or ANTHROPIC_AUTH_TOKEN) to run the "
            "Fable 5 analysis. The existing data/analysis.json is left untouched.",
            file=sys.stderr,
        )
        return 1

    import anthropic

    universe, market = load_inputs()
    client = anthropic.Anthropic()

    print(f"Running analysis with {MODEL} (fallback: {FALLBACK_MODEL}) ...")
    with client.beta.messages.stream(
        model=MODEL,
        max_tokens=64000,
        betas=["server-side-fallback-2026-06-01"],
        fallbacks=[{"model": FALLBACK_MODEL}],
        system=SYSTEM_PROMPT,
        output_config={
            "effort": "high",
            "format": {"type": "json_schema", "schema": OUTPUT_SCHEMA},
        },
        messages=[{"role": "user", "content": build_user_prompt(universe, market)}],
    ) as stream:
        response = stream.get_final_message()

    if response.stop_reason == "refusal":
        # Whole fallback chain declined - extremely unlikely for this content.
        detail = getattr(response, "stop_details", None)
        print(f"ERROR: request was refused by the whole model chain ({detail}).", file=sys.stderr)
        return 2
    if response.stop_reason == "max_tokens":
        print("ERROR: output truncated at max_tokens; not saving partial JSON.", file=sys.stderr)
        return 3

    served_by = response.model
    fallback_ran = any(
        getattr(entry, "type", None) == "fallback_message"
        for entry in (response.usage.iterations or [])
    ) if getattr(response.usage, "iterations", None) else False

    text = next(block.text for block in response.content if block.type == "text")
    analysis = json.loads(text)
    analysis["_meta"] = {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "model_requested": MODEL,
        "model_served": served_by,
        "fallback_used": fallback_ran,
        "input_tokens": response.usage.input_tokens,
        "output_tokens": response.usage.output_tokens,
    }

    out = DATA / "analysis.json"
    out.write_text(json.dumps(analysis, indent=2) + "\n")
    print(f"Wrote {out} (served by {served_by}, {response.usage.output_tokens} output tokens)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
