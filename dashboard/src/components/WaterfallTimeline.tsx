import { useMemo } from "react";
import { RotateCcw, Zap } from "lucide-react";
import type { StepRecord } from "../types";
import { formatMs, formatUsd, stepMeta } from "../utils";

interface WaterfallTimelineProps {
  steps: StepRecord[];
  resumedFromStep: string | null;
  selectedStepName: string | null;
  onSelectStep: (stepName: string) => void;
}

interface LaneLayout {
  step: StepRecord;
  startPct: number;
  execWidthPct: number;
  backoffPct: number;
  backoffLabel: string | null;
  isResumedStart: boolean;
}

export function WaterfallTimeline({
  steps,
  resumedFromStep,
  selectedStepName,
  onSelectStep,
}: WaterfallTimelineProps) {
  const { lanes, totalVisualMs } = useMemo(() => {
    // Visual timeline uses real execution ms plus compressed representation of retry backoff gaps
    // so both sub-second steps and 5s/30s/120s backoff waits remain clearly legible side-by-side.
    const visualDurs = steps.map((s) => {
      const execMs = s.status === "cached" ? 420 : s.status === "pending" ? 0 : Math.max(s.duration_ms || 0, 220);
      const backoffMs = s.retry_schedule.length > 0 ? Math.min(3400, s.retry_schedule.length * 1000) : 0;
      return { execMs, backoffMs };
    });

    const total = Math.max(
      visualDurs.reduce((acc, d) => acc + d.execMs + d.backoffMs, 0),
      1200
    );

    let cursor = 0;
    const computed: LaneLayout[] = steps.map((step, i) => {
      const { execMs, backoffMs } = visualDurs[i];
      const startPct = (cursor / total) * 100;
      const backoffPct = (backoffMs / total) * 100;
      const execWidthPct = execMs > 0 ? Math.max(3.5, (execMs / total) * 100) : 0;
      cursor += execMs + backoffMs;

      const backoffLabel =
        step.retry_schedule.length > 0
          ? step.retry_schedule.map((sec) => `${Math.round(sec)}s`).join(" → ")
          : null;

      return {
        step,
        startPct,
        execWidthPct: Math.min(execWidthPct, 100 - startPct - backoffPct),
        backoffPct: Math.min(backoffPct, 100 - startPct),
        backoffLabel,
        isResumedStart: resumedFromStep === step.step_name,
      };
    });

    const rawTotal = steps.reduce((acc, s) => acc + (s.duration_ms || 0), 0);
    return { lanes: computed, totalVisualMs: Math.max(rawTotal, 1000) };
  }, [steps, resumedFromStep]);

  const ticks = [0, 0.25, 0.5, 0.75, 1];

  return (
    <div className="border border-line bg-panel rounded-md overflow-hidden">
      {/* Header + Legend */}
      <div className="px-3.5 py-2 border-b border-line bg-elevated/60 flex flex-wrap items-center justify-between gap-2">
        <span className="text-[11px] font-medium text-fg-secondary tracking-tight">
          Execution Waterfall
        </span>
        <div className="flex flex-wrap items-center gap-3 text-[11px] text-fg-muted">
          <span className="inline-flex items-center gap-1.5">
            <span className="w-2.5 h-2 rounded-[2px] wf-cached inline-block" /> Cached
          </span>
          <span className="inline-flex items-center gap-1.5">
            <span className="w-2.5 h-2 rounded-[2px] wf-succeeded inline-block" /> Succeeded
          </span>
          <span className="inline-flex items-center gap-1.5">
            <span className="w-2.5 h-2 rounded-[2px] wf-backoff inline-block" /> Backoff
          </span>
          <span className="inline-flex items-center gap-1.5">
            <span className="w-2.5 h-2 rounded-[2px] wf-failed inline-block" /> Failed
          </span>
          <span className="inline-flex items-center gap-1.5">
            <span className="w-2 h-2 rounded-full bg-status-blue inline-block" /> Resumed
          </span>
        </div>
      </div>

      {/* Time Ruler */}
      <div className="grid grid-cols-[190px_1fr_64px] border-b border-line bg-bg/50 px-3.5 py-1.5 text-[10px] font-mono text-fg-dim tabular-nums">
        <span>STEP</span>
        <div className="relative h-3.5">
          {ticks.map((t) => (
            <span
              key={t}
              style={{ left: `${t * 100}%` }}
              className={`absolute top-0 whitespace-nowrap ${
                t === 1 ? "-translate-x-full" : t > 0 ? "-translate-x-1/2" : ""
              }`}
            >
              {formatMs(totalVisualMs * t)}
            </span>
          ))}
        </div>
        <span className="text-right">TIME</span>
      </div>

      {/* Waterfall Lanes */}
      <div className="divide-y divide-line/70">
        {lanes.map(({ step, startPct, execWidthPct, backoffPct, backoffLabel, isResumedStart }) => {
          const meta = stepMeta(step.status);
          const selected = selectedStepName === step.step_name;

          let barCls = "bg-line/70 border border-line-strong";
          if (step.status === "cached") barCls = "wf-cached";
          else if (step.status === "succeeded") barCls = "wf-succeeded";
          else if (step.status === "failed") barCls = "wf-failed";
          else if (step.status === "retrying") barCls = "wf-backoff";
          else if (step.status === "running") barCls = "wf-running dot-pulse";

          return (
            <button
              key={step.step_name}
              type="button"
              onClick={() => onSelectStep(step.step_name)}
              className={`w-full text-left grid grid-cols-[190px_1fr_64px] items-center gap-0 px-3.5 py-2 transition-colors ${
                selected ? "bg-[#171A1F]" : "hover:bg-hover/70"
              }`}
            >
              {/* Step Label Column */}
              <div className="flex items-center gap-2 min-w-0 pr-3">
                <span className={`w-1.5 h-1.5 rounded-full shrink-0 ${meta.dot}`} />
                <span className="font-mono text-[10px] text-fg-dim shrink-0 tabular-nums">
                  0{step.step_index + 1}
                </span>
                <span
                  className={`text-[12px] truncate ${
                    selected ? "text-fg font-medium" : "text-fg-secondary"
                  }`}
                >
                  {step.step_name}
                </span>
                {step.is_llm_step && (
                  <Zap
                    className="w-3 h-3 text-fg-muted shrink-0"
                    aria-label={`LLM step (${formatUsd(step.estimated_cost_usd)})`}
                  />
                )}
              </div>

              {/* Horizontal Time Track */}
              <div className="relative h-6 flex items-center">
                {/* Subtle vertical ruler gridlines */}
                {[0.25, 0.5, 0.75].map((g) => (
                  <div
                    key={g}
                    style={{ left: `${g * 100}%` }}
                    className="absolute top-0 bottom-0 w-px bg-line/60 pointer-events-none"
                  />
                ))}

                {/* Resumed marker */}
                {isResumedStart && (
                  <div
                    style={{ left: `${Math.max(0, startPct)}%` }}
                    className="absolute top-0 bottom-0 w-[2px] bg-status-blue z-10"
                    title="Resumed from this step"
                  />
                )}

                {step.status === "pending" ? (
                  <span className="ml-2 text-[10px] font-mono text-fg-dim">pending</span>
                ) : (
                  <div
                    style={{ left: `${Math.min(startPct, 96)}%` }}
                    className="absolute h-[18px] flex items-center gap-0.5 right-0 pointer-events-none"
                  >
                    {/* Retry backoff wait gap (dashed amber) */}
                    {backoffPct > 0 && step.status !== "cached" && (
                      <div
                        style={{ width: `${Math.max(backoffPct, 18)}%` }}
                        className="h-full rounded-[3px] wf-backoff flex items-center justify-center px-1.5 overflow-hidden shrink-0"
                        title={`Retry backoff: ${backoffLabel}`}
                      >
                        <span className="font-mono text-[9px] text-status-amber whitespace-nowrap">
                          {backoffLabel}
                        </span>
                      </div>
                    )}

                    {/* Execution / Cache Hit bar */}
                    {execWidthPct > 0 && (
                      <div
                        style={{ width: `${Math.max(execWidthPct, step.status === "cached" ? 9 : 4.5)}%` }}
                        className={`h-full rounded-[3px] flex items-center justify-center px-1.5 overflow-hidden shrink-0 ${barCls}`}
                      >
                        {step.status === "cached" && (
                          <span className="font-mono text-[9px] text-status-green whitespace-nowrap">
                            skip
                          </span>
                        )}
                        {isResumedStart && step.status !== "cached" && (
                          <RotateCcw className="w-2.5 h-2.5 text-status-blue mr-1 shrink-0" />
                        )}
                        {step.status === "failed" && step.is_permanent_error && (
                          <span className="font-mono text-[9px] text-status-red whitespace-nowrap">
                            halt
                          </span>
                        )}
                      </div>
                    )}
                  </div>
                )}
              </div>

              {/* Duration / Savings Readout */}
              <div className="text-right font-mono text-[11px] tabular-nums pl-2">
                {step.status === "cached" ? (
                  <span className="text-status-green">0ms</span>
                ) : step.duration_ms > 0 ? (
                  <span className={step.status === "failed" ? "text-status-red" : "text-fg-muted"}>
                    {formatMs(step.duration_ms)}
                  </span>
                ) : (
                  <span className="text-fg-dim">—</span>
                )}
              </div>
            </button>
          );
        })}
      </div>
    </div>
  );
}
