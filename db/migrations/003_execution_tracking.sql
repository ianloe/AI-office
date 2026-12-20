-- TS-Office Migration 003: At-most-once execution tracking & email dedup

-- 1. Extend approvals with execution state, final approved snapshot, and idempotency key
ALTER TABLE approvals
    ADD COLUMN IF NOT EXISTS mcp_tool TEXT,
    ADD COLUMN IF NOT EXISTS final_payload JSONB,
    ADD COLUMN IF NOT EXISTS final_payload_hash TEXT,
    ADD COLUMN IF NOT EXISTS execution_key UUID UNIQUE,
    ADD COLUMN IF NOT EXISTS claimed_at TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS executed_at TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS execution_result JSONB,
    ADD COLUMN IF NOT EXISTS execution_error TEXT;

CREATE INDEX IF NOT EXISTS idx_approvals_execution_status
    ON approvals (status, claimed_at)
    WHERE status IN ('approved', 'executing', 'outcome_unknown');

-- 2. Track processed inbound emails so polling never re-triages the same message
CREATE TABLE IF NOT EXISTS processed_emails (
    mailbox TEXT NOT NULL,
    uid TEXT NOT NULL,
    message_id TEXT,
    task_id UUID REFERENCES tasks(task_id),
    processed_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (mailbox, uid)
);
