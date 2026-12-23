"""Decides which jobs are worth sending to the LLM, by comparing titles and skills."""

import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from difflib import SequenceMatcher

from app.config import Search
from app.places import open_to
from app.sources import Job

PHRASES = {
    r"front[\s-]end": "frontend",
    r"back[\s-]end": "backend",
    r"full[\s-]stack": "fullstack",
    r"dev[\s-]ops": "devops",
    r"machine[\s-]learning": "ml",
    r"\bsite reliability engineer(ing)?\b": "sre engineer",
}
SYNONYMS = {
    "developer": "engineer",
    "programmer": "engineer",
    "eng": "engineer",
    "dev": "engineer",
    "mgr": "manager",
}
IGNORED = set(
    "a an and at for in of on or the to with "
    "junior jr associate mid level senior sr staff principal lead entry i ii iii iv v".split()
)


@dataclass(frozen=True)
class Match:
    title_match: float
    skills: list[str]


def title_words(title: str) -> list[str]:
    title = title.lower()
    for pattern, replacement in PHRASES.items():
        title = re.sub(pattern, replacement, title)
    words = re.findall(r"[a-z0-9][a-z0-9+#.]*", title)
    words = [SYNONYMS.get(word.rstrip("."), word.rstrip(".")) for word in words]
    return [word for word in words if word not in IGNORED]


def _same_word(a: str, b: str) -> bool:
    # Fuzzy only for longer words: engineer/engineering, analyst/analysts.
    if a == b:
        return True
    return min(len(a), len(b)) > 4 and SequenceMatcher(None, a, b).ratio() >= 0.8


def title_match(title: str, wanted: list[str]) -> float:
    """The largest share of words that any wanted title has in common with this one."""
    words = title_words(title)
    best = 0.0
    for candidate in wanted:
        needed = title_words(candidate)
        if needed:
            found = sum(any(_same_word(need, word) for word in words) for need in needed)
            best = max(best, found / len(needed))
    return best


def mentions(text: str, term: str) -> bool:
    """Whether the term appears as a whole word, so that Java does not match JavaScript."""
    # Terms such as Go, R and AI would match ordinary words if case were ignored.
    flags = re.IGNORECASE if len(term) > 2 else 0
    pattern = r"\s+".join(re.escape(part) for part in term.split())
    return re.search(rf"(?<![\w]){pattern}(?![\w+#])", text, flags) is not None


def right_place(job: Job, search: Search) -> bool:
    if not search.locations and not search.remote_in:
        return True
    if any(mentions(job.location, place) for place in search.locations):
        return True
    return (
        job.remote
        and bool(search.remote_in)
        and open_to(job.location, job.title, job.countries, search.remote_in)
    )


def could_match(job: Job, search: Search, now: datetime) -> bool:
    """Checks everything except skills, so the description is not needed yet."""
    if search.max_age_days and job.posted_at:
        if now - job.posted_at > timedelta(days=search.max_age_days):
            return False
    if any(mentions(job.title, term) for term in search.exclude_titles):
        return False
    if not right_place(job, search):
        return False
    return title_match(job.title, search.titles) >= search.min_title_match


def match_job(job: Job, search: Search, now: datetime) -> Match | None:
    """Returns how the job matches, or None if it does not meet the search settings."""
    if not could_match(job, search, now):
        return None
    text = f"{job.title}\n{job.description}"
    skills = [skill for skill in search.skills if mentions(text, skill)]
    if len(skills) < search.min_skills:
        return None
    return Match(title_match(job.title, search.titles), skills)
