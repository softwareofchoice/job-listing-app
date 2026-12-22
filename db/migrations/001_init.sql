-- Creates the initial tables. Safe to run more than once.

CREATE TABLE IF NOT EXISTS jobs (
	id               integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
	source           text NOT NULL CHECK (source IN ('greenhouse', 'lever', 'ashby')),
	board            text NOT NULL,
	external_id      text NOT NULL,
	title            text NOT NULL,
	company          text NOT NULL,
	location         text NOT NULL,
	url              text NOT NULL,
	salary           text,
	description      text NOT NULL,
	posted_at        timestamptz,

	-- From comparing titles and skills with the config file.
	title_match      real NOT NULL,
	matched_skills   text[] NOT NULL,

	-- False once a job closes or no longer matches the config file.
	active           boolean NOT NULL DEFAULT true,
	hidden           boolean NOT NULL DEFAULT false,
	first_seen_at    timestamptz NOT NULL DEFAULT now(),
	last_seen_at     timestamptz NOT NULL DEFAULT now(),

	-- From the LLM, 0 to 100. Null until the job has been ranked.
	title_score       smallint,
	skills_score      smallint,
	experience_score  smallint,
	preferences_score smallint,
	summary           text,
	strengths         text[],
	gaps              text[],
	-- Identifies the resume, settings and job text that were ranked, so a job is
	-- ranked again only when one of them changes.
	ranked_key        text,
	ranked_by         text,
	ranked_at         timestamptz,

	UNIQUE (source, board, external_id)
);

CREATE TABLE IF NOT EXISTS scans (
	id           integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
	status       text NOT NULL CHECK (status IN ('running', 'done', 'failed')),
	started_at   timestamptz NOT NULL DEFAULT now(),
	finished_at  timestamptz,
	fetched      integer NOT NULL DEFAULT 0,
	matched      integer NOT NULL DEFAULT 0,
	to_rank      integer NOT NULL DEFAULT 0,
	ranked       integer NOT NULL DEFAULT 0,
	problems     text[] NOT NULL DEFAULT '{}'
);
