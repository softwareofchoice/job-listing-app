"""Finds companies that are not on the list yet, using Brave Search.

Brave's terms do not allow storing its results on ordinary plans. Nothing found here
is saved: each company is checked on its own job board, shown once, and it is up to
the user to add it to their config.
"""

import os
import re
import time
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from itertools import product
from urllib.parse import parse_qs, urlsplit

import httpx

from app.companies import boards_to_scan, is_excluded
from app.config import Board, Config
from app.matching import match_job
from app.sources import SourceError, fetch_jobs

SEARCH_URL = "https://api.search.brave.com/res/v1/web/search"
SITES = {
    "job-boards.greenhouse.io": "greenhouse",
    "boards.greenhouse.io": "greenhouse",
    "jobs.lever.co": "lever",
    "jobs.ashbyhq.com": "ashby",
}
MAX_PAGES = 10  # Brave's limit.


class DiscoveryError(Exception):
    pass


@dataclass(frozen=True)
class Found:
    source: str
    board: str
    company: str
    open_jobs: int
    matches: int


def board_from_url(url: str) -> tuple[str, str] | None:
    """Reads the service and board name from a job posting's address."""
    parts = urlsplit(url)
    source = SITES.get(parts.hostname or "")
    board = parts.path.strip("/").split("/")[0]
    if source == "greenhouse" and board == "embed":
        board = parse_qs(parts.query).get("for", [""])[0]
    if source and re.fullmatch(r"[A-Za-z0-9._%-]+", board):
        return source, board
    return None


def search_page(client: httpx.Client, key: str, query: str, page: int) -> tuple[list[str], bool]:
    """Returns the result addresses, and whether there are more pages."""
    for attempt in range(3):
        try:
            response = client.get(
                SEARCH_URL,
                params={"q": query, "count": 20, "offset": page, "freshness": "pm"},
                headers={"X-Subscription-Token": key, "Accept": "application/json"},
            )
        except httpx.HTTPError as error:
            raise DiscoveryError(
                f"Could not reach Brave Search: {type(error).__name__}."
            ) from error
        if response.status_code != 429 or attempt == 2:
            break
        time.sleep(1.5)
    if response.status_code == 429:
        raise DiscoveryError("Brave Search says you have reached your plan's limit.")
    if response.status_code != 200:
        raise DiscoveryError(
            f"Brave Search returned HTTP {response.status_code}. Check BRAVE_API_KEY and your plan."
        )
    data = response.json()
    urls = [result["url"] for result in (data.get("web") or {}).get("results") or []]
    more = bool((data.get("query") or {}).get("more_results_available"))
    return urls, more and bool(urls)


def search_boards(client: httpx.Client, key: str, config: Config) -> set[tuple[str, str]]:
    """Searches every title on every site, first pages first, within the request limit."""
    queries = [
        f'site:{site} "{title.replace(chr(34), "")}"'
        for title, site in product(config.search.titles, SITES)
    ]
    found = {}
    requests = 0
    for page in range(MAX_PAGES):
        remaining = []
        for query in queries:
            if requests == config.discovery.max_requests:
                return set(found.values())
            urls, more = search_page(client, key, query, page)
            requests += 1
            for item in filter(None, map(board_from_url, urls)):
                found.setdefault((item[0], item[1].casefold()), item)
            if more:
                remaining.append(query)
        queries = remaining
    return set(found.values())


def find_companies(config: Config, listed: Iterable[tuple[str, str]] = ()) -> list[Found]:
    """Companies with open jobs that are not listed yet, most matching jobs first."""
    key = os.environ.get("BRAVE_API_KEY")
    if not key:
        raise DiscoveryError("Set BRAVE_API_KEY in .env and restart to find companies.")
    known = {(source, board.board.casefold()) for source, board in boards_to_scan(config, listed)}
    now = datetime.now(UTC)

    with httpx.Client(timeout=60, follow_redirects=True) as client:

        def check(item: tuple[str, str]) -> Found | None:
            source, board = item
            try:
                jobs = fetch_jobs(client, source, Board(board=board))
            except SourceError:
                return None
            if not jobs or is_excluded(config, board, jobs[0].company):
                return None
            matches = sum(match_job(job, config.search, now) is not None for job in jobs)
            return Found(source, board, jobs[0].company, len(jobs), matches)

        new = [
            item
            for item in search_boards(client, key, config)
            if (item[0], item[1].casefold()) not in known
        ]
        with ThreadPoolExecutor(6) as pool:
            found = [item for item in pool.map(check, new) if item]
    return sorted(found, key=lambda item: (-item.matches, item.company.casefold()))


def as_config(found: list[Found]) -> str:
    """The lines to paste under 'boards:' in config.yaml."""
    lines = []
    for source in ("greenhouse", "lever", "ashby"):
        boards = [item.board for item in found if item.source == source]
        if boards:
            # Quoted, because YAML would read a name such as 1234 or "on" as another type.
            lines += [f"  {source}:", *(f'    - "{board}"' for board in boards)]
    return "\n".join(lines)
