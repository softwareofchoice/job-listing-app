"""Works out which company boards to search."""

import re
from collections.abc import Iterable
from functools import cache
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

import yaml

from app.config import Board, Config
from app.sources import company_name

SOURCES = ("greenhouse", "lever", "ashby")
SITES = {
    "job-boards.greenhouse.io": "greenhouse",
    "boards.greenhouse.io": "greenhouse",
    "jobs.lever.co": "lever",
    "jobs.ashbyhq.com": "ashby",
}
BOARD_URLS = {
    "greenhouse": "https://job-boards.greenhouse.io/",
    "lever": "https://jobs.lever.co/",
    "ashby": "https://jobs.ashbyhq.com/",
}


@cache
def built_in() -> tuple[tuple[str, Board], ...]:
    data = yaml.safe_load((Path(__file__).parent / "companies.yaml").read_text(encoding="utf-8"))
    return tuple(
        (source, Board(board=board, name=name))
        for source in SOURCES
        for board, name in data[source].items()
    )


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


def own_boards(config: Config) -> list[tuple[str, Board]]:
    return [(source, board) for source in SOURCES for board in getattr(config.boards, source)]


def is_excluded(config: Config, *names: str | None) -> bool:
    excluded = {name.casefold() for name in config.companies.exclude}
    return any(name and name.casefold() in excluded for name in names)


def boards_to_scan(
    config: Config, found: Iterable[tuple[str, str]] = ()
) -> list[tuple[str, Board]]:
    """The user's own boards, the built-in list, then the ones found, without repeats."""
    boards = own_boards(config)
    if config.companies.use_built_in:
        boards += built_in()
    if config.companies.auto_update:
        boards += [(source, Board(board=board)) for source, board in found]
    unique = {}
    for source, board in boards:
        if not is_excluded(config, board.board, board.name):
            unique.setdefault((source, board.board.casefold()), (source, board))
    return list(unique.values())


def list_companies(config: Config, dates: dict[tuple[str, str], dict]) -> list[dict]:
    """The companies the next scan checks, by name. `dates` describes the ones found."""
    own = {(source, board.board.casefold()) for source, board in own_boards(config)}
    listed = {(source, board.board.casefold()) for source, board in built_in()}
    active = [(source, row["board"]) for (source, _), row in dates.items() if row["active"]]
    companies = []
    for source, board in boards_to_scan(config, active):
        key = (source, board.board.casefold())
        row = dates.get(key) or {}
        companies.append(
            {
                "source": source,
                "board": board.board,
                "name": unquote(company_name(board)),
                "url": BOARD_URLS[source] + board.board,
                "origin": "own" if key in own else "built_in" if key in listed else "found",
                "added_at": row.get("added_at"),
                "last_read_at": row.get("last_ok_at"),
            }
        )
    return sorted(companies, key=lambda item: (item["name"].casefold(), item["source"]))
