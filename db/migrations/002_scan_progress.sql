-- Shows how many company boards a scan has read. Safe to run more than once.

ALTER TABLE scans ADD COLUMN IF NOT EXISTS boards_total integer NOT NULL DEFAULT 0;
ALTER TABLE scans ADD COLUMN IF NOT EXISTS boards_done integer NOT NULL DEFAULT 0;
