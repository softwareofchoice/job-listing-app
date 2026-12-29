# job-listing-app

A Python REST API that finds recent jobs on Greenhouse, Lever and Ashby, keeps those that match `config/config.yaml`,
and has Claude or Ollama rank them against a resume. The goal is a daily job search. It has no pages: its UI is
**Find jobs** in [job-tracker](https://github.com/softwareofchoice/job-tracker).

`README.md` covers setup, the API, companies, email and checks. It is the place for user-facing instructions.

## How a scan works

`app/scan.py` runs every step, started by `app/schedule.py` (daily), `POST /api/scans` or `python -m app.scan`:

1. `company_index.py` adds Greenhouse and Ashby companies from Common Crawl, and `jobspipe.py` adds companies from the
   optional paid JobsPipe search.
2. `sources.py` reads each company's board. These services have no search across companies, which is why the lists exist.
3. `matching.py` checks title, date and place first, and skills last, because descriptions are slow to process.
4. `llm.py` ranks the matches, only when the job, resume or settings changed.
5. `notify.py` emails the result.

`POST /api/rankings` and `--rank-only` run only step 4 on the stored jobs. These runs are rows in `scans` with `rank_only`
set, share the scan lock, and do not count as the daily scan.

## Decisions to keep

- There is no login: ports are only published on `127.0.0.1`, and `app/api.py` refuses requests that a browser sends
  from another website, because scans can cost money.
- A problem in an optional step (Common Crawl, JobsPipe, email, single boards) is reported in the scan's `problems` and
  never stops the scan.
- Existing config files must stay valid. New settings need defaults.
- `config/config.example.yaml` holds the owner's own values. Do not change them, or make tests depend on them.
- The database can be far away (Neon), so a scan saves many boards at once. One call for each board took over 20 minutes.
- Neon sleeps after 5 minutes without queries, which also drops the scan lock. A running scan therefore sends a query
  every minute, and nothing may query on a timer otherwise. `schedule.py` only asks when a daily scan is due.
- API keys and mail settings go in `.env`, never in the config or the repository.

## Facts that were hard to find

- Ashby sets `isRemote` for hybrid jobs too, so `workplaceType` decides. `app/places.py` was tuned on the location text
  of about 7,500 real remote jobs.
- Lever blocked Common Crawl in late 2025. The Lever names in `app/companies.yaml` come from older indexes and were
  each checked. New ones come only from JobsPipe or the user.
- `index.commoncrawl.org` is often down, so the list of indexes is read from `data.commoncrawl.org`. Reading everything
  twice within minutes gets a temporary HTTP 403.
- Greenhouse answers HTTP 429 after thousands of requests. The waiting times in `sources.py` fixed that.
- A full scan checked 10,478 companies in under 6 minutes.
- JobsPipe charges one credit for each job, once per calendar month. Its terms do not clearly say whether results may
  be stored, so only company board names are kept.
- Brave Search was removed on purpose.

Not yet confirmed by the developer sessions: ranking with a real model, JobsPipe with a real key, and email through a
real mail service.

## Conventions

- Python 3.12 or newer, 100 columns, few comments, plain words in messages to the user. Tabs in SQL.
- `db/migrations`: numbered SQL files, applied at startup. Never edit one that has been merged; add a new file that is
  safe to run twice, without `BEGIN` or `COMMIT`.
- Before committing: `ruff check .`, `ruff format --check .` and `pytest` with `TEST_DATABASE_URL`. Those tests empty
  their database, so never point them at the real one.
- Do not open pull requests unless asked.
