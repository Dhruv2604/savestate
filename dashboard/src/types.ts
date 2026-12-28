export type StepStatus =
  | "pending"
  | "running"
  | "succeeded"
  | "cached"
  | "retrying"
  | "failed"
  | "skipped";

export type WorkflowStatus = "running" | "retrying" | "failed" | "completed";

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
  name: string;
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
  running_count: number;
  completed_count: number;
  saved_cost_usd: number;
  saved_llm_calls: number;
  saved_tokens: number;
  saved_ms: number;
  duplicates_blocked: number;
}

export interface ApiKeyItem {
  id: string;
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
