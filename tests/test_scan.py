"""Scan and web tests against a real Postgres. Set TEST_DATABASE_URL to run them.

The tables in that database are emptied, so do not point it at your own data.
"""

import os
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from app import db, scan, web
from app.config import Board
from app.llm import Fit, LLMUnavailable, RankingFailed
from app.sources import BoardNotFound, Job, SourceError

URL = os.environ.get("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not URL, reason="TEST_DATABASE_URL is not set")

CONFIG = """
resume: resume.txt
search: {titles: [Backend Engineer], skills: [Python]}
companies: {use_built_in: false}
boards: {greenhouse: [acme], lever: [other]}
llm: {max_jobs_per_scan: 2}
"""
JOB = Job(
    "greenhouse",
    "acme",
    "1",
    "Backend Engineer",
    "Acme",
    "Remote",
    "https://e.com/1",
    "Python",
    None,
)


class FakeRanker:
    workers = 2

    def __init__(self):
        self.calls = 0
        self.error = None

    def rank(self, prompt):
        self.calls += 1
        if self.error:
            raise self.error
        score = 90 if "Title: Backend Engineer\n" in prompt else 40
        return Fit(
            title_score=score,
            skills_score=score,
            experience_score=score,
            preferences_score=score,
            summary="Summary",
            strengths=[],
            gaps=[],
        )


@pytest.fixture
def setup(tmp_path, monkeypatch):
    path = tmp_path / "config.yaml"
    path.write_text(CONFIG)
    (tmp_path / "resume.txt").write_text("Backend engineer who writes Python. " * 5)
    monkeypatch.setenv("DATABASE_URL", URL)
    monkeypatch.setattr(scan, "CONFIG_PATH", path)
    monkeypatch.setattr(scan, "load_config", lambda: web_config(path))
    monkeypatch.setattr(web, "load_config", lambda: web_config(path))
    db.migrate()
    with db.connect() as conn:
        conn.execute("TRUNCATE jobs, scans")

    boards = {"acme": [JOB], "other": []}

    def fetch(_client, _source, board):
        if isinstance(boards[board.board], Exception):
            raise boards[board.board]
        return boards[board.board]

    ranker = FakeRanker()
    monkeypatch.setattr(scan, "fetch_jobs", fetch)
    monkeypatch.setattr(scan, "create_ranker", lambda *_: ranker)
    return boards, ranker, path


def web_config(path):
    from app.config import load_config

    return load_config(path)


def run():
    status = scan.Scan().run()
    with db.connect() as conn:
        return status, db.latest_scan(conn)


def jobs(show="open"):
    from app.config import Weights

    with db.connect() as conn:
        return db.list_jobs(conn, Weights(), "", show)


def test_ranks_best_first_and_only_once(setup):
    boards, ranker, _ = setup
    boards["acme"] = [
        replace(JOB, external_id="2", title="Backend Engineer, Billing"),
        JOB,
        replace(JOB, external_id="3", title="Accountant"),
    ]
    status, result = run()
    assert (status, result["fetched"], result["matched"], result["ranked"]) == ("done", 3, 2, 2)
    assert [(job["title"], job["fit"]) for job in jobs()] == [
        ("Backend Engineer", 90),
        ("Backend Engineer, Billing", 40),
    ]
    run()
    assert ranker.calls == 2

    boards["acme"][0] = replace(boards["acme"][0], description="Python and Go")
    run()
    assert ranker.calls == 3  # Only the job whose text changed.


def test_limit_leaves_the_rest_for_the_next_scan(setup):
    boards, ranker, _ = setup
    boards["acme"] = [replace(JOB, external_id=str(n)) for n in range(3)]
    run()
    assert sorted(job["fit"] is None for job in jobs()) == [False, False, True]
    run()
    assert ranker.calls == 3


def test_closed_jobs_and_failed_boards(setup):
    boards, _, _ = setup
    run()
    boards["acme"] = SourceError("The board is down.")
    _, result = run()
    assert result["problems"] == ["The board is down."]
    assert len(jobs()) == 1  # A failed board does not close its jobs.
    boards["acme"] = []
    run()
    assert jobs() == []
    assert len(jobs("closed")) == 1


def test_built_in_boards_that_fail_are_reported_together(setup, monkeypatch):
    boards, _, _ = setup
    run()
    built_in = [Board(board=f"co{n}", name=f"Company {n:02}") for n in range(12)]
    everything = [("greenhouse", Board(board="acme")), *(("ashby", board) for board in built_in)]
    monkeypatch.setattr(scan, "boards_to_scan", lambda _: everything)
    boards |= {board.board: SourceError("x") for board in built_in} | {"co0": BoardNotFound("x")}
    _, result = run()
    assert (result["boards_done"], result["boards_total"]) == (13, 13)
    unread, gone = result["problems"]
    assert "Company 10 and 1 more" in unread
    assert gone.endswith("skipped: Company 00.")

    boards["acme"] = BoardNotFound("No such board.")
    run()
    assert jobs() == []  # A board that is gone closes its jobs.


def test_excluded_company_name(setup):
    _, _, path = setup
    path.write_text(
        CONFIG.replace("use_built_in: false", "use_built_in: false, exclude: [ACME Ltd]")
    )
    boards = setup[0]
    boards["acme"] = [replace(JOB, company="Acme Ltd"), replace(JOB, external_id="2")]
    run()
    assert [job["company"] for job in jobs()] == ["Acme"]


def test_llm_problems(setup):
    _, ranker, _ = setup
    ranker.error = RankingFailed("odd answer")
    status, result = run()
    assert status == "done"
    assert "odd answer" in result["problems"][0]
    ranker.error = LLMUnavailable("No key.")
    status, result = run()
    assert (status, result["problems"]) == ("failed", ["No key."])
    assert len(jobs()) == 1  # Listed, but not ranked.


def test_only_one_scan_at_a_time(setup):
    first = scan.Scan()
    with pytest.raises(scan.ScanRunning):
        scan.Scan()
    first.run()
    run()


def test_web(setup):
    boards, _, path = setup
    boards["acme"] = [replace(JOB, title="Backend Engineer <b>&", url="https://e.com/1?a=b&c=d")]
    run()
    with TestClient(web.app, base_url="http://localhost") as client:
        page = client.get("/")
        assert "Backend Engineer &lt;b&gt;&amp;" in page.text
        assert "job_title=Backend+Engineer+%3Cb%3E%26" in page.text
        assert "url=https%3A%2F%2Fe.com%2F1%3Fa%3Db%26c%3Dd" in page.text
        assert client.get("/?q=%25").text.count('class="card job"') == 0

        job_id = jobs()[0]["id"]
        assert client.get(f"/jobs/{job_id}").status_code == 200
        assert client.get("/jobs/99999999999").status_code == 404

        hide = f"/jobs/{job_id}/hide"
        assert client.post(hide, headers={"origin": "https://evil.example"}).status_code == 403
        assert client.post(hide).status_code == 403
        assert client.post(hide, headers={"origin": "http://localhost"}).status_code == 200
        assert jobs() == []

        path.write_text("resume: [")
        assert "not valid YAML" in client.get("/").text
