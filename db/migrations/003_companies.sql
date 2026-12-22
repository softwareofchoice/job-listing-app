-- The company list that updates itself. Safe to run more than once.

CREATE TABLE IF NOT EXISTS companies (
	source      text NOT NULL CHECK (source IN ('greenhouse', 'lever', 'ashby')),
	board       text NOT NULL,
	added_at    timestamptz NOT NULL DEFAULT now(),
	-- Null until the board has been read once.
	last_ok_at  timestamptz,
	-- How many scans in a row did not find the board.
	misses      integer NOT NULL DEFAULT 0,
	-- False once the board is gone, so scans skip it.
	active      boolean NOT NULL DEFAULT true
);

-- The same company can appear with different capital letters.
CREATE UNIQUE INDEX IF NOT EXISTS companies_board_key ON companies (source, lower(board));

-- Common Crawl indexes that have already been read.
CREATE TABLE IF NOT EXISTS company_indexes (
	name     text PRIMARY KEY,
	read_at  timestamptz NOT NULL DEFAULT now()
);
