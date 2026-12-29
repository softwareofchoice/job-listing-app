"""Scan and API tests against a real Postgres. Set TEST_DATABASE_URL to run them.

The tables in that database are emptied, so do not point it at your own data.
"""

import json
import os
import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from fastapi.testclient import TestClient

from app import api, company_index, db, jobspipe, scan, schedule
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
    for name in ("JOBSPIPE_API_KEY", "EMAIL_TO", "SMTP_HOST"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(scan, "CONFIG_PATH", path)
    monkeypatch.setattr(scan, "load_config", lambda: web_config(path))
    monkeypatch.setattr(api, "load_config", lambda: web_config(path))
    db.migrate()
    with db.connect() as conn:
        conn.execute("TRUNCATE jobs, scans, companies, company_indexes, jobspipe_checks")

    boards = {"acme": [JOB], "other": []}

    def fetch(_client, _source, board, _wanted):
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


def test_rank_only_ranks_stored_jobs_without_reading_boards(setup, monkeypatch):
    boards, ranker, _ = setup
    boards["acme"] = [replace(JOB, external_id=str(n)) for n in range(3)]
    run()

    def unexpected(*_):
        raise AssertionError("a ranking run must not do this")

    for name in ("fetch_jobs", "update_companies", "find_companies", "send_result"):
        monkeypatch.setattr(scan, name, unexpected)
    assert scan.Scan(rank_only=True).run() == "done"
    with db.connect() as conn:
        result = db.latest_scan(conn)
    assert (result["rank_only"], result["to_rank"], result["ranked"]) == (True, 1, 1)
    assert (result["boards_total"], result["problems"]) == (0, [])
    assert [job["fit"] for job in jobs()] == [90, 90, 90]

    assert scan.Scan(rank_only=True).run() == "done"
    assert ranker.calls == 3  # Nothing had changed.


def test_rank_only_does_not_replace_the_daily_scan(setup, monkeypatch):
    path = setup[2]
    path.write_text(CONFIG + "daily_scan: {at: '07:00', time_zone: UTC}\n")
    started = []
    monkeypatch.setattr(schedule, "load_config", lambda: web_config(path))
    monkeypatch.setattr(schedule, "start_in_background", lambda: started.append(True))
    monkeypatch.setattr(schedule, "last_started", None)
    scan.Scan(rank_only=True).run()
    assert schedule.start_if_due(datetime.now(UTC))
    run()
    monkeypatch.setattr(schedule, "last_started", None)
    assert not schedule.start_if_due(datetime.now(UTC))
    assert started == [True]


def test_api_starts_ranking(setup, monkeypatch):
    started = []
    monkeypatch.setattr(api, "start_in_background", lambda **options: started.append(options))
    client = TestClient(api.app)
    assert client.post("/api/rankings").status_code == 202
    assert started == [{"rank_only": True}]

    def busy(**_):
        raise scan.ScanRunning("A scan is already running.")

    monkeypatch.setattr(api, "start_in_background", busy)
    assert client.post("/api/rankings").status_code == 409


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
    monkeypatch.setattr(scan, "boards_to_scan", lambda *_: everything)
    boards |= {board.board: SourceError("x") for board in built_in} | {"co0": BoardNotFound("x")}
    _, result = run()
    assert (result["boards_done"], result["boards_total"]) == (13, 13)
    unread, gone = result["problems"]
    assert "Company 10 and 1 more" in unread
    assert unread.endswith("Last reason: x")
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


def test_self_updating_companies(setup, monkeypatch):
    boards, _, path = setup
    path.write_text(CONFIG.replace("use_built_in: false", "use_built_in: false, auto_update: true"))
    contents = {"CC-MAIN-2026-47": [("ashby", "Acme-2"), ("ashby", "dead"), ("greenhouse", "ACME")]}
    reads = []

    def read_index(_client, index):
        reads.append(index)
        return contents[index]

    names = ["CC-MAIN-2026-47", "CC-MAIN-2009-2010"]
    monkeypatch.setattr(company_index, "read_index", read_index)
    monkeypatch.setattr(
        company_index,
        "request",
        lambda *_: httpx.Response(200, text="".join(f"<a>{name}</a>" for name in names)),
    )
    job = replace(JOB, source="ashby", board="Acme-2", company="Acme 2")
    boards |= {"Acme-2": [job], "dead": BoardNotFound("x")}

    def listed():
        with db.connect() as conn:
            return db.companies(conn)

    _, result = run()
    # The user's own "acme" is not read twice, and the dead board is dropped quietly.
    assert (result["boards_total"], result["problems"]) == (4, [])
    assert listed() == [("ashby", "Acme-2"), ("greenhouse", "ACME")]
    assert {job["company"] for job in jobs()} == {"Acme", "Acme 2"}

    boards["Acme-2"] = BoardNotFound("x")
    for remaining in (2, 2, 1):  # Dropped after three misses in a row.
        run()
        assert len(listed()) == remaining
    assert reads == ["CC-MAIN-2026-47"]  # Each index is read once.

    boards["Acme-2"] = [job]
    names.insert(0, "CC-MAIN-2026-51")
    contents["CC-MAIN-2026-51"] = [("ashby", "acme-2")]
    run()
    assert ("ashby", "Acme-2") in listed()  # Back in a later index, so tried again.


def test_company_list_problem_does_not_stop_the_scan(setup, monkeypatch):
    _, _, path = setup
    path.write_text(CONFIG.replace("use_built_in: false", "use_built_in: false, auto_update: true"))

    def fail(*_):
        raise company_index.IndexUnavailable("HTTP 503")

    monkeypatch.setattr(company_index, "request", fail)
    status, result = run()
    assert status == "done"
    assert "new companies (HTTP 503)" in result["problems"][0]


JOBSPIPE = CONFIG.replace("use_built_in: false", "use_built_in: false, auto_update: true")


@pytest.fixture
def pipe(setup, monkeypatch):
    """Answers JobsPipe requests from a list, and records what was asked."""
    boards, _, path = setup
    path.write_text(JOBSPIPE)
    monkeypatch.setenv("JOBSPIPE_API_KEY", "key")
    monkeypatch.setattr(scan, "update_companies", lambda _: 0)
    monkeypatch.setattr(jobspipe.time, "sleep", lambda _: None)
    answers, asked = [], []

    def answer(request):
        assert request.headers["authorization"] == "Bearer key"
        asked.append(json.loads(request.content))
        return answers.pop(0)

    client = httpx.Client
    monkeypatch.setattr(
        jobspipe.httpx, "Client", lambda **_: client(transport=httpx.MockTransport(answer))
    )
    return boards, path, answers, asked


def found(*urls, cursor=None, total=None, charged=None):
    return httpx.Response(
        200,
        json={
            "metadata": {
                "next_cursor": cursor,
                "total_results": total,
                "credits_charged": len(urls) if charged is None else charged,
            },
            "data": [{"url": url} for url in urls],
        },
    )


def test_jobspipe_adds_new_companies(pipe):
    boards, _, answers, asked = pipe
    boards["NewCo"] = [replace(JOB, source="lever", board="NewCo", company="Newco")]
    lever = "https://jobs.lever.co"
    answers.append(
        found(f"{lever}/NewCo/1", f"{lever}/newco/2", f"{lever}/other/1", "https://e.com/x")
    )
    _, result = run()
    assert result["problems"] == []
    assert {job["company"] for job in jobs()} == {"Acme", "Newco"}  # Read in the same scan.
    assert asked[0]["job_title_or"] == ["Backend Engineer"]
    assert (asked[0]["source_or"], asked[0]["limit"]) == (["lever"], 25)
    with db.connect() as conn:
        [totals] = db.jobspipe_totals(conn)
    assert (totals["jobs"], totals["new_companies"]) == (4, 1)

    answers.append(found(f"{lever}/other/1", charged=0))
    run()
    with db.connect() as conn:
        assert db.jobspipe_totals(conn)[0]["jobs"] == 4  # A repeat costs nothing.
    assert asked[1]["limit"] == 21  # What is left of today's limit.
    assert asked[1]["discovered_at_gte"] > asked[0]["discovered_at_gte"]
    with TestClient(api.app, base_url="http://localhost") as client:
        [totals] = client.get("/api/jobspipe").json()
    assert (totals["source"], totals["jobs"], totals["new_companies"]) == ("lever", 4, 1)


def test_jobspipe_daily_limit(pipe):
    _, path, answers, asked = pipe
    path.write_text(JOBSPIPE + "jobspipe: {sources: [lever, ashby], max_jobs_per_day: 3}\n")
    answers += [
        found("https://e.com/1", "https://e.com/2", cursor="c", total=9),
        found("https://e.com/3", cursor="d", total=9),
    ]
    _, result = run()
    assert [(item["limit"], item.get("cursor")) for item in asked] == [(3, None), (1, "c")]
    assert "more jobs (6 or more)" in result["problems"][0]
    status, result = run()
    assert (status, result["problems"], len(asked)) == ("done", [], 2)  # Used up for today.


@pytest.mark.parametrize(
    ("answer", "message"),
    [
        (httpx.Response(401), "did not accept"),
        (httpx.Response(402), "run out"),
        (httpx.Response(500), "HTTP 500"),
        (httpx.Response(200, json={"odd": 1}), "unexpected answer"),
        (httpx.Response(200, text="<html>"), "unexpected answer"),
    ],
)
def test_jobspipe_problems_do_not_stop_the_scan(pipe, answer, message):
    _, _, answers, asked = pipe
    answers += [answer, found()]
    status, result = run()
    assert status == "done"
    assert message in result["problems"][0]
    run()
    # The period is asked for again, to within the time between the two scans.
    first, second = (datetime.fromisoformat(item["discovered_at_gte"]) for item in asked)
    assert second - first < timedelta(minutes=1)


def test_jobspipe_is_skipped_without_a_key(pipe, monkeypatch):
    monkeypatch.delenv("JOBSPIPE_API_KEY")
    _, result = run()
    assert (result["problems"], pipe[3]) == ([], [])


def test_new_jobs(setup):
    boards, ranker, path = setup
    run()
    with db.connect() as conn:
        conn.execute("UPDATE jobs SET first_seen_at = now() - interval '2 days'")
    path.write_text(CONFIG.replace("max_jobs_per_scan: 2", "max_jobs_per_scan: 1"))
    # The old job is the closer match and needs ranking again, but the new one goes first.
    boards["acme"] = [
        replace(JOB, description="Python, changed"),
        replace(JOB, external_id="2", title="Senior Backend Engineer, Billing"),
    ]
    run()
    assert [job["title"] for job in jobs("new")] == ["Senior Backend Engineer, Billing"]
    assert jobs("new")[0]["fit"] is not None
    assert ranker.calls == 2
    with TestClient(api.app, base_url="http://localhost") as client:
        assert client.get("/api/status").json()["new_jobs"] == 1
        assert client.get("/api/jobs?show=new").json()["total"] == 1


def test_daily_scan_runs_once_a_day_and_catches_up(setup, monkeypatch):
    _, _, path = setup
    monkeypatch.setattr(schedule, "last_started", None)
    monkeypatch.setattr(schedule, "load_config", lambda: web_config(path))
    monkeypatch.setattr(schedule, "start_in_background", lambda: scan.Scan().run())
    now = datetime.now(UTC)
    assert not schedule.start_if_due(now)  # No time is set.
    due = now - timedelta(minutes=5)
    path.write_text(CONFIG + f'daily_scan: {{at: "{due:%H:%M}"}}\n')
    assert schedule.start_if_due(now)
    assert not schedule.start_if_due(now)
    assert not schedule.start_if_due(now + timedelta(hours=23))
    with monkeypatch.context() as patch:
        patch.setattr(db, "connect", lambda: pytest.fail("woke the database"))
        assert not schedule.start_if_due(now)
    assert schedule.start_if_due(now + timedelta(days=3))


def test_slow_steps_keep_the_database_awake(setup, monkeypatch):
    monkeypatch.setattr(scan, "KEEP_AWAKE_SECONDS", 0.05)
    first = scan.Scan()
    query = "SELECT query FROM pg_stat_activity WHERE pid = %s"
    with db.connect(autocommit=True) as conn:
        for _ in range(100):
            if conn.execute(query, [first.conn.info.backend_pid]).fetchone()["query"] == "SELECT 1":
                break
            time.sleep(0.05)
        else:
            pytest.fail("no query was sent")
    assert first.run() == "done"


def test_refuses_pooled_connections(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@ep-x-1-pooler.aws.neon.tech/neondb")
    with pytest.raises(RuntimeError, match="pooling"):
        db.connect()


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


def test_emails_the_jobs_a_scan_found_first(setup, monkeypatch):
    boards, _, path = setup
    sent = []
    monkeypatch.setattr(scan, "send_result", lambda result, jobs: sent.append((result, jobs)))
    run()
    boards["acme"] = [JOB, replace(JOB, external_id="2", title="Backend Engineer, Billing")]
    run()
    boards["acme"] = [JOB]
    run()
    titles = [[job["title"] for job in jobs] for _, jobs in sent]
    assert titles == [["Backend Engineer"], ["Backend Engineer, Billing"], []]
    assert sent[0][0]["status"] == "done"
    assert sent[0][1][0]["fit"] == 90

    path.write_text("resume: [")
    run()
    assert (sent[3][0]["status"], sent[3][1]) == ("failed", [])
    assert "not valid YAML" in sent[3][0]["problems"][0]


def test_email_problem_does_not_fail_the_scan(setup, monkeypatch):
    monkeypatch.setenv("EMAIL_TO", "me@example.com")
    status, result = run()
    assert (status, result["status"]) == ("done", "done")
    assert "Set SMTP_HOST and EMAIL_FROM" in result["problems"][0]


def test_api(setup):
    boards, _, path = setup
    boards["acme"] = [JOB, replace(JOB, external_id="2", title="Backend Engineer, Billing")]
    with TestClient(api.app, base_url="http://localhost") as client:
        assert client.get("/api/status").json() == {
            "scan": None,
            "new_jobs": 0,
            "config_problem": None,
        }
        run()
        found = client.get("/api/jobs").json()
        assert found["total"] == 2
        assert (found["jobs"][0]["title"], found["jobs"][0]["fit"]) == ("Backend Engineer", 90)
        assert client.get("/api/jobs?q=billing").json()["total"] == 1
        assert client.get("/api/jobs?q=%25").json() == {"total": 0, "jobs": []}
        assert client.get("/api/jobs?show=other").status_code == 422

        status = client.get("/api/status").json()
        assert (status["scan"]["status"], status["new_jobs"]) == ("done", 2)

        url = f"/api/jobs/{found['jobs'][0]['id']}"
        assert client.get(url).json()["description"] == "Python"
        assert client.get("/api/jobs/2147483647").status_code == 404
        assert client.get("/api/jobs/99999999999").status_code == 422

        other_site = {"origin": "https://evil.example"}
        assert client.patch(url, json={"hidden": True}, headers=other_site).status_code == 403
        assert client.post("/api/scans", headers=other_site).status_code == 403
        assert client.patch(url, json={"hidden": True}).status_code == 204
        assert client.get("/api/jobs").json()["total"] == 1
        assert client.get("/api/jobs?show=hidden").json()["total"] == 1
        missing = client.patch("/api/jobs/2147483647", json={"hidden": True})
        assert missing.status_code == 404

        path.write_text("resume: [")
        assert "not valid YAML" in client.get("/api/status").json()["config_problem"]


def test_api_lists_companies(setup, monkeypatch):
    _, _, path = setup
    with db.connect() as conn:
        # ACME repeats a board from the config, and Gone was dropped.
        found = [("greenhouse", "ACME"), ("ashby", "new%20co"), ("ashby", "Gone")]
        db.add_companies(conn, found)
        conn.execute("UPDATE companies SET active = false WHERE board = 'Gone'")
    with TestClient(api.app, base_url="http://localhost") as client:

        def get(query=""):
            return client.get(f"/api/companies{query}").json()

        assert get()["total"] == 2  # Found companies are only scanned with auto_update.
        path.write_text(CONFIG.replace("use_built_in: false", "auto_update: true"))
        monkeypatch.setattr("app.companies.built_in", lambda: (("lever", Board(board="listed")),))
        result = get()
        assert [(item["name"], item["origin"]) for item in result["companies"]] == [
            ("Acme", "own"),
            ("Listed", "built_in"),
            ("New Co", "found"),
            ("Other", "own"),
        ]
        assert result["companies"][2]["url"] == "https://jobs.ashbyhq.com/new%20co"
        assert result["companies"][1]["added_at"] is None
        assert get("?sort=newest")["companies"][-1]["added_at"] is None
        assert [item["board"] for item in get("?q=NEW co")["companies"]] == ["new%20co"]
        assert get("?source=lever")["total"] == 2

        monkeypatch.setattr(api, "COMPANIES_PER_PAGE", 3)
        last = get("?page=9")
        assert (last["page"], last["pages"], len(last["companies"])) == (2, 2, 1)
        assert client.get("/api/companies?page=0").status_code == 422
        path.write_text("resume: [")
        assert "not valid YAML" in get()["config_problem"]


def test_api_sorts_by_posting_date(setup):
    boards, _, path = setup
    path.write_text(CONFIG.replace("max_jobs_per_scan: 2", "max_jobs_per_scan: 3"))
    now = datetime.now(UTC)
    boards["acme"] = [
        JOB,  # The best fit, but without a date.
        replace(JOB, external_id="2", title="Backend Engineer, Old", posted_at=now - timedelta(3)),
        replace(JOB, external_id="3", title="Backend Engineer, New", posted_at=now),
    ]
    run()
    with TestClient(api.app, base_url="http://localhost") as client:

        def titles(query):
            return [job["title"] for job in client.get(f"/api/jobs{query}").json()["jobs"]]

        newest = ["Backend Engineer, New", "Backend Engineer, Old", "Backend Engineer"]
        assert titles("?sort=newest") == newest
        assert titles("?sort=newest&show=new") == newest
        assert titles("")[0] == titles("?sort=fit")[0] == "Backend Engineer"
        assert client.get("/api/jobs?sort=other").status_code == 422


def test_api_starts_one_scan_at_a_time(setup, monkeypatch):
    started = []
    monkeypatch.setattr(api, "start_in_background", lambda: started.append(1))
    with TestClient(api.app, base_url="http://localhost") as client:
        assert client.post("/api/scans").status_code == 202
        assert started == [1]

        def running():
            raise scan.ScanRunning("A scan is already running.")

        monkeypatch.setattr(api, "start_in_background", running)
        assert client.post("/api/scans").status_code == 409
