-- TS-Office Migration 005: Content calendar, training registrations, and fan-out executions

CREATE TABLE IF NOT EXISTS content_calendar (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    topic TEXT NOT NULL,
    format TEXT NOT NULL,
    scheduled_date TEXT NOT NULL DEFAULT 'TBD',
    approval_id UUID REFERENCES approvals(approval_id),
    status TEXT NOT NULL DEFAULT 'draft',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS training_registrations (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    course_title TEXT NOT NULL,
    course_date TEXT,
    participant_name TEXT NOT NULL,
    participant_email TEXT NOT NULL,
    organisation TEXT,
    attended BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (course_title, participant_email)
);

CREATE TABLE IF NOT EXISTS approval_executions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    approval_id UUID NOT NULL REFERENCES approvals(approval_id),
    recipient TEXT NOT NULL,
    execution_key UUID NOT NULL UNIQUE,
    status TEXT NOT NULL, -- executed | execution_failed | outcome_unknown
    result JSONB,
    error TEXT,
    executed_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_approval_executions_approval_id
    ON approval_executions (approval_id);
