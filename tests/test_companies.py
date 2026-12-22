import httpx
import pytest

from app import discovery
from app.companies import boards_to_scan, built_in
from app.config import Config
from app.discovery import DiscoveryError, Found, as_config, board_from_url, find_companies
from app.sources import Job, SourceError


def config(**changes):
    return Config(
        **({"resume": "r.pdf", "search": {"titles": ["Engineer"], "min_skills": 0}} | changes)
    )


def slugs(settings):
    return [(source, board.board) for source, board in boards_to_scan(settings)]


def test_built_in_list_has_no_repeats():
    boards = [(source, board.board.casefold()) for source, board in built_in()]
    assert len(boards) == len(set(boards)) > 300
    assert all(board.name for _, board in built_in())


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


@pytest.fixture
def brave(monkeypatch):
    """Answers Brave requests from a function, and records them."""
    monkeypatch.setenv("BRAVE_API_KEY", "key")
    monkeypatch.setattr(discovery.time, "sleep", lambda _: None)
    requests = []
    real_client = httpx.Client

    def install(answer):
        def handler(request):
            requests.append(request)
            return answer(request)

        monkeypatch.setattr(
            discovery.httpx,
            "Client",
            lambda **_: real_client(transport=httpx.MockTransport(handler)),
        )
        return requests

    return install


def test_find_companies_skips_known_and_dead_boards(brave, monkeypatch):
    def answer(request):
        assert request.headers["x-subscription-token"] == "key"
        site = request.url.params["q"].split()[0].removeprefix("site:")
        urls = [f"https://{site}/{name}/1" for name in ("gitlab", "new-co", "NEW-CO", "dead")]
        return httpx.Response(
            200,
            json={
                "web": {"results": [{"url": url} for url in urls]},
                "query": {"more_results_available": False},
            },
        )

    def fetch(_client, source, board):
        if board.board == "dead" or source != "greenhouse":
            raise SourceError("gone")
        job = Job(
            "greenhouse", board.board, "1", "Engineer", "New Co", "", "https://e.com", "", None
        )
        return [job]

    requests = brave(answer)
    monkeypatch.setattr(discovery, "fetch_jobs", fetch)
    [found] = find_companies(config())
    assert (found.board.casefold(), found.company, found.matches) == ("new-co", "New Co", 1)
    assert len(requests) == 4  # One title on four sites, with no second pages.


def test_request_limit(brave):
    more = {
        "web": {"results": [{"url": "https://example.com"}]},
        "query": {"more_results_available": True},
    }
    requests = brave(lambda _: httpx.Response(200, json=more))
    assert find_companies(config(discovery={"max_requests": 6})) == []
    assert [request.url.params["offset"] for request in requests] == ["0"] * 4 + ["1"] * 2


@pytest.mark.parametrize(("status", "message"), [(422, "BRAVE_API_KEY"), (429, "limit")])
def test_brave_problems(brave, status, message):
    brave(lambda _: httpx.Response(status))
    with pytest.raises(DiscoveryError, match=message):
        find_companies(config())


def test_missing_key(monkeypatch):
    monkeypatch.delenv("BRAVE_API_KEY", raising=False)
    with pytest.raises(DiscoveryError, match="BRAVE_API_KEY"):
        find_companies(config())


def test_lines_can_be_pasted_into_the_config():
    import yaml

    lines = as_config([Found("lever", "1234", "A", 1, 0), Found("ashby", "b", "B", 1, 1)])
    boards = yaml.safe_load("boards:\n" + lines)["boards"]
    assert config(boards=boards).boards.lever[0].board == "1234"
