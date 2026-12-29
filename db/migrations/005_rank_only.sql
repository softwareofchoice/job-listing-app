-- Marks runs that only rank the stored jobs, without reading any boards. Safe to run more than once.

ALTER TABLE scans ADD COLUMN IF NOT EXISTS rank_only boolean NOT NULL DEFAULT false;
