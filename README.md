# job-listing-app

Finds recent jobs on the Greenhouse, Lever and Ashby boards of thousands of companies, keeps the ones whose
title and skills match what you want, and has an LLM rank them by how well they fit your resume.

This is a REST API with no pages of its own. You use it through **Find jobs** in
[job-tracker](https://github.com/softwareofchoice/job-tracker).

1. **Fetch:** reads the open jobs of every company on the list. These services publish jobs one company at a time.
2. **Match:** keeps jobs posted in your time frame whose titles and skills match your settings. No LLM is used, so this step is free.
3. **Rank:** the LLM scores each match from 0 to 100 on title, skills, experience (including your years) and
   preferences, and says where you fit and what may be missing. The overall fit is an average using the weights you choose.

Jobs are stored in Postgres and ranked again only if the posting, your resume or your settings change.

## Set up

1. Copy the settings file, then edit it. Every setting is explained inside.

   ```bash
   cp config/config.example.yaml config/config.yaml
   ```

2. Put your resume (PDF, DOCX, TXT or MD) in the `config` folder and set `resume` to its name. Git ignores both files.

3. Choose an LLM, as described below.

4. Start the API:

   ```bash
   docker compose up --build -d
   ```

5. Start [job-tracker](https://github.com/softwareofchoice/job-tracker) the same way, open <http://localhost:3000/jobs>
   and choose **Scan now**.

The two can start in any order. They reach each other through a Docker network called `job-apps`. Whichever starts
second prints a warning that this network was not created for it, which is expected.

> The API has no login, so Docker Compose only publishes it on `localhost`.

### Rank the jobs you already have

**Rank saved jobs** in job-tracker ranks open jobs that have no score yet, or whose score is out of date because you
changed your resume or settings. It does not look for new jobs. Use it when a scan found more jobs than
`max_jobs_per_scan`: each time ranks up to that many. It costs the same per job as ranking in a scan, sends no email and
does not replace the daily scan. Jobs are matched against `search` only during a scan.

### Each day

`daily_scan` in the config is optional: without it, the app scans only when you choose **Scan now**. With it set,
the app scans at that time every day while it is running, and catches up when it starts again if it was off. Set
`time_zone` to yours.

Open **New** in job-tracker to see jobs found in the last 24 hours, best fit first. New jobs are also ranked before
older ones, up to `max_jobs_per_scan`.

### Locations

A job is kept if it meets either of these settings under `search`. With both empty, jobs anywhere are kept.

- `locations` compares text: `Chicago` keeps "Chicago, IL". Use it for places where you can go to an office.
- `remote_in` lists countries you can work from. It keeps remote jobs open to them, such as "Americas (Remote)" for
  `US`, and leaves out ones for other countries. It uses the location text, then the country given by Lever or Ashby.
  Hybrid jobs do not count as remote.

### Email after each scan

Optional. The email lists the 10 best jobs that the scan found for the first time, links to the postings, and says if
anything went wrong. It is sent after every scan, also when nothing new was found or the scan stopped early.

1. Choose an account to send from. Any service with SMTP works. Gmail needs 2-Step Verification and an
   [app password](https://myaccount.google.com/apppasswords). Outlook.com can receive the emails, but does not let apps
   send with a password.
2. In `.env`, set `EMAIL_TO`, `SMTP_HOST`, `SMTP_USERNAME` and `SMTP_PASSWORD`, as shown in `.env.example`.
3. Restart the API, then send yourself a test:

   ```bash
   docker compose up -d
   docker compose exec app python -m app.notify
   ```

If an email cannot be sent, the scan is not affected and **Find jobs** shows why.

### Claude API

Copy `.env.example` to `.env` and set `ANTHROPIC_API_KEY`. Your resume, preferences and the matching job postings are
sent to Anthropic. `claude-opus-5-6` requires 30-day data retention on your account.

Each ranked job is one request. `max_jobs_per_scan` limits how many are sent, and `model` and `effort` set the price
of each.

### Local model with Ollama

Nothing leaves your computer. In `config/config.yaml`, set:

```yaml
llm:
  provider: ollama
  model: qwen3:8b
```

Then start the app together with Ollama, and download the model once:

```bash
docker compose --profile local-llm up --build -d
docker compose exec ollama ollama pull qwen3:8b
```

In Docker, Ollama uses the CPU unless you set up GPU access, which can take minutes per job. If you already run Ollama
directly on your computer, set `OLLAMA_URL=http://host.docker.internal:11434` in `.env` and leave out
`--profile local-llm`.

## Companies

A scan searches three lists:

- **Your own**, under `boards` in `config/config.yaml`.
- **Built-in**, in `app/companies.yaml`, including about 2,000 companies on Lever. A scan
  tells you when one is no longer on its job board.
- **Self-updating**, taken from [Common Crawl](https://commoncrawl.org), a free public archive of web addresses. Each
  scan checks for a new index, which comes out about once a month, and adds the Greenhouse and Ashby companies in it.
  Companies whose board never worked, or was missing in three scans in a row, are dropped. Lever
  stopped allowing Common Crawl in late 2025, so newer Lever companies are not found this way. Add those yourself, or
  use JobsPipe as described below.

Leave companies out with `companies.exclude`. To search only your own, set `use_built_in: false` and
`auto_update: false`.

### Find new companies with JobsPipe

Optional. [JobsPipe](https://jobspipe.dev) is a paid job search with some free credits to start. In each scan, the app
asks it for new jobs with your titles and adds any new company to the self-updating list, so later scans read that
company's own board for free. This mainly helps with Lever.

1. Get a JobsPipe API key and add it to `.env` as `JOBSPIPE_API_KEY`.
2. Restart the app with `docker compose up -d`. The next scan uses it.

The first check looks back 7 days, and later ones cover the time since the last check. Each job costs one credit the
first time it is returned in a month, even from a company you already have. `jobspipe.max_jobs_per_day` limits this.

To see whether Greenhouse and Ashby are worth paying for, set `sources: [lever, greenhouse, ashby]` and
`max_jobs_per_day: 100` for one scan. **Companies** in job-tracker then shows the jobs used and new companies for each service.
Remove the ones that find few new companies.

## API

The full reference is at <http://localhost:8000/docs> while the app is running.

| Request | Result |
| --- | --- |
| `GET /api/status` | The latest scan and its progress, how many jobs are new, and any problem with `config.yaml` |
| `GET /api/jobs?show=open&sort=fit&q=` | Up to 200 jobs. `show` is `open`, `new`, `hidden` or `closed`. `sort` is `fit` (best first) or `newest` (by posting date) |
| `GET /api/jobs/{id}` | One job with its description and scores |
| `PATCH /api/jobs/{id}` | Hides or shows a job, with `{"hidden": true}` or `{"hidden": false}` |
| `POST /api/scans` | Starts a scan, or returns 409 if one is running |
| `POST /api/rankings` | Ranks the stored jobs without looking for new ones, or returns 409 if a scan is running |
| `GET /api/companies?q=&source=&sort=name&page=1` | The companies the next scan checks, 100 to a page. `sort` is `name` or `newest` (by the date found) |
| `GET /api/jobspipe` | Jobs used and new companies found through JobsPipe |

Requests that a browser sends from another website are refused.

## Scan from the command line

Shows the result when it is done:

```bash
docker compose exec app python -m app.scan
```

Add `--rank-only` to only rank the jobs you already have.

## Database

Tables are created at startup from the numbered files in `db/migrations`. To change the schema, add a new file that is
safe to run twice.

To keep it on Neon, a hosted Postgres that sleeps when idle, and use it from several computers, follow
[the guide in job-tracker](https://github.com/softwareofchoice/job-tracker/blob/main/docs/neon.md), which covers both apps.

## Run without Docker

Requires Python 3.12 or newer. This uses the Compose database:

```bash
docker compose up -d db
python -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
export DATABASE_URL=postgres://joblistings:joblistings@localhost:5433/joblistings
ant auth login   # or set ANTHROPIC_API_KEY, ant CLI: https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart
uvicorn app.api:app --reload
```

## Checks

The database tests empty the tables they use, so give them their own database:

```bash
docker compose exec db createdb -U joblistings test
ruff check . && ruff format --check .
TEST_DATABASE_URL=postgres://joblistings:joblistings@localhost:5433/test pytest
```
