import type {
  AlertLogItem,
  ApiKeyItem,
  AuditLogItem,
  AuthState,
  ExecutionLogItem,
  JobItem,
  PlanItem,
  ProjectItem,
  RunsSummary,
  UsageInfo,
  WebhookItem,
  WorkerItem,
  WorkflowRun,
} from "./types";

const BASE = (import.meta.env.VITE_API_URL as string | undefined)?.replace(/\/$/, "") || "/api";
const TOKEN_KEY = "savestate_session_token";

export function getStoredToken(): string | null {
  try {
    return localStorage.getItem(TOKEN_KEY);
  } catch {
    return null;
  }
}

export function setStoredToken(token: string | null): void {
  try {
    if (token) localStorage.setItem(TOKEN_KEY, token);
    else localStorage.removeItem(TOKEN_KEY);
  } catch {
    // ignore storage errors
  }
}

async function req<T>(path: string, init?: RequestInit): Promise<T> {
  const token = getStoredToken();
  const headers: Record<string, string> = {
    "Content-Type": "application/json",
    ...(init?.headers as Record<string, string> | undefined),
  };
  if (token) {
    headers["Authorization"] = `Bearer ${token}`;
  }
  const res = await fetch(`${BASE}${path}`, { ...init, headers });
  if (!res.ok) {
    const text = await res.text();
    let msg = text || `HTTP ${res.status}`;
    try {
      const parsed = JSON.parse(text);
      if (parsed?.detail) msg = String(parsed.detail);
    } catch {
      // keep raw text
    }
    throw new Error(msg);
  }
  return res.json() as Promise<T>;
}

export const api = {
  health: () => req<{ status: string; version: string; storage: string; auth_required: boolean }>("/health"),

  // Auth
  me: () => req<AuthState>("/auth/me"),
  login: (email: string, password: string) =>
    req<{ access_token: string; user: { id: string; email: string; name: string } }>("/auth/login", {
      method: "POST",
      body: JSON.stringify({ email, password }),
    }),
  register: (payload: { email: string; password: string; name: string; org_name?: string }) =>
    req<{ access_token: string; user: { id: string; email: string; name: string } }>("/auth/register", {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  // Executions & Recovery
  listRuns: (status?: string, q?: string, projectId?: string) => {
    const params = new URLSearchParams();
    if (status && status !== "all") params.set("status", status);
    if (q && q.trim()) params.set("q", q.trim());
    if (projectId && projectId !== "all") params.set("project_id", projectId);
    const qs = params.toString();
    return req<{ runs: WorkflowRun[]; summary: RunsSummary }>(`/runs${qs ? `?${qs}` : ""}`);
  },
  getRun: (id: string) => req<WorkflowRun>(`/runs/${id}`),
  getRunLogs: (id: string) => req<{ logs: ExecutionLogItem[] }>(`/runs/${id}/logs`),
  deleteRun: (id: string) => req<{ deleted: boolean }>(`/runs/${id}`, { method: "DELETE" }),
  pauseRun: (id: string) => req<WorkflowRun>(`/runs/${id}/pause`, { method: "POST" }),
  cancelRun: (id: string) => req<WorkflowRun>(`/runs/${id}/cancel`, { method: "POST" }),
  resumeRun: (id: string, fromStep?: string) =>
    req<WorkflowRun>(`/runs/${id}/resume`, {
      method: "POST",
      body: JSON.stringify({ from_step: fromStep, mode: "queue" }),
    }),
  replayRun: (
    id: string,
    fromStep: string,
    outcome: "succeed" | "fail_502" | "fail_400" = "succeed",
    mode: "auto" | "queue" | "simulate" = "auto"
  ) =>
    req<WorkflowRun>(`/runs/${id}/replay`, {
      method: "POST",
      body: JSON.stringify({ from_step: fromStep, outcome, mode }),
    }),
  runDemo: (payload: {
    pipeline_name: string;
    failure_mode: "timeout_502" | "rate_limit_429" | "permanent_400" | "clean_pass";
    customer_email: string;
    amount_usd: number;
  }) => req<WorkflowRun>("/runs/demo", { method: "POST", body: JSON.stringify(payload) }),

  // Projects & API Keys
  listProjects: () => req<{ projects: ProjectItem[] }>("/projects"),
  createProject: (name: string) =>
    req<ProjectItem>("/projects", { method: "POST", body: JSON.stringify({ name }) }),
  listKeys: () => req<{ api_keys: ApiKeyItem[] }>("/api-keys"),
  createKey: (name: string, projectId?: string) =>
    req<ApiKeyItem>("/api-keys", {
      method: "POST",
      body: JSON.stringify({ name, project_id: projectId || null }),
    }),
  rotateKey: (id: string) => req<ApiKeyItem>(`/api-keys/${id}/rotate`, { method: "POST" }),
  revokeKey: (id: string) => req<{ revoked: boolean }>(`/api-keys/${id}`, { method: "DELETE" }),

  // Workers & Jobs
  listWorkers: () => req<{ workers: WorkerItem[] }>("/workers"),
  listJobs: () => req<{ jobs: JobItem[] }>("/jobs"),
  reclaimLeases: () =>
    req<{ reclaimed: number; jobs_reclaimed: number; steps_reclaimed: number }>("/workers/reclaim-leases", {
      method: "POST",
      body: JSON.stringify({}),
    }),

  // Webhooks & Alerts
  listWebhooks: () => req<{ webhooks: WebhookItem[] }>("/webhooks"),
  createWebhook: (payload: { name: string; provider: "slack" | "discord" | "generic"; url: string; events: string[] }) =>
    req<WebhookItem>("/webhooks", { method: "POST", body: JSON.stringify(payload) }),
  toggleWebhook: (id: string, enabled: boolean) =>
    req<WebhookItem>(`/webhooks/${id}`, { method: "PATCH", body: JSON.stringify({ enabled }) }),
  deleteWebhook: (id: string) => req<{ deleted: boolean }>(`/webhooks/${id}`, { method: "DELETE" }),
  testWebhook: (id: string) => req<{ delivery: AlertLogItem }>(`/webhooks/${id}/test`, { method: "POST" }),
  listAlerts: () => req<{ alerts: AlertLogItem[] }>("/alerts"),

  // Usage, Plans, Audit Logs
  listPlans: () => req<{ plans: PlanItem[] }>("/plans"),
  getUsage: () => req<UsageInfo>("/usage"),
  listAuditLogs: () => req<{ audit_logs: AuditLogItem[] }>("/audit-logs"),
};
