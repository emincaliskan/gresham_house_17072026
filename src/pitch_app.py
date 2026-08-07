#!/usr/bin/env python3
"""Pitch Screener web app: upload a startup pitch (.pptx/.pdf), get a Gresham
House policy screen + market-trend ROI report.

Run:  python3 src/pitch_app.py   (or `make pitch-app`)  ->  http://localhost:5000

Set ANTHROPIC_API_KEY for the full Claude Fable 5 analysis; without it the app
runs in a clearly-labelled heuristic mode (keyword screen + regex financials),
and the deterministic ROI engine still works.
"""

from __future__ import annotations

import json
import os
import sys
import uuid
from pathlib import Path

from flask import Flask, abort, redirect, render_template, request, url_for
from werkzeug.utils import secure_filename

sys.path.insert(0, str(Path(__file__).resolve().parent))

from analyze_pitch import api_key_available, screen_document
from extract_pitch import SUPPORTED_EXTENSIONS, ExtractionError

ROOT = Path(__file__).resolve().parent.parent
UPLOAD_DIR = ROOT / "data" / "pitch_uploads"
REPORT_DIR = ROOT / "data" / "pitch_reports"

app = Flask(__name__, template_folder=str(ROOT / "templates"))
app.config["MAX_CONTENT_LENGTH"] = 50 * 1024 * 1024  # 50 MB


@app.before_request
def _basic_auth_gate():
    """HTTP basic auth, enabled only when BOTH env vars are set (see render.yaml)."""
    user = os.environ.get("PITCH_APP_USER")
    password = os.environ.get("PITCH_APP_PASS")
    if not (user and password):
        return None
    auth = request.authorization
    if auth and auth.username == user and auth.password == password:
        return None
    return app.response_class(
        "Authentication required.", 401,
        {"WWW-Authenticate": 'Basic realm="Pitch Screener"'},
    )


@app.route("/")
def index():
    reports = sorted(REPORT_DIR.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    recent = []
    for p in reports[:10]:
        try:
            r = json.loads(p.read_text())
            recent.append({
                "id": p.stem,
                "source_file": r.get("source_file", "?"),
                "company": r.get("analysis", {}).get("company", {}).get("name", "?"),
                "verdict": r.get("final_verdict", "?"),
                "generated_at": r.get("generated_at", ""),
            })
        except (json.JSONDecodeError, OSError):
            continue
    return render_template("pitch_upload.html", fable_enabled=api_key_available(), recent=recent, error=None)


@app.route("/analyze", methods=["POST"])
def analyze():
    file = request.files.get("pitch")
    if file is None or not file.filename:
        return render_template("pitch_upload.html", fable_enabled=api_key_available(),
                               recent=[], error="Choose a .pptx or .pdf file first."), 400
    ext = Path(file.filename).suffix.lower()
    if ext not in SUPPORTED_EXTENSIONS:
        return render_template("pitch_upload.html", fable_enabled=api_key_available(),
                               recent=[], error=f"Unsupported file type '{ext}' - upload .pptx or .pdf."), 400

    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    report_id = uuid.uuid4().hex[:12]
    saved = UPLOAD_DIR / f"{report_id}_{secure_filename(file.filename)}"
    file.save(saved)

    try:
        report = screen_document(saved)
    except ExtractionError as exc:
        return render_template("pitch_upload.html", fable_enabled=api_key_available(),
                               recent=[], error=str(exc)), 400
    except Exception as exc:  # analysis/API failure - surface it, keep the app up
        return render_template("pitch_upload.html", fable_enabled=api_key_available(),
                               recent=[], error=f"Analysis failed: {exc}"), 500

    (REPORT_DIR / f"{report_id}.json").write_text(json.dumps(report, indent=2) + "\n")
    return redirect(url_for("show_report", report_id=report_id))


@app.route("/report/<report_id>")
def show_report(report_id: str):
    if not re_id(report_id):
        abort(404)
    path = REPORT_DIR / f"{report_id}.json"
    if not path.exists():
        abort(404)
    report = json.loads(path.read_text())
    return render_template("pitch_report.html", r=report, report_id=report_id)


def re_id(value: str) -> bool:
    return value.isalnum() and len(value) <= 32


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "5000"))
    print(f"Pitch Screener on http://localhost:{port} "
          f"(engine: {'Claude Fable 5' if api_key_available() else 'heuristic - set ANTHROPIC_API_KEY'})")
    app.run(host="0.0.0.0", port=port, debug=False)
