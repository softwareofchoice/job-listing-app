from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from app.config import Search
from app.matching import match_job, mentions, title_match
from app.sources import Job

NOW = datetime(2026, 12, 21, tzinfo=UTC)


def job(**changes):
    values = dict(
        source="lever",
        board="acme",
        external_id="1",
        title="Senior Backend Engineer",
        company="Acme",
        location="Chicago, IL (Remote)",
        url="https://example.com",
        description="We use Python and PostgreSQL.",
        posted_at=NOW - timedelta(days=5),
    )
    return Job(**(values | changes))


def search(**changes):
    return Search(**({"titles": ["Backend Engineer"], "skills": ["Python", "Go"]} | changes))


@pytest.mark.parametrize(
    ("title", "wanted", "expected"),
    [
        ("Senior Back-End Developer", "Backend Engineer", 1),
        ("Software Engineering Lead", "Software Engineer", 1),
        ("Site Reliability Engineer", "SRE", 1),
        ("Sales Engineer", "Backend Engineer", 0.5),
        ("Accountant", "Backend Engineer", 0),
    ],
)
def test_title_match(title, wanted, expected):
    assert title_match(title, [wanted]) == expected


@pytest.mark.parametrize(
    ("text", "term", "expected"),
    [
        ("Uses JavaScript", "Java", False),
        ("Uses java daily", "Java", True),
        ("C++ and C#", "C", False),
        ("C++ and C#", "C++", True),
        ("(.NET)", ".NET", True),
        ("ready to go", "Go", False),
        ("Go, Rust", "Go", True),
        ("machine\nlearning", "Machine Learning", True),
        ("Austin, TX", "US", False),
    ],
)
def test_mentions(text, term, expected):
    assert mentions(text, term) is expected


def test_match_reports_skills_found():
    match = match_job(job(), search(), NOW)
    assert match.title_match == 1
    assert match.skills == ["Python"]


@pytest.mark.parametrize(
    "settings",
    [
        {"titles": ["Data Analyst"]},
        {"min_skills": 2},
        {"exclude_titles": ["Senior"]},
        {"locations": ["New York"]},
        {"max_age_days": 3},
    ],
)
def test_jobs_outside_the_settings_are_skipped(settings):
    assert match_job(job(), search(**settings), NOW) is None


def test_remote_in_adds_to_locations():
    settings = search(locations=["Chicago"], remote_in=["United States"])
    remote = replace(job(), location="Americas (Remote)", remote=True)
    assert match_job(remote, settings, NOW)
    assert match_job(replace(job(), location="Chicago, IL"), settings, NOW)
    assert match_job(replace(remote, location="Europe (Remote)"), settings, NOW) is None
    assert match_job(replace(job(), location="Dallas, TX"), settings, NOW) is None
    # Without remote_in, only the text counts, as before.
    assert match_job(remote, search(locations=["Chicago"]), NOW) is None
    assert match_job(replace(job(), location="Dallas, TX"), search(), NOW)


def test_remote_location():
    assert match_job(job(), search(locations=["Remote"]), NOW)
