# job-listing-app

Finds recent jobs on the Greenhouse, Lever and Ashby boards of several hundred companies, keeps the ones whose title and skills match what you
want, and has an LLM rank them by how well they fit your resume.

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

`app/companies.yaml` holds the built-in list. In `config/config.yaml` you can add companies under `boards`, leave some
out with `companies.exclude`, or search only your own with `use_built_in: false`. A scan tells you when a company is no
longer on its job board.

**Find companies** in the app is optional. It uses [Brave Search](https://brave.com/search/api) to look for your job
titles on the three services, checks each new company's board, and shows the lines to paste into your config. It needs
`BRAVE_API_KEY` in `.env`. Results are not saved, because Brave's terms do not allow storing them on ordinary plans.

## Link to the job tracker

**Track this job** opens [job-tracker](https://github.com/softwareofchoice/job-tracker) with the title, company and URL
filled in. Set `TRACKER_URL` in `.env` if it is not at <http://localhost:3000>.

## Scan from the command line

Useful for running scans on a schedule:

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
