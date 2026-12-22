"""Finds new companies through JobsPipe, a paid job search.

It is asked for new jobs with the user's titles. Only the company's board name is kept:
the jobs themselves are then read from the company's own board, for free.
"""

import os
import time
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import httpx

from app import db
from app.companies import boards_to_scan, is_excluded
from app.config import Config
from app.discovery import board_from_url

SEARCH_URL = "https://api.jobspipe.dev/v1/jobs/search"
MAX_PAGE = 100  # Smaller plans return fewer without an error.
FIRST_CHECK_DAYS = 7
# Some jobs become searchable late. Seeing one again in the same month costs nothing.
OVERLAP = timedelta(days=1)


class JobsPipeError(Exception):
    pass


def search(client: httpx.Client, key: str, body: dict) -> dict:
    for attempt in range(2):
        try:
            response = client.post(
                SEARCH_URL, json=body, headers={"Authorization": f"Bearer {key}"}
            )
        except httpx.HTTPError as error:
            # Not tried again, because the request may have been charged.
            raise JobsPipeError(f"Could not reach JobsPipe: {type(error).__name__}.") from error
        if response.status_code != 429 or attempt:
            break
        time.sleep(5)
    if response.status_code == 401:
        raise JobsPipeError("JobsPipe did not accept JOBSPIPE_API_KEY. Check it in .env.")
    if response.status_code == 402:
        raise JobsPipeError(
            "Your JobsPipe credits have run out. Add more, or set jobspipe.sources to []."
        )
    if response.status_code != 200:
        raise JobsPipeError(f"JobsPipe returned HTTP {response.status_code}.")
    return response.json()


def board_of(job: dict, source: str) -> str | None:
    """The company's board name, from any of the job's addresses."""
    seen = [item.get("url") for item in job.get("sources") or []]
    for url in filter(None, [job.get("url"), job.get("source_url"), *seen]):
        found = board_from_url(url)
        if found and found[0] == source:
            return found[1]
    return None


def check_source(conn, client: httpx.Client, key: str, config: Config, source: str, limit: int):
    """Adds the companies behind new jobs on one service. Returns (jobs used, jobs left out)."""
    now = datetime.now(UTC)
    last = db.last_jobspipe_check(conn, source)
    since = last - OVERLAP if last else now - timedelta(days=FIRST_CHECK_DAYS)
    body = {
        "job_title_or": config.search.titles,
        "source_or": [source],
        "include_total_results": True,
        "discovered_at_gte": since.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    if config.search.max_age_days:
        body["posted_at_max_age_days"] = min(config.search.max_age_days, 365)

    known = {(kind, board.board.casefold()) for kind, board in boards_to_scan(config)}
    used = added = left_out = seen = 0
    complete = False
    cursor = None
    try:
        while True:
            page = {"limit": min(limit - used, MAX_PAGE)} | ({"cursor": cursor} if cursor else {})
            answer = search(client, key, body | page)
            jobs = answer["data"]
            metadata = answer["metadata"]
            seen += len(jobs)
            used += metadata.get("credits_charged", len(jobs))
            boards = {}
            for job in jobs:
                board = board_of(job, source)
                if board and (source, board.casefold()) not in known:
                    if not is_excluded(config, board):
                        boards.setdefault(board.casefold(), (source, board))
            added += db.add_companies(conn, list(boards.values()))
            cursor = metadata.get("next_cursor")
            if not cursor or not jobs:
                break
            if used >= limit:
                left_out = max((metadata.get("total_results") or 0) - seen, 1)
                break
        complete = True
    except (KeyError, TypeError, ValueError, AttributeError) as error:
        raise JobsPipeError(f"JobsPipe sent an unexpected answer: {error!r}.") from error
    finally:
        db.save_jobspipe_check(conn, source, now, used, added, complete)
    return used, left_out


def find_companies(conn, config: Config) -> None:
    """Checks each chosen service, within the daily limit. Does nothing without a key."""
    key = os.environ.get("JOBSPIPE_API_KEY")
    if not key:
        return
    zone = ZoneInfo(config.daily_scan.time_zone)
    today = datetime.now(zone).replace(hour=0, minute=0, second=0, microsecond=0)
    limit = config.jobspipe.max_jobs_per_day - db.jobspipe_jobs_since(conn, today)
    skipped = []
    left_out = 0
    with httpx.Client(timeout=60) as client:
        for source in config.jobspipe.sources:
            if limit <= 0:
                skipped.append(source.title())
                continue
            used, more = check_source(conn, client, key, config, source, limit)
            limit -= used
            left_out += more
    if left_out:
        raise JobsPipeError(
            f"JobsPipe had more jobs ({left_out} or more) than jobspipe.max_jobs_per_day allows."
        )
    # A second scan on the same day is expected to find the limit used up.
    if skipped and len(skipped) < len(config.jobspipe.sources):
        raise JobsPipeError(
            f"JobsPipe was not asked about {' and '.join(skipped)}, because "
            "jobspipe.max_jobs_per_day was used up."
        )
