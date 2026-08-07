#!/usr/bin/env python3
"""Login-protected web app for the Gresham House competitor intelligence monitor.

Run locally:   python3 src/app.py             (http://localhost:8000)
Run in prod:   gunicorn -w 2 -b 0.0.0.0:$PORT src.app:app

Environment:
  DASHBOARD_PASSWORD  login password (default "gresham-house"; change it!)
  SECRET_KEY          Flask session key (random per boot if unset - sessions
                      reset on restart, fine for a single-user tool)
  REFRESH_MINUTES     background feed-refresh interval (default 180; 0 disables)
  ENABLE_AI           "1" to run the Fable 5 brief on background refreshes
                      (needs ANTHROPIC_API_KEY; default off - rule-based
                      signals still refresh)

Routes:
  /login /logout      session auth
  /                   the monitor UI (templates/monitor.html)
  /analysis           the deep strategic-analysis dashboard (dashboard/index.html)
  /api/intel          all data the UI needs, as one JSON payload
  /api/refresh (POST) trigger an immediate feed refresh in the background
"""

import hmac
import json
import os
import secrets
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from flask import Flask, Response, jsonify, redirect, request, session, url_for

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
TEMPLATES = ROOT / "templates"

PASSWORD = os.environ.get("DASHBOARD_PASSWORD", "gresham-house")
REFRESH_MINUTES = int(os.environ.get("REFRESH_MINUTES", "180"))
ENABLE_AI = os.environ.get("ENABLE_AI", "0") == "1"

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY") or secrets.token_hex(32)
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    PERMANENT_SESSION_LIFETIME=60 * 60 * 24 * 14,
)

_refresh_lock = threading.Lock()
_refresh_state = {"running": False, "last_run": None, "last_status": None}


def _load_json(name: str):
    path = DATA / name
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text())
    except json.JSONDecodeError:
        return None


def _run_refresh(with_ai: bool) -> None:
    """Run the fetch + analyze pipeline as subprocesses (isolated from the app)."""
    with _refresh_lock:
        if _refresh_state["running"]:
            return
        _refresh_state["running"] = True
    status = "ok"
    try:
        py = sys.executable or "python3"
        steps = [[py, str(ROOT / "src" / "fetch_news.py")]]
        analyze = [py, str(ROOT / "src" / "analyze_news.py")]
        if not with_ai:
            analyze.append("--no-ai")
        steps.append(analyze)
        for cmd in steps:
            result = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=1800)
            if result.returncode != 0:
                status = f"step failed: {' '.join(cmd[-1:])} - {result.stderr.strip()[:300]}"
                break
    except Exception as exc:  # noqa: BLE001 - background thread must never die silently
        status = f"{type(exc).__name__}: {exc}"
    finally:
        with _refresh_lock:
            _refresh_state["running"] = False
            _refresh_state["last_run"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
            _refresh_state["last_status"] = status


def _background_loop() -> None:
    while True:
        news = _load_json("news.json")
        stale = True
        if news and news.get("fetched_at"):
            try:
                age = datetime.now(timezone.utc) - datetime.fromisoformat(news["fetched_at"])
                stale = age.total_seconds() > REFRESH_MINUTES * 60
            except ValueError:
                pass
        if stale:
            _run_refresh(with_ai=ENABLE_AI)
        time.sleep(300)


if REFRESH_MINUTES > 0 and os.environ.get("WERKZEUG_RUN_MAIN") != "true":
    threading.Thread(target=_background_loop, daemon=True, name="feed-refresh").start()


def logged_in() -> bool:
    return session.get("auth") is True


@app.get("/login")
def login_form():
    return Response((TEMPLATES / "login.html").read_text(), mimetype="text/html")


@app.post("/login")
def login_submit():
    supplied = request.form.get("password", "")
    if hmac.compare_digest(supplied, PASSWORD):
        session.permanent = True
        session["auth"] = True
        return redirect(url_for("index"))
    time.sleep(1.2)  # blunt brute-force throttle
    return redirect(url_for("login_form", error=1))


@app.get("/logout")
def logout():
    session.clear()
    return redirect(url_for("login_form"))


@app.get("/")
def index():
    if not logged_in():
        return redirect(url_for("login_form"))
    return Response((TEMPLATES / "monitor.html").read_text(), mimetype="text/html")


@app.get("/analysis")
def analysis_page():
    if not logged_in():
        return redirect(url_for("login_form"))
    page = ROOT / "dashboard" / "index.html"
    if not page.exists():
        return Response("Strategic dashboard not built yet - run `make build`.", mimetype="text/plain", status=404)
    return Response(page.read_text(), mimetype="text/html")


@app.get("/api/intel")
def api_intel():
    if not logged_in():
        return jsonify({"error": "unauthorised"}), 401
    with _refresh_lock:
        refresh = dict(_refresh_state)
    return jsonify({
        "served_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "refresh": refresh | {"interval_minutes": REFRESH_MINUTES, "ai_enabled": ENABLE_AI},
        "universe": _load_json("companies.json"),
        "feeds": _load_json("feeds.json"),
        "news": _load_json("news.json"),
        "signals": _load_json("signals.json"),
        "analysis": _load_json("analysis.json"),
        "market": _load_json("market_data.json"),
    })


@app.post("/api/refresh")
def api_refresh():
    if not logged_in():
        return jsonify({"error": "unauthorised"}), 401
    with_ai = ENABLE_AI and request.args.get("ai") != "0"
    if not _refresh_state["running"]:
        threading.Thread(target=_run_refresh, args=(with_ai,), daemon=True).start()
    return jsonify({"started": True, "already_running": _refresh_state["running"]})


@app.get("/healthz")
def healthz():
    return "ok"


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8000"))
    print(f"Gresham House intel monitor on http://localhost:{port} "
          f"(password: {'custom' if 'DASHBOARD_PASSWORD' in os.environ else 'default - set DASHBOARD_PASSWORD!'})")
    app.run(host="0.0.0.0", port=port, debug=False)
