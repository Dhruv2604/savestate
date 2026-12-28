-- Migration 002: Idempotently upgrade existing v0.1.0 Supabase/PostgreSQL databases to v0.3.0
-- Safe to run on both brand-new databases and pre-existing v0.1.0 schemas.

ALTER TABLE api_keys  ADD COLUMN IF NOT EXISTS tenant_id       TEXT NOT NULL DEFAULT 'default';
ALTER TABLE api_keys  ADD COLUMN IF NOT EXISTS project_id      TEXT;
ALTER TABLE api_keys  ADD COLUMN IF NOT EXISTS rotated_from_id TEXT;

ALTER TABLE workflows ADD COLUMN IF NOT EXISTS tenant_id        TEXT NOT NULL DEFAULT 'default';
ALTER TABLE workflows ADD COLUMN IF NOT EXISTS project_id       TEXT;
ALTER TABLE workflows ADD COLUMN IF NOT EXISTS workflow_version TEXT NOT NULL DEFAULT 'v1';

ALTER TABLE steps     ADD COLUMN IF NOT EXISTS lease_owner      TEXT;
ALTER TABLE steps     ADD COLUMN IF NOT EXISTS lease_expires_at TIMESTAMPTZ;

ALTER TABLE webhooks   ADD COLUMN IF NOT EXISTS tenant_id TEXT NOT NULL DEFAULT 'default';
ALTER TABLE alert_logs ADD COLUMN IF NOT EXISTS tenant_id TEXT NOT NULL DEFAULT 'default';

ALTER TABLE workflows DROP CONSTRAINT IF EXISTS workflows_status_check;
ALTER TABLE workflows ADD CONSTRAINT workflows_status_check
    CHECK (status IN ('pending', 'queued', 'running', 'retrying', 'paused', 'failed', 'cancelled', 'completed'));

INSERT INTO organizations (id, name, slug, plan_id)
VALUES ('default', 'Default Workspace', 'default', 'pro')
ON CONFLICT (id) DO NOTHING;

INSERT INTO projects (id, tenant_id, name, slug)
VALUES ('proj_default', 'default', 'Production', 'production')
ON CONFLICT (id) DO NOTHING;
