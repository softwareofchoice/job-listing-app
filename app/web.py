"""The web page that lists ranked jobs."""

import os
import threading
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal
from urllib.parse import urlencode, urlsplit

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from app import db
from app.config import ConfigError, Weights, load_config
from app.discovery import DiscoveryError, as_config, find_companies
from app.scan import ScanRunning, close_interrupted_on_startup, start_in_background
from app.schedule import run_until

Show = Literal["open", "new", "hidden", "closed"]
HERE = Path(__file__).parent
TRACKER_URL = os.environ.get("TRACKER_URL", "http://localhost:3000").rstrip("/")


@asynccontextmanager
async def lifespan(_: FastAPI):
    db.migrate()
    close_interrupted_on_startup()
    stop = threading.Event()
    threading.Thread(target=run_until, args=[stop], daemon=True).start()
    yield
    stop.set()


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
templates = Jinja2Templates(directory=HERE / "templates")


@app.middleware("http")
async def block_cross_site_posts(request: Request, call_next):
    """Stops other websites from starting scans, which can cost money."""
    if request.method == "POST":
        origin = request.headers.get("origin")
        if origin is None or urlsplit(origin).netloc != request.headers.get("host"):
            return PlainTextResponse("Cross-site requests are not allowed.", status_code=403)
    return await call_next(request)


def tracker_link(job: dict) -> str:
    query = urlencode(
        {"job_title": job["title"], "company_name": job["company"], "url": job["url"]}
    )
    return f"{TRACKER_URL}/applications/new?{query}"


def fit_band(score: int | None) -> str:
    if score is None:
        return "none"
    return "high" if score >= 70 else "medium" if score >= 50 else "low"


templates.env.globals.update(tracker_link=tracker_link, fit_band=fit_band)


def read_weights() -> tuple[Weights, str | None]:
    """The weights, with a message when the config cannot be used."""
    try:
        return load_config().weights, None
    except ConfigError as error:
        return Weights(), str(error)


@app.get("/")
def index(request: Request, q: str = "", show: Show = "open"):
    weights, config_problem = read_weights()
    with db.connect() as conn:
        jobs = db.list_jobs(conn, weights, q.strip(), show)
        scan = db.latest_scan(conn)
        new = db.count_new(conn)
    return templates.TemplateResponse(
        request,
        "index.html",
        {
            "jobs": jobs,
            "scan": scan,
            "new": new,
            "q": q,
            "show": show,
            "config_problem": config_problem,
        },
    )


@app.get("/jobs/{job_id}")
def job_page(request: Request, job_id: int):
    weights, _ = read_weights()
    with db.connect() as conn:
        job = db.get_job(conn, job_id, weights) if job_id < 2**31 else None
    if not job:
        raise HTTPException(404, "Job not found")
    return templates.TemplateResponse(request, "job.html", {"job": job})


def companies_page(request: Request, context: dict):
    with db.connect() as conn:
        context["jobspipe"] = db.jobspipe_totals(conn)
    return templates.TemplateResponse(request, "companies.html", context)


@app.get("/companies")
def companies(request: Request):
    return companies_page(request, {})


@app.post("/companies")
def search_companies(request: Request):
    # The results are only shown, never stored: see app/discovery.py.
    context = {}
    try:
        with db.connect() as conn:
            listed = db.companies(conn)
        found = find_companies(load_config(), listed)
        context = {"found": found, "lines": as_config(found)}
    except (ConfigError, DiscoveryError) as error:
        context = {"problem": str(error)}
    return companies_page(request, context)


@app.post("/scan")
def scan():
    try:
        start_in_background()
    except ScanRunning:
        pass  # The page already shows its progress.
    return RedirectResponse("/", status_code=303)


@app.post("/jobs/{job_id}/{action}")
def change_hidden(job_id: int, action: Literal["hide", "unhide"], show: Show = "open"):
    with db.connect() as conn:
        found = job_id < 2**31 and db.set_hidden(conn, job_id, action == "hide")
    if not found:
        raise HTTPException(404, "Job not found")
    return RedirectResponse(
        f"/?show={show}" if action == "hide" else f"/jobs/{job_id}", status_code=303
    )
