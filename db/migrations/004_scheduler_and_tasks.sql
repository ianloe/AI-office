-- TS-Office Migration 004: Timed scheduler job tracking

CREATE TABLE IF NOT EXISTS scheduler_jobs (
    job_name TEXT PRIMARY KEY,
    last_run_key TEXT NOT NULL,
    last_run_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_trace_id TEXT
);
