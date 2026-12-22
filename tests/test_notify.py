import smtplib

import pytest

from app import notify
from app.notify import EmailError, build, read_settings, send_result

SCAN = {
    "status": "done",
    "boards_done": 8900,
    "fetched": 275886,
    "matched": 142,
    "to_rank": 25,
    "ranked": 25,
    "problems": [],
}
JOB = {
    "title": "Engineer <C&A>",
    "company": "Acme",
    "location": "",
    "url": "https://example.com/1?a=b&c=d",
    "salary": None,
    "summary": "Good fit.",
    "fit": 88,
    "total": 12,
}


class FakeSMTP:
    encrypts = True
    error = None

    def __init__(self, host, port, **_):
        self.steps = [(host, port)]
        FakeSMTP.last = self

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def ehlo(self):
        pass

    def has_extn(self, _):
        return self.encrypts

    def starttls(self, context):
        self.steps.append("starttls")

    def login(self, username, password):
        self.steps.append((username, password))
        if self.error:
            raise self.error

    def send_message(self, message):
        self.message = message


@pytest.fixture
def smtp(monkeypatch):
    for name in ("SMTP_PORT", "EMAIL_FROM", "TRACKER_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("EMAIL_TO", "me@example.com")
    monkeypatch.setenv("SMTP_HOST", "smtp.example.com")
    monkeypatch.setenv("SMTP_USERNAME", "sender@example.com")
    monkeypatch.setenv("SMTP_PASSWORD", "secret")
    fake = type("Fake", (FakeSMTP,), {})
    monkeypatch.setattr(notify.smtplib, "SMTP", fake)
    monkeypatch.setattr(notify.smtplib, "SMTP_SSL", fake)
    return fake


def test_message():
    message = build(SCAN, [JOB], "http://localhost:3000/")
    assert message["Subject"] == "Job scan finished: 12 new jobs"
    text, html = (part.get_content() for part in message.iter_parts())
    assert "12 new jobs, best 1 shown" in text
    assert "Fit 88 · Acme\nGood fit.\nhttps://example.com/1?a=b&c=d" in text
    assert "http://localhost:3000/jobs?show=new" in text
    assert "Engineer &lt;C&amp;A&gt;" in html
    assert "Problems" not in text


def test_message_without_jobs_or_with_problems():
    failed = SCAN | {"status": "failed", "problems": ["No <key>"]}
    message = build(failed, [], "http://localhost:3000")
    assert message["Subject"] == "Job scan stopped early: no new jobs"
    text, html = (part.get_content() for part in message.iter_parts())
    assert "- No <key>" in text
    assert "No &lt;key&gt;" in html


def test_encrypts_before_signing_in(smtp):
    send_result(SCAN, [JOB])
    assert smtp.last.steps == [
        ("smtp.example.com", 587),
        "starttls",
        ("sender@example.com", "secret"),
    ]
    assert smtp.last.message["To"] == "me@example.com"
    assert smtp.last.message["From"] == "sender@example.com"


def test_does_not_send_a_password_without_encryption(smtp):
    smtp.encrypts = False
    with pytest.raises(EmailError, match="does not encrypt"):
        send_result(SCAN, [])
    assert len(smtp.last.steps) == 1


def test_wrong_password(smtp):
    smtp.error = smtplib.SMTPAuthenticationError(535, b"no")
    with pytest.raises(EmailError, match="app password"):
        send_result(SCAN, [])


def test_settings(smtp, monkeypatch):
    monkeypatch.setenv("SMTP_PASSWORD", "")
    with pytest.raises(EmailError, match="Set SMTP_PASSWORD in .env"):
        read_settings()
    monkeypatch.setenv("EMAIL_TO", "")
    monkeypatch.setenv("SMTP_HOST", "")
    assert read_settings() is None
