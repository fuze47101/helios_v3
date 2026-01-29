from pathlib import Path
from fastapi import Request
from fastapi.templating import Jinja2Templates

BASE_DIR = Path(__file__).resolve().parents[1]
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))

def render_report(request: Request, run_id: str, rp: Path):
    # rp is passed for future use (paths, counts, etc.)
    return templates.TemplateResponse("report.html", {"request": request, "run_id": run_id})
