import type { StepStatus, WorkflowRun, WorkflowStatus } from "./types";

export function formatMs(ms: number): string {
  if (!ms || ms <= 0) return "0ms";
  if (ms < 1000) return `${Math.round(ms)}ms`;
  return `${(ms / 1000).toFixed(2)}s`;
}

export function formatUsd(val: number): string {
  const num = Math.max(0, Number.isFinite(val) ? val : 0);
  return `$${num.toFixed(num > 0 && num < 0.01 ? 4 : 3)}`;
}

export function formatTokens(n: number): string {
  if (!n) return "0";
  if (n >= 1000) return `${(n / 1000).toFixed(1)}k`;
  return String(n);
}

export function formatBytes(bytes: number): string {
  if (!bytes || bytes <= 0) return "0 B";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

export function formatRelative(iso: string | null): string {
  if (!iso) return "—";
  const diffSec = Math.max(0, Math.floor((Date.now() - new Date(iso).getTime()) / 1000));
  if (diffSec < 60) return `${diffSec}s ago`;
  const min = Math.floor(diffSec / 60);
  if (min < 60) return `${min}m ago`;
  const hr = Math.floor(min / 60);
  if (hr < 24) return `${hr}h ago`;
  return `${Math.floor(hr / 24)}d ago`;
}

export function runDisplayStatus(run: WorkflowRun): {
  key: string;
  label: string;
  dot: string;
  text: string;
  badge: string;
} {
  if (run.status === "completed" && run.replay_count > 0) {
    return {
      key: "resumed",
      label: "Recovered",
      dot: "bg-status-blue",
      text: "text-status-blue",
      badge: "bg-status-blue-bg text-status-blue border-status-blue/30",
    };
  }
  return workflowMeta(run.status);
}

export function workflowMeta(status: WorkflowStatus): {
  key: string;
  label: string;
  dot: string;
  text: string;
  badge: string;
} {
  switch (status) {
    case "completed":
      return {
        key: "completed",
        label: "Completed",
        dot: "bg-status-green",
        text: "text-status-green",
        badge: "bg-status-green-bg text-status-green border-status-green/30",
      };
    case "failed":
      return {
        key: "failed",
        label: "Failed",
        dot: "bg-status-red",
        text: "text-status-red",
        badge: "bg-status-red-bg text-status-red border-status-red/30",
      };
    case "retrying":
      return {
        key: "retrying",
        label: "Retrying",
        dot: "bg-status-amber dot-pulse",
        text: "text-status-amber",
        badge: "bg-status-amber-bg text-status-amber border-status-amber/30",
      };
    case "queued":
      return {
        key: "queued",
        label: "Queued",
        dot: "bg-status-violet dot-pulse",
        text: "text-status-violet",
        badge: "bg-status-violet-bg text-status-violet border-status-violet/30",
      };
    case "paused":
      return {
        key: "paused",
        label: "Paused",
        dot: "bg-status-amber",
        text: "text-status-amber",
        badge: "bg-status-amber-bg text-status-amber border-status-amber/30",
      };
    case "cancelled":
      return {
        key: "cancelled",
        label: "Cancelled",
        dot: "bg-fg-dim",
        text: "text-fg-muted",
        badge: "bg-elevated text-fg-muted border-line-strong",
      };
    case "pending":
      return {
        key: "pending",
        label: "Pending",
        dot: "bg-fg-dim",
        text: "text-fg-muted",
        badge: "bg-elevated text-fg-muted border-line-strong",
      };
    case "running":
    default:
      return {
        key: "running",
        label: "Running",
        dot: "bg-status-blue dot-pulse",
        text: "text-status-blue",
        badge: "bg-status-blue-bg text-status-blue border-status-blue/30",
      };
  }
}

export function stepMeta(status: StepStatus): {
  label: string;
  dot: string;
  badge: string;
} {
  switch (status) {
    case "cached":
      return { label: "Cached", dot: "bg-status-green", badge: "bg-status-green-bg text-status-green border-status-green/30" };
    case "succeeded":
      return { label: "Succeeded", dot: "bg-status-green", badge: "bg-status-green-bg text-status-green border-status-green/30" };
    case "failed":
      return { label: "Failed", dot: "bg-status-red", badge: "bg-status-red-bg text-status-red border-status-red/30" };
    case "retrying":
      return { label: "Retrying", dot: "bg-status-amber dot-pulse", badge: "bg-status-amber-bg text-status-amber border-status-amber/30" };
    case "running":
      return { label: "Running", dot: "bg-status-blue dot-pulse", badge: "bg-status-blue-bg text-status-blue border-status-blue/30" };
    default:
      return { label: "Pending", dot: "bg-fg-dim", badge: "bg-elevated text-fg-muted border-line-strong" };
  }
}

export function prettyJson(value: unknown): string {
  if (value === null || value === undefined) return "null";
  try {
    return JSON.stringify(value, null, 2);
  } catch {
    return String(value);
  }
}
