"""The REST API. Its pages are in job-tracker; the generated reference is at /docs."""

import threading
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Annotated, Literal
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Path, Query, Request
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel

from app import db
from app.companies import list_companies
from app.config import ConfigError, Weights, load_config
from app.scan import ScanRunning, close_interrupted_on_startup, start_in_background
from app.schedule import run_until

Source = Literal["greenhouse", "lever", "ashby"]
COMPANIES_PER_PAGE = 100
JobId = Annotated[int, Path(ge=1, le=2**31 - 1)]


class JobSummary(BaseModel):
    id: int
    title: str
    company: str
    location: str
    url: str
    salary: str | None
    posted_at: datetime | None
    matched_skills: list[str]
    hidden: bool
    summary: str | None
    fit: int | None  # 0 to 100, or null until the job has been ranked.


class JobList(BaseModel):
    total: int  # Everything that was found. Only the first 200 are in "jobs".
    jobs: list[JobSummary]


class JobDetail(JobSummary):
    source: Source
    description: str
    active: bool
    first_seen_at: datetime
    title_score: int | None
    skills_score: int | None
    experience_score: int | None
    preferences_score: int | None
    strengths: list[str] | None
    gaps: list[str] | None
    ranked_by: str | None
    ranked_at: datetime | None


class JobChange(BaseModel):
    hidden: bool


class ScanResult(BaseModel):
    id: int
    status: Literal["running", "done", "failed"]
    rank_only: bool  # Ranked the stored jobs without reading any boards.
    started_at: datetime
    finished_at: datetime | None
    boards_total: int
    boards_done: int
    fetched: int
    matched: int
    to_rank: int
    ranked: int
    problems: list[str]


class Status(BaseModel):
    scan: ScanResult | None  # The latest one.
    new_jobs: int  # Found in the last 24 hours.
    config_problem: str | None


class JobsPipeTotals(BaseModel):
    source: Source
    jobs: int
    new_companies: int
    checked_at: datetime


class Company(BaseModel):
    source: Source
    board: str
    name: str
    url: str
    origin: Literal["own", "built_in", "found"]  # "own" is from config.yaml.
    # Null for companies that are only in config.yaml or the built-in list.
    added_at: datetime | None
    last_read_at: datetime | None


class CompanyList(BaseModel):
    total: int
    page: int  # The last page when a later one was asked for.
    pages: int
    companies: list[Company]
    config_problem: str | None


@asynccontextmanager
async def lifespan(_: FastAPI):
    db.migrate()
    close_interrupted_on_startup()
    stop = threading.Event()
    threading.Thread(target=run_until, args=[stop], daemon=True).start()
    yield
    stop.set()


app = FastAPI(title="job-listing-app", lifespan=lifespan, redoc_url=None)


@app.middleware("http")
async def block_other_websites(request: Request, call_next):
    """Stops websites you visit from starting scans, which can cost money.

    Browsers always say which site such a request comes from. Other programs do not.
    """
    origin = request.headers.get("origin")
    if origin is not None and urlsplit(origin).netloc != request.headers.get("host"):
        return JSONResponse({"detail": "Cross-site requests are not allowed."}, status_code=403)
    return await call_next(request)


def read_weights() -> tuple[Weights, str | None]:
    """The weights, with a message when the config cannot be used."""
    try:
        return load_config().weights, None
    except ConfigError as error:
        return Weights(), str(error)


@app.get("/", include_in_schema=False)
def root():
    return RedirectResponse("/docs")


@app.get("/api/status")
def get_status() -> Status:
    _, config_problem = read_weights()
    with db.connect() as conn:
        return Status(
            scan=db.latest_scan(conn), new_jobs=db.count_new(conn), config_problem=config_problem
        )


@app.get("/api/jobs")
def list_jobs(
    q: str = "",
    show: Literal["open", "new", "hidden", "closed"] = "open",
    sort: Literal["fit", "newest"] = "fit",
) -> JobList:
    """The best fit or newest posting first. `q` searches titles, companies and locations."""
    weights, _ = read_weights()
    with db.connect() as conn:
        jobs = db.list_jobs(conn, weights, q.strip(), show, sort)
    return JobList(total=jobs[0]["total"] if jobs else 0, jobs=jobs)


@app.get("/api/jobs/{job_id}")
def get_job(job_id: JobId) -> JobDetail:
    weights, _ = read_weights()
    with db.connect() as conn:
        job = db.get_job(conn, job_id, weights)
    if not job:
        raise HTTPException(404, "Job not found")
    return JobDetail(**job)


@app.patch("/api/jobs/{job_id}", status_code=204)
def change_job(job_id: JobId, change: JobChange) -> None:
    with db.connect() as conn:
        found = db.set_hidden(conn, job_id, change.hidden)
    if not found:
        raise HTTPException(404, "Job not found")


@app.post("/api/scans", status_code=202)
def start_scan() -> None:
    """Starts a scan in the background. `/api/status` shows its progress."""
    try:
        start_in_background()
    except ScanRunning as error:
        raise HTTPException(409, str(error)) from error


@app.post("/api/rankings", status_code=202)
def start_ranking() -> None:
    """Ranks the stored open jobs that need it, without looking for new ones.

    It runs in the background like a scan, with the same limit on jobs.
    `/api/status` shows its progress.
    """
    try:
        start_in_background(rank_only=True)
    except ScanRunning as error:
        raise HTTPException(409, str(error)) from error


@app.get("/api/jobspipe")
def get_jobspipe() -> list[JobsPipeTotals]:
    """What JobsPipe has cost and found so far, for each service."""
    with db.connect() as conn:
        return db.jobspipe_totals(conn)


@app.get("/api/companies")
def get_companies(
    q: str = "",
    source: Source | None = None,
    sort: Literal["name", "newest"] = "name",
    page: Annotated[int, Query(ge=1)] = 1,
) -> CompanyList:
    """The companies the next scan checks, 100 to a page. `q` searches names."""
    try:
        config = load_config()
    except ConfigError as error:
        return CompanyList(total=0, page=1, pages=1, companies=[], config_problem=str(error))
    with db.connect() as conn:
        found = list_companies(config, db.company_dates(conn))
    search = q.strip().casefold()
    found = [
        item
        for item in found
        if source in (None, item["source"])
        and (search in item["name"].casefold() or search in item["board"].casefold())
    ]
    if sort == "newest":
        # Sorting keeps the order by name among equal dates.
        found.sort(key=lambda item: -item["added_at"].timestamp() if item["added_at"] else 0)
    pages = max(1, -(-len(found) // COMPANIES_PER_PAGE))
    page = min(page, pages)
    start = (page - 1) * COMPANIES_PER_PAGE
    return CompanyList(
        total=len(found),
        page=page,
        pages=pages,
        companies=found[start : start + COMPANIES_PER_PAGE],
        config_problem=None,
    )
