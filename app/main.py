import os
import re
import json
import uuid
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Optional

from fastapi import FastAPI, UploadFile, File, Query, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, FileResponse, JSONResponse
from fastapi.templating import Jinja2Templates
from fastapi import FastAPI, Request, UploadFile, File, Query
from fastapi.responses import HTMLResponse, JSONResponse, FileResponse, Response
import shutil
from app.report_renderer import render_report
from app.pdf_report import build_pdf
app = FastAPI()

BASE_DIR = Path(__file__).resolve().parents[1]          # ~/Documents/helios_v3
RUNS_DIR = BASE_DIR / "runs"                           # canonical storage
STATUS_DIR = RUNS_DIR / "_status"
TEMPLATES_DIR = BASE_DIR / "templates"

RUNS_DIR.mkdir(parents=True, exist_ok=True)
STATUS_DIR.mkdir(parents=True, exist_ok=True)

templates = Jinja2Templates(directory=str(TEMPLATES_DIR))


def run_dir(run_id: str) -> Path:
    rp = RUNS_DIR / run_id
    (rp / "input" / "csv").mkdir(parents=True, exist_ok=True)
    (rp / "input" / "png").mkdir(parents=True, exist_ok=True)
    (rp / "analysis_out").mkdir(parents=True, exist_ok=True)
    return rp


def _safe_name(name: str, fallback: str) -> str:
    name = os.path.basename(name or fallback)
    name = name.replace("\\", "_").replace("/", "_")
    return name or fallback


def _read_json(p: Path, default):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return default


def _utcnow_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00","Z")

def _slug(s: str) -> str:
    s = (s or "").strip()
    s = re.sub(r"[^A-Za-z0-9._-]+", "_", s)
    s = re.sub(r"_+", "_", s).strip("_")
    return s




def _write_json(p: Path, obj) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(obj, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def _status_path(run_id: str) -> Path:
    return STATUS_DIR / f"{run_id}.json"


def _set_status(run_id: str, state: str, error: Optional[str] = None) -> None:
    payload = {
        "run_id": run_id,
        "state": state,  # idle|running|done|error
        "updated_at": datetime.utcnow().isoformat(timespec="seconds") + "Z",
    }
    if error:
        payload["error"] = error
    _write_json(_status_path(run_id), payload)


def _get_status(run_id: str):
    p = _status_path(run_id)
    if not p.exists():
        return {"run_id": run_id, "state": "idle"}
    return _read_json(p, {"run_id": run_id, "state": "idle"})


def _meta_path(rp: Path) -> Path:
    return rp



@app.get("/", response_class=RedirectResponse)
def root():
    return RedirectResponse("/start.html", status_code=307)


@app.get("/start.html", response_class=HTMLResponse)
def start_page(request: Request):
    return templates.TemplateResponse("start.html", {"request": request})


# -------------------------
# Create new run
# -------------------------
@app.post("/api/runs/new")
def new_run():
    run_id = uuid.uuid4().hex[:10]
    run_dir(run_id)
    _set_status(run_id, "idle")
    return RedirectResponse(url=f"/runs/{run_id}/report", status_code=303)


# -------------------------
# Upload endpoints
# -------------------------
@app.post("/api/runs/{run_id}/upload_csv")
async def upload_csv(run_id: str, files: List[UploadFile] = File(...)):
    rp = run_dir(run_id)
    out_dir = rp / "input" / "csv"
    n = 0
    for f in files:
        fn = _safe_name(f.filename, f"file_{n}.csv")
        dest = out_dir / fn
        data = await f.read()
        dest.write_bytes(data)
        n += 1
    return RedirectResponse(url=f"/runs/{run_id}/report?csv={n}", status_code=303)


@app.post("/api/runs/{run_id}/upload_png")
async def upload_png(run_id: str, files: List[UploadFile] = File(...)):
    rp = run_dir(run_id)
    out_dir = rp / "input" / "png"
    n = 0
    for f in files:
        fn = _safe_name(f.filename, f"image_{n}.png")
        dest = out_dir / fn
        data = await f.read()
        dest.write_bytes(data)
        n += 1
    return RedirectResponse(url=f"/runs/{run_id}/report?png={n}", status_code=303)


# -------------------------
# Meta (JSON)
# -------------------------
@app.post("/api/runs/{run_id}/meta")
async def save_meta(run_id: str, request: Request):
    rp = run_dir(run_id)
    mp = _meta_path(rp)
    try:
        incoming = await request.json()
        if not isinstance(incoming, dict):
            raise ValueError("meta must be a JSON object")
        meta = _read_json(mp, {})
        meta.update(incoming)
        meta["run_id"] = run_id
        meta["updated_at"] = datetime.utcnow().isoformat(timespec="seconds") + "Z"
        _write_json(mp, meta)
        return JSONResponse({"ok": True, "run_id": run_id, "meta": meta})
    except Exception as e:
        return JSONResponse({"ok": False, "run_id": run_id, "error": str(e)}, status_code=500)


@app.get("/api/runs/{run_id}/meta")
def get_meta(run_id: str):
    return JSONResponse({"ok": True, "run_id": run_id, "meta": _read_meta(run_id)})


# -------------------------
# Analyze (threaded)
# -------------------------
def _analysis_worker(run_id: str, force: bool):
    try:
        _set_status(run_id, "running")
        rp = run_dir(run_id)
        run_analysis(run_id, rp, force=force)
        _set_status(run_id, "done")
    except Exception as e:
        _set_status(run_id, "error", error=str(e))




@app.get("/runs/{run_id}/report.json")
def report_json(run_id: str):
    rp = run_dir(run_id)

    csv_count = len(list((rp / "input" / "csv").glob("*.csv")))
    img_count = len(list((rp / "input" / "png").glob("*.*")))

    # If analysis produced a report.json, use it and enrich counts/meta
    produced = rp / "analysis_out" / "report.json"
    if produced.exists():
        data = _read_json(produced, {})
    else:
        data = {}

    data["run_id"] = run_id
    data["csv_count"] = data.get("csv_count", csv_count)
    data["image_count"] = data.get("image_count", img_count)
    data["meta"] = _read_meta(run_id)
    data["status"] = _get_status(run_id)

    return JSONResponse(data)


# -------------------------
# Report HTML
# -------------------------

@app.get("/runs/{run_id}/artifact/{rel_path:path}")
def artifact(run_id: str, rel_path: str):
    rp = run_dir(run_id)
    target = (rp / rel_path).resolve()
    if not str(target).startswith(str(rp.resolve())):
        raise HTTPException(status_code=400, detail="Bad path")
    if not target.exists() or not target.is_file():
        raise HTTPException(status_code=404, detail="Not found")
    return FileResponse(target)


# -------------------------
# PDF Report (A inline + B download) with auto filename = run_id + meta.test_name
# -------------------------


@app.get("/runs/{run_id}/report.pdf")
def run_report_pdf(
    run_id: str,
    sec_per_frame: float = Query(1.0, ge=0.01, le=60.0),
    download: bool = Query(False),
):
    rp = run_dir(run_id)
    pdf_path = build_pdf(run_id, rp, sec_per_frame=sec_per_frame)

    # Build filename = helios_<runid>__<meta.test_name>.pdf (safe chars only)
    test_name = ""
    meta_path = rp / "meta.json"
    try:
        if meta_path.exists():
            meta = json.loads(meta_path.read_text(encoding="utf-8", errors="ignore") or "{}")
            test_name = str(meta.get("test_name", "") or "").strip()
    except Exception:
        test_name = ""

    test_name = re.sub(r"[^A-Za-z0-9._-]+", "_", test_name)
    test_name = re.sub(r"_+", "_", test_name).strip("_")[:80]
    suffix = f"__{test_name}" if test_name else ""
    fname = f"helios_{run_id}{suffix}.pdf"

    if download:
        return FileResponse(pdf_path, media_type="application/pdf", filename=fname)

    return FileResponse(
        pdf_path,
        media_type="application/pdf",
        headers={"Content-Disposition": f'inline; filename="{fname}"'},
    )

@app.head("/runs/{run_id}/report.pdf")
def run_report_pdf_head(run_id: str, download: bool = False):
    # HEAD should be header-only. Do NOT build the PDF here.
    rp = run_dir(run_id)
    meta_path = rp / "meta.json"

    test_name = ""
    try:
        if meta_path.exists():
            import json as _json
            meta = _json.loads(meta_path.read_text(encoding="utf-8", errors="ignore") or "{}")
            test_name = str(meta.get("test_name", "") or "").strip()
    except Exception:
        test_name = ""

    # same safe filename rules as GET
    test_name = re.sub(r"[^A-Za-z0-9._-]+", "_", test_name)
    test_name = re.sub(r"_+", "_", test_name).strip("_")[:80]
    suffix = f"__{test_name}" if test_name else ""
    fname = f"helios_{run_id}{suffix}.pdf"

    dispo = "attachment" if download else "inline"
    from fastapi import Response
    return Response(
        status_code=200,
        headers={
            "Content-Type": "application/pdf",
            "Content-Disposition": f'{dispo}; filename="{fname}"',
        },
    )

@app.get("/runs/{run_id}/report", response_class=HTMLResponse)
def run_report(run_id: str, request: Request):
    rp = run_dir(run_id)
    return render_report(request, run_id, rp)


### V3_UPLOAD_ANALYZE_BLOCK ###

def _utc_now_iso():
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")

def _safe_name(name: str) -> str:
    name = (name or "").strip()
    name = name.replace("\\", "/").split("/")[-1]
    name = re.sub(r"[^A-Za-z0-9._-]+", "_", name)
    name = re.sub(r"_+", "_", name).strip("_")
    return name[:180] if name else "file"

def _ensure_dir(p: Path) -> None:
    p.mkdir(parents=True, exist_ok=True)

def _run_paths(run_id: str):
    rp = run_dir(run_id)
    in_csv = rp / "input" / "csv"
    in_png = rp / "input" / "png"
    out_dir = rp / "analysis_out"
    _ensure_dir(in_csv); _ensure_dir(in_png); _ensure_dir(out_dir)
    return rp, in_csv, in_png, out_dir

@app.get("/runs/{run_id}/files")
def list_run_files(run_id: str):
    rp = run_dir(run_id)
    csv_dir = rp / "input" / "csv"
    png_dir = rp / "input" / "png"
    csv_files = sorted([p.name for p in csv_dir.glob("*.csv")])
    png_files = sorted([p.name for p in png_dir.glob("*.png")])
    return {
        "ok": True,
        "run_id": run_id,
        "csv_count": len(csv_files),
        "png_count": len(png_files),
        "csv_files": csv_files,
        "png_files": png_files,
    }

@app.post("/api/runs/{run_id}/upload/csv")
async def upload_csv(run_id: str, files: list[UploadFile] = File(...)):
    rp = run_dir(run_id)
    outdir = rp / "input" / "csv"
    saved = []
    for f in files:
        name = Path(f.filename or "").name
        if not name.lower().endswith(".csv"):
            continue
        dst = outdir / name
        with dst.open("wb") as w:
            shutil.copyfileobj(f.file, w)
        saved.append(name)
    return {"ok": True, "run_id": run_id, "saved": saved, "saved_count": len(saved)}

@app.post("/api/runs/{run_id}/upload/png")
async def upload_png(run_id: str, files: list[UploadFile] = File(...)):
    rp = run_dir(run_id)
    outdir = rp / "input" / "png"
    saved = []
    for f in files:
        name = Path(f.filename or "").name
        if not name.lower().endswith(".png"):
            continue
        dst = outdir / name
        with dst.open("wb") as w:
            shutil.copyfileobj(f.file, w)
        saved.append(name)
    return {"ok": True, "run_id": run_id, "saved": saved, "saved_count": len(saved)}


@app.post("/api/runs/{run_id}/analyze")
def analyze_run(run_id: str):
    """
    Minimal deterministic analysis pass:
    - validate CSV/PNG presence and basename matching
    - write analysis_out/frame_metrics.csv + analysis_out/summary.json
    - write runs/<run_id>/_status.json
    """
    rp = run_dir(run_id)
    csv_dir = rp / "input" / "csv"
    png_dir = rp / "input" / "png"
    out_dir = rp / "analysis_out"
    out_dir.mkdir(parents=True, exist_ok=True)

    # Collect inputs
    csv_files = sorted([p.name for p in csv_dir.glob("*.csv")])
    png_files = sorted([p.name for p in png_dir.glob("*.png")])

    # Basenames (IR000475)
    csv_bases = [Path(x).stem for x in csv_files]
    png_bases = [Path(x).stem for x in png_files]

    errors = []
    if len(csv_files) == 0:
        errors.append("No CSV files found in input/csv")
    if len(png_files) == 0:
        errors.append("No PNG files found in input/png")

    # Enforce same set if both exist
    matched = False
    common = []
    if not errors:
        set_csv = set(csv_bases)
        set_png = set(png_bases)
        missing_png = sorted(set_csv - set_png)
        missing_csv = sorted(set_png - set_csv)
        if missing_png:
            errors.append(f"Missing PNG for: {missing_png[:10]}{'...' if len(missing_png)>10 else ''}")
        if missing_csv:
            errors.append(f"Missing CSV for: {missing_csv[:10]}{'...' if len(missing_csv)>10 else ''}")
        if not missing_png and not missing_csv:
            matched = True
            common = sorted(set_csv)

    # Write status (fail fast)
    status_path = rp / "_status.json"
    if errors:
        status = {
            "run_id": run_id,
            "state": "error",
            "frames": 0,
            "matched": False,
            "errors": errors,
            "updated_at": _utcnow_iso(),
        }
        status_path.write_text(json.dumps(status, indent=2), encoding="utf-8")
        return {"ok": False, "run_id": run_id, "error": "; ".join(errors)}

    # Minimal frame_metrics.csv
    fm_path = out_dir / "frame_metrics.csv"
    lines = ["idx,base,csv_file,png_file\n"]
    for i, base in enumerate(common):
        lines.append(f'{i},{base},{base}.csv,{base}.png\n')
    fm_path.write_text("".join(lines), encoding="utf-8")

    # Minimal summary.json
    summary = {
        "run_id": run_id,
        "frames": len(common),
        "matched": True,
        "csv_count": len(csv_files),
        "png_count": len(png_files),
        "first": common[0] if common else None,
        "last": common[-1] if common else None,
        "generated_at": _utcnow_iso(),
        "outputs": {
            "frame_metrics_csv": str(fm_path.relative_to(rp)),
        },
    }
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")

    # Ensure folders for later phases
    (out_dir / "plots").mkdir(parents=True, exist_ok=True)
    (out_dir / "thumbnails").mkdir(parents=True, exist_ok=True)

    # Status ok
    status = {
        "run_id": run_id,
        "state": "done",
        "frames": len(common),
        "matched": True,
        "errors": [],
        "updated_at": _utcnow_iso(),
    }
    status_path.write_text(json.dumps(status, indent=2), encoding="utf-8")

    return {"ok": True, "run_id": run_id, "frames": len(common), "matched": True}




@app.get("/api/runs/{run_id}/status")
def run_status(run_id: str):
    rp = run_dir(run_id)
    st = rp / "_status.json"
    if st.exists():
        try:
            data = json.loads(st.read_text(encoding="utf-8", errors="ignore") or "{}")
            data["ok"] = True
            return data
        except Exception as e:
            return {"ok": False, "run_id": run_id, "error": f"Could not parse _status.json: {e}"}
    return {"ok": True, "run_id": run_id, "state": "idle", "message": "No analysis run yet."}




# -------------------------
# List analysis outputs (plots, thumbnails, key files)
# -------------------------
@app.get("/runs/{run_id}/analysis_files")
def analysis_files(run_id: str):
    rp = run_dir(run_id)
    out = rp / "analysis_out"

    def list_dir(p: Path, exts=None):
        if not p.exists() or not p.is_dir():
            return []
        items = []
        for f in sorted(p.iterdir()):
            if f.is_file():
                if exts:
                    if f.suffix.lower() in exts:
                        items.append(f.name)
                else:
                    items.append(f.name)
        return items

    plots = list_dir(out / "plots", exts={".png"})
    thumbs = list_dir(out / "thumbnails", exts={".png", ".jpg", ".jpeg", ".webp"})

    return {
        "ok": True,
        "run_id": run_id,
        "has_analysis_out": out.exists(),
        "plots": plots,
        "thumbnails": thumbs,
        "has_frame_metrics": (out / "frame_metrics.csv").exists(),
        "has_summary": (out / "summary.json").exists(),
        "frame_metrics": "analysis_out/frame_metrics.csv",
        "summary": "analysis_out/summary.json",
    }
