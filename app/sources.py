"""Fetches open jobs from public Greenhouse, Lever and Ashby job boards."""

import html
import re
import time
from dataclasses import dataclass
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


def _company(board: Board) -> str:
    return board.name or board.board.replace("-", " ").title()


def parse_greenhouse(data: dict, board: Board) -> list[Job]:
    return [
        Job(
            source="greenhouse",
            board=board.board,
            external_id=str(job["id"]),
            title=tidy(job["title"]),
            company=board.name or tidy(job.get("company_name") or "") or _company(board),
            location=(job.get("location") or {}).get("name") or "",
            url=_web_url(job["absolute_url"]),
            # Greenhouse returns HTML that has itself been escaped.
            description=html_to_text(html.unescape(job.get("content") or "")),
            posted_at=_iso(job.get("first_published") or job.get("updated_at")),
        )
        for job in data["jobs"]
    ]


def parse_lever(data: list, board: Board) -> list[Job]:
    jobs = []
    for job in data:
        categories = job.get("categories") or {}
        places = categories.get("allLocations") or [categories.get("location") or ""]
        sections = [job.get("descriptionPlain") or ""]
        for section in job.get("lists") or []:
            sections.append(f"{section['text']}\n{html_to_text(section['content'])}")
        sections.append(job.get("additionalPlain") or "")
        created = job.get("createdAt")
        jobs.append(
            Job(
                source="lever",
                board=board.board,
                external_id=job["id"],
                title=tidy(job["text"]),
                company=_company(board),
                location=_location(places, job.get("workplaceType") == "remote"),
                url=_web_url(job["hostedUrl"]),
                description=tidy("\n\n".join(filter(None, sections))),
                posted_at=datetime.fromtimestamp(created / 1000, UTC) if created else None,
                salary=_lever_salary(job.get("salaryRange")),
            )
        )
    return jobs


def parse_ashby(data: dict, board: Board) -> list[Job]:
    return [
        Job(
            source="ashby",
            board=board.board,
            external_id=job["id"],
            title=tidy(job["title"]),
            company=_company(board),
            location=_location(
                [job.get("location") or ""]
                + [place["location"] for place in job.get("secondaryLocations") or []],
                bool(job.get("isRemote")),
            ),
            url=_web_url(job["jobUrl"]),
            description=tidy(job.get("descriptionPlain") or ""),
            posted_at=_iso(job.get("publishedAt")),
            salary=(job.get("compensation") or {}).get("compensationTierSummary"),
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


def _retry_delay(response: httpx.Response) -> float:
    try:
        return min(max(float(response.headers["retry-after"]), 1), 30)
    except (KeyError, ValueError):
        return 5


def fetch_jobs(client: httpx.Client, source: str, board: Board) -> list[Job]:
    url, parse = SOURCES[source]
    label = f"{source} board '{board.board}'"
    try:
        response = client.get(url.format(board=board.board))
        if response.status_code == 429:
            time.sleep(_retry_delay(response))
            response = client.get(url.format(board=board.board))
        if response.status_code == 404:
            raise BoardNotFound(f"No {label} exists. Check the name in config.yaml.")
        response.raise_for_status()
        return parse(response.json(), board)
    except httpx.HTTPStatusError as error:
        raise SourceError(f"The {label} returned HTTP {error.response.status_code}.") from error
    except httpx.HTTPError as error:
        raise SourceError(f"Could not reach the {label}: {type(error).__name__}.") from error
    except (KeyError, TypeError, ValueError, AttributeError) as error:
        raise SourceError(f"The {label} sent data in an unexpected format: {error!r}.") from error
