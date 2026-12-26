from datetime import datetime

import pytest

from app import schedule
from app.config import Companies, ConfigError, DailyScan, load_config


def at(text):
    return datetime.fromisoformat(text)


@pytest.mark.parametrize(
    ("now", "due"),
    [
        ("2026-12-22T13:00:00+00:00", "2026-12-22T07:00:00-06:00"),
        ("2026-12-22T12:59:00+00:00", "2026-12-21T07:00:00-06:00"),
        ("2026-12-23T03:00:00+00:00", "2026-12-22T07:00:00-06:00"),
        ("2026-03-08T12:30:00+00:00", "2026-03-08T07:00:00-05:00"),  # Clocks went forward.
    ],
)
def test_last_due(now, due):
    settings = DailyScan(at="7:00", time_zone="America/Chicago")
    assert schedule.last_due(settings, at(now)) == at(due)


@pytest.mark.parametrize(
    ("text", "expected"), [("18:30", "18:30"), ('"07:00"', "07:00"), ("07:00", "07:00")]
)
def test_time_with_or_without_quotes(tmp_path, text, expected):
    path = tmp_path / "config.yaml"
    base = "resume: r\nsearch: {titles: [a], min_skills: 0}\ndaily_scan:\n  at: "
    path.write_text(base + text)
    assert load_config(path).daily_scan.at == expected


@pytest.mark.parametrize("settings", [{"at": "25:00"}, {"at": "7am"}, {"time_zone": "Nowhere/X"}])
def test_bad_settings(settings):
    with pytest.raises(ValueError):
        DailyScan(**settings)


def test_no_daily_scan_without_a_time_or_config(monkeypatch):
    monkeypatch.setattr(schedule, "start_in_background", lambda: pytest.fail("started"))

    def broken():
        raise ConfigError("x")

    monkeypatch.setattr(schedule, "load_config", broken)
    assert not schedule.start_if_due(at("2026-12-22T13:00:00+00:00"))


@pytest.mark.parametrize(
    "section",
    ["", "daily_scan:\n", "daily_scan:\n  # at: 07:00\n", "daily_scan: {time_zone: UTC}\n"],
)
def test_daily_scan_is_optional(tmp_path, monkeypatch, section):
    path = tmp_path / "config.yaml"
    path.write_text("resume: r\nsearch: {titles: [a], min_skills: 0}\n" + section)
    config = load_config(path)
    assert config.daily_scan.at is None
    monkeypatch.setattr(schedule, "load_config", lambda: config)
    monkeypatch.setattr(schedule, "start_in_background", lambda: pytest.fail("started"))
    assert not schedule.start_if_due(at("2026-12-22T13:00:00+00:00"))


def test_auto_update_follows_built_in_unless_set():
    assert Companies().auto_update
    assert not Companies(use_built_in=False).auto_update
    assert Companies(use_built_in=False, auto_update=True).auto_update
