"""Finds companies in Common Crawl, a free public archive of web addresses.

A new index comes out about once a month. It is a set of large sorted files, plus
"cluster.idx", which says where each part starts. Only the parts that hold job board
addresses are downloaded, about 8 MB in all.

Lever does not allow Common Crawl, so Lever companies cannot be found this way.
"""

import json
import re
import time
import zlib
from collections import Counter
from urllib.parse import parse_qs, urlsplit

import httpx

from app import db

# A page on the file server, because index.commoncrawl.org is often unavailable.
LIST_URL = "https://data.commoncrawl.org/cc-index/collections/index.html"
FILES_URL = "https://data.commoncrawl.org/cc-index/collections/{index}/indexes/"
# The index writes host names backwards and sorts by them.
PREFIXES = [
    ("ashby", "com,ashbyhq,jobs)/"),
    ("greenhouse", "io,greenhouse,boards)/"),
    ("greenhouse", "io,greenhouse,job-boards)/"),
]
INDEXES_TO_COMBINE = 3  # Each one misses some companies.
NOT_COMPANIES = {"robots.txt", "favicon.ico", "sitemap.xml", "embed"}
SEARCH_WINDOW = 30_000
READ_SIZE = 60_000
PAUSE_SECONDS = 0.3  # Common Crawl blocks clients that ask too quickly.


class IndexUnavailable(Exception):
    pass


def request(client: httpx.Client, method: str, url: str, **kwargs) -> httpx.Response:
    for attempt in range(3):
        if attempt:
            time.sleep(3 * attempt)
        try:
            response = client.request(method, url, **kwargs)
        except httpx.HTTPError as error:
            problem = type(error).__name__
            continue
        if response.is_success:
            return response
        problem = f"HTTP {response.status_code}"
        if response.status_code < 500 and response.status_code != 429:
            break
    raise IndexUnavailable(problem)


def read_part(client: httpx.Client, url: str, start: int, length: int) -> bytes:
    time.sleep(PAUSE_SECONDS)
    response = request(client, "GET", url, headers={"Range": f"bytes={start}-{start + length - 1}"})
    if response.status_code != 206:
        raise IndexUnavailable("the server sent a whole file instead of a part")
    return response.content


def find_parts(client: httpx.Client, base: str, size: int, prefix: str) -> list[str]:
    """The cluster.idx lines whose parts can hold addresses starting with the prefix."""
    url = base + "cluster.idx"
    low, high = 0, size
    while high - low > SEARCH_WINDOW:
        middle = (low + high) // 2
        # The first line is usually cut off, so compare the second.
        line = read_part(client, url, middle, 2000).split(b"\n")[1].decode()
        if line < prefix:
            low = middle
        else:
            high = middle

    parts = []
    before = None  # Its part may run on into the first matching address.
    position, rest, cut_off = low, b"", low > 0
    while position < size:
        lines = (rest + read_part(client, url, position, READ_SIZE)).split(b"\n")
        position += READ_SIZE
        rest = lines.pop()
        if cut_off:
            lines, cut_off = lines[1:], False
        for line in map(bytes.decode, lines):
            if line < prefix:
                before = line
                continue
            if before:
                parts.append(before)
                before = None
            if not line.startswith(prefix):
                return parts
            parts.append(line)
    return parts + ([before] if before else [])


def board_from_address(url: str) -> str | None:
    parts = urlsplit(url)
    board = parts.path.strip("/").split("/")[0]
    if board == "embed":
        board = parse_qs(parts.query).get("for", [""])[0]
    if re.fullmatch(r"[A-Za-z0-9._%-]{1,100}", board) and board.lower() not in NOT_COMPANIES:
        return board
    return None


def read_index(client: httpx.Client, index: str) -> list[tuple[str, str]]:
    """Every (service, board) in one index."""
    base = FILES_URL.format(index=index)
    size = int(request(client, "HEAD", base + "cluster.idx").headers["content-length"])
    seen: dict[tuple[str, str], Counter] = {}
    for source, prefix in PREFIXES:
        for part in find_parts(client, base, size, prefix):
            _, file, start, length, *_ = part.split("\t")
            data = zlib.decompress(read_part(client, base + file, int(start), int(length)), 31)
            for line in data.decode("utf-8", "replace").split("\n"):
                if line.startswith(prefix):
                    board = board_from_address(json.loads(line.split(" ", 2)[2])["url"])
                    if board:
                        seen.setdefault((source, board.lower()), Counter())[board] += 1
    # Keep the most common spelling.
    return [(source, names.most_common(1)[0][0]) for (source, _), names in seen.items()]


def update_companies(conn) -> int:
    """Reads indexes that have not been read yet. Returns how many companies were added."""
    added = 0
    with httpx.Client(timeout=30, headers={"User-Agent": "job-listing-app"}) as client:
        try:
            page = request(client, "GET", LIST_URL).text
            indexes = sorted(set(re.findall(r"CC-MAIN-\d{4}-\d{2}\b(?!-)", page)), reverse=True)
            if not indexes:
                raise IndexUnavailable("no indexes are listed")
            for index in indexes[:INDEXES_TO_COMBINE]:
                if not db.index_was_read(conn, index):
                    added += db.save_companies(conn, index, read_index(client, index))
        except (ValueError, KeyError, IndexError, TypeError, zlib.error) as error:
            raise IndexUnavailable(f"unexpected answer, {type(error).__name__}") from error
    return added
