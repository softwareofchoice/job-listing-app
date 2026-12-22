import pytest

from app.companies import board_from_url, boards_to_scan, built_in
from app.config import Config


def config(**changes):
    return Config(
        **({"resume": "r.pdf", "search": {"titles": ["Engineer"], "min_skills": 0}} | changes)
    )


def slugs(settings):
    return [(source, board.board) for source, board in boards_to_scan(settings)]


def test_built_in_list_has_no_repeats():
    boards = [(source, board.board.casefold()) for source, board in built_in()]
    assert len(boards) == len(set(boards)) > 2000


def test_own_boards_come_first_and_are_not_repeated():
    found = slugs(config(boards={"greenhouse": ["GitLab", "acme"]}))
    assert found[:2] == [("greenhouse", "GitLab"), ("greenhouse", "acme")]
    assert ("greenhouse", "gitlab") not in found


def test_exclude_by_slug_or_name_and_own_list_only():
    found = slugs(config(companies={"exclude": ["GITLAB", "Scale AI"]}))
    assert ("greenhouse", "gitlab") not in found
    assert ("greenhouse", "scaleai") not in found
    only = config(companies={"use_built_in": False}, boards={"lever": ["acme"]})
    assert slugs(only) == [("lever", "acme")]


def test_nothing_to_search_is_an_error():
    with pytest.raises(ValueError, match="at least one board"):
        config(companies={"use_built_in": False}, boards=None)


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://job-boards.greenhouse.io/acme/jobs/1?x=1", ("greenhouse", "acme")),
        ("https://boards.greenhouse.io/embed/job_app?for=acme&token=1", ("greenhouse", "acme")),
        ("https://jobs.lever.co/acme/123", ("lever", "acme")),
        ("https://jobs.ashbyhq.com/Acme%20Inc/123", ("ashby", "Acme%20Inc")),
        ("https://jobs.lever.co/", None),
        ("https://jobs.lever.co.evil.example/acme", None),
    ],
)
def test_board_from_url(url, expected):
    assert board_from_url(url) == expected


def test_settings_of_the_removed_brave_search_are_ignored():
    assert config(discovery={"max_requests": 8}).search.titles == ["Engineer"]
