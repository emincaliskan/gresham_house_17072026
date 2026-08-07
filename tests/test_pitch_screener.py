#!/usr/bin/env python3
"""Smoke tests for the pitch screener (no API key required).

Run: python3 tests/test_pitch_screener.py
Covers: pptx extraction, heuristic analysis, ROI maths, the full
screen_document pipeline, and both Flask routes.
"""

from __future__ import annotations

import io
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))


def make_sample_deck(path: Path) -> None:
    from pptx import Presentation

    prs = Presentation()
    slides = [
        ("GridFlex Energy", "Battery storage optimisation software for UK grid flexibility markets"),
        ("Traction", "ARR of £2.4m, growing at 80% YoY. 14 BESS operators under contract."),
        ("The round", "Raising £6m at a £24m pre-money valuation to expand into DACH markets."),
        ("Why now", "UK battery storage buildout accelerating; grid constraint costs at record highs."),
    ]
    for title, body in slides:
        slide = prs.slides.add_slide(prs.slide_layouts[1])
        slide.shapes.title.text = title
        slide.placeholders[1].text = body
    prs.save(str(path))


def test_roi_engine():
    from roi_engine import compute_roi, hurdle_check, load_trends

    trends = load_trends()
    fin = {"raise_gbp_m": 6.0, "pre_money_gbp_m": 24.0, "revenue_gbp_m": 2.4, "growth_rate": 0.8}
    roi = compute_roi(fin, "new_energy", trends)

    assert roi["inputs"]["post_money_gbp_m"] == 30.0
    assert abs(roi["inputs"]["ownership_at_entry"] - 0.2) < 1e-9
    # base scenario, hand-checked: rev 2.4*(1.8^5)=45.35, EV=45.35*4=181.4,
    # proceeds=181.4*0.2*0.85=30.84, MOIC=5.14
    base = roi["scenarios"]["base"]
    assert abs(base["moic"] - 5.14) < 0.02, base
    assert roi["scenarios"]["bear"]["moic"] < base["moic"] < roi["scenarios"]["bull"]["moic"]
    for s in roi["scenarios"].values():
        # moic is rounded to 2dp, so recomputed IRR only matches loosely
        assert abs((s["moic"] ** (1 / roi["hold_years"]) - 1) - s["irr"]) < 5e-3

    policy = json.loads((ROOT / "data" / "gresham_house_policy.json").read_text())
    hurdle = hurdle_check(roi, policy)
    assert hurdle["meets_hurdle"] is True

    # Missing everything -> defaults applied and flagged
    roi_min = compute_roi({}, "no_such_segment", trends)
    assert roi_min["segment"] == "generic"
    assert len(roi_min["assumptions"]) >= 4


def test_extraction_and_heuristic(deck: Path):
    from analyze_pitch import analyze_heuristic, load_reference_data
    from extract_pitch import extract_text

    text = extract_text(deck)
    assert "GridFlex" in text and "=== Slide 3 ===" in text

    policy, companies, _ = load_reference_data()
    analysis = analyze_heuristic(text, policy, companies)
    assert analysis["segment_fit"]["primary_segment"] == "new_energy"
    assert analysis["financials"]["raise_gbp_m"] == 6.0
    assert analysis["financials"]["pre_money_gbp_m"] == 24.0
    assert analysis["financials"]["revenue_gbp_m"] == 2.4
    assert abs(analysis["financials"]["growth_rate"] - 0.8) < 1e-9
    assert analysis["policy_check"]["overall"] != "fail"
    assert any(c["competitor"] == "Gore Street" for c in analysis["portfolio_fit"]["competitor_overlap"])

    # Excluded sector must fail the screen
    bad = text + "\nWe also operate a casino and sportsbook platform."
    bad_analysis = analyze_heuristic(bad, policy, companies)
    assert bad_analysis["policy_check"]["overall"] == "fail"
    assert bad_analysis["recommendation"]["verdict"] == "decline"


def test_screen_document(deck: Path):
    from analyze_pitch import screen_document

    report = screen_document(deck)
    assert report["final_verdict"] in ("pursue", "monitor", "decline")
    assert report["roi"]["segment"] == "new_energy"
    assert report["hurdle"]["expected_moic"] > 0
    json.dumps(report)  # must be serialisable


def test_flask_app(deck: Path):
    import pitch_app

    client = pitch_app.app.test_client()
    r = client.get("/")
    assert r.status_code == 200 and b"Upload a startup pitch" in r.data

    r = client.post("/analyze", data={"pitch": (io.BytesIO(deck.read_bytes()), deck.name)},
                    content_type="multipart/form-data")
    assert r.status_code == 302, r.data[:500]
    report_url = r.headers["Location"]
    r = client.get(report_url)
    assert r.status_code == 200 and b"ROI scenarios" in r.data and b"GridFlex" in r.data

    r = client.post("/analyze", data={"pitch": (io.BytesIO(b"not a deck"), "x.txt")},
                    content_type="multipart/form-data")
    assert r.status_code == 400


def test_basic_auth():
    import base64
    import os

    import pitch_app

    client = pitch_app.app.test_client()
    os.environ["PITCH_APP_USER"] = "gh"
    os.environ["PITCH_APP_PASS"] = "secret"
    try:
        assert client.get("/").status_code == 401
        good = {"Authorization": "Basic " + base64.b64encode(b"gh:secret").decode()}
        assert client.get("/", headers=good).status_code == 200
        bad = {"Authorization": "Basic " + base64.b64encode(b"gh:wrong").decode()}
        assert client.get("/", headers=bad).status_code == 401
    finally:
        del os.environ["PITCH_APP_USER"]
        del os.environ["PITCH_APP_PASS"]


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        deck = Path(tmp) / "sample_pitch.pptx"
        make_sample_deck(deck)
        test_roi_engine()
        print("ok: roi engine")
        test_extraction_and_heuristic(deck)
        print("ok: extraction + heuristic screen")
        test_screen_document(deck)
        print("ok: screen_document pipeline")
        test_flask_app(deck)
        print("ok: flask app routes")
        test_basic_auth()
        print("ok: basic auth gate")
    print("All pitch-screener tests passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
