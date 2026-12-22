-- One row for each time JobsPipe was asked for new jobs. Safe to run more than once.

CREATE TABLE IF NOT EXISTS jobspipe_checks (
	id             integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
	source         text NOT NULL CHECK (source IN ('greenhouse', 'lever', 'ashby')),
	checked_at     timestamptz NOT NULL,
	-- Jobs paid for, at one JobsPipe credit each.
	jobs           integer NOT NULL,
	new_companies  integer NOT NULL,
	-- False if it stopped early, so the next check covers the same period again.
	complete       boolean NOT NULL
);
