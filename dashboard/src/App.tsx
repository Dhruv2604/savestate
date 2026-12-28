import { useCallback, useEffect, useMemo, useState } from "react";
import {
  Activity,
  Bell,
  ChevronDown,
  Code2,
  FolderKanban,
  KeyRound,
  Play,
  RefreshCw,
  Search,
  Server,
  Settings,
} from "lucide-react";
import { api, setStoredToken } from "./api";
import { AlertsView } from "./components/AlertsView";
import { KeysView } from "./components/KeysView";
import { ProjectsView, WorkersView } from "./components/ProjectsAndWorkers";
import { RunDrawer } from "./components/RunDrawer";
import { SdkView } from "./components/SdkView";
import { SettingsView } from "./components/SettingsView";
import type {
  AlertLogItem,
  ApiKeyItem,
  AuditLogItem,
  AuthState,
  JobItem,
  PlanItem,
  ProjectItem,
  RunsSummary,
  UsageInfo,
  WebhookItem,
  WorkerItem,
  WorkflowRun,
} from "./types";
import { formatMs, formatRelative, formatUsd, runDisplayStatus } from "./utils";

type NavTab = "runs" | "projects" | "workers" | "alerts" | "sdk" | "keys" | "settings";

const EMPTY_SUMMARY: RunsSummary = {
  total_runs: 0,
  failed_count: 0,
  retrying_count: 0,
  paused_count: 0,
  cancelled_count: 0,
  running_count: 0,
  completed_count: 0,
  recovered_count: 0,
  success_rate_pct: 100,
  avg_duration_ms: 0,
  total_retries: 0,
  queued_jobs: 0,
  saved_cost_usd: 0,
  saved_llm_calls: 0,
  saved_tokens: 0,
  saved_ms: 0,
  duplicates_blocked: 0,
};

function BrandIcon() {
  return (
    <div className="w-6 h-6 rounded-[5px] bg-fg text-bg flex items-center justify-center shrink-0">
      <svg viewBox="0 0 20 20" className="w-3.5 h-3.5" fill="none" stroke="currentColor" strokeWidth="2">
        <path d="M4 5.5A1.5 1.5 0 0 1 5.5 4h6.8L16 7.7V14.5A1.5 1.5 0 0 1 14.5 16h-9A1.5 1.5 0 0 1 4 14.5v-9Z" />
        <path d="M7 4v4h5.5V4" />
        <rect x="7" y="11" width="6" height="5" />
      </svg>
    </div>
  );
}

function getRelevantStep(run: WorkflowRun): { label: string; isError: boolean; isResumed: boolean } {
  const failed = run.steps.find((s) => s.status === "failed");
  if (failed) return { label: failed.step_name, isError: true, isResumed: false };
  const retrying = run.steps.find((s) => s.status === "retrying");
  if (retrying) return { label: retrying.step_name, isError: false, isResumed: false };
  if (run.resumed_from_step) return { label: run.resumed_from_step, isError: false, isResumed: true };
  return { label: "—", isError: false, isResumed: false };
}

export default function App() {
  const [tab, setTab] = useState<NavTab>("runs");
  const [runs, setRuns] = useState<WorkflowRun[]>([]);
  const [summary, setSummary] = useState<RunsSummary>(EMPTY_SUMMARY);
  const [drawerRunId, setDrawerRunId] = useState<string | null>(null);
  const [statusFilter, setStatusFilter] = useState<string>("all");
  const [projectFilter, setProjectFilter] = useState<string>("all");
  const [search, setSearch] = useState<string>("");

  const [projects, setProjects] = useState<ProjectItem[]>([]);
  const [workers, setWorkers] = useState<WorkerItem[]>([]);
  const [jobs, setJobs] = useState<JobItem[]>([]);
  const [apiKeys, setApiKeys] = useState<ApiKeyItem[]>([]);
  const [webhooks, setWebhooks] = useState<WebhookItem[]>([]);
  const [alerts, setAlerts] = useState<AlertLogItem[]>([]);
  const [plans, setPlans] = useState<PlanItem[]>([]);
  const [usage, setUsage] = useState<UsageInfo | null>(null);
  const [auditLogs, setAuditLogs] = useState<AuditLogItem[]>([]);
  const [auth, setAuth] = useState<AuthState | null>(null);
  const [storageDriver, setStorageDriver] = useState<string>("sqlite");

  const [online, setOnline] = useState<boolean | null>(null);
  const [loading, setLoading] = useState<boolean>(true);
  const [replaying, setReplaying] = useState<boolean>(false);
  const [simMode, setSimMode] = useState<"timeout_502" | "rate_limit_429" | "permanent_400" | "clean_pass">("timeout_502");
  const [simRunning, setSimRunning] = useState<boolean>(false);
  const [toast, setToast] = useState<{ text: string; kind: "ok" | "err" } | null>(null);

  const showToast = useCallback((text: string, kind: "ok" | "err" = "ok") => {
    setToast({ text, kind });
    setTimeout(() => setToast(null), 3800);
  }, []);

  const loadRuns = useCallback(async () => {
    try {
      const apiStatus = statusFilter === "resumed" ? "completed" : statusFilter;
      const data = await api.listRuns(apiStatus, search, projectFilter);
      setRuns(data.runs);
      setSummary(data.summary);
      setOnline(true);
    } catch {
      setOnline(false);
    } finally {
      setLoading(false);
    }
  }, [statusFilter, search, projectFilter]);

  const loadMeta = useCallback(async () => {
    try {
      const [h, me, p, w, j, k, wh, a, pl, u] = await Promise.all([
        api.health(),
        api.me().catch(() => null),
        api.listProjects().catch(() => ({ projects: [] })),
        api.listWorkers().catch(() => ({ workers: [] })),
        api.listJobs().catch(() => ({ jobs: [] })),
        api.listKeys().catch(() => ({ api_keys: [] })),
        api.listWebhooks().catch(() => ({ webhooks: [] })),
        api.listAlerts().catch(() => ({ alerts: [] })),
        api.listPlans().catch(() => ({ plans: [] })),
        api.getUsage().catch(() => null),
      ]);
      setStorageDriver(h.storage);
      setAuth(me);
      setProjects(p.projects);
      setWorkers(w.workers);
      setJobs(j.jobs);
      setApiKeys(k.api_keys);
      setWebhooks(wh.webhooks);
      setAlerts(a.alerts);
      setPlans(pl.plans);
      setUsage(u);
      api.listAuditLogs().then((d) => setAuditLogs(d.audit_logs)).catch(() => setAuditLogs([]));
    } catch {
      // silent during offline startup
    }
  }, []);

  useEffect(() => {
    loadRuns();
  }, [loadRuns]);

  useEffect(() => {
    loadMeta();
  }, [loadMeta]);

  const visibleRuns = useMemo(() => {
    if (statusFilter === "resumed") return runs.filter((r) => r.replay_count > 0 && r.status === "completed");
    return runs;
  }, [runs, statusFilter]);

  const drawerRun = drawerRunId ? runs.find((r) => r.id === drawerRunId) || null : null;

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.target instanceof HTMLInputElement || e.target instanceof HTMLSelectElement) return;
      if (e.key === "Escape") setDrawerRunId(null);
      else if ((e.key === "j" || e.key === "ArrowDown") && tab === "runs" && visibleRuns.length) {
        const idx = visibleRuns.findIndex((r) => r.id === drawerRunId);
        setDrawerRunId(visibleRuns[idx < 0 ? 0 : Math.min(visibleRuns.length - 1, idx + 1)].id);
      } else if ((e.key === "k" || e.key === "ArrowUp") && tab === "runs" && visibleRuns.length) {
        const idx = visibleRuns.findIndex((r) => r.id === drawerRunId);
        setDrawerRunId(visibleRuns[idx <= 0 ? 0 : idx - 1].id);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [tab, visibleRuns, drawerRunId]);

  const handleSimulate = async () => {
    setSimRunning(true);
    try {
      const created = await api.runDemo({
        pipeline_name: "ai_invoice_pipeline",
        failure_mode: simMode,
        customer_email: "maya@northstarlabs.io",
        amount_usd: 480,
      });
      await Promise.all([loadRuns(), loadMeta()]);
      setTab("runs");
      setDrawerRunId(created.id);
      showToast(
        created.status === "failed"
          ? `Demo run ${created.id} failed — checkpoints saved & webhook logged`
          : created.status === "retrying"
          ? `Demo run ${created.id} hit 429 — queued for 30s backoff`
          : `Demo run ${created.id} completed all 5 steps`,
        created.status === "failed" ? "err" : "ok"
      );
    } catch (err) {
      showToast(`Simulation failed: ${err instanceof Error ? err.message : "unknown"}`, "err");
    } finally {
      setSimRunning(false);
    }
  };

  const handleReplay = async (runId: string, fromStep: string, outcome: "succeed" | "fail_502" | "fail_400") => {
    setReplaying(true);
    try {
      const target = runs.find((r) => r.id === runId);
      const mode = target?.trigger_source === "live_simulator" ? "simulate" : "queue";
      const updated = await api.replayRun(runId, fromStep, outcome, mode);
      await Promise.all([loadRuns(), loadMeta()]);
      setDrawerRunId(updated.id);
      if (updated.execution_mode === "queued_for_worker") {
        showToast(`Queued real replay job from ${fromStep} for SavestateWorker`);
      } else if (updated.status === "completed") {
        const s = updated.replay_savings;
        showToast(`Simulated replay resumed at ${s?.resumed_from_step} — est. saved ${formatUsd(s?.saved_cost_usd ?? 0)}`);
      } else {
        showToast(`Simulated replay failed at ${fromStep}`, "err");
      }
    } catch (err) {
      showToast(`Replay error: ${err instanceof Error ? err.message : "unknown"}`, "err");
    } finally {
      setReplaying(false);
    }
  };

  const titles: Record<NavTab, string> = {
    runs: "Executions",
    projects: "Projects",
    workers: "Workers & Queue",
    alerts: "Alerts",
    sdk: "Python SDK",
    keys: "API Keys",
    settings: "Settings & Usage",
  };

  const navItems: { id: NavTab; label: string; icon: typeof Activity; badge?: number; red?: boolean }[] = [
    { id: "runs", label: "Executions", icon: Activity, badge: summary.failed_count || undefined, red: true },
    { id: "workers", label: "Workers", icon: Server, badge: summary.queued_jobs || undefined },
    { id: "projects", label: "Projects", icon: FolderKanban },
    { id: "alerts", label: "Alerts", icon: Bell, badge: alerts.length || undefined },
  ];

  const devItems: { id: NavTab; label: string; icon: typeof Activity }[] = [
    { id: "sdk", label: "SDK Quickstart", icon: Code2 },
    { id: "keys", label: "API Keys", icon: KeyRound },
    { id: "settings", label: "Settings", icon: Settings },
  ];

  return (
    <div className="min-h-screen flex bg-bg text-fg">
      {/* Slim Left Sidebar */}
      <aside className="hidden md:flex w-[220px] shrink-0 flex-col bg-sidebar border-r border-line sticky top-0 h-screen">
        <div className="h-12 px-3.5 border-b border-line flex items-center gap-2.5">
          <BrandIcon />
          <div className="min-w-0 leading-none">
            <div className="text-[13px] font-semibold tracking-tight text-fg truncate">SaveState</div>
            <div className="text-[10px] font-mono text-fg-dim mt-0.5 truncate">
              {auth?.organization?.name || "workspace"}
            </div>
          </div>
        </div>

        <div className="flex-1 overflow-y-auto px-2 py-3 space-y-5">
          <div className="space-y-0.5">
            <div className="px-2 pb-1 text-[10px] font-medium uppercase tracking-wider text-fg-dim">Monitor</div>
            {navItems.map((item) => {
              const Icon = item.icon;
              const active = tab === item.id;
              return (
                <button
                  key={item.id}
                  type="button"
                  onClick={() => setTab(item.id)}
                  className={`w-full h-8 px-2 rounded-[5px] flex items-center justify-between text-[13px] transition-colors ${
                    active ? "bg-elevated text-fg font-medium" : "text-fg-muted hover:bg-hover hover:text-fg-secondary"
                  }`}
                >
                  <span className="inline-flex items-center gap-2">
                    <Icon className="w-3.5 h-3.5" />
                    {item.label}
                  </span>
                  {item.badge ? (
                    <span
                      className={`text-[10px] font-mono px-1.5 py-[1px] rounded tabular-nums ${
                        item.red ? "bg-status-red-bg text-status-red" : "bg-bg text-fg-muted border border-line"
                      }`}
                    >
                      {item.badge}
                    </span>
                  ) : null}
                </button>
              );
            })}
          </div>

          <div className="space-y-0.5">
            <div className="px-2 pb-1 text-[10px] font-medium uppercase tracking-wider text-fg-dim">Status Filters</div>
            {[
              { id: "all", label: "All", dot: "bg-fg-muted", count: summary.total_runs },
              { id: "failed", label: "Failed", dot: "bg-status-red", count: summary.failed_count },
              { id: "retrying", label: "Retrying", dot: "bg-status-amber", count: summary.retrying_count },
              { id: "paused", label: "Paused", dot: "bg-status-amber", count: summary.paused_count },
              { id: "resumed", label: "Recovered", dot: "bg-status-blue", count: summary.recovered_count },
              { id: "completed", label: "Completed", dot: "bg-status-green", count: summary.completed_count },
            ].map((f) => {
              const active = tab === "runs" && statusFilter === f.id;
              return (
                <button
                  key={f.id}
                  type="button"
                  onClick={() => {
                    setTab("runs");
                    setStatusFilter(f.id);
                  }}
                  className={`w-full h-7 px-2 rounded-[5px] flex items-center justify-between text-[12px] transition-colors ${
                    active ? "bg-elevated text-fg font-medium" : "text-fg-muted hover:bg-hover hover:text-fg-secondary"
                  }`}
                >
                  <span className="inline-flex items-center gap-2">
                    <span className={`w-1.5 h-1.5 rounded-full ${f.dot}`} />
                    {f.label}
                  </span>
                  <span className="text-[11px] font-mono text-fg-dim tabular-nums">{f.count}</span>
                </button>
              );
            })}
          </div>

          <div className="space-y-0.5">
            <div className="px-2 pb-1 text-[10px] font-medium uppercase tracking-wider text-fg-dim">Developers</div>
            {devItems.map((item) => {
              const Icon = item.icon;
              const active = tab === item.id;
              return (
                <button
                  key={item.id}
                  type="button"
                  onClick={() => setTab(item.id)}
                  className={`w-full h-8 px-2 rounded-[5px] flex items-center gap-2 text-[13px] transition-colors ${
                    active ? "bg-elevated text-fg font-medium" : "text-fg-muted hover:bg-hover hover:text-fg-secondary"
                  }`}
                >
                  <Icon className="w-3.5 h-3.5" />
                  {item.label}
                </button>
              );
            })}
          </div>
        </div>

        <div className="px-3.5 py-2.5 border-t border-line space-y-1.5">
          <div className="flex items-center justify-between text-[11px] text-fg-muted">
            <span className="inline-flex items-center gap-1.5">
              <span
                className={`w-1.5 h-1.5 rounded-full ${
                  online === true ? "bg-status-green dot-pulse" : online === false ? "bg-status-red" : "bg-status-amber"
                }`}
              />
              {online === true ? "Engine online" : online === false ? "Offline" : "Connecting"}
            </span>
            <span className="font-mono text-[9px] uppercase text-fg-dim">{storageDriver}</span>
          </div>
          <div className="flex items-center gap-2 text-[10px] font-mono text-fg-dim">
            <kbd className="px-1 py-[1px] rounded border border-line bg-elevated">J/K</kbd> nav
            <kbd className="px-1 py-[1px] rounded border border-line bg-elevated">Esc</kbd> close
          </div>
        </div>
      </aside>

      {/* Main Content Shell */}
      <div className="flex-1 min-w-0 flex flex-col">
        <header className="sticky top-0 z-20 h-12 px-4 sm:px-5 bg-bg/90 backdrop-blur border-b border-line flex items-center justify-between gap-3">
          <div className="flex items-center gap-3 min-w-0">
            <div className="md:hidden">
              <BrandIcon />
            </div>
            <h1 className="text-[14px] font-semibold tracking-tight text-fg whitespace-nowrap">{titles[tab]}</h1>
            {tab === "runs" && <span className="text-[12px] font-mono text-fg-dim tabular-nums">{visibleRuns.length}</span>}
          </div>

          <div className="flex items-center gap-2 shrink-0">
            {tab === "runs" && (
              <div className="hidden sm:block relative">
                <select
                  value={simMode}
                  onChange={(e) => setSimMode(e.target.value as "timeout_502" | "rate_limit_429" | "permanent_400" | "clean_pass")}
                  className="h-7 pl-2.5 pr-7 rounded-[5px] bg-[#101113] border border-[#2C3037] text-[12px] text-[#B4B8BF] focus:outline-none focus:border-[#727883]"
                >
                  <option value="timeout_502">Simulate: 502 Timeout (Step 4)</option>
                  <option value="rate_limit_429">Simulate: 429 Rate Limit</option>
                  <option value="permanent_400">Simulate: 401 Invalid Key</option>
                  <option value="clean_pass">Simulate: Clean 5-Step Run</option>
                </select>
                <ChevronDown className="pointer-events-none w-3.5 h-3.5 text-[#727883] absolute right-2 top-1/2 -translate-y-1/2" />
              </div>
            )}

            <button
              type="button"
              disabled={simRunning}
              onClick={handleSimulate}
              className="h-7 px-2.5 rounded-[5px] inline-flex items-center gap-1.5 text-[12px] font-medium btn-primary whitespace-nowrap"
            >
              <Play className="w-3 h-3" />
              {simRunning ? "Running..." : "Simulate run"}
            </button>

            <button
              type="button"
              onClick={() => {
                loadRuns();
                loadMeta();
              }}
              className="h-7 w-7 rounded-[5px] inline-flex items-center justify-center btn-ghost"
              title="Refresh"
            >
              <RefreshCw className="w-3.5 h-3.5" />
            </button>
          </div>
        </header>

        {/* Clean Mobile Sub-Nav Row */}
        <nav className="flex md:hidden items-center gap-1 px-4 py-1.5 border-b border-line bg-sidebar overflow-x-auto">
          {(["runs", "workers", "projects", "alerts", "sdk", "keys", "settings"] as const).map((id) => (
            <button
              key={id}
              type="button"
              onClick={() => setTab(id)}
              className={`px-2.5 py-1 rounded-[4px] text-[12px] capitalize whitespace-nowrap ${
                tab === id ? "bg-elevated text-fg font-medium" : "text-fg-muted"
              }`}
            >
              {id}
            </button>
          ))}
        </nav>

        <main className="flex-1 min-w-0 px-4 sm:px-5 py-4">
          {tab === "runs" && (
            <div className="space-y-4">
              {/* Quiet Overview Metric Strip */}
              <section className="grid grid-cols-2 sm:grid-cols-3 xl:grid-cols-6 gap-px bg-line rounded-md border border-line overflow-hidden">
                <RoiCell label="Success Rate" value={`${summary.success_rate_pct}%`} accent="green" />
                <RoiCell label="Recovered" value={String(summary.recovered_count)} accent="blue" />
                <RoiCell label="Failed" value={String(summary.failed_count)} accent={summary.failed_count > 0 ? "red" : undefined} />
                <RoiCell label="Avg Duration" value={formatMs(summary.avg_duration_ms)} />
                <RoiCell label="Retries" value={String(summary.total_retries)} />
                <RoiCell label="Est. Cost Saved" value={formatUsd(summary.saved_cost_usd)} accent="green" />
              </section>

              {/* Filter Toolbar */}
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex flex-wrap items-center gap-2 w-full sm:w-auto">
                  <div className="relative flex-1 sm:w-72">
                    <Search className="w-3.5 h-3.5 text-fg-dim absolute left-2.5 top-1/2 -translate-y-1/2" />
                    <input
                      type="text"
                      value={search}
                      onChange={(e) => setSearch(e.target.value)}
                      placeholder="Filter execution ID, workflow..."
                      className="w-full h-8 pl-8 pr-3 rounded-[5px] bg-panel border border-line text-[12px] text-fg placeholder:text-fg-dim focus:outline-none focus:border-line-strong"
                    />
                  </div>
                  {projects.length > 0 && (
                    <div className="relative">
                      <select
                        value={projectFilter}
                        onChange={(e) => setProjectFilter(e.target.value)}
                        className="h-8 pl-2.5 pr-7 rounded-[5px] bg-[#101113] border border-[#2C3037] text-[12px] text-[#B4B8BF] focus:outline-none"
                      >
                        <option value="all">All projects</option>
                        {projects.map((p) => (
                          <option key={p.id} value={p.id}>
                            {p.name}
                          </option>
                        ))}
                      </select>
                      <ChevronDown className="pointer-events-none w-3 h-3 text-[#727883] absolute right-2 top-1/2 -translate-y-1/2" />
                    </div>
                  )}
                </div>

                <div className="flex items-center gap-1 flex-wrap">
                  {(["all", "failed", "retrying", "paused", "resumed", "completed"] as const).map((f) => (
                    <button
                      key={f}
                      type="button"
                      onClick={() => setStatusFilter(f)}
                      className={`h-7 px-2.5 rounded-[5px] text-[12px] capitalize border transition-colors ${
                        statusFilter === f
                          ? "bg-elevated border-line-strong text-fg font-medium"
                          : "bg-transparent border-transparent text-fg-muted hover:text-fg-secondary hover:bg-hover"
                      }`}
                    >
                      {f === "resumed" ? "Recovered" : f}
                    </button>
                  ))}
                </div>
              </div>

              {/* Executions Table */}
              <div className="rounded-md border border-line bg-panel overflow-hidden">
                <div className="overflow-x-auto">
                  <table className="w-full text-left border-collapse">
                    <thead>
                      <tr className="border-b border-line bg-elevated/35 text-[11px] font-medium text-fg-dim">
                        <th className="py-2 px-3.5 w-[116px]">Status</th>
                        <th className="py-2 px-3 w-[150px]">Execution ID</th>
                        <th className="py-2 px-3">Workflow</th>
                        <th className="py-2 px-3">Failed / Resumed Step</th>
                        <th className="py-2 px-3 hidden lg:table-cell w-[72px] text-center">Steps</th>
                        <th className="py-2 px-3 text-right w-[90px]">Duration</th>
                        <th className="py-2 px-3 text-right w-[108px]">Est. Saved</th>
                        <th className="py-2 px-3.5 text-right w-[86px]">Started</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-line text-[13px]">
                      {loading && (
                        <tr>
                          <td colSpan={8} className="py-12 text-center text-[12px] text-fg-muted">Loading executions...</td>
                        </tr>
                      )}
                      {!loading && online === false && (
                        <tr>
                          <td colSpan={8} className="py-10 text-center space-y-1">
                            <div className="text-[13px] text-status-red font-medium">Cannot reach SaveState backend</div>
                            <div className="text-[12px] font-mono text-fg-dim">uvicorn app.main:app --port 8000</div>
                          </td>
                        </tr>
                      )}
                      {!loading && online !== false && visibleRuns.length === 0 && (
                        <tr>
                          <td colSpan={8} className="py-12 text-center text-[12px] text-fg-muted">No executions match this filter.</td>
                        </tr>
                      )}
                      {visibleRuns.map((run) => {
                        const st = runDisplayStatus(run);
                        const stepInfo = getRelevantStep(run);
                        const active = drawerRunId === run.id;
                        return (
                          <tr
                            key={run.id}
                            onClick={() => setDrawerRunId(run.id)}
                            className={`cursor-pointer transition-colors ${active ? "bg-[#171A20]" : "hover:bg-hover/70"}`}
                          >
                            <td className="py-2.5 px-3.5 whitespace-nowrap">
                              <span className="inline-flex items-center gap-2 text-[12px] text-fg-secondary">
                                <span className={`w-2 h-2 rounded-full shrink-0 ${st.dot}`} />
                                {st.label}
                              </span>
                            </td>
                            <td className="py-2.5 px-3 font-mono text-[12px] text-fg-muted whitespace-nowrap">{run.id}</td>
                            <td className="py-2.5 px-3 font-medium text-fg whitespace-nowrap">
                              {run.name}
                              <span className="ml-2 text-[10px] font-mono text-fg-dim">{run.workflow_version || "v1"}</span>
                            </td>
                            <td className="py-2.5 px-3 font-mono text-[12px] whitespace-nowrap">
                              {stepInfo.isError ? (
                                <span className="text-status-red">{stepInfo.label}</span>
                              ) : stepInfo.isResumed ? (
                                <span className="text-status-blue">{stepInfo.label}</span>
                              ) : (
                                <span className="text-fg-dim">{stepInfo.label}</span>
                              )}
                            </td>
                            <td className="py-2.5 px-3 hidden lg:table-cell text-center font-mono text-[12px] text-fg-muted tabular-nums">
                              {run.steps.length}
                            </td>
                            <td className="py-2.5 px-3 text-right font-mono text-[12px] text-fg-muted tabular-nums whitespace-nowrap">
                              {formatMs(run.duration_ms)}
                            </td>
                            <td className="py-2.5 px-3 text-right font-mono text-[12px] tabular-nums whitespace-nowrap">
                              {run.saved_cost_usd > 0 ? (
                                <span className="text-status-green">{formatUsd(run.saved_cost_usd)}</span>
                              ) : (
                                <span className="text-fg-dim">—</span>
                              )}
                            </td>
                            <td className="py-2.5 px-3.5 text-right font-mono text-[12px] text-fg-dim tabular-nums whitespace-nowrap">
                              {formatRelative(run.started_at)}
                            </td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
              </div>
            </div>
          )}

          {tab === "projects" && (
            <ProjectsView
              projects={projects}
              onCreateProject={async (name) => {
                await api.createProject(name);
                await loadMeta();
                showToast(`Created project "${name}"`);
              }}
            />
          )}

          {tab === "workers" && (
            <WorkersView
              workers={workers}
              jobs={jobs}
              onRefresh={loadMeta}
              onReclaimLeases={async () => {
                const res = await api.reclaimLeases();
                await Promise.all([loadMeta(), loadRuns()]);
                showToast(`Reclaimed ${res.jobs_reclaimed} job(s), ${res.steps_reclaimed} step lease(s)`);
              }}
            />
          )}

          {tab === "sdk" && <SdkView />}

          {tab === "keys" && (
            <KeysView
              apiKeys={apiKeys}
              onCreate={async (name) => {
                const created = await api.createKey(name);
                await loadMeta();
                showToast(`Created key "${name}"`);
                return created;
              }}
              onRotate={async (id) => {
                const rotated = await api.rotateKey(id);
                await loadMeta();
                showToast("Key rotated — copy new secret now");
                return rotated;
              }}
              onRevoke={async (id) => {
                await api.revokeKey(id);
                await loadMeta();
                showToast("API key revoked");
              }}
            />
          )}

          {tab === "alerts" && (
            <AlertsView
              webhooks={webhooks}
              alerts={alerts}
              onCreate={async (payload) => {
                await api.createWebhook(payload);
                await loadMeta();
                showToast(`Added ${payload.provider} webhook`);
              }}
              onToggle={async (id, enabled) => {
                await api.toggleWebhook(id, enabled);
                await loadMeta();
                showToast(enabled ? "Webhook enabled" : "Webhook paused");
              }}
              onDelete={async (id) => {
                await api.deleteWebhook(id);
                await loadMeta();
                showToast("Webhook deleted");
              }}
              onTest={async (id) => {
                const res = await api.testWebhook(id);
                await loadMeta();
                showToast(
                  res.delivery.delivered ? `Ping delivered (HTTP ${res.delivery.status_code ?? 200})` : `Ping failed: ${res.delivery.response_excerpt}`,
                  res.delivery.delivered ? "ok" : "err"
                );
              }}
            />
          )}

          {tab === "settings" && (
            <SettingsView
              auth={auth}
              usage={usage}
              plans={plans}
              auditLogs={auditLogs}
              storageDriver={storageDriver}
              onLogin={async (email, password) => {
                const res = await api.login(email, password);
                setStoredToken(res.access_token);
                await Promise.all([loadMeta(), loadRuns()]);
                showToast(`Signed in as ${res.user.email}`);
              }}
              onRegister={async (payload) => {
                const res = await api.register(payload);
                setStoredToken(res.access_token);
                await Promise.all([loadMeta(), loadRuns()]);
                showToast(`Created workspace for ${res.user.email}`);
              }}
              onLogout={() => {
                setStoredToken(null);
                loadMeta();
                loadRuns();
                showToast("Signed out");
              }}
            />
          )}
        </main>
      </div>

      {drawerRun && (
        <>
          <div onClick={() => setDrawerRunId(null)} className="fixed inset-0 z-30 bg-black/45" aria-hidden="true" />
          <RunDrawer
            run={drawerRun}
            onClose={() => setDrawerRunId(null)}
            onReplay={handleReplay}
            onPause={async (id) => {
              await api.pauseRun(id);
              await loadRuns();
              showToast(`Paused ${id}`);
            }}
            onCancel={async (id) => {
              await api.cancelRun(id);
              await Promise.all([loadRuns(), loadMeta()]);
              showToast(`Cancelled ${id}`);
            }}
            onDelete={async (id) => {
              await api.deleteRun(id);
              setDrawerRunId(null);
              await loadRuns();
              showToast(`Deleted ${id}`);
            }}
            replaying={replaying}
          />
        </>
      )}

      {toast && (
        <div
          className={`fixed bottom-4 left-1/2 -translate-x-1/2 z-50 px-3.5 py-2 rounded-md border text-[12px] font-medium ${
            toast.kind === "err" ? "bg-[#1A0D0E] border-status-red/40 text-status-red" : "bg-elevated border-line-strong text-fg"
          }`}
        >
          {toast.text}
        </div>
      )}
    </div>
  );
}

function RoiCell({ label, value, accent }: { label: string; value: string; accent?: "green" | "blue" | "red" }) {
  const color =
    accent === "green" ? "text-status-green" : accent === "blue" ? "text-status-blue" : accent === "red" ? "text-status-red" : "text-fg";
  return (
    <div className="bg-panel px-4 py-2.5 flex items-baseline justify-between gap-2 min-w-0">
      <span className="text-[11px] text-fg-muted whitespace-nowrap truncate">{label}</span>
      <span className={`font-mono text-[14px] font-semibold tabular-nums shrink-0 ${color}`}>{value}</span>
    </div>
  );
}
