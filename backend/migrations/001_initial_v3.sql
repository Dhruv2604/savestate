-- Migration 001: SaveState v0.3.0 Production PostgreSQL Schema
-- Multi-tenant organisations, projects, RBAC, versioned workflows, leases, workers,
-- durable SKIP LOCKED replay/retry queue, audit logs, and usage tracking.

CREATE TABLE IF NOT EXISTS schema_migrations (
    version     TEXT PRIMARY KEY,
    applied_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS organizations (
    id          TEXT PRIMARY KEY,
    name        TEXT NOT NULL,
    slug        TEXT UNIQUE,
    plan_id     TEXT NOT NULL DEFAULT 'free',
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS users (
    id            TEXT PRIMARY KEY,
    email         TEXT NOT NULL UNIQUE,
    name          TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS org_memberships (
    id          TEXT PRIMARY KEY,
    org_id      TEXT NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    user_id     TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    role        TEXT NOT NULL CHECK (role IN ('owner', 'admin', 'member', 'viewer')),
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (org_id, user_id)
);

CREATE TABLE IF NOT EXISTS projects (
    id          TEXT PRIMARY KEY,
    tenant_id   TEXT NOT NULL DEFAULT 'default',
    name        TEXT NOT NULL,
    slug        TEXT NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (tenant_id, slug)
);

CREATE TABLE IF NOT EXISTS api_keys (
    id              TEXT PRIMARY KEY,
    tenant_id       TEXT NOT NULL DEFAULT 'default',
    project_id      TEXT,
    name            TEXT NOT NULL,
    key_prefix      TEXT NOT NULL,
    key_hash        TEXT NOT NULL UNIQUE,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_used_at    TIMESTAMPTZ,
    rotated_from_id TEXT,
    revoked         BOOLEAN NOT NULL DEFAULT FALSE
);

ALTER TABLE api_keys ADD COLUMN IF NOT EXISTS tenant_id       TEXT NOT NULL DEFAULT 'default';
ALTER TABLE api_keys ADD COLUMN IF NOT EXISTS project_id      TEXT;
ALTER TABLE api_keys ADD COLUMN IF NOT EXISTS rotated_from_id TEXT;

CREATE INDEX IF NOT EXISTS idx_api_keys_tenant ON api_keys (tenant_id);

CREATE TABLE IF NOT EXISTS workflows (
    id                  TEXT PRIMARY KEY,
    tenant_id           TEXT NOT NULL DEFAULT 'default',
    project_id          TEXT,
    name                TEXT NOT NULL,
    workflow_version    TEXT NOT NULL DEFAULT 'v1',
    status              TEXT NOT NULL CHECK (status IN ('pending', 'queued', 'running', 'retrying', 'paused', 'failed', 'cancelled', 'completed')),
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

ALTER TABLE workflows ADD COLUMN IF NOT EXISTS tenant_id        TEXT NOT NULL DEFAULT 'default';
ALTER TABLE workflows ADD COLUMN IF NOT EXISTS project_id       TEXT;
ALTER TABLE workflows ADD COLUMN IF NOT EXISTS workflow_version TEXT NOT NULL DEFAULT 'v1';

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
    lease_owner         TEXT,
    lease_expires_at    TIMESTAMPTZ,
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

ALTER TABLE steps ADD COLUMN IF NOT EXISTS lease_owner      TEXT;
ALTER TABLE steps ADD COLUMN IF NOT EXISTS lease_expires_at TIMESTAMPTZ;

CREATE INDEX IF NOT EXISTS idx_steps_workflow ON steps (workflow_id, step_index);

CREATE TABLE IF NOT EXISTS replay_jobs (
    id               TEXT PRIMARY KEY,
    tenant_id        TEXT NOT NULL DEFAULT 'default',
    workflow_id      TEXT NOT NULL REFERENCES workflows(id) ON DELETE CASCADE,
    workflow_name    TEXT NOT NULL,
    from_step        TEXT,
    reason           TEXT NOT NULL DEFAULT 'replay',
    status           TEXT NOT NULL CHECK (status IN ('queued', 'claimed', 'completed', 'failed', 'cancelled')),
    payload_json     JSONB NOT NULL DEFAULT '{}'::jsonb,
    run_after        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    worker_id        TEXT,
    lease_expires_at TIMESTAMPTZ,
    claimed_at       TIMESTAMPTZ,
    finished_at      TIMESTAMPTZ,
    error_message    TEXT,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_replay_jobs_claimable
    ON replay_jobs (status, run_after)
    WHERE status = 'queued';

CREATE TABLE IF NOT EXISTS workers (
    id                  TEXT PRIMARY KEY,
    tenant_id           TEXT NOT NULL DEFAULT 'default',
    hostname            TEXT,
    workflow_names_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    status              TEXT NOT NULL DEFAULT 'online',
    last_heartbeat_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    started_at          TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS execution_logs (
    id          BIGSERIAL PRIMARY KEY,
    tenant_id   TEXT NOT NULL DEFAULT 'default',
    workflow_id TEXT NOT NULL REFERENCES workflows(id) ON DELETE CASCADE,
    step_name   TEXT,
    level       TEXT NOT NULL DEFAULT 'info',
    message     TEXT NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_exec_logs_workflow ON execution_logs (workflow_id, created_at DESC);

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

CREATE TABLE IF NOT EXISTS audit_logs (
    id          TEXT PRIMARY KEY,
    tenant_id   TEXT NOT NULL DEFAULT 'default',
    actor_id    TEXT,
    actor_email TEXT,
    action      TEXT NOT NULL,
    resource    TEXT,
    detail_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_audit_logs_tenant ON audit_logs (tenant_id, created_at DESC);

CREATE TABLE IF NOT EXISTS usage_events (
    id           BIGSERIAL PRIMARY KEY,
    tenant_id    TEXT NOT NULL DEFAULT 'default',
    month_bucket TEXT NOT NULL,
    event_type   TEXT NOT NULL,
    quantity     INTEGER NOT NULL DEFAULT 1,
    bytes_stored INTEGER NOT NULL DEFAULT 0,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_usage_tenant_month ON usage_events (tenant_id, month_bucket);
