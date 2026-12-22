"""Emails the result of a scan. Send a test email with: python -m app.notify"""

import os
import smtplib
import ssl
import sys
from dataclasses import dataclass
from email.message import EmailMessage
from html import escape


class EmailError(Exception):
    pass


@dataclass(frozen=True)
class Settings:
    host: str
    port: int
    username: str
    password: str
    sender: str
    to: str


def read_settings() -> Settings | None:
    """From the environment, or None when email is not set up."""

    def value(name: str) -> str:
        return os.environ.get(name, "").strip()

    to, host = value("EMAIL_TO"), value("SMTP_HOST")
    if not to and not host:
        return None
    username, password = value("SMTP_USERNAME"), value("SMTP_PASSWORD")
    sender = value("EMAIL_FROM") or username
    missing = [
        name
        for name, given in [("EMAIL_TO", to), ("SMTP_HOST", host), ("EMAIL_FROM", sender)]
        if not given
    ]
    if bool(username) != bool(password):
        missing.append("SMTP_PASSWORD" if username else "SMTP_USERNAME")
    if missing:
        raise EmailError(f"Set {' and '.join(missing)} in .env.")
    port = value("SMTP_PORT") or "587"
    if not port.isdecimal():
        raise EmailError("SMTP_PORT in .env must be a number.")
    return Settings(host, int(port), username, password, sender, to)


def send(settings: Settings, message: EmailMessage) -> None:
    tls = ssl.create_default_context()
    try:
        message["From"], message["To"] = settings.sender, settings.to
        if settings.port == 465:
            smtp = smtplib.SMTP_SSL(settings.host, settings.port, timeout=30, context=tls)
        else:
            smtp = smtplib.SMTP(settings.host, settings.port, timeout=30)
        with smtp:
            smtp.ehlo()
            if settings.port != 465 and smtp.has_extn("starttls"):
                smtp.starttls(context=tls)
            elif settings.port != 465 and settings.username:
                raise EmailError(f"{settings.host} does not encrypt, so no password was sent.")
            if settings.username:
                smtp.login(settings.username, settings.password)
            smtp.send_message(message)
    except smtplib.SMTPAuthenticationError as error:
        raise EmailError(
            f"{settings.host} did not accept SMTP_USERNAME and SMTP_PASSWORD. "
            "Many services need an app password."
        ) from error
    except (OSError, smtplib.SMTPException, ValueError) as error:
        raise EmailError(f"{settings.host}: {error}") from error


def build(scan: dict, jobs: list[dict], tracker_url: str) -> EmailMessage:
    """`jobs` are the best of those first seen in this scan, each with the "total" number."""
    total = jobs[0]["total"] if jobs else 0
    count = f"{total or 'No'} new job{'' if total == 1 else 's'}"
    done = scan["status"] == "done"
    result = (
        f"{scan['boards_done']:,} companies checked, {scan['fetched']:,} jobs read, "
        f"{scan['matched']:,} matched, {scan['ranked']} of {scan['to_rank']} ranked."
    )
    heading = count + (f", best {len(jobs)} shown" if total > len(jobs) else "")
    link = f"{tracker_url.rstrip('/')}/jobs?show=new"

    text = [heading, ""]
    html = [f"<h2>{heading}</h2>"]
    for job in jobs:
        fit = "Not ranked" if job["fit"] is None else f"Fit {job['fit']}"
        about = " · ".join(filter(None, [fit, job["company"], job["location"], job["salary"]]))
        text += [job["title"], about, *filter(None, [job["summary"]]), job["url"], ""]
        html.append(
            f'<p><a href="{escape(job["url"])}"><b>{escape(job["title"])}</b></a>'
            f"<br>{escape(about)}<br>{escape(job['summary'] or '')}</p>"
        )
    text += [f"See them all: {link}", "", result]
    html.append(f'<p><a href="{escape(link)}">See them all in Job Tracker</a></p><p>{result}</p>')
    if scan["problems"]:
        text += ["", "Problems:", *(f"- {problem}" for problem in scan["problems"])]
        items = "".join(f"<li>{escape(problem)}</li>" for problem in scan["problems"])
        html.append(f"<p>Problems:</p><ul>{items}</ul>")

    message = EmailMessage()
    message["Subject"] = f"Job scan {'finished' if done else 'stopped early'}: {count.lower()}"
    message.set_content("\n".join(text))
    message.add_alternative("\n".join(html), subtype="html")
    return message


def send_result(scan: dict, jobs: list[dict]) -> None:
    """Does nothing when email is not set up."""
    settings = read_settings()
    if settings:
        tracker_url = os.environ.get("TRACKER_URL") or "http://localhost:3000"
        send(settings, build(scan, jobs, tracker_url))


def main() -> int:
    try:
        settings = read_settings()
        if not settings:
            raise EmailError("Set EMAIL_TO and SMTP_HOST in .env first.")
        message = EmailMessage()
        message["Subject"] = "Test from job-listing-app"
        message.set_content("Email works. You will get one like this after each scan.")
        send(settings, message)
    except EmailError as error:
        print(f"Could not send the email. {error}", file=sys.stderr)
        return 1
    print(f"Sent a test email to {settings.to}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
