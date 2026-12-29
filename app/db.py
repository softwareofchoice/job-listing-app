"""Postgres access."""

import os
from datetime import datetime
from pathlib import Path

import psycopg
from psycopg.rows import dict_row

from app.config import Weights
from app.matching import Match
from app.sources import Job

MIGRATIONS = Path(__file__).parent.parent / "db" / "migrations"
MIGRATE_LOCK = 727101
SCAN_LOCK = 727102


def connect(**kwargs) -> psycopg.Connection:
    url = os.environ.get("DATABASE_URL")
    if not url:
        raise RuntimeError("DATABASE_URL must be set (see .env.example)")
    if "-pooler." in url:
        raise RuntimeError(
            "DATABASE_URL uses Neon's connection pooling, which breaks scans. Turn off "
            "Connection pooling where you copy the address, or remove -pooler from it."
        )
    # A scan can leave its connection unused for minutes, which routers may otherwise close.
    return psycopg.connect(url, row_factory=dict_row, keepalives_idle=30, **kwargs)


def migrate() -> None:
    """Applies any migration files that have not run yet, in filename order."""
    with connect() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(%s)", [MIGRATE_LOCK])
        conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations "
            "(name text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())"
        )
        done = {row["name"] for row in conn.execute("SELECT name FROM schema_migrations")}
        for path in sorted(MIGRATIONS.glob("*.sql")):
            if path.name not in done:
                conn.execute(path.read_text(encoding="utf-8"))
                conn.execute("INSERT INTO schema_migrations (name) VALUES (%s)", [path.name])
                print(f"Applied migration {path.name}")


def save_boards(conn, boards: list[tuple[str, str, list[tuple[Job, Match]] | None]]) -> None:
    """Stores what was read from each (service, board): its matching jobs, or None if it is gone.

    A board's other stored jobs become inactive. Many boards are saved at once, because the
    database can be far away.
    """
    if not boards:
        return
    found = [(source, board) for source, board, matches in boards if matches is not None]
    gone = [(source, board) for source, board, matches in boards if matches is None]
    jobs = [vars(job) | vars(match) for _, _, matches in boards for job, match in matches or []]
    with conn.transaction():
        conn.execute(
            """
            UPDATE jobs SET active = false FROM unnest(%s::text[], %s::text[]) AS b (source, board)
            WHERE jobs.active AND jobs.source = b.source AND jobs.board = b.board
            """,
            columns(found + gone),
        )
        if jobs:
            conn.cursor().executemany(
                """
                INSERT INTO jobs (source, board, external_id, title, company, location, url,
                    salary, description, posted_at, title_match, matched_skills)
                VALUES (%(source)s, %(board)s, %(external_id)s, %(title)s, %(company)s,
                    %(location)s, %(url)s, %(salary)s, %(description)s, %(posted_at)s,
                    %(title_match)s, %(skills)s)
                ON CONFLICT (source, board, external_id) DO UPDATE SET
                    title = excluded.title, company = excluded.company,
                    location = excluded.location, url = excluded.url, salary = excluded.salary,
                    description = excluded.description, posted_at = excluded.posted_at,
                    title_match = excluded.title_match, matched_skills = excluded.matched_skills,
                    active = true, last_seen_at = now()
                """,
                jobs,
            )
        if found:
            conn.execute(
                """
                UPDATE companies SET last_ok_at = now(), misses = 0
                FROM unnest(%s::text[], %s::text[]) AS b (source, board)
                WHERE companies.source = b.source AND companies.board = b.board
                """,
                columns(found),
            )
        if gone:
            # Drops a company that never worked, or was missing in three scans in a row.
            conn.execute(
                """
                UPDATE companies
                SET misses = misses + 1, active = last_ok_at IS NOT NULL AND misses < 2
                FROM unnest(%s::text[], %s::text[]) AS b (source, board)
                WHERE companies.source = b.source AND companies.board = b.board
                """,
                columns(gone),
            )


def columns(pairs: list[tuple[str, str]]) -> list[list[str]]:
    return [[first for first, _ in pairs], [second for _, second in pairs]]


def deactivate_other_boards(conn, boards: list[tuple[str, str]]) -> None:
    """Marks jobs inactive when their board has been removed from the config."""
    conn.execute(
        """
        UPDATE jobs SET active = false
        WHERE active AND (source, board) NOT IN (SELECT * FROM unnest(%s::text[], %s::text[]))
        """,
        columns(boards),
    )


def companies(conn) -> list[tuple[str, str]]:
    """The (service, board) pairs of the list that updates itself."""
    rows = conn.execute("SELECT source, board FROM companies WHERE active ORDER BY source, board")
    return [(row["source"], row["board"]) for row in rows]


def company_dates(conn) -> dict[tuple[str, str], dict]:
    """When each company of that list was added and last read, by (service, lowercase board)."""
    rows = conn.execute("SELECT source, board, added_at, last_ok_at, active FROM companies")
    return {(row["source"], row["board"].casefold()): row for row in rows}


def index_was_read(conn, name: str) -> bool:
    return bool(conn.execute("SELECT 1 FROM company_indexes WHERE name = %s", [name]).fetchone())


def add_companies(conn, boards: list[tuple[str, str]]) -> int:
    """Returns how many were added. Any that had been dropped get another try."""
    return conn.execute(
        """
        INSERT INTO companies (source, board)
        SELECT * FROM unnest(%s::text[], %s::text[])
        ON CONFLICT (source, lower(board)) DO UPDATE SET active = true, misses = 0
            WHERE NOT companies.active
        """,
        columns(boards),
    ).rowcount


def save_companies(conn, index: str, boards: list[tuple[str, str]]) -> int:
    """Adds the companies in a Common Crawl index, and marks it as read."""
    with conn.transaction():
        added = add_companies(conn, boards)
        conn.execute("INSERT INTO company_indexes (name) VALUES (%s)", [index])
    return added


def last_jobspipe_check(conn, source: str) -> datetime | None:
    return conn.execute(
        "SELECT max(checked_at) AS at FROM jobspipe_checks WHERE source = %s AND complete",
        [source],
    ).fetchone()["at"]


def jobspipe_jobs_since(conn, start: datetime) -> int:
    return conn.execute(
        "SELECT coalesce(sum(jobs), 0)::int AS jobs FROM jobspipe_checks WHERE checked_at >= %s",
        [start],
    ).fetchone()["jobs"]


def save_jobspipe_check(
    conn, source: str, at: datetime, jobs: int, new_companies: int, complete: bool
) -> None:
    conn.execute(
        """
        INSERT INTO jobspipe_checks (source, checked_at, jobs, new_companies, complete)
        VALUES (%s, %s, %s, %s, %s)
        """,
        [source, at, jobs, new_companies, complete],
    )


def jobspipe_totals(conn) -> list[dict]:
    return conn.execute(
        """
        SELECT source, sum(jobs)::int AS jobs, sum(new_companies)::int AS new_companies,
            max(checked_at) AS checked_at
        FROM jobspipe_checks GROUP BY source ORDER BY source
        """
    ).fetchall()


# Not "since the last scan", so an extra scan during the day does not empty the list.
NEW = "first_seen_at > now() - interval '24 hours'"


def rankable_jobs(conn) -> list[dict]:
    """Active jobs, new ones first, then the closest matches."""
    return conn.execute(
        f"""
        SELECT id, title, company, location, salary, description, ranked_key FROM jobs
        WHERE active AND NOT hidden
        ORDER BY {NEW} DESC, title_match DESC, cardinality(matched_skills) DESC,
            posted_at DESC NULLS LAST, id
        """
    ).fetchall()


def save_fit(conn, job_id: int, fit: dict, key: str, model: str) -> None:
    conn.execute(
        """
        UPDATE jobs SET title_score = %(title_score)s, skills_score = %(skills_score)s,
            experience_score = %(experience_score)s, preferences_score = %(preferences_score)s,
            summary = %(summary)s, strengths = %(strengths)s, gaps = %(gaps)s,
            ranked_key = %(key)s, ranked_by = %(model)s, ranked_at = now()
        WHERE id = %(id)s
        """,
        fit | {"id": job_id, "key": key, "model": model},
    )


# Worked out when read, so changing the weights needs no new LLM calls.
FIT = """round((title_score * %(title)s + skills_score * %(skills)s
    + experience_score * %(experience)s + preferences_score * %(preferences)s)
    / (%(title)s + %(skills)s + %(experience)s + %(preferences)s))::int"""


def list_jobs(
    conn, weights: Weights, search: str, show: str, sort: str = "fit", limit: int = 200
) -> list[dict]:
    """The best or newest jobs. Each row also has the total number found, as "total"."""
    where = {
        "open": "active AND NOT hidden",
        "new": f"active AND NOT hidden AND {NEW}",
        "hidden": "hidden",
        "closed": "NOT active AND NOT hidden",
    }[show]
    first = {"fit": "", "newest": "posted_at DESC NULLS LAST,"}[sort]
    pattern = "%" + search.replace("\\", r"\\").replace("%", r"\%").replace("_", r"\_") + "%"
    return conn.execute(
        f"""
        SELECT id, title, company, location, url, salary, posted_at, matched_skills, hidden,
            summary, {FIT} AS fit, count(*) OVER () AS total
        FROM jobs
        WHERE {where} AND (title ILIKE %(pattern)s OR company ILIKE %(pattern)s
            OR location ILIKE %(pattern)s)
        ORDER BY {first} fit DESC NULLS LAST, title_match DESC, cardinality(matched_skills) DESC,
            posted_at DESC NULLS LAST, id
        LIMIT %(limit)s
        """,
        weights.model_dump() | {"pattern": pattern, "limit": limit},
    ).fetchall()


def jobs_found_since(conn, weights: Weights, since: datetime, limit: int = 10) -> list[dict]:
    """The best jobs first seen since then, each with the number found as "total"."""
    return conn.execute(
        f"""
        SELECT title, company, location, url, salary, summary, {FIT} AS fit,
            count(*) OVER () AS total
        FROM jobs
        WHERE active AND NOT hidden AND first_seen_at >= %(since)s
        ORDER BY fit DESC NULLS LAST, title_match DESC, cardinality(matched_skills) DESC,
            posted_at DESC NULLS LAST, id
        LIMIT %(limit)s
        """,
        weights.model_dump() | {"since": since, "limit": limit},
    ).fetchall()


def count_new(conn) -> int:
    query = f"SELECT count(*) AS count FROM jobs WHERE active AND NOT hidden AND {NEW}"
    return conn.execute(query).fetchone()["count"]


def get_job(conn, job_id: int, weights: Weights) -> dict | None:
    return conn.execute(
        f"SELECT *, {FIT} AS fit FROM jobs WHERE id = %(id)s",
        weights.model_dump() | {"id": job_id},
    ).fetchone()


def set_hidden(conn, job_id: int, hidden: bool) -> bool:
    return conn.execute("UPDATE jobs SET hidden = %s WHERE id = %s", [hidden, job_id]).rowcount == 1


def latest_scan(conn) -> dict | None:
    return conn.execute("SELECT * FROM scans ORDER BY id DESC LIMIT 1").fetchone()


def last_full_scan_start(conn) -> datetime | None:
    """Leaves out runs that only ranked stored jobs."""
    query = "SELECT max(started_at) AS at FROM scans WHERE NOT rank_only"
    return conn.execute(query).fetchone()["at"]
