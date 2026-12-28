-- Savestate Production Schema (PostgreSQL 15+ / Supabase / Neon)
-- Multi-tenant isolated schema + real durable replay/retry job queue using SKIP LOCKED.

CREATE TABLE IF NOT EXISTS api_keys (
    id              TEXT PRIMARY KEY,
    tenant_id       TEXT NOT NULL DEFAULT 'default',
    name            TEXT NOT NULL,
    key_prefix      TEXT NOT NULL,
    key_hash        TEXT NOT NULL UNIQUE,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_used_at    TIMESTAMPTZ,
    revoked         BOOLEAN NOT NULL DEFAULT FALSE
);

CREATE INDEX IF NOT EXISTS idx_api_keys_tenant ON api_keys (tenant_id);

CREATE TABLE IF NOT EXISTS workflows (
    id                  TEXT PRIMARY KEY,
    tenant_id           TEXT NOT NULL DEFAULT 'default',
    name                TEXT NOT NULL,
    status              TEXT NOT NULL CHECK (status IN ('queued', 'running', 'retrying', 'failed', 'completed')),
    trigger_source      TEXT NOT NULL DEFAULT 'python_sdk',
    started_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    finished_at         TIMESTAMPTZ,
    duration_ms         INTEGER NOT NULL DEFAULT 0,
    saved_cost_usd      DOUBLE PRECISION NOT NULL DEFAULT 0,
    saved_llm_calls     INTEGER NOT NULL DEFAULT 0,
    saved_tokens        INTEGER NOT NULL DEFAULT 0,
    saved_ms            INTEGER NOT NULL DEFAULT 0,
    replay_count        INTEGER NOT NULL DEFAULT 0,
    resumed_from_step   TEXT,
    metadata_json       JSONB NOT NULL DEFAULT '{}'::jsonb
);

CREATE INDEX IF NOT EXISTS idx_workflows_tenant_status_started
    ON workflows (tenant_id, status, started_at DESC);

CREATE TABLE IF NOT EXISTS steps (
    id                  BIGSERIAL PRIMARY KEY,
    workflow_id         TEXT NOT NULL REFERENCES workflows(id) ON DELETE CASCADE,
    step_index          INTEGER NOT NULL DEFAULT 0,
    step_name           TEXT NOT NULL,
    status              TEXT NOT NULL CHECK (status IN ('pending', 'running', 'succeeded', 'cached', 'retrying', 'failed', 'skipped')),
    input_json          JSONB,
    output_json         JSONB,
    error_message       TEXT,
    error_type          TEXT,
    error_trace         TEXT,
    is_permanent_error  BOOLEAN NOT NULL DEFAULT FALSE,
    attempt_count       INTEGER NOT NULL DEFAULT 0,
    max_retries         INTEGER NOT NULL DEFAULT 3,
    next_retry_at       TIMESTAMPTZ,
    retry_schedule_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    idempotency_key     TEXT NOT NULL,
    started_at          TIMESTAMPTZ,
    finished_at         TIMESTAMPTZ,
    duration_ms         INTEGER NOT NULL DEFAULT 0,
    estimated_cost_usd  DOUBLE PRECISION NOT NULL DEFAULT 0,
    llm_tokens          INTEGER NOT NULL DEFAULT 0,
    is_llm_step         BOOLEAN NOT NULL DEFAULT FALSE,
    cache_hits          INTEGER NOT NULL DEFAULT 0,
    UNIQUE (workflow_id, step_name),
    UNIQUE (workflow_id, idempotency_key)
);

-- Real durable replay & retry queue (no Redis required)
CREATE TABLE IF NOT EXISTS replay_jobs (
    id              TEXT PRIMARY KEY,
    tenant_id       TEXT NOT NULL DEFAULT 'default',
    workflow_id     TEXT NOT NULL REFERENCES workflows(id) ON DELETE CASCADE,
    workflow_name   TEXT NOT NULL,
    from_step       TEXT,
    reason          TEXT NOT NULL DEFAULT 'replay',
    status          TEXT NOT NULL CHECK (status IN ('queued', 'claimed', 'completed', 'failed')),
    payload_json    JSONB NOT NULL DEFAULT '{}'::jsonb,
    run_after       TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    worker_id       TEXT,
    claimed_at      TIMESTAMPTZ,
    finished_at     TIMESTAMPTZ,
    error_message   TEXT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_replay_jobs_claimable
    ON replay_jobs (status, run_after)
    WHERE status = 'queued';

CREATE TABLE IF NOT EXISTS webhooks (
    id          TEXT PRIMARY KEY,
    tenant_id   TEXT NOT NULL DEFAULT 'default',
    name        TEXT NOT NULL,
    provider    TEXT NOT NULL CHECK (provider IN ('slack', 'discord', 'generic')),
    url         TEXT NOT NULL,
    events_json JSONB NOT NULL DEFAULT '["workflow.failed","step.permanent_error"]'::jsonb,
    enabled     BOOLEAN NOT NULL DEFAULT TRUE,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS alert_logs (
    id               TEXT PRIMARY KEY,
    tenant_id        TEXT NOT NULL DEFAULT 'default',
    webhook_id       TEXT REFERENCES webhooks(id) ON DELETE SET NULL,
    workflow_id      TEXT,
    step_name        TEXT,
    event_type       TEXT NOT NULL,
    status_code      INTEGER,
    delivered        BOOLEAN NOT NULL DEFAULT FALSE,
    payload_json     JSONB NOT NULL,
    response_excerpt TEXT,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Atomic worker claim query used by backend/app/db.py when DATABASE_URL is PostgreSQL:
-- WITH next_job AS (
--     SELECT id FROM replay_jobs
--     WHERE status = 'queued' AND run_after <= NOW() AND tenant_id = %s
--     ORDER BY run_after ASC, created_at ASC
--     LIMIT 1
--     FOR UPDATE SKIP LOCKED
-- )
-- UPDATE replay_jobs
-- SET status = 'claimed', worker_id = %s, claimed_at = NOW()
-- FROM next_job
-- WHERE replay_jobs.id = next_job.id
-- RETURNING replay_jobs.*;
