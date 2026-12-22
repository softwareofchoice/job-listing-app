"""Works out which company boards to search."""

from functools import cache
from pathlib import Path

import yaml

from app.config import Board, Config

SOURCES = ("greenhouse", "lever", "ashby")


@cache
def built_in() -> tuple[tuple[str, Board], ...]:
    data = yaml.safe_load((Path(__file__).parent / "companies.yaml").read_text(encoding="utf-8"))
    return tuple(
        (source, Board(board=board, name=name))
        for source in SOURCES
        for board, name in data[source].items()
    )


def own_boards(config: Config) -> list[tuple[str, Board]]:
    return [(source, board) for source in SOURCES for board in getattr(config.boards, source)]


def is_excluded(config: Config, *names: str | None) -> bool:
    excluded = {name.casefold() for name in config.companies.exclude}
    return any(name and name.casefold() in excluded for name in names)


def boards_to_scan(config: Config) -> list[tuple[str, Board]]:
    """The user's own boards first, then the built-in list, without repeats."""
    boards = own_boards(config)
    if config.companies.use_built_in:
        boards += built_in()
    unique = {}
    for source, board in boards:
        if not is_excluded(config, board.board, board.name):
            unique.setdefault((source, board.board.casefold()), (source, board))
    return list(unique.values())
