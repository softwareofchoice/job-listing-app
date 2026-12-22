import json
import zlib

import httpx
import pytest

from app import company_index
from app.company_index import IndexUnavailable, board_from_address, read_index


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    monkeypatch.setattr(company_index.time, "sleep", lambda _: None)


def pack(lines):
    packer = zlib.compressobj(wbits=31)
    return packer.compress("\n".join(lines).encode()) + packer.flush()


def fake_index(addresses, per_part):
    """Builds cluster.idx and one data file, as Common Crawl does."""
    rows = sorted(
        f"{key} 20261201000000 " + json.dumps({"url": url, "status": "200"})
        for key, url in addresses
    )
    data, cluster = b"", []
    for start in range(0, len(rows), per_part):
        part = pack(rows[start : start + per_part])
        first = " ".join(rows[start].split(" ")[:2])
        cluster.append(f"{first}\tcdx-00000.gz\t{len(data)}\t{len(part)}\t{start}")
        data += part
    return {"cluster.idx": ("\n".join(cluster) + "\n").encode(), "cdx-00000.gz": data}


def client_for(files):
    def answer(request):
        content = files[request.url.path.rsplit("/", 1)[1]]
        if request.method == "HEAD":
            return httpx.Response(200, headers={"content-length": str(len(content))})
        start, end = request.headers["range"].removeprefix("bytes=").split("-")
        return httpx.Response(206, content=content[int(start) : int(end) + 1])

    return httpx.Client(transport=httpx.MockTransport(answer))


@pytest.mark.parametrize("per_part", [3, 50, 5000])
@pytest.mark.parametrize("filler", [0, 1500])
def test_finds_every_board(monkeypatch, per_part, filler):
    # Small steps, so that the search and reading across chunks are both used.
    monkeypatch.setattr(company_index, "SEARCH_WINDOW", 3000)
    monkeypatch.setattr(company_index, "READ_SIZE", 700)
    addresses = [(f"com,a{n:05})/", "https://a.com/") for n in range(filler)]
    addresses += [(f"org,z{n:05})/", "https://z.org/") for n in range(filler)]
    expected = set()
    for source, prefix, host in [
        ("ashby", "com,ashbyhq,jobs)/", "jobs.ashbyhq.com"),
        ("greenhouse", "io,greenhouse,boards)/", "boards.greenhouse.io"),
        ("greenhouse", "io,greenhouse,job-boards)/", "job-boards.greenhouse.io"),
    ]:
        for n in range(200):
            name = f"{host[:3]}-{n}"
            addresses.append((f"{prefix}{name}/1", f"https://{host}/{name}/1"))
            expected.add((source, name))
    found = read_index(client_for(fake_index(addresses, per_part)), "x")
    assert len(found) == len(expected)
    assert set(found) == expected


def test_keeps_the_most_common_spelling():
    addresses = [
        (f"com,ashbyhq,jobs)/acme/{n}", f"https://jobs.ashbyhq.com/{name}/{n}")
        for n, name in enumerate(["Acme", "acme", "Acme"])
    ]
    assert read_index(client_for(fake_index(addresses, 10)), "x") == [("ashby", "Acme")]


@pytest.mark.parametrize(
    ("url", "board"),
    [
        ("https://boards.greenhouse.io/embed/job_board?for=acme", "acme"),
        ("https://boards.greenhouse.io/embed/job_board", None),
        ("https://jobs.ashbyhq.com/robots.txt", None),
        ("https://jobs.ashbyhq.com/", None),
        ("https://jobs.ashbyhq.com/a b", None),
    ],
)
def test_board_from_address(url, board):
    assert board_from_address(url) == board


def test_server_problems():
    client = httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(503)))
    with pytest.raises(IndexUnavailable, match="503"):
        read_index(client, "x")
