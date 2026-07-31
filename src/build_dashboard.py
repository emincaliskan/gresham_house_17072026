#!/usr/bin/env python3
"""Render dashboard/index.html from data/companies.json + data/analysis.json.

The template (templates/dashboard_template.html) is a complete self-contained
page with a single injection point; this script inlines the three data files
as JSON so the dashboard needs no server and no external requests.
"""

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
TEMPLATE = ROOT / "templates" / "dashboard_template.html"
OUT = ROOT / "dashboard" / "index.html"

TOKEN = "/*__DASHBOARD_DATA__*/"


def main() -> int:
    companies = json.loads((DATA / "companies.json").read_text())
    analysis_path = DATA / "analysis.json"
    analysis = json.loads(analysis_path.read_text()) if analysis_path.exists() else None
    market_path = DATA / "market_data.json"
    market = json.loads(market_path.read_text()) if market_path.exists() else None

    payload = {
        "built_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "universe": companies,
        "analysis": analysis,
        "market": market,
    }

    template = TEMPLATE.read_text()
    if TOKEN not in template:
        print(f"ERROR: injection token {TOKEN} missing from template", file=sys.stderr)
        return 1

    # </script> inside JSON strings would terminate the inline script block.
    blob = json.dumps(payload).replace("</", "<\\/")
    html = template.replace(TOKEN, f"const DASH = {blob};")

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(html)
    print(f"Wrote {OUT} ({len(html) // 1024} KiB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
