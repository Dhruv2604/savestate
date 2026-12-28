import { useEffect, useState } from "react";
import {
  AlertTriangle,
  Ban,
  Check,
  ChevronDown,
  Copy,
  Database,
  Pause,
  Play,
  RotateCcw,
  Trash2,
  X,
  XCircle,
  Zap,
} from "lucide-react";
import { api } from "../api";
import type { ExecutionLogItem, StepRecord, WorkflowRun } from "../types";
import {
  formatMs,
  formatRelative,
  formatTokens,
  formatUsd,
  prettyJson,
  runDisplayStatus,
  stepMeta,
} from "../utils";
import { WaterfallTimeline } from "./WaterfallTimeline";

interface RunDrawerProps {
  run: WorkflowRun;
  onClose: () => void;
  onReplay: (runId: string, fromStep: string, outcome: "succeed" | "fail_502" | "fail_400") => Promise<void>;
  onPause: (runId: string) => Promise<void>;
  onCancel: (runId: string) => Promise<void>;
  onDelete: (runId: string) => Promise<void>;
  replaying: boolean;
}

type InspectorTab = "payload" | "trace" | "logs" | "meta";

function CopyBtn({ text, label = "Copy" }: { text: string; label?: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <button
      type="button"
      onClick={(e) => {
        e.stopPropagation();
        navigator.clipboard?.writeText(text);
        setCopied(true);
        setTimeout(() => setCopied(false), 1200);
      }}
      className="inline-flex items-center gap-1 px-2 py-0.5 rounded-[4px] text-[11px] font-medium btn-ghost"
    >
      {copied ? <Check className="w-3 h-3 text-status-green" /> : <Copy className="w-3 h-3" />}
      {copied ? "Copied" : label}
    </button>
  );
}

export function RunDrawer({ run, onClose, onReplay, onPause, onCancel, onDelete, replaying }: RunDrawerProps) {
  const [selectedStepName, setSelectedStepName] = useState<string | null>(null);
  const [inspectorTab, setInspectorTab] = useState<InspectorTab>("payload");
  const [replayOutcome, setReplayOutcome] = useState<"succeed" | "fail_502" | "fail_400">("succeed");
  const [logs, setLogs] = useState<ExecutionLogItem[]>([]);

  useEffect(() => {
    const target =
      run.steps.find((s) => s.status === "failed" || s.status === "retrying") ||
      run.steps.find((s) => s.step_name === run.resumed_from_step) ||
      run.steps[0];
    setSelectedStepName(target?.step_name ?? null);
    setInspectorTab(target?.error_trace ? "trace" : "payload");
  }, [run.id, run.steps.length]);

  useEffect(() => {
    if (inspectorTab === "logs") {
      api.getRunLogs(run.id).then((d) => setLogs(d.logs)).catch(() => setLogs([]));
    }
  }, [inspectorTab, run.id]);

  const selectedStep: StepRecord | undefined =
    run.steps.find((s) => s.step_name === selectedStepName) || run.steps[0];
  const status = runDisplayStatus(run);
  const actionableStep =
    run.steps.find((s) => s.status === "failed" || s.status === "retrying") ||
    selectedStep ||
    run.steps[0];

  return (
    <aside
      aria-label="Execution detail drawer"
      className="animate-drawer-in fixed inset-y-0 right-0 z-40 w-full max-w-[760px] bg-panel border-l border-line-strong flex flex-col"
    >
      {/* Top Bar */}
      <div className="px-5 py-3.5 border-b border-line flex items-center justify-between gap-3 bg-sidebar/80">
        <div className="flex items-center gap-2 min-w-0 flex-wrap">
          <span
            className={`inline-flex items-center gap-1.5 px-2 py-0.5 rounded-full border text-[11px] font-medium whitespace-nowrap ${status.badge}`}
          >
            <span className={`w-1.5 h-1.5 rounded-full ${status.dot}`} />
            {status.label}
          </span>
          <span className="font-mono text-[12px] text-fg-muted truncate">{run.id}</span>
          <span className="text-[10px] font-mono text-fg-secondary px-1.5 py-0.5 rounded border border-line bg-elevated">
            {run.workflow_version || "v1"}
          </span>
          <span className="hidden sm:inline text-[11px] text-fg-dim px-1.5 py-0.5 rounded border border-line bg-elevated">
            {run.trigger_source}
          </span>
        </div>

        <div className="flex items-center gap-1 shrink-0">
          {run.status !== "cancelled" && run.status !== "completed" && (
            <>
              <button
                type="button"
                onClick={() => onPause(run.id)}
                className="h-7 px-2 inline-flex items-center gap-1 rounded-[4px] text-[11px] btn-ghost"
                title="Pause execution"
              >
                <Pause className="w-3 h-3" /> Pause
              </button>
              <button
                type="button"
                onClick={() => onCancel(run.id)}
                className="h-7 px-2 inline-flex items-center gap-1 rounded-[4px] text-[11px] btn-ghost hover:text-status-red"
                title="Cancel execution"
              >
                <Ban className="w-3 h-3" /> Cancel
              </button>
            </>
          )}
          <button
            type="button"
            onClick={() => onDelete(run.id)}
            className="h-7 w-7 inline-flex items-center justify-center rounded-[4px] text-fg-muted hover:text-status-red hover:bg-status-red-bg transition-colors"
            title="Delete execution"
          >
            <Trash2 className="w-3.5 h-3.5" />
          </button>
          <button
            type="button"
            onClick={onClose}
            className="h-7 w-7 inline-flex items-center justify-center rounded-[4px] text-fg-muted hover:text-fg hover:bg-hover transition-colors"
            title="Close (Esc)"
          >
            <X className="w-4 h-4" />
          </button>
        </div>
      </div>

      {/* Body */}
      <div className="flex-1 overflow-y-auto px-5 py-5 space-y-5">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="min-w-0">
            <h2 className="text-[18px] font-semibold tracking-tight text-fg">{run.name}</h2>
            <div className="mt-1 flex flex-wrap items-center gap-x-3 gap-y-1 text-[12px] text-fg-muted tabular-nums">
              <span>Duration {formatMs(run.duration_ms)}</span>
              <span className="text-fg-dim">·</span>
              <span>Started {formatRelative(run.started_at)}</span>
              <span className="text-fg-dim">·</span>
              <span>Replays: {run.replay_count}</span>
            </div>
          </div>

          <div className="flex items-center gap-2 shrink-0">
            <div className="relative">
              <select
                value={replayOutcome}
                onChange={(e) => setReplayOutcome(e.target.value as "succeed" | "fail_502" | "fail_400")}
                className="h-8 pl-2.5 pr-7 rounded-[5px] bg-[#15171A] border border-[#2C3037] text-[12px] text-[#B4B8BF] focus:outline-none focus:border-[#727883]"
              >
                <option value="succeed">Recover OK</option>
                <option value="fail_502">Simulate 502</option>
                <option value="fail_400">Halt 400</option>
              </select>
              <ChevronDown className="pointer-events-none w-3.5 h-3.5 text-[#727883] absolute right-2 top-1/2 -translate-y-1/2" />
            </div>

            {actionableStep && (
              <button
                type="button"
                disabled={replaying}
                onClick={() => onReplay(run.id, actionableStep.step_name, replayOutcome)}
                className="h-8 px-3 rounded-[5px] inline-flex items-center gap-1.5 text-[12px] font-medium btn-replay whitespace-nowrap"
              >
                <RotateCcw className={`w-3.5 h-3.5 ${replaying ? "animate-spin" : ""}`} />
                {replaying
                  ? "Working..."
                  : run.trigger_source === "live_simulator"
                  ? `Simulate Replay (Step ${actionableStep.step_index + 1})`
                  : `Queue Replay (Step ${actionableStep.step_index + 1})`}
              </button>
            )}
          </div>
        </div>

        {(run.saved_cost_usd > 0 || run.saved_llm_calls > 0 || run.resumed_from_step) && (
          <div className="px-3.5 py-2.5 rounded-md border border-status-blue/25 bg-status-blue-bg/60 flex flex-wrap items-center justify-between gap-2 text-[12px]">
            <span className="text-fg-secondary">
              Resumed at{" "}
              <span className="font-mono text-status-blue">{run.resumed_from_step || "checkpoint"}</span>
              {" — skipped "}
              <span className="text-fg font-medium tabular-nums">
                {run.saved_llm_calls} LLM {run.saved_llm_calls === 1 ? "call" : "calls"}
              </span>
              {" · est. saved "}
              <span className="text-status-green font-medium tabular-nums">
                {formatUsd(run.saved_cost_usd)}
              </span>
              {" ("}
              <span className="text-fg-muted tabular-nums">{formatTokens(run.saved_tokens)} tokens</span>
              {")"}
            </span>
            <span className="text-[11px] font-mono text-fg-secondary/80">
              at-least-once · forward idempotency_key
            </span>
          </div>
        )}

        <WaterfallTimeline
          steps={run.steps}
          resumedFromStep={run.resumed_from_step}
          selectedStepName={selectedStep?.step_name ?? null}
          onSelectStep={(name) => {
            setSelectedStepName(name);
            const target = run.steps.find((s) => s.step_name === name);
            if (target?.error_trace) setInspectorTab("trace");
            else setInspectorTab("payload");
          }}
        />

        {selectedStep && (
          <div className="border border-line bg-bg rounded-md overflow-hidden">
            <div className="px-4 py-3 border-b border-line bg-panel flex flex-wrap items-center justify-between gap-3">
              <div className="flex items-center gap-2.5 min-w-0">
                <span className={`w-2 h-2 rounded-full shrink-0 ${stepMeta(selectedStep.status).dot}`} />
                <span className="font-mono text-[11px] text-fg-dim">0{selectedStep.step_index + 1}</span>
                <span className="font-mono text-[13px] font-semibold text-fg truncate">
                  {selectedStep.step_name}
                </span>
                <span
                  className={`px-1.5 py-0.5 rounded-full border text-[10px] font-medium whitespace-nowrap ${
                    stepMeta(selectedStep.status).badge
                  }`}
                >
                  {stepMeta(selectedStep.status).label}
                </span>
                {selectedStep.is_llm_step && (
                  <span className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded border border-line-strong bg-elevated text-[10px] font-mono text-fg-muted">
                    <Zap className="w-2.5 h-2.5" /> est. {formatUsd(selectedStep.estimated_cost_usd)}
                  </span>
                )}
              </div>

              <button
                type="button"
                disabled={replaying}
                onClick={() => onReplay(run.id, selectedStep.step_name, replayOutcome)}
                className="h-7 px-2.5 rounded-[4px] inline-flex items-center gap-1.5 text-[11px] font-medium btn-ghost whitespace-nowrap"
              >
                <Play className="w-3 h-3" /> Replay from here
              </button>
            </div>

            <div className="px-4 pt-2 border-b border-line bg-panel/60 flex items-center gap-5 text-[12px]">
              {(
                [
                  { id: "payload", label: "Payload JSON" },
                  { id: "trace", label: selectedStep.error_trace ? "Error Trace" : "Retry Policy" },
                  { id: "logs", label: "Logs" },
                  { id: "meta", label: "Idempotency & Leases" },
                ] as const
              ).map((t) => (
                <button
                  key={t.id}
                  type="button"
                  onClick={() => setInspectorTab(t.id)}
                  className={`pb-2 border-b-[1.5px] transition-colors ${
                    inspectorTab === t.id
                      ? "border-fg text-fg font-medium"
                      : "border-transparent text-fg-muted hover:text-fg-secondary"
                  }`}
                >
                  {t.label}
                  {t.id === "trace" && selectedStep.error_trace && (
                    <span className="ml-1.5 inline-block w-1.5 h-1.5 rounded-full bg-status-red align-middle" />
                  )}
                </button>
              ))}
            </div>

            <div className="p-4">
              {inspectorTab === "payload" && (
                <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
                  <JsonPane title="Input (redacted)" data={selectedStep.input} />
                  <JsonPane
                    title={selectedStep.status === "cached" ? "Cached Output (reused)" : "Output (redacted)"}
                    data={selectedStep.output}
                    highlight={selectedStep.status === "cached" || selectedStep.status === "succeeded"}
                  />
                </div>
              )}

              {inspectorTab === "trace" && (
                <div className="space-y-3">
                  <div className="p-3 rounded-md border border-line bg-panel">
                    <div className="flex flex-wrap items-center justify-between gap-2 mb-2.5 text-[11px]">
                      <span className="font-medium text-fg-secondary">Exponential Backoff Schedule</span>
                      <span className="font-mono text-[10px] text-fg-muted">
                        {selectedStep.is_permanent_error
                          ? "Permanent error — halted immediately"
                          : selectedStep.status === "retrying"
                          ? "Retry scheduled durably"
                          : selectedStep.retry_schedule.length
                          ? `${selectedStep.retry_schedule.length} retry attempt(s) scheduled`
                          : "Default policy: 5s → 30s → 120s"}
                      </span>
                    </div>
                    <div className="flex flex-wrap items-center gap-2 font-mono text-[11px]">
                      {["5s", "30s", "120s"].map((delay, idx) => {
                        const used = selectedStep.retry_schedule.length > idx;
                        return (
                          <div key={delay} className="flex items-center gap-2">
                            <span
                              className={`px-2 py-1 rounded-[4px] border ${
                                selectedStep.is_permanent_error
                                  ? "border-line bg-elevated/40 text-fg-dim line-through"
                                  : used
                                  ? "border-status-amber/40 bg-status-amber-bg text-status-amber"
                                  : "border-line bg-elevated text-fg-muted"
                              }`}
                            >
                              Retry {idx + 1} · {delay}
                            </span>
                            {idx < 2 && <span className="text-fg-dim">→</span>}
                          </div>
                        );
                      })}
                    </div>
                  </div>

                  {selectedStep.error_trace ? (
                    <div className="rounded-md border border-status-red/30 bg-[#120B0C] overflow-hidden">
                      <div className="px-3 py-2 border-b border-status-red/20 flex items-center justify-between gap-2">
                        <span className="inline-flex items-center gap-1.5 font-mono text-[11px] text-status-red">
                          {selectedStep.is_permanent_error ? (
                            <XCircle className="w-3.5 h-3.5 shrink-0" />
                          ) : (
                            <AlertTriangle className="w-3.5 h-3.5 shrink-0" />
                          )}
                          {selectedStep.error_type || "Exception"}
                        </span>
                        <CopyBtn text={selectedStep.error_trace} label="Copy trace" />
                      </div>
                      <pre className="p-3.5 font-mono text-[11.5px] leading-relaxed text-[#F5D6D7] overflow-x-auto whitespace-pre-wrap">
                        {selectedStep.error_trace}
                      </pre>
                    </div>
                  ) : (
                    <div className="p-4 rounded-md border border-line bg-panel text-[12px] text-fg-muted">
                      No errors recorded for this step.
                    </div>
                  )}
                </div>
              )}

              {inspectorTab === "logs" && (
                <div className="rounded-md border border-line bg-[#0A0B0C] divide-y divide-line/60 max-h-64 overflow-y-auto font-mono text-[11.5px]">
                  {logs.map((l) => (
                    <div key={l.id} className="px-3 py-2 flex items-start gap-3">
                      <span
                        className={`uppercase text-[9px] px-1.5 py-0.5 rounded shrink-0 ${
                          l.level === "error"
                            ? "bg-status-red-bg text-status-red"
                            : l.level === "warning"
                            ? "bg-status-amber-bg text-status-amber"
                            : "bg-elevated text-fg-muted"
                        }`}
                      >
                        {l.level}
                      </span>
                      <span className="text-fg-secondary flex-1">{l.message}</span>
                      <span className="text-fg-dim text-[10px] shrink-0">{formatRelative(l.created_at)}</span>
                    </div>
                  ))}
                  {!logs.length && (
                    <div className="p-6 text-center font-sans text-[12px] text-fg-muted">
                      No structured execution logs recorded yet for this run.
                    </div>
                  )}
                </div>
              )}

              {inspectorTab === "meta" && (
                <div className="space-y-3">
                  <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
                    <MetaItem
                      label="Idempotency Key"
                      value={selectedStep.idempotency_key}
                      copyable
                      icon={<Database className="w-3 h-3" />}
                    />
                    <MetaItem label="Workflow Version" value={run.workflow_version || "v1"} />
                    <MetaItem label="Cache Hits (Saved)" value={`${selectedStep.cache_hits}×`} />
                    <MetaItem label="Active Lease Owner" value={selectedStep.lease_owner || "none"} />
                    <MetaItem label="Attempts Used" value={`${selectedStep.attempt_count} / ${selectedStep.max_retries + 1}`} />
                    <MetaItem label="Duration" value={formatMs(selectedStep.duration_ms)} />
                  </div>
                  <div className="px-3 py-2 rounded-md border border-status-amber/25 bg-status-amber-bg text-[11px] text-fg-secondary leading-relaxed">
                    <strong className="text-status-amber font-medium">Execution semantics:</strong>{" "}
                    Steps are checkpointed <em>at-least-once</em>. Forward{" "}
                    <code className="font-mono text-fg">current_idempotency_key()</code> to Stripe, email, or SQL constraints for end-to-end deduplication on crash-before-save.
                  </div>
                </div>
              )}
            </div>
          </div>
        )}
      </div>
    </aside>
  );
}

function JsonPane({ title, data, highlight }: { title: string; data: unknown; highlight?: boolean }) {
  const formatted = prettyJson(data);
  return (
    <div className={`rounded-md border overflow-hidden ${highlight ? "border-status-green/25" : "border-line"}`}>
      <div className="px-3 py-1.5 bg-panel border-b border-line flex items-center justify-between">
        <span className="text-[11px] font-medium text-fg-muted">{title}</span>
        <CopyBtn text={formatted} />
      </div>
      <pre className="p-3 bg-[#0A0B0C] text-[#D7DBE2] font-mono text-[11.5px] leading-relaxed overflow-x-auto max-h-60">
        {formatted}
      </pre>
    </div>
  );
}

function MetaItem({ label, value, copyable, icon }: { label: string; value: string; copyable?: boolean; icon?: React.ReactNode }) {
  return (
    <div className="p-3 rounded-md border border-line bg-panel">
      <div className="flex items-center justify-between gap-2 mb-1">
        <span className="text-[11px] text-fg-muted inline-flex items-center gap-1.5">
          {icon}
          {label}
        </span>
        {copyable && <CopyBtn text={value} />}
      </div>
      <div className="font-mono text-[12px] text-fg break-all tabular-nums">{value}</div>
    </div>
  );
}
