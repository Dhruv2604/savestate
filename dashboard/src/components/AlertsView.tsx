import { useState } from "react";
import { CheckCircle2, ChevronDown, Plus, Send, Trash2, XCircle } from "lucide-react";
import type { AlertLogItem, WebhookItem } from "../types";
import { formatRelative } from "../utils";

interface AlertsViewProps {
  webhooks: WebhookItem[];
  alerts: AlertLogItem[];
  onCreate: (payload: {
    name: string;
    provider: "slack" | "discord" | "generic";
    url: string;
    events: string[];
  }) => Promise<void>;
  onToggle: (id: string, enabled: boolean) => Promise<void>;
  onDelete: (id: string) => Promise<void>;
  onTest: (id: string) => Promise<void>;
}

export function AlertsView({
  webhooks,
  alerts,
  onCreate,
  onToggle,
  onDelete,
  onTest,
}: AlertsViewProps) {
  const [name, setName] = useState("");
  const [provider, setProvider] = useState<"slack" | "discord" | "generic">("slack");
  const [url, setUrl] = useState("");
  const [saving, setSaving] = useState(false);
  const [testingId, setTestingId] = useState<string | null>(null);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!name.trim() || !url.trim()) return;
    setSaving(true);
    try {
      await onCreate({
        name: name.trim(),
        provider,
        url: url.trim(),
        events: ["workflow.failed", "step.permanent_error"],
      });
      setName("");
      setUrl("");
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="max-w-4xl space-y-5">
      <div className="rounded-md border border-line bg-panel p-5">
        <h2 className="text-[15px] font-semibold text-fg">Failure Alerts & Webhooks</h2>
        <p className="mt-1 text-[13px] text-fg-muted">
          Receive an instant Slack, Discord, or JSON webhook ping whenever a workflow exhausts retries or halts on a permanent error.
        </p>

        <form onSubmit={handleSubmit} className="mt-4 grid grid-cols-1 md:grid-cols-12 gap-2">
          <input
            type="text"
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder="Channel label (e.g. #ops-alerts)"
            className="md:col-span-3 h-9 px-3 rounded-[5px] bg-bg border border-line-strong text-[13px] text-fg placeholder:text-fg-dim focus:outline-none focus:border-fg-muted"
          />
          <div className="md:col-span-2 relative">
            <select
              value={provider}
              onChange={(e) => setProvider(e.target.value as "slack" | "discord" | "generic")}
              className="w-full h-9 pl-3 pr-8 appearance-none rounded-[5px] bg-[#08090A] border border-[#2C3037] text-[13px] text-[#F4F5F6] focus:outline-none focus:border-[#727883]"
            >
              <option value="slack">Slack</option>
              <option value="discord">Discord</option>
              <option value="generic">Generic</option>
            </select>
            <ChevronDown className="pointer-events-none w-3.5 h-3.5 text-[#727883] absolute right-2.5 top-1/2 -translate-y-1/2" />
          </div>
          <input
            type="url"
            value={url}
            onChange={(e) => setUrl(e.target.value)}
            placeholder="https://hooks.slack.com/services/DEMO/..."
            className="md:col-span-5 h-9 px-3 rounded-[5px] bg-bg border border-line-strong font-mono text-[12px] text-fg placeholder:text-fg-dim focus:outline-none focus:border-fg-muted"
          />
          <button
            type="submit"
            disabled={saving || !name.trim() || !url.trim()}
            className="md:col-span-2 h-9 px-3 rounded-[5px] inline-flex items-center justify-center gap-1.5 text-[12px] font-medium btn-primary whitespace-nowrap"
          >
            <Plus className="w-3.5 h-3.5" /> Add hook
          </button>
        </form>
      </div>

      {/* Channels */}
      <div className="rounded-md border border-line bg-panel overflow-hidden">
        <div className="px-4 py-2.5 border-b border-line bg-elevated/40 text-[11px] font-medium text-fg-muted">
          Configured Channels ({webhooks.length})
        </div>
        <div className="divide-y divide-line">
          {webhooks.map((wh) => (
            <div
              key={wh.id}
              className="px-4 py-3 flex flex-wrap items-center justify-between gap-3 hover:bg-hover/50 transition-colors"
            >
              <div className="min-w-0 flex-1">
                <div className="flex items-center gap-2 flex-wrap">
                  <span className="text-[13px] font-medium text-fg">{wh.name}</span>
                  <span className="text-[10px] font-mono uppercase px-1.5 py-0.5 rounded bg-elevated border border-line text-fg-muted">
                    {wh.provider}
                  </span>
                  <span
                    className={`inline-flex items-center gap-1.5 px-2 py-0.5 rounded-full border text-[10px] ${
                      wh.enabled
                        ? "border-status-green/30 bg-status-green-bg text-status-green"
                        : "border-line bg-elevated text-fg-dim"
                    }`}
                  >
                    <span
                      className={`w-1.5 h-1.5 rounded-full ${
                        wh.enabled ? "bg-status-green" : "bg-fg-dim"
                      }`}
                    />
                    {wh.enabled ? "Active" : "Paused"}
                  </span>
                </div>
                <div className="mt-0.5 font-mono text-[11px] text-fg-dim truncate max-w-xl">
                  {wh.url}
                </div>
              </div>

              <div className="flex items-center gap-1.5">
                <button
                  type="button"
                  disabled={testingId === wh.id}
                  onClick={async () => {
                    setTestingId(wh.id);
                    try {
                      await onTest(wh.id);
                    } finally {
                      setTestingId(null);
                    }
                  }}
                  className="h-7 px-2.5 rounded-[4px] inline-flex items-center gap-1.5 text-[11px] font-medium btn-ghost"
                >
                  <Send className="w-3 h-3" /> {testingId === wh.id ? "Sending..." : "Test ping"}
                </button>
                <button
                  type="button"
                  onClick={() => onToggle(wh.id, !wh.enabled)}
                  className="h-7 px-2.5 rounded-[4px] text-[11px] font-medium btn-ghost"
                >
                  {wh.enabled ? "Pause" : "Enable"}
                </button>
                <button
                  type="button"
                  onClick={() => onDelete(wh.id)}
                  className="h-7 w-7 inline-flex items-center justify-center rounded-[4px] text-fg-muted hover:text-status-red hover:bg-status-red-bg transition-colors"
                  title="Delete webhook"
                >
                  <Trash2 className="w-3.5 h-3.5" />
                </button>
              </div>
            </div>
          ))}
        </div>
      </div>

      {/* Delivery Ledger */}
      <div className="rounded-md border border-line bg-panel overflow-hidden">
        <div className="px-4 py-2.5 border-b border-line bg-elevated/40 text-[11px] font-medium text-fg-muted">
          Delivery Log ({alerts.length})
        </div>
        <div className="divide-y divide-line">
          {alerts.map((a) => (
            <div
              key={a.id}
              className="px-4 py-2.5 flex flex-wrap items-center justify-between gap-3 text-[12px]"
            >
              <div className="flex items-center gap-2.5 min-w-0 flex-1">
                {a.delivered ? (
                  <CheckCircle2 className="w-3.5 h-3.5 text-status-green shrink-0" />
                ) : (
                  <XCircle className="w-3.5 h-3.5 text-status-red shrink-0" />
                )}
                <div className="min-w-0">
                  <div className="flex items-center gap-2 flex-wrap font-mono text-[11px]">
                    <span className="text-fg font-medium">{a.event_type}</span>
                    <span className="text-fg-dim">{a.workflow_id || "—"}</span>
                    {a.step_name && <span className="text-fg-muted">· {a.step_name}</span>}
                  </div>
                  <div className="text-[11px] text-fg-dim truncate max-w-2xl">
                    {a.response_excerpt}
                  </div>
                </div>
              </div>
              <div className="flex items-center gap-3 shrink-0 font-mono text-[11px] tabular-nums">
                <span
                  className={`px-1.5 py-0.5 rounded border text-[10px] ${
                    a.delivered
                      ? "border-status-green/30 bg-status-green-bg text-status-green"
                      : "border-status-red/30 bg-status-red-bg text-status-red"
                  }`}
                >
                  {a.status_code ?? "ERR"}
                </span>
                <span className="text-fg-dim">{formatRelative(a.created_at)}</span>
              </div>
            </div>
          ))}
          {!alerts.length && (
            <div className="py-10 text-center text-[13px] text-fg-muted">
              No webhook deliveries yet. Trigger a failed run or click Test ping.
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
