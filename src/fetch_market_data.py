#!/usr/bin/env python3
"""Fetch latest market quotes for every public ticker in the peer universe.

Writes data/market_data.json. Fully optional: if the network or yfinance is
unavailable the script exits 0 and the pipeline continues with the curated
fundamentals in data/companies.json alone.
"""

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
COMPANIES = ROOT / "data" / "companies.json"
OUT = ROOT / "data" / "market_data.json"


def collect_tickers(universe: dict) -> list[str]:
    tickers: list[str] = []
    for company in universe["companies"]:
        if company.get("ticker"):
            tickers.append(company["ticker"])
        for vehicle in company.get("listed_vehicles", []):
            if vehicle.get("ticker"):
                tickers.append(vehicle["ticker"])
    return sorted(set(tickers))


def main() -> int:
    universe = json.loads(COMPANIES.read_text())
    tickers = collect_tickers(universe)

    try:
        import yfinance as yf
    except ImportError:
        print("yfinance not installed - skipping market data fetch", file=sys.stderr)
        return 0

    quotes = {}
    for ticker in tickers:
        try:
            info = yf.Ticker(ticker).fast_info
            quotes[ticker] = {
                "price": round(float(info["last_price"]), 4),
                "currency": info.get("currency"),
                "market_cap": info.get("market_cap"),
                "year_high": info.get("year_high"),
                "year_low": info.get("year_low"),
                "year_change_pct": (
                    round(float(info["year_change"]) * 100, 2)
                    if info.get("year_change") is not None
                    else None
                ),
            }
            print(f"  {ticker}: ok")
        except Exception as exc:  # network errors, delistings, rate limits
            print(f"  {ticker}: skipped ({exc})", file=sys.stderr)

    OUT.write_text(
        json.dumps(
            {
                "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "quotes": quotes,
            },
            indent=2,
        )
        + "\n"
    )
    print(f"Wrote {OUT} ({len(quotes)}/{len(tickers)} tickers)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
