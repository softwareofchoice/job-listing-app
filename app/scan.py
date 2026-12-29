"""One scan: fetch every board, store matching jobs, then rank the new ones.

Run through the API, or from the command line with: python -m app.scan
Add --rank-only to rank the stored jobs without reading any boards.
"""

import argparse
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import UTC, datetime

import httpx
import psycopg

from app import db
from app.companies import SOURCES, boards_to_scan, is_excluded, own_boards
from app.company_index import IndexUnavailable, update_companies
from app.config import CONFIG_PATH, Board, Config, ConfigError, Weights, load_config
from app.jobspipe import JobsPipeError, find_companies
from app.llm import (
    LLMUnavailable,
    RankingFailed,
    build_prompt,
    build_system,
    create_ranker,
    ranking_key,
)
from app.matching import Match, could_match, match_job
from app.notify import EmailError, send_result
from app.resume import read_resume
from app.sources import BoardNotFound, Job, SourceError, fetch_jobs

BOARDS_AT_ONCE = 4
SAVE_EVERY_SECONDS = 2
KEEP_AWAKE_SECONDS = 60


def summary(names: list[str]) -> str:
    """Names the first few, so one outage does not fill the page."""
    names = sorted(names, key=str.casefold)
    extra = len(names) - 10
    return ", ".join(names[:10]) + (f" and {extra} more" if extra > 0 else "")


class ScanRunning(Exception):
    pass


class Scan:
    """Holds a database lock, so only one scan runs at a time across all processes."""

    def __init__(self, rank_only: bool = False):
        self.rank_only = rank_only
        self.conn = db.connect(autocommit=True)
        locked = self.conn.execute("SELECT pg_try_advisory_lock(%s) AS ok", [db.SCAN_LOCK])
        if not locked.fetchone()["ok"]:
            self.conn.close()
            raise ScanRunning("A scan is already running.")
        close_interrupted(self.conn)
        row = self.conn.execute(
            "INSERT INTO scans (status, rank_only) VALUES ('running', %s) RETURNING id", [rank_only]
        )
        self.id = row.fetchone()["id"]
        self.problems: list[str] = []
        self.finished = threading.Event()
        threading.Thread(target=self.keep_awake, daemon=True).start()

    def keep_awake(self) -> None:
        """Slow steps send no queries. A database that sleeps when idle would drop the lock."""
        while not self.finished.wait(KEEP_AWAKE_SECONDS):
            try:
                self.conn.execute("SELECT 1")
            except psycopg.Error:
                return  # The scan itself reports a lost connection.

    def update(self, **values) -> None:
        columns = ", ".join(f"{name} = %({name})s" for name in values)
        self.conn.execute(f"UPDATE scans SET {columns} WHERE id = %(id)s", values | {"id": self.id})

    def problem(self, message: str) -> None:
        self.problems.append(message)
        self.update(problems=self.problems)

    def run(self) -> str:
        status = "failed"
        config = None
        try:
            config = load_config()
            resume = read_resume(CONFIG_PATH.parent / config.resume)
            if self.rank_only or self.fetch(config):
                self.rank(config, resume)
                status = "done"
        except (ConfigError, LLMUnavailable) as error:
            self.problem(str(error))
        except Exception as error:
            self.problem(f"Unexpected error: {error!r}")
            raise
        finally:
            self.update(status=status, finished_at=datetime.now(UTC))
            if not self.rank_only:  # The email is about newly found jobs.
                self.email(config.weights if config else Weights())
            self.finished.set()
            self.conn.close()  # Also releases the lock.
        return status

    def email(self, weights: Weights) -> None:
        try:
            scan = db.latest_scan(self.conn)
            send_result(scan, db.jobs_found_since(self.conn, weights, scan["started_at"]))
        except EmailError as error:
            self.problem(f"Could not send the email. {error}")

    def fetch(self, config: Config) -> bool:
        """Returns whether at least one board could be read."""
        if config.companies.auto_update:
            try:
                update_companies(self.conn)
            except IndexUnavailable as error:
                self.problem(
                    f"Could not check for new companies ({error}). The next scan will try again."
                )
            try:
                find_companies(self.conn, config)
            except JobsPipeError as error:
                self.problem(str(error))
        found = set(db.companies(self.conn))
        boards = boards_to_scan(config, sorted(found))
        own = {(source, board.board) for source, board in own_boards(config)}
        db.deactivate_other_boards(self.conn, [(source, board.board) for source, board in boards])
        self.update(boards_total=len(boards))
        now = datetime.now(UTC)
        fetched = matched = done = succeeded = 0
        gone: list[str] = []
        unread: list[str] = []
        reason = ""
        unsaved: list[tuple[str, str, list[tuple[Job, Match]] | None]] = []
        saved_at = time.monotonic()

        def read(source: str, board: Board) -> tuple[int, list[tuple[Job, Match]]]:
            def wanted(job: Job) -> bool:
                return could_match(job, config.search, now) and not is_excluded(config, job.company)

            jobs = fetch_jobs(client, source, board, wanted)
            # Filtering here means the many jobs that do not match are not kept in memory.
            return len(jobs), [
                (job, match)
                for job in jobs
                if wanted(job) and (match := match_job(job, config.search, now))
            ]

        # Each service gets its own few workers, so none receives many requests at once.
        pools = {source: ThreadPoolExecutor(BOARDS_AT_ONCE) for source in SOURCES}
        try:
            with httpx.Client(timeout=60, follow_redirects=True) as client:
                tasks = {pools[item[0]].submit(read, *item): item for item in boards}
                for task in as_completed(tasks):
                    source, board = tasks.pop(task)
                    done += 1
                    try:
                        count, matches = task.result()
                    except SourceError as error:
                        missing = isinstance(error, BoardNotFound)
                        if missing:
                            unsaved.append((source, board.board, None))
                        # For other errors, jobs already stored for the board stay as they are.
                        if (source, board.board) in own:
                            self.problem(str(error))
                        elif not (missing and (source, board.board) in found):
                            # Found companies that are gone are dropped without a message.
                            (gone if missing else unread).append(board.name or board.board)
                            reason = reason if missing else str(error)
                    else:
                        unsaved.append((source, board.board, matches))
                        succeeded += 1
                        fetched += count
                        matched += len(matches)
                    if not tasks or time.monotonic() - saved_at >= SAVE_EVERY_SECONDS:
                        db.save_boards(self.conn, unsaved)
                        self.update(boards_done=done, fetched=fetched, matched=matched)
                        unsaved = []
                        saved_at = time.monotonic()
        finally:
            for pool in pools.values():
                pool.shutdown(cancel_futures=True)

        if unread:
            self.problem(
                f"Could not read {summary(unread)}. The next scan will try again. "
                f"Last reason: {reason}"
            )
        if gone:
            self.problem(f"No longer on their job board, so skipped: {summary(gone)}.")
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


def start_in_background(rank_only: bool = False) -> None:
    scan = Scan(rank_only)
    threading.Thread(target=scan.run, daemon=True).start()


def main() -> int:
    parser = argparse.ArgumentParser(prog="python -m app.scan")
    parser.add_argument(
        "--rank-only", action="store_true", help="rank the stored jobs without reading any boards"
    )
    rank_only = parser.parse_args().rank_only
    db.migrate()
    try:
        scan = Scan(rank_only)
    except ScanRunning as error:
        print(error, file=sys.stderr)
        return 1
    status = scan.run()
    for problem in scan.problems:
        print(problem, file=sys.stderr)
    with db.connect() as conn:
        result = db.latest_scan(conn)
    if rank_only:
        print(f"Ranking {status}: {result['ranked']} of {result['to_rank']} ranked.")
        return 0 if status == "done" else 1
    print(
        f"Scan {status}: {result['boards_done']} of {result['boards_total']} companies checked, "
        f"{result['fetched']} jobs read, {result['matched']} matched, "
        f"{result['ranked']} of {result['to_rank']} ranked."
    )
    return 0 if status == "done" else 1


if __name__ == "__main__":
    sys.exit(main())
