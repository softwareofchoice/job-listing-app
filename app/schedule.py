"""Starts the daily scan while the app is running."""

import threading
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from app import db
from app.config import ConfigError, DailyScan, load_config
from app.scan import ScanRunning, start_in_background

CHECK_EVERY_SECONDS = 30

# Start of the latest known scan. Saves asking the database, so that it can sleep when idle.
last_started: datetime | None = None


def last_due(settings: DailyScan, now: datetime) -> datetime:
    """The most recent time a daily scan should have started."""
    local = now.astimezone(ZoneInfo(settings.time_zone))
    hour, minute = map(int, settings.at.split(":"))
    due = local.replace(hour=hour, minute=minute, second=0, microsecond=0)
    return due if due <= local else due - timedelta(days=1)


def start_if_due(now: datetime) -> bool:
    """Also catches up after the app or computer was off at the usual time."""
    try:
        settings = load_config().daily_scan
    except ConfigError:
        return False  # The page shows what is wrong.
    if not settings.at:
        return False
    global last_started
    due = last_due(settings, now)
    if last_started and last_started >= due:
        return False
    with db.connect() as conn:
        latest = db.latest_scan(conn)
    last_started = latest["started_at"] if latest else None
    if last_started and last_started >= due:
        return False
    try:
        start_in_background()
    except ScanRunning:
        return False
    return True


def run_until(stop: threading.Event) -> None:
    while True:
        try:
            start_if_due(datetime.now().astimezone())
        except Exception as error:
            # Such as the database restarting. The next check tries again.
            print(f"Could not check the daily scan: {error!r}")
        if stop.wait(CHECK_EVERY_SECONDS):
            return
