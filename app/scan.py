"""One scan: fetch every board, store matching jobs, then rank the new ones.

Run from the web page, or from the command line with: python -m app.scan
"""

import sys
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import UTC, datetime

import httpx

from app import db
from app.config import CONFIG_PATH, Config, ConfigError, load_config
from app.llm import (
    LLMUnavailable,
    RankingFailed,
    build_prompt,
    build_system,
    create_ranker,
    ranking_key,
)
from app.matching import match_job
from app.resume import read_resume
from app.sources import SourceError, fetch_jobs


class ScanRunning(Exception):
    pass


class Scan:
    """Holds a database lock, so only one scan runs at a time across all processes."""

    def __init__(self):
        self.conn = db.connect(autocommit=True)
        locked = self.conn.execute("SELECT pg_try_advisory_lock(%s) AS ok", [db.SCAN_LOCK])
        if not locked.fetchone()["ok"]:
            self.conn.close()
            raise ScanRunning("A scan is already running.")
        close_interrupted(self.conn)
        row = self.conn.execute("INSERT INTO scans (status) VALUES ('running') RETURNING id")
        self.id = row.fetchone()["id"]
        self.problems: list[str] = []

    def update(self, **values) -> None:
        columns = ", ".join(f"{name} = %({name})s" for name in values)
        self.conn.execute(f"UPDATE scans SET {columns} WHERE id = %(id)s", values | {"id": self.id})

    def problem(self, message: str) -> None:
        self.problems.append(message)
        self.update(problems=self.problems)

    def run(self) -> str:
        status = "failed"
        try:
            config = load_config()
            resume = read_resume(CONFIG_PATH.parent / config.resume)
            if self.fetch(config):
                self.rank(config, resume)
                status = "done"
        except (ConfigError, LLMUnavailable) as error:
            self.problem(str(error))
        except Exception as error:
            self.problem(f"Unexpected error: {error!r}")
            raise
        finally:
            self.update(status=status, finished_at=datetime.now(UTC))
            self.conn.close()  # Also releases the lock.
        return status

    def fetch(self, config: Config) -> bool:
        """Returns whether at least one board could be read."""
        boards = [
            (source, board)
            for source in ("greenhouse", "lever", "ashby")
            for board in getattr(config.boards, source)
        ]
        db.deactivate_other_boards(self.conn, [(source, board.board) for source, board in boards])
        now = datetime.now(UTC)
        fetched = matched = succeeded = 0
        with (
            httpx.Client(timeout=60, follow_redirects=True) as client,
            ThreadPoolExecutor(4) as pool,
        ):
            tasks = {pool.submit(fetch_jobs, client, *item): item for item in boards}
            for task in as_completed(tasks):
                source, board = tasks[task]
                try:
                    jobs = task.result()
                except SourceError as error:
                    # Jobs already stored for this board stay as they are.
                    self.problem(str(error))
                    continue
                matches = [
                    (job, match) for job in jobs if (match := match_job(job, config.search, now))
                ]
                db.save_board(self.conn, source, board.board, matches)
                succeeded += 1
                fetched += len(jobs)
                matched += len(matches)
                self.update(fetched=fetched, matched=matched)
        return succeeded > 0

    def rank(self, config: Config, resume: str) -> None:
        system = build_system(config, resume)
        waiting = []
        for job in db.rankable_jobs(self.conn):
            prompt = build_prompt(job)
            key = ranking_key(config.llm, system, prompt)
            if key != job["ranked_key"]:
                waiting.append((job, prompt, key))
        waiting = waiting[: config.llm.max_jobs_per_scan]
        self.update(to_rank=len(waiting))
        if not waiting:
            return

        ranker = create_ranker(config.llm, system)
        ranked = 0

        def finish(item, get_fit) -> None:
            nonlocal ranked
            job, _, key = item
            try:
                fit = get_fit()
            except RankingFailed as error:
                self.problem(f"Not ranked: {job['title']} at {job['company']}: {error}.")
                return
            db.save_fit(self.conn, job["id"], fit.model_dump(), key, config.llm.model)
            ranked += 1
            self.update(ranked=ranked)

        # The first job goes alone: it finds setup problems before many requests are
        # sent, and stores the shared part of the prompt in the cache for the rest.
        first, *rest = waiting
        finish(first, lambda: ranker.rank(first[1]))
        with ThreadPoolExecutor(ranker.workers) as pool:
            tasks = {pool.submit(ranker.rank, item[1]): item for item in rest}
            try:
                for task in as_completed(tasks):
                    finish(tasks[task], task.result)
            except LLMUnavailable:
                pool.shutdown(cancel_futures=True)
                raise


def close_interrupted(conn) -> None:
    """Fails scans left as running by a crash. Call only while holding the scan lock."""
    conn.execute(
        """
        UPDATE scans SET status = 'failed', finished_at = now(),
            problems = array_append(problems, 'The scan was interrupted.')
        WHERE status = 'running'
        """
    )


def close_interrupted_on_startup() -> None:
    with db.connect() as conn:
        locked = conn.execute("SELECT pg_try_advisory_xact_lock(%s) AS ok", [db.SCAN_LOCK])
        if locked.fetchone()["ok"]:
            close_interrupted(conn)


def start_in_background() -> None:
    scan = Scan()
    threading.Thread(target=scan.run, daemon=True).start()


def main() -> int:
    db.migrate()
    try:
        scan = Scan()
    except ScanRunning as error:
        print(error, file=sys.stderr)
        return 1
    status = scan.run()
    for problem in scan.problems:
        print(problem, file=sys.stderr)
    with db.connect() as conn:
        result = db.latest_scan(conn)
    print(
        f"Scan {status}: {result['fetched']} jobs read, {result['matched']} matched, "
        f"{result['ranked']} of {result['to_rank']} ranked."
    )
    return 0 if status == "done" else 1


if __name__ == "__main__":
    sys.exit(main())
