#!/usr/bin/env python3
"""Deterministic ROI scenario engine for startup pitch screening.

Takes the financials extracted from a pitch document plus the segment-level
market-trend assumptions in data/market_trends.json and computes bear/base/bull
exit scenarios (MOIC and IRR) for a hypothetical Gresham House investment in
the round being raised. All maths is plain Python so results are reproducible
and auditable; every default applied to a missing input is recorded in the
returned ``assumptions`` list.

Model (revenue-multiple exit):
  ownership_entry = raise / post_money
  revenue_exit    = revenue_entry * (1 + g)^hold_years
  ev_exit         = revenue_exit * segment exit multiple (per scenario)
  proceeds        = ev_exit * ownership_entry * (1 - future dilution)
  MOIC            = proceeds / raise;  IRR = MOIC^(1/hold) - 1
"""

from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TRENDS_PATH = ROOT / "data" / "market_trends.json"

# Guardrails on inputs extracted from marketing documents.
MAX_ANNUAL_GROWTH = 1.5      # cap claimed growth at +150%/yr
DEFAULT_RAISE_GBP_M = 5.0
DEFAULT_REVENUE_TO_POST_MONEY = 0.10   # pre-revenue proxy: entry revenue = 10% of post-money
DEFAULT_POST_MONEY_TO_RAISE = 5.0      # if no valuation given, assume 20% sold


def load_trends(path: str | Path = TRENDS_PATH) -> dict:
    return json.loads(Path(path).read_text())


def compute_roi(
    financials: dict,
    segment_key: str,
    trends: dict | None = None,
    hold_years: int | None = None,
) -> dict:
    """Compute bear/base/bull ROI scenarios for the round described in a pitch.

    ``financials`` may contain (all in GBP millions unless noted):
      raise_gbp_m, pre_money_gbp_m, post_money_gbp_m, revenue_gbp_m,
      growth_rate (annual fraction, e.g. 0.4 for 40%).
    Missing values fall back to documented defaults and are flagged.
    """
    trends = trends or load_trends()
    assumptions: list[str] = []

    segment = trends["segments"].get(segment_key)
    if segment is None:
        segment = trends["segments"]["generic"]
        assumptions.append(
            f"Segment '{segment_key}' not in market-trend data; used generic assumptions."
        )
        segment_key = "generic"

    hold = hold_years or trends.get("default_hold_years", 5)

    raise_m = _positive(financials.get("raise_gbp_m"))
    if raise_m is None:
        raise_m = DEFAULT_RAISE_GBP_M
        assumptions.append(f"Raise amount not found; assumed GBP {raise_m}m.")

    post_money = _positive(financials.get("post_money_gbp_m"))
    pre_money = _positive(financials.get("pre_money_gbp_m"))
    if post_money is None and pre_money is not None:
        post_money = pre_money + raise_m
    if post_money is None:
        post_money = raise_m * DEFAULT_POST_MONEY_TO_RAISE
        assumptions.append(
            f"No valuation found; assumed the round buys "
            f"{1 / DEFAULT_POST_MONEY_TO_RAISE:.0%} (post-money GBP {post_money:.1f}m)."
        )
    if post_money < raise_m:
        post_money = raise_m
        assumptions.append("Stated valuation below raise amount; floored post-money at the raise.")

    revenue = _positive(financials.get("revenue_gbp_m"))
    if revenue is None:
        revenue = post_money * DEFAULT_REVENUE_TO_POST_MONEY
        assumptions.append(
            f"No current revenue found (pre-revenue?); proxied entry revenue at "
            f"{DEFAULT_REVENUE_TO_POST_MONEY:.0%} of post-money (GBP {revenue:.2f}m)."
        )

    market_cagr = segment["market_cagr"]
    growth = financials.get("growth_rate")
    if growth is None or growth <= 0:
        growth = min(3 * market_cagr, 0.6)
        assumptions.append(
            f"No credible growth rate found; assumed 3x segment CAGR "
            f"({growth:.0%}/yr, capped at 60%)."
        )
    elif growth > MAX_ANNUAL_GROWTH:
        assumptions.append(
            f"Claimed growth of {growth:.0%}/yr capped at {MAX_ANNUAL_GROWTH:.0%}/yr."
        )
        growth = MAX_ANNUAL_GROWTH

    ownership = raise_m / post_money

    scenarios = {}
    for key, cfg in trends["scenarios"].items():
        g = growth * cfg["growth_multiplier"]
        multiple = segment[cfg["exit_multiple_field"]]
        revenue_exit = revenue * (1 + g) ** hold
        ev_exit = revenue_exit * multiple
        proceeds = ev_exit * ownership * (1 - cfg["extra_dilution"])
        moic = proceeds / raise_m
        irr = moic ** (1 / hold) - 1 if moic > 0 else -1.0
        scenarios[key] = {
            "label": cfg["label"],
            "growth_rate": round(g, 4),
            "exit_multiple": multiple,
            "revenue_exit_gbp_m": round(revenue_exit, 2),
            "ev_exit_gbp_m": round(ev_exit, 2),
            "dilution": cfg["extra_dilution"],
            "proceeds_gbp_m": round(proceeds, 2),
            "moic": round(moic, 2),
            "irr": round(irr, 4),
        }

    weights = trends["scenario_weights"]
    expected_moic = sum(scenarios[k]["moic"] * w for k, w in weights.items())
    expected_irr = expected_moic ** (1 / hold) - 1 if expected_moic > 0 else -1.0

    return {
        "segment": segment_key,
        "segment_label": segment["label"],
        "market_cagr": market_cagr,
        "momentum": segment["momentum"],
        "trend_notes": segment["trend_notes"],
        "multiple_basis": segment["multiple_basis"],
        "hold_years": hold,
        "inputs": {
            "raise_gbp_m": round(raise_m, 2),
            "post_money_gbp_m": round(post_money, 2),
            "entry_revenue_gbp_m": round(revenue, 2),
            "entry_growth_rate": round(growth, 4),
            "ownership_at_entry": round(ownership, 4),
        },
        "scenarios": scenarios,
        "expected": {
            "moic": round(expected_moic, 2),
            "irr": round(expected_irr, 4),
            "weights": weights,
        },
        "assumptions": assumptions,
    }


def hurdle_check(roi: dict, policy: dict) -> dict:
    """Compare expected returns against the Gresham House VCT/growth hurdle."""
    targets = policy["mandate"]["return_targets"]["vct_growth_equity"]
    expected = roi["expected"]
    meets_moic = expected["moic"] >= targets["target_gross_moic"]
    meets_irr = expected["irr"] >= targets["target_gross_irr"]
    return {
        "target_moic": targets["target_gross_moic"],
        "target_irr": targets["target_gross_irr"],
        "expected_moic": expected["moic"],
        "expected_irr": expected["irr"],
        "meets_moic": meets_moic,
        "meets_irr": meets_irr,
        "meets_hurdle": meets_moic and meets_irr,
    }


def _positive(value) -> float | None:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    return v if v > 0 else None
