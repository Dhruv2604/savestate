export type StepStatus =
  | "pending"
  | "running"
  | "succeeded"
  | "cached"
  | "retrying"
  | "failed"
  | "skipped";

export type WorkflowStatus =
  | "pending"
  | "queued"
  | "running"
  | "retrying"
  | "paused"
  | "failed"
  | "cancelled"
  | "completed";

export interface StepRecord {
  id: number;
  workflow_id: string;
  step_index: number;
  step_name: string;
  status: StepStatus;
  input: unknown;
  output: unknown;
  input_json: string | null;
  output_json: string | null;
  error_message: string | null;
  error_type: string | null;
  error_trace: string | null;
  is_permanent_error: boolean;
  attempt_count: number;
  max_retries: number;
  next_retry_at: string | null;
  retry_schedule: number[];
  idempotency_key: string;
  lease_owner: string | null;
  lease_expires_at: string | null;
  started_at: string | null;
  finished_at: string | null;
  duration_ms: number;
  estimated_cost_usd: number;
  llm_tokens: number;
  is_llm_step: boolean;
  cache_hits: number;
}

export interface WorkflowRun {
  id: string;
  tenant_id: string;
  project_id: string | null;
  name: string;
  workflow_version: string;
  status: WorkflowStatus;
  trigger_source: string;
  started_at: string;
  finished_at: string | null;
  duration_ms: number;
  saved_cost_usd: number;
  saved_llm_calls: number;
  saved_tokens: number;
  saved_ms: number;
  replay_count: number;
  resumed_from_step: string | null;
  metadata: Record<string, unknown>;
  steps: StepRecord[];
  execution_mode?: string;
  replay_savings?: {
    resumed_from_step: string;
    saved_cost_usd: number;
    saved_llm_calls: number;
    saved_tokens: number;
    saved_ms: number;
  };
}

export interface RunsSummary {
  total_runs: number;
  failed_count: number;
  retrying_count: number;
  paused_count: number;
  cancelled_count: number;
  running_count: number;
  completed_count: number;
  recovered_count: number;
  success_rate_pct: number;
  avg_duration_ms: number;
  total_retries: number;
  queued_jobs: number;
  saved_cost_usd: number;
  saved_llm_calls: number;
  saved_tokens: number;
  saved_ms: number;
  duplicates_blocked: number;
}

export interface ExecutionLogItem {
  id: number;
  workflow_id: string;
  step_name: string | null;
  level: string;
  message: string;
  created_at: string;
}

export interface ProjectItem {
  id: string;
  tenant_id: string;
  name: string;
  slug: string;
  created_at: string;
}

export interface WorkerItem {
  id: string;
  hostname: string | null;
  workflow_names: string[];
  status: string;
  last_heartbeat_at: string;
  started_at: string;
}

export interface JobItem {
  id: string;
  workflow_id: string;
  workflow_name: string;
  from_step: string | null;
  reason: string;
  status: string;
  worker_id: string | null;
  run_after: string | null;
  lease_expires_at: string | null;
  created_at: string | null;
}

export interface ApiKeyItem {
  id: string;
  tenant_id?: string;
  project_id?: string | null;
  name: string;
  key_prefix: string;
  secret?: string;
  created_at: string;
  last_used_at: string | null;
  revoked: boolean;
}

export interface WebhookItem {
  id: string;
  name: string;
  provider: "slack" | "discord" | "generic";
  url: string;
  events: string[];
  enabled: boolean;
  created_at: string;
}

export interface AlertLogItem {
  id: string;
  webhook_id: string | null;
  workflow_id: string | null;
  step_name: string | null;
  event_type: string;
  status_code: number | null;
  delivered: boolean;
  payload: Record<string, unknown>;
  response_excerpt: string;
  created_at: string;
}

export interface PlanItem {
  id: string;
  name: string;
  price_monthly_usd: number;
  monthly_executions: number;
  retention_days: number;
  max_projects: number;
  max_members: number;
  description: string;
}

export interface UsageInfo {
  month: string;
  plan: PlanItem;
  executions: number;
  steps_completed: number;
  steps_failed: number;
  retries: number;
  storage_bytes: number;
  execution_limit: number;
}

export interface AuditLogItem {
  id: string;
  actor_email: string | null;
  action: string;
  resource: string | null;
  detail: Record<string, unknown>;
  created_at: string;
}

export interface AuthState {
  authenticated: boolean;
  auth_type: string;
  role: string;
  user: { id: string; email: string; name: string } | null;
  organization: { id: string; name: string; plan_id: string; slug?: string };
}
