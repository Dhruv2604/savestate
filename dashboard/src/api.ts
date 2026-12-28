import type {
  AlertLogItem,
  ApiKeyItem,
  RunsSummary,
  WebhookItem,
  WorkflowRun,
} from "./types";

const BASE = (import.meta.env.VITE_API_URL as string | undefined)?.replace(/\/$/, "") || "/api";

async function req<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${BASE}${path}`, {
    ...init,
    headers: {
      "Content-Type": "application/json",
      ...(init?.headers || {}),
    },
  });
  if (!res.ok) {
    const text = await res.text();
    throw new Error(text || `HTTP ${res.status}`);
  }
  return res.json() as Promise<T>;
}

export const api = {
  health: () => req<{ status: string; service: string }>("/health"),

  listRuns: (status?: string, q?: string) => {
    const params = new URLSearchParams();
    if (status && status !== "all") params.set("status", status);
    if (q && q.trim()) params.set("q", q.trim());
    const qs = params.toString();
    return req<{ runs: WorkflowRun[]; summary: RunsSummary }>(`/runs${qs ? `?${qs}` : ""}`);
  },

  getRun: (id: string) => req<WorkflowRun>(`/runs/${id}`),

  deleteRun: (id: string) => req<{ deleted: boolean }>(`/runs/${id}`, { method: "DELETE" }),

  replayRun: (id: string, fromStep: string, outcome: "succeed" | "fail_502" | "fail_400" = "succeed") =>
    req<WorkflowRun>(`/runs/${id}/replay`, {
      method: "POST",
      body: JSON.stringify({ from_step: fromStep, outcome }),
    }),

  runDemo: (payload: {
    pipeline_name: string;
    failure_mode: "timeout_502" | "rate_limit_429" | "permanent_400" | "clean_pass";
    customer_email: string;
    amount_usd: number;
  }) =>
    req<WorkflowRun>("/runs/demo", {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  listKeys: () => req<{ api_keys: ApiKeyItem[] }>("/api-keys"),

  createKey: (name: string) =>
    req<ApiKeyItem>("/api-keys", { method: "POST", body: JSON.stringify({ name }) }),

  revokeKey: (id: string) =>
    req<{ revoked: boolean }>(`/api-keys/${id}`, { method: "DELETE" }),

  listWebhooks: () => req<{ webhooks: WebhookItem[] }>("/webhooks"),

  createWebhook: (payload: { name: string; provider: "slack" | "discord" | "generic"; url: string; events: string[] }) =>
    req<WebhookItem>("/webhooks", { method: "POST", body: JSON.stringify(payload) }),

  toggleWebhook: (id: string, enabled: boolean) =>
    req<WebhookItem>(`/webhooks/${id}`, { method: "PATCH", body: JSON.stringify({ enabled }) }),

  deleteWebhook: (id: string) =>
    req<{ deleted: boolean }>(`/webhooks/${id}`, { method: "DELETE" }),

  testWebhook: (id: string) =>
    req<{ delivery: AlertLogItem }>(`/webhooks/${id}/test`, { method: "POST" }),

  listAlerts: () => req<{ alerts: AlertLogItem[] }>("/alerts"),
};
