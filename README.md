# job-listing-app

Finds recent jobs on the Greenhouse, Lever and Ashby boards of thousands of companies, keeps the ones whose
title and skills match what you want, and has an LLM rank them by how well they fit your resume.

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

4. Start the app, open <http://localhost:8000> and choose **Scan now**.

   ```bash
   docker compose up --build -d
   ```

> The app has no login, so Docker Compose only publishes it on `localhost`.

### Each day

With `daily_scan` set in the config, the app scans at that time every day while it is running, and catches up when it
starts again if it was off. Set `time_zone` to yours. Open **New** to see jobs found in the last 24 hours, best fit
first. New jobs are also ranked before older ones, up to `max_jobs_per_scan`.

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
- **Built-in**, in `app/companies.yaml`, including about 1,700 companies on Lever. A scan
  tells you when one is no longer on its job board.
- **Self-updating**, taken from [Common Crawl](https://commoncrawl.org), a free public archive of web addresses. Each
  scan checks for a new index, which comes out about once a month, and adds the Greenhouse and Ashby companies in it.
  Companies whose board never worked, or was missing in three scans in a row, are dropped. Lever
  stopped allowing Common Crawl in late 2025, so newer Lever companies are not found this way. Add those yourself, or
  look for them with **Find companies**.

Leave companies out with `companies.exclude`. To search only your own, set `use_built_in: false` and
`auto_update: false`.

### Find more companies

Optional. This uses [Brave Search](https://brave.com/search/api) to look for your job titles on the three services and
lists companies you are not searching yet.

1. Get a Brave Search API key and add it to `.env`:

   ```bash
   BRAVE_API_KEY=your-key
   ```

2. Restart the app so it reads the key:

   ```bash
   docker compose up -d
   ```

3. Open <http://localhost:8000/companies>, or choose **Find companies** at the top of the app, then choose **Search for
   companies**. It can take a minute. Each company's own job board is checked, so you see how many jobs are open and how
   many match your settings.

4. Copy the companies you want into `config/config.yaml` under `boards`. If a service already has a list there, add only
   the lines starting with a dash:

   ```yaml
   boards:
     greenhouse:
       - "acme"
     lever: []
     ashby:
       - "example-co"
   ```

5. Choose **Scan now**. The new companies are included in this and every later scan.

Copy what you want before leaving the page: results are not saved, because Brave's terms do not allow storing them on
ordinary plans. Running it about once a week is plenty.

It searches for the `titles` in your config. Each search uses up to `discovery.max_requests` Brave requests. Every
title needs at least four, so two titles need 8 or more; with fewer, some titles or services are not searched.

### Find new companies with JobsPipe

Optional. [JobsPipe](https://jobspipe.dev) is a paid job search with some free credits to start. In each scan, the app
asks it for new jobs with your titles and adds any new company to the self-updating list, so later scans read that
company's own board for free. This mainly helps with Lever.

1. Get a JobsPipe API key and add it to `.env` as `JOBSPIPE_API_KEY`.
2. Restart the app with `docker compose up -d`. The next scan uses it.

The first check looks back 7 days, and later ones cover the time since the last check. Each job costs one credit the
first time it is returned in a month, even from a company you already have. `jobspipe.max_jobs_per_day` limits this.

To see whether Greenhouse and Ashby are worth paying for, set `sources: [lever, greenhouse, ashby]` and
`max_jobs_per_day: 100` for one scan. **Find companies** then shows the jobs used and new companies for each service.
Remove the ones that find few new companies.

## Link to the job tracker

**Track this job** opens [job-tracker](https://github.com/softwareofchoice/job-tracker) with the title, company and URL
filled in. Set `TRACKER_URL` in `.env` if it is not at <http://localhost:3000>.

## Scan from the command line

Shows the result when it is done:

```bash
docker compose exec app python -m app.scan
```

## Database

Tables are created at startup from the numbered files in `db/migrations`. To change the schema, add a new file that is
safe to run twice.

## Run without Docker

Requires Python 3.12 or newer. This uses the Compose database:

```bash
docker compose up -d db
python -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
export DATABASE_URL=postgres://joblistings:joblistings@localhost:5433/joblistings
ant auth login   # or set ANTHROPIC_API_KEY, ant CLI: https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart
uvicorn app.web:app --reload
```

## Checks

The database tests empty the tables they use, so give them their own database:

```bash
docker compose exec db createdb -U joblistings test
ruff check . && ruff format --check .
TEST_DATABASE_URL=postgres://joblistings:joblistings@localhost:5433/test pytest
```
