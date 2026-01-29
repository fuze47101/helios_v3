"""
PDF generation for Helios runs.

Creates a simple PDF summary from:
- runs/{run_id}/meta.json (if present)
- runs/{run_id}/analysis_out/summary.csv (or *_summary.csv fallback)

This is intentionally dependency-light. It uses reportlab if available.
If reportlab is missing, it raises a clear error.
"""

from __future__ import annotations

import json
from pathlib import Path
from datetime import datetime

def _read_json(p: Path) -> dict:
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8", errors="ignore") or "{}")
    except Exception:
        return {}

def _find_summary_csv(run_dir: Path) -> Path | None:
    ao = run_dir / "analysis_out"
    if not ao.exists():
        return None

    # Prefer canonical
    p = ao / "summary.csv"
    if p.exists():
        return p

    # Fallback: any *_summary.csv
    cands = sorted(ao.glob("*_summary.csv"))
    return cands[-1] if cands else None

def build_pdf(run_id: str, run_dir: Path, sec_per_frame: float = 1.0) -> Path:
    """
    Returns path to generated PDF under:
      runs/{run_id}/analysis_out/helios_{run_id}__{test_name}.pdf
    """
    try:
        from reportlab.lib.pagesizes import letter
        from reportlab.pdfgen import canvas
    except Exception as e:
        raise RuntimeError(
            "reportlab is required for PDF output. Install with: pip install reportlab"
        ) from e

    ao = run_dir / "analysis_out"
    ao.mkdir(parents=True, exist_ok=True)

    meta = _read_json(run_dir / "meta.json")
    test_name = (meta.get("test_name") or "").strip()
    safe_name = "".join(ch for ch in test_name if ch.isalnum() or ch in (" ","-","_")).strip().replace(" ", "_")
    suffix = f"__{safe_name}" if safe_name else ""
    out = ao / f"helios_{run_id}{suffix}.pdf"

    summ = _find_summary_csv(run_dir)
    rows = []
    if summ and summ.exists():
        # Read a few key lines only (avoid huge PDF)
        try:
            txt = summ.read_text(encoding="utf-8", errors="ignore").splitlines()
            rows = txt[:60]  # header + first ~59 rows
        except Exception:
            rows = []

    c = canvas.Canvas(str(out), pagesize=letter)
    width, height = letter

    y = height - 54
    c.setFont("Helvetica-Bold", 18)
    c.drawString(54, y, "Helios Test Report")
    y -= 26

    c.setFont("Helvetica", 11)
    c.drawString(54, y, f"Run ID: {run_id}")
    y -= 16
    if test_name:
        c.drawString(54, y, f"Test Name: {test_name}")
        y -= 16

    notes = (meta.get("notes") or "").strip()
    if notes:
        c.drawString(54, y, f"Notes: {notes[:120]}")
        y -= 16

    c.setFillGray(0.35)
    c.drawString(54, y, f"Generated: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    c.setFillGray(0.0)
    y -= 22

    c.setFont("Helvetica-Bold", 12)
    c.drawString(54, y, "Summary (top rows)")
    y -= 16

    c.setFont("Helvetica", 8.5)
    if rows:
        for line in rows:
            if y < 70:
                c.showPage()
                y = height - 54
                c.setFont("Helvetica", 8.5)
            c.drawString(54, y, line[:140])
            y -= 10
    else:
        c.drawString(54, y, "No summary.csv found yet. Run analysis first.")
        y -= 12

    c.showPage()
    c.save()
    return out
