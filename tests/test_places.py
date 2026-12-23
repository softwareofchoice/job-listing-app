import pytest

from app.places import country_code, open_to


@pytest.mark.parametrize(
    ("location", "countries", "expected"),
    [
        ("Americas (Remote)", ("United States",), True),
        ("Remote - US", (), True),
        ("Remote, U.S.", (), True),
        ("US-CA-Bay Area-Remote", (), True),
        ("Remote - CA", (), True),
        ("Remote, Georgia", (), True),
        ("New Mexico (Remote)", (), True),
        ("United States (Remote); Canada (Remote)", (), True),
        ("Remote US & Canada; Toronto, ON", ("CA",), True),
        ("Europe (Remote)", ("Ireland",), False),
        ("Remote - Mexico", (), False),
        ("Anywhere in Latin America", (), False),
        ("Remote, Ontario, Canada", (), False),
        ("Canada - Remote (ON, AB, BC, or NS Only)", (), False),
        ("Pune (Remote)", ("IN",), False),
        # Only the remote part counts.
        ("New York, NY; Remote - Canada", ("United States",), False),
        ("London; Remote (US)", ("United Kingdom",), True),
        # Unless all of it is remote, or it only says "Remote".
        ("New York; Toronto (Remote)", ("United States", "Canada"), True),
        ("Remote; London", ("United Kingdom", "United States"), True),
        ("Remote", ("Lithuania",), False),
        # Not known, so not left out.
        ("Remote", (), True),
        ("Remote, Global", (), True),
    ],
)
def test_open_to_the_us(location, countries, expected):
    assert open_to(location, "Engineer", countries, ["US"]) is expected


def test_the_title_is_used_when_nothing_else_says_where():
    assert not open_to("Remote", "Engineer (Canada)", (), ["US"])
    assert open_to("Remote - US", "Engineer, Canada team", (), ["US"])


def test_country_names():
    names = ("us", "UK", "Canada ", "Mars")
    assert [country_code(name) for name in names] == ["US", "GB", "CA", None]
