import httpx
import pytest

from app import sources
from app.config import Board
from app.sources import (
    SourceError,
    fetch_jobs,
    html_to_text,
    parse_ashby,
    parse_greenhouse,
    parse_lever,
    tidy,
)

ACME = Board(board="acme-inc")
GREENHOUSE_JOB = {
    "id": 7,
    "title": " Engineer ",
    "company_name": "Acme",
    "location": {"name": "Remote, US"},
    "absolute_url": "https://example.com/7",
    "content": "&lt;p&gt;Python &amp;amp; Go&lt;/p&gt;&lt;ul&gt;&lt;li&gt;One&lt;/li&gt;",
    "first_published": "2026-12-16T04:49:42-05:00",
}


def test_greenhouse():
    [job] = parse_greenhouse({"jobs": [GREENHOUSE_JOB]}, ACME)
    assert (job.external_id, job.title, job.company) == ("7", "Engineer", "Acme")
    assert job.description == "Python & Go\n\n- One"
    assert job.posted_at.isoformat() == "2026-12-16T04:49:42-05:00"


def test_lever():
    data = {
        "id": "a",
        "text": "Engineer",
        "categories": {"location": "Paris", "allLocations": ["Paris", "Lyon"]},
        "workplaceType": "remote",
        "hostedUrl": "https://example.com/a",
        "createdAt": 1786469891368,
        "descriptionPlain": "Intro",
        "lists": [{"text": "Needs", "content": "<li>Python</li>"}],
        "additionalPlain": "More",
        "salaryRange": {
            "min": 100000,
            "max": 150000,
            "currency": "USD",
            "interval": "per-year-salary",
        },
    }
    [job] = parse_lever([data], ACME)
    assert job.company == "Acme Inc"
    assert job.location == "Paris; Lyon (Remote)"
    assert job.description == "Intro\n\nNeeds\n- Python\n\nMore"
    assert job.salary == "USD 100,000 – 150,000 per year salary"
    assert job.posted_at.year == 2026


def test_ashby_skips_unlisted_jobs():
    data = {
        "id": "a",
        "title": "Engineer",
        "location": "Berlin",
        "secondaryLocations": [{"location": "Remote - EU"}],
        "isRemote": True,
        "isListed": True,
        "jobUrl": "https://example.com/a",
        "publishedAt": "2024-03-04T14:29:08.532+00:00",
        "descriptionPlain": "Text",
        "compensation": {"compensationTierSummary": "€150K"},
    }
    jobs = parse_ashby({"jobs": [data, data | {"id": "b", "isListed": False}]}, ACME)
    assert [job.external_id for job in jobs] == ["a"]
    assert (jobs[0].location, jobs[0].salary) == ("Berlin; Remote - EU", "€150K")


@pytest.mark.parametrize(
    ("board", "company"),
    [("acme-inc", "Acme Inc"), ("acme-2", "Acme"), ("lab37", "Lab37"), ("7-eleven", "7 Eleven")],
)
def test_company_name_from_address(board, company):
    assert sources.company_name(Board(board=board)) == company


def test_text_cleanup():
    assert html_to_text("<script>bad()</script>A<br>B") == "A\nB"
    assert tidy("See [data:image/png;base64,iVBOR/+a=] here\x00") == "See here"


def client(status=200, body=None):
    transport = httpx.MockTransport(lambda _: httpx.Response(status, json=body))
    return httpx.Client(transport=transport)


@pytest.mark.parametrize(
    ("status", "body", "message"),
    [
        (404, {}, "Check the name"),
        (500, {}, "HTTP 500"),
        (200, {"unexpected": 1}, "unexpected format"),
        (200, {"jobs": [GREENHOUSE_JOB | {"absolute_url": "javascript:x"}]}, "unexpected format"),
    ],
)
def test_fetch_problems(monkeypatch, status, body, message):
    monkeypatch.setattr(sources.time, "sleep", lambda _: None)
    with pytest.raises(SourceError, match=message):
        fetch_jobs(client(status, body), "greenhouse", ACME)


def test_greenhouse_descriptions_are_fetched_only_when_wanted():
    urls = []

    def answer(request):
        urls.append(str(request.url))
        jobs = [GREENHOUSE_JOB, GREENHOUSE_JOB | {"id": 8, "title": "Chef"}]
        if "content=true" not in urls[-1]:
            jobs = [{key: job[key] for key in job if key != "content"} for job in jobs]
        return httpx.Response(200, json={"jobs": jobs})

    http = httpx.Client(transport=httpx.MockTransport(answer))
    assert len(fetch_jobs(http, "greenhouse", ACME, lambda _: False)) == 2
    assert len(urls) == 1
    engineer, chef = fetch_jobs(http, "greenhouse", ACME, lambda job: job.title == "Engineer")
    assert "Python" in engineer.description
    assert chef.description == ""
    assert len(urls) == 3


def test_tries_again_when_busy_or_disconnected(monkeypatch):
    monkeypatch.setattr(sources.time, "sleep", lambda _: None)
    answers = [
        httpx.ConnectError("dropped"),
        httpx.Response(429),
        httpx.Response(200, json={"jobs": []}),
    ]

    def answer(_):
        result = answers.pop(0)
        if isinstance(result, Exception):
            raise result
        return result

    http = httpx.Client(transport=httpx.MockTransport(answer))
    assert fetch_jobs(http, "ashby", ACME) == []


def test_ashby_marks_hybrid_jobs_as_remote_too():
    job = {
        "id": "a",
        "title": "Engineer",
        "location": "Americas",
        "isRemote": True,
        "workplaceType": "Remote",
        "address": {"postalAddress": {"addressCountry": "United States"}},
        "jobUrl": "https://example.com/a",
        "descriptionPlain": "",
    }
    hybrid_job = job | {"location": "Boston", "workplaceType": "Hybrid"}
    [remote, hybrid] = parse_ashby({"jobs": [job, hybrid_job]}, ACME)
    assert (remote.location, remote.remote) == ("Americas (Remote)", True)
    assert remote.countries == ("United States",)
    assert (hybrid.location, hybrid.remote) == ("Boston", False)
