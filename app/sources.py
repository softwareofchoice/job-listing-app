"""Fetches open jobs from public Greenhouse, Lever and Ashby job boards."""

import html
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from html.parser import HTMLParser
from urllib.parse import urlsplit

import httpx

from app.config import Board


class SourceError(Exception):
    pass


class BoardNotFound(SourceError):
    pass


@dataclass(frozen=True)
class Job:
    source: str
    board: str
    external_id: str
    title: str
    company: str
    location: str
    url: str
    description: str
    posted_at: datetime | None
    salary: str | None = None
    remote: bool = False
    # Where the job board itself says the job is, if it does. Codes or names.
    countries: tuple[str, ...] = ()


# Decides from a job's title, date and place whether its description is needed.
Wanted = Callable[[Job], bool]


def everything(_: Job) -> bool:
    return True


class _TextExtractor(HTMLParser):
    BLOCKS = {"p", "div", "br", "li", "ul", "ol", "tr", "h1", "h2", "h3", "h4", "h5", "h6"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.skipping = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.skipping += 1
        elif tag in self.BLOCKS:
            self.parts.append("\n- " if tag == "li" else "\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self.skipping = max(0, self.skipping - 1)
        elif tag in self.BLOCKS:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.skipping:
            self.parts.append(re.sub(r"\s+", " ", data))


def html_to_text(value: str) -> str:
    parser = _TextExtractor()
    parser.feed(value)
    parser.close()
    return tidy("".join(parser.parts))


def tidy(text: str) -> str:
    text = text.replace("\x00", "")  # Postgres cannot store it.
    # Images pasted into a posting can add hundreds of thousands of characters.
    text = re.sub(r"\[?data:[\w/+.-]+;base64,[A-Za-z0-9+/=]*\]?", "", text)
    text = re.sub(r"[^\S\n]+", " ", text)
    text = re.sub(r" ?\n ?", "\n", text)
    text = re.sub(r"\n-\s+", "\n- ", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def _web_url(value: str) -> str:
    if urlsplit(value).scheme not in ("http", "https"):
        raise ValueError(f"unexpected job address {value!r}")
    return value


def company_name(board: Board) -> str:
    # Some addresses end in a number, such as acme-2, because "acme" was taken.
    return board.name or re.sub(r"-\d+$", "", board.board).replace("-", " ").title()


def _described(job: Job, wanted: Wanted, describe: Callable[[], str]) -> Job:
    """Adds the description if it is needed. Most jobs are not, and cleaning up text is slow."""
    return replace(job, description=describe()) if wanted(job) else job


def parse_greenhouse(data: dict, board: Board, wanted: Wanted = everything) -> list[Job]:
    return [
        _described(
            Job(
                source="greenhouse",
                board=board.board,
                external_id=str(job["id"]),
                title=tidy(job["title"]),
                company=board.name or tidy(job.get("company_name") or "") or company_name(board),
                location=(location := (job.get("location") or {}).get("name") or ""),
                url=_web_url(job["absolute_url"]),
                description="",
                posted_at=_iso(job.get("first_published") or job.get("updated_at")),
                remote=_says_remote(location, job["title"]),
            ),
            wanted,
            # Greenhouse returns HTML that has itself been escaped.
            lambda job=job: html_to_text(html.unescape(job.get("content") or "")),
        )
        for job in data["jobs"]
    ]


def _lever_description(job: dict) -> str:
    sections = [job.get("descriptionPlain") or ""]
    for section in job.get("lists") or []:
        sections.append(f"{section['text']}\n{html_to_text(section['content'])}")
    sections.append(job.get("additionalPlain") or "")
    return tidy("\n\n".join(filter(None, sections)))


def parse_lever(data: list, board: Board, wanted: Wanted = everything) -> list[Job]:
    jobs = []
    for job in data:
        categories = job.get("categories") or {}
        places = categories.get("allLocations") or [categories.get("location") or ""]
        created = job.get("createdAt")
        parsed = Job(
            source="lever",
            board=board.board,
            external_id=job["id"],
            title=tidy(job["text"]),
            company=company_name(board),
            location=(location := _location(places, job.get("workplaceType") == "remote")),
            url=_web_url(job["hostedUrl"]),
            description="",
            posted_at=datetime.fromtimestamp(created / 1000, UTC) if created else None,
            salary=_lever_salary(job.get("salaryRange")),
            remote=_says_remote(location),
            countries=tuple(filter(None, [job.get("country")])),
        )
        jobs.append(_described(parsed, wanted, lambda job=job: _lever_description(job)))
    return jobs


def parse_ashby(data: dict, board: Board, wanted: Wanted = everything) -> list[Job]:
    return [
        _described(
            Job(
                source="ashby",
                board=board.board,
                external_id=job["id"],
                title=tidy(job["title"]),
                company=company_name(board),
                location=(
                    location := _location(
                        [job.get("location") or ""]
                        + [place["location"] for place in job.get("secondaryLocations") or []],
                        # "isRemote" is also set for hybrid jobs.
                        bool(job.get("isRemote")) and job.get("workplaceType") in (None, "Remote"),
                    )
                ),
                url=_web_url(job["jobUrl"]),
                description="",
                posted_at=_iso(job.get("publishedAt")),
                salary=(job.get("compensation") or {}).get("compensationTierSummary"),
                remote=_says_remote(location),
                countries=_ashby_countries(job),
            ),
            wanted,
            lambda job=job: tidy(job.get("descriptionPlain") or ""),
        )
        for job in data["jobs"]
        if job.get("isListed", True)
    ]


def _iso(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


def _location(places: list[str], remote: bool) -> str:
    text = "; ".join(dict.fromkeys(filter(None, places)))
    if remote and "remote" not in text.lower():
        text = f"{text} (Remote)".strip()
    return text


def _says_remote(*texts: str) -> bool:
    return any(re.search(r"\bremote|\banywhere\b", text, re.IGNORECASE) for text in texts)


def _ashby_countries(job: dict) -> tuple[str, ...]:
    addresses = [
        (place.get("address") or {}).get("postalAddress") or {}
        for place in [job, *(job.get("secondaryLocations") or [])]
    ]
    return tuple(
        address["addressCountry"] for address in addresses if address.get("addressCountry")
    )


def _lever_salary(pay: dict | None) -> str | None:
    if not pay or not (pay.get("min") or pay.get("max")):
        return None
    amounts = " – ".join(f"{pay[key]:,.0f}" for key in ("min", "max") if pay.get(key))
    interval = (pay.get("interval") or "").replace("-", " ")
    return " ".join(filter(None, [pay.get("currency"), amounts, interval]))


SOURCES = {
    "greenhouse": (
        "https://boards-api.greenhouse.io/v1/boards/{board}/jobs?content=true",
        parse_greenhouse,
    ),
    "lever": ("https://api.lever.co/v0/postings/{board}?mode=json", parse_lever),
    "ashby": (
        "https://api.ashbyhq.com/posting-api/job-board/{board}?includeCompensation=true",
        parse_ashby,
    ),
}


RETRY_SECONDS = (5, 15, 30)


def _retry_delay(response: httpx.Response, default: int) -> float:
    try:
        return min(max(float(response.headers["retry-after"]), default), 60)
    except (KeyError, ValueError):
        return default


def _get(client: httpx.Client, url: str) -> httpx.Response:
    """Waits and tries again when the service is busy or the connection drops."""
    for seconds in RETRY_SECONDS:
        try:
            response = client.get(url)
            if response.status_code != 429 and response.status_code < 500:
                return response.raise_for_status()
            time.sleep(_retry_delay(response, seconds))
        except httpx.TransportError:
            time.sleep(seconds)
    return client.get(url).raise_for_status()


def fetch_jobs(
    client: httpx.Client, source: str, board: Board, wanted: Wanted = everything
) -> list[Job]:
    """All open jobs on a board. Only the wanted ones have a description."""
    url, parse = SOURCES[source]
    url = url.format(board=board.board)
    label = f"{source} board '{board.board}'"
    try:
        if source == "greenhouse":
            # Its list without descriptions is far smaller, and often shows nothing is wanted.
            jobs = parse(
                _get(client, url.removesuffix("?content=true")).json(), board, lambda _: False
            )
            if not any(map(wanted, jobs)):
                return jobs
        return parse(_get(client, url).json(), board, wanted)
    except httpx.HTTPStatusError as error:
        if error.response.status_code == 404:
            raise BoardNotFound(f"No {label} exists. Check the name in config.yaml.") from error
        raise SourceError(f"The {label} returned HTTP {error.response.status_code}.") from error
    except httpx.HTTPError as error:
        raise SourceError(f"Could not reach the {label}: {type(error).__name__}.") from error
    except (KeyError, TypeError, ValueError, AttributeError) as error:
        raise SourceError(f"The {label} sent data in an unexpected format: {error!r}.") from error
