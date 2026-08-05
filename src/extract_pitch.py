#!/usr/bin/env python3
"""Extract text from startup pitch documents (.pptx / .pdf).

Returns a plain-text representation of the deck plus light structure
(per-slide / per-page markers) so the analysis stage can cite locations.
"""

from __future__ import annotations

from pathlib import Path

SUPPORTED_EXTENSIONS = {".pptx", ".pdf"}

# Cap what we send to the model; pitch decks are short, anything beyond this
# is almost certainly an appendix or a data dump.
MAX_CHARS = 120_000


class ExtractionError(Exception):
    pass


def extract_text(path: str | Path) -> str:
    """Extract text from a .pptx or .pdf pitch document."""
    path = Path(path)
    ext = path.suffix.lower()
    if ext == ".pptx":
        text = _extract_pptx(path)
    elif ext == ".pdf":
        text = _extract_pdf(path)
    else:
        raise ExtractionError(
            f"Unsupported file type '{ext}'. Upload a .pptx or .pdf pitch document."
        )
    text = text.strip()
    if not text:
        raise ExtractionError(
            "No text could be extracted. If the document is a scanned image, "
            "run OCR first and upload the text-based version."
        )
    return text[:MAX_CHARS]


def _extract_pptx(path: Path) -> str:
    from pptx import Presentation

    try:
        prs = Presentation(str(path))
    except Exception as exc:
        raise ExtractionError(f"Could not open PowerPoint file: {exc}") from exc

    parts: list[str] = []
    for i, slide in enumerate(prs.slides, start=1):
        lines: list[str] = []
        for shape in slide.shapes:
            lines.extend(_shape_text(shape))
        if slide.has_notes_slide and slide.notes_slide.notes_text_frame is not None:
            notes = slide.notes_slide.notes_text_frame.text.strip()
            if notes:
                lines.append(f"[speaker notes] {notes}")
        body = "\n".join(line for line in lines if line.strip())
        parts.append(f"=== Slide {i} ===\n{body}")
    return "\n\n".join(parts)


def _shape_text(shape) -> list[str]:
    lines: list[str] = []
    if getattr(shape, "has_text_frame", False):
        for para in shape.text_frame.paragraphs:
            text = "".join(run.text for run in para.runs) or para.text
            if text.strip():
                lines.append(text.strip())
    if getattr(shape, "has_table", False):
        for row in shape.table.rows:
            cells = [cell.text.strip() for cell in row.cells]
            if any(cells):
                lines.append(" | ".join(cells))
    if getattr(shape, "shape_type", None) == 6:  # GROUP
        for sub in shape.shapes:
            lines.extend(_shape_text(sub))
    return lines


def _extract_pdf(path: Path) -> str:
    from pypdf import PdfReader

    try:
        reader = PdfReader(str(path))
    except Exception as exc:
        raise ExtractionError(f"Could not open PDF file: {exc}") from exc

    parts: list[str] = []
    for i, page in enumerate(reader.pages, start=1):
        try:
            body = page.extract_text() or ""
        except Exception:
            body = ""
        parts.append(f"=== Page {i} ===\n{body.strip()}")
    return "\n\n".join(parts)


if __name__ == "__main__":
    import sys

    if len(sys.argv) != 2:
        print("usage: extract_pitch.py <deck.pptx|deck.pdf>", file=sys.stderr)
        raise SystemExit(1)
    print(extract_text(sys.argv[1]))
