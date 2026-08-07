#!/usr/bin/env python3
"""Poll news/RSS feeds for Gresham House and its competitor universe.

Reads data/feeds.json (queries + optional direct RSS feeds per company), pulls
the Google News RSS UK edition for each query plus any extra feeds, merges the
results with what is already in data/news.json (dedupe by normalised
title+source), prunes to the rolling window, and writes data/news.json.

Stdlib XML parsing only - no feedparser dependency. Individual feed failures
never kill a run; they are recorded in the output's `feed_status` so the
dashboard can surface stale sources.
"""

import hashlib
import html
import json
import re
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import quote

import requests

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
NEWS_PATH = DATA / "news.json"

GOOGLE_NEWS = "https://news.google.com/rss/search?q={q}&hl=en-GB&gl=GB&ceid=GB:en"
UA = "Mozilla/5.0 (X11; Linux x86_64) GreshamHouseIntelMonitor/1.0"
TIMEOUT = 20
PAUSE_SECONDS = 0.6  # politeness between requests

TAG_RE = re.compile(r"<[^>]+>")
WS_RE = re.compile(r"\s+")


def clean_text(raw: str, limit: int = 400) -> str:
    text = WS_RE.sub(" ", html.unescape(TAG_RE.sub(" ", raw or ""))).strip()
    return text[: limit - 1] + "…" if len(text) > limit else text


def item_id(title: str, source: str) -> str:
    key = WS_RE.sub(" ", (title or "").lower().strip()) + "|" + (source or "").lower().strip()
    return hashlib.sha1(key.encode()).hexdigest()[:16]


def parse_date(raw: str | None) -> datetime | None:
    if not raw:
        return None
    try:
        dt = parsedate_to_datetime(raw)
    except (TypeError, ValueError):
        try:
            dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def strip_ns(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def parse_feed(xml_text: str) -> list[dict]:
    """Parse RSS 2.0 or Atom into a list of raw item dicts."""
    root = ET.fromstring(xml_text)
    items = []
    for el in root.iter():
        if strip_ns(el.tag) not in ("item", "entry"):
            continue
        fields: dict[str, str] = {}
        for child in el:
            tag = strip_ns(child.tag)
            if tag == "link":
                fields["link"] = (child.get("href") or child.text or "").strip()
            elif tag in ("title", "description", "summary", "content"):
                fields[tag] = child.text or ""
            elif tag in ("pubDate", "published", "updated", "date"):
                fields.setdefault("date", child.text or "")
            elif tag == "source":
                fields["source"] = child.text or ""
        items.append(fields)
    return items


def fetch_feed(session: requests.Session, url: str) -> tuple[list[dict], str | None]:
    """Return (items, error). Never raises."""
    try:
        resp = session.get(url, timeout=TIMEOUT, headers={"User-Agent": UA})
        resp.raise_for_status()
        return parse_feed(resp.text), None
    except ET.ParseError as exc:
        return [], f"parse error: {exc}"
    except requests.RequestException as exc:
        return [], f"{type(exc).__name__}: {exc}"


def google_title_split(title: str) -> tuple[str, str | None]:
    """Google News titles end with ' - Publisher'. Split it off."""
    if " - " in title:
        head, _, tail = title.rpartition(" - ")
        if head and 0 < len(tail) <= 60:
            return head.strip(), tail.strip()
    return title.strip(), None


def collect_company(session: requests.Session, cfg: dict, cutoff: datetime) -> tuple[list[dict], dict]:
    company = cfg["short_name"]
    items: list[dict] = []
    status: dict[str, str] = {}

    feeds = [("google_news", GOOGLE_NEWS.format(q=quote(cfg["query"])))]
    feeds += [(f"feed_{i}", url) for i, url in enumerate(cfg.get("extra_feeds", []))]

    for label, url in feeds:
        raw_items, err = fetch_feed(session, url)
        status[label] = "ok" if err is None else err
        for raw in raw_items:
            published = parse_date(raw.get("date"))
            if published is None or published < cutoff:
                continue
            title = clean_text(raw.get("title", ""), 300)
            source = clean_text(raw.get("source", ""), 80)
            if label == "google_news":
                title, from_title = google_title_split(title)
                source = source or from_title or "Google News"
            if not title:
                continue
            items.append(
                {
                    "id": item_id(title, source),
                    "company": company,
                    "title": title,
                    "link": raw.get("link", ""),
                    "source": source or "RSS",
                    "published": published.isoformat(timespec="seconds"),
                    "summary": clean_text(raw.get("description") or raw.get("summary") or raw.get("content") or ""),
                }
            )
        time.sleep(PAUSE_SECONDS)
    return items, status


def main() -> int:
    feeds_cfg = json.loads((DATA / "feeds.json").read_text())
    window_days = feeds_cfg.get("window_days", 120)
    cap = feeds_cfg.get("max_items_per_company", 60)
    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(days=window_days)

    existing: dict[str, dict] = {}
    if NEWS_PATH.exists():
        try:
            for item in json.loads(NEWS_PATH.read_text()).get("items", []):
                existing[item["id"]] = item
        except (json.JSONDecodeError, KeyError):
            pass

    session = requests.Session()
    feed_status: dict[str, dict] = {}
    fetched = 0
    for cfg in feeds_cfg["companies"]:
        items, status = collect_company(session, cfg, cutoff)
        feed_status[cfg["short_name"]] = status
        for item in items:
            if item["id"] not in existing:
                fetched += 1
            # Newer fetch wins so summaries/links refresh, but keep first-seen time.
            first_seen = existing.get(item["id"], {}).get("first_seen") or now.isoformat(timespec="seconds")
            item["first_seen"] = first_seen
            existing[item["id"]] = item
        ok = sum(1 for v in status.values() if v == "ok")
        print(f"  {cfg['short_name']:<14} {len(items):>3} items ({ok}/{len(status)} feeds ok)")

    # Prune to window and per-company cap, newest first.
    per_company: dict[str, list[dict]] = {}
    for item in existing.values():
        published = parse_date(item.get("published"))
        if published and published >= cutoff:
            per_company.setdefault(item["company"], []).append(item)

    kept: list[dict] = []
    for company, items in per_company.items():
        items.sort(key=lambda x: x["published"], reverse=True)
        kept.extend(items[:cap])
    kept.sort(key=lambda x: x["published"], reverse=True)

    NEWS_PATH.write_text(
        json.dumps(
            {
                "fetched_at": now.isoformat(timespec="seconds"),
                "window_days": window_days,
                "item_count": len(kept),
                "new_items_this_run": fetched,
                "feed_status": feed_status,
                "items": kept,
            },
            indent=2,
        )
        + "\n"
    )
    print(f"Wrote {NEWS_PATH}: {len(kept)} items ({fetched} new this run)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
