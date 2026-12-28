import { useState } from "react";
import { LogOut, ShieldCheck } from "lucide-react";
import type { AuditLogItem, AuthState, PlanItem, UsageInfo } from "../types";
import { formatBytes, formatRelative } from "../utils";

interface SettingsViewProps {
  auth: AuthState | null;
  usage: UsageInfo | null;
  plans: PlanItem[];
  auditLogs: AuditLogItem[];
  storageDriver: string;
  onLogin: (email: string, password: string) => Promise<void>;
  onRegister: (payload: { email: string; password: string; name: string; org_name: string }) => Promise<void>;
  onLogout: () => void;
}

export function SettingsView({
  auth,
  usage,
  plans,
  auditLogs,
  storageDriver,
  onLogin,
  onRegister,
  onLogout,
}: SettingsViewProps) {
  const [mode, setMode] = useState<"login" | "register">("login");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [name, setName] = useState("");
  const [orgName, setOrgName] = useState("");
  const [busy, setBusy] = useState(false);

  const pct = usage ? Math.min(100, Math.round((usage.executions / Math.max(1, usage.execution_limit)) * 100)) : 0;

  return (
    <div className="max-w-4xl space-y-5">
      {/* Account & Org Session */}
      <div className="rounded-md border border-line bg-panel p-5">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h2 className="text-[15px] font-semibold text-fg">Account & Organisation</h2>
            <p className="mt-1 text-[13px] text-fg-muted">
              Storage driver:{" "}
              <span className="font-mono text-fg-secondary">{storageDriver}</span> · Auth mode:{" "}
              <span className="font-mono text-fg-secondary">
                {auth?.authenticated ? `Signed in (${auth.role})` : "Workspace demo"}
              </span>
            </p>
          </div>
          {auth?.authenticated && (
            <button
              type="button"
              onClick={onLogout}
              className="h-8 px-3 rounded-[5px] inline-flex items-center gap-1.5 text-[12px] font-medium btn-ghost"
            >
              <LogOut className="w-3.5 h-3.5" /> Sign out
            </button>
          )}
        </div>

        {auth?.authenticated && auth.user ? (
          <div className="mt-4 p-3.5 rounded-md border border-line bg-bg grid grid-cols-1 sm:grid-cols-3 gap-3 text-[12px]">
            <div>
              <div className="text-fg-dim">User</div>
              <div className="text-fg font-medium mt-0.5">{auth.user.name}</div>
              <div className="font-mono text-[11px] text-fg-muted">{auth.user.email}</div>
            </div>
            <div>
              <div className="text-fg-dim">Organisation</div>
              <div className="text-fg font-medium mt-0.5">{auth.organization.name}</div>
              <div className="font-mono text-[11px] text-fg-muted">{auth.organization.id}</div>
            </div>
            <div>
              <div className="text-fg-dim">Role & Plan</div>
              <div className="text-fg font-medium mt-0.5 capitalize">{auth.role}</div>
              <div className="font-mono text-[11px] text-status-blue uppercase">{auth.organization.plan_id}</div>
            </div>
          </div>
        ) : (
          <form
            onSubmit={async (e) => {
              e.preventDefault();
              setBusy(true);
              try {
                if (mode === "login") await onLogin(email, password);
                else await onRegister({ email, password, name, org_name: orgName });
              } finally {
                setBusy(false);
              }
            }}
            className="mt-4 pt-4 border-t border-line space-y-3"
          >
            <div className="inline-flex rounded-[5px] border border-line bg-bg p-0.5 text-[12px]">
              <button
                type="button"
                onClick={() => setMode("login")}
                className={`px-3 py-1 rounded-[4px] ${mode === "login" ? "bg-elevated text-fg font-medium" : "text-fg-muted"}`}
              >
                Sign in
              </button>
              <button
                type="button"
                onClick={() => setMode("register")}
                className={`px-3 py-1 rounded-[4px] ${mode === "register" ? "bg-elevated text-fg font-medium" : "text-fg-muted"}`}
              >
                Create org account
              </button>
            </div>
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
              {mode === "register" && (
                <>
                  <input
                    required
                    value={name}
                    onChange={(e) => setName(e.target.value)}
                    placeholder="Full name"
                    className="h-9 px-3 rounded-[5px] bg-bg border border-line-strong text-[13px] text-fg placeholder:text-fg-dim focus:outline-none focus:border-fg-muted"
                  />
                  <input
                    value={orgName}
                    onChange={(e) => setOrgName(e.target.value)}
                    placeholder="Organisation name"
                    className="h-9 px-3 rounded-[5px] bg-bg border border-line-strong text-[13px] text-fg placeholder:text-fg-dim focus:outline-none focus:border-fg-muted"
                  />
                </>
              )}
              <input
                required
                type="email"
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                placeholder="you@company.com"
                className="h-9 px-3 rounded-[5px] bg-bg border border-line-strong text-[13px] text-fg placeholder:text-fg-dim focus:outline-none focus:border-fg-muted"
              />
              <input
                required
                type="password"
                minLength={8}
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                placeholder="Password (min 8 chars)"
                className="h-9 px-3 rounded-[5px] bg-bg border border-line-strong text-[13px] text-fg placeholder:text-fg-dim focus:outline-none focus:border-fg-muted"
              />
            </div>
            <button
              type="submit"
              disabled={busy}
              className="h-9 px-4 rounded-[5px] text-[12px] font-medium btn-primary"
            >
              {busy ? "Working..." : mode === "login" ? "Sign in" : "Create account & workspace"}
            </button>
          </form>
        )}
      </div>

      {/* Usage & Plan Quotas */}
      {usage && (
        <div className="rounded-md border border-line bg-panel p-5 space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <h3 className="text-[14px] font-semibold text-fg">Usage & Billing Foundation</h3>
              <p className="text-[12px] text-fg-muted">
                Period {usage.month} · Current tier:{" "}
                <span className="text-fg font-medium">{usage.plan.name}</span> (server-side quota enforced)
              </p>
            </div>
            <span className="font-mono text-[12px] text-fg-secondary tabular-nums">
              {usage.executions.toLocaleString()} / {usage.execution_limit.toLocaleString()} executions
            </span>
          </div>

          <div className="h-2 rounded-full bg-bg border border-line overflow-hidden">
            <div
              style={{ width: `${pct}%` }}
              className={`h-full transition-all ${pct > 90 ? "bg-status-red" : "bg-status-blue"}`}
            />
          </div>

          <div className="grid grid-cols-2 sm:grid-cols-4 gap-2.5 text-[12px]">
            <MetricMini label="Completed Steps" value={usage.steps_completed.toLocaleString()} />
            <MetricMini label="Failed Steps" value={usage.steps_failed.toLocaleString()} />
            <MetricMini label="Retry Attempts" value={usage.retries.toLocaleString()} />
            <MetricMini label="Checkpoint Storage" value={formatBytes(usage.storage_bytes)} />
          </div>

          <div className="grid grid-cols-1 md:grid-cols-3 gap-2.5 pt-2">
            {plans.map((p) => {
              const current = p.id === usage.plan.id;
              return (
                <div
                  key={p.id}
                  className={`rounded-md border p-3.5 ${
                    current ? "border-status-blue/50 bg-status-blue-bg/40" : "border-line bg-bg"
                  }`}
                >
                  <div className="flex items-center justify-between">
                    <span className="text-[13px] font-semibold text-fg">{p.name}</span>
                    <span className="font-mono text-[12px] text-fg-secondary">
                      ${p.price_monthly_usd}/mo
                    </span>
                  </div>
                  <p className="mt-1.5 text-[11.5px] text-fg-muted leading-relaxed">{p.description}</p>
                  <div className="mt-2.5 text-[11px] font-mono text-fg-dim">
                    {p.monthly_executions.toLocaleString()} exec/mo · {p.retention_days}d retention
                  </div>
                </div>
              );
            })}
          </div>
          <p className="text-[11px] text-fg-dim">
            Billing hooks are structured for Stripe / Razorpay integration. No charges are processed in this build.
          </p>
        </div>
      )}

      {/* Audit Logs */}
      <div className="rounded-md border border-line bg-panel overflow-hidden">
        <div className="px-4 py-2.5 border-b border-line bg-elevated/40 text-[11px] font-medium text-fg-muted flex items-center gap-1.5">
          <ShieldCheck className="w-3.5 h-3.5" /> Security Audit Log ({auditLogs.length})
        </div>
        <div className="divide-y divide-line">
          {auditLogs.map((a) => (
            <div key={a.id} className="px-4 py-2.5 flex flex-wrap items-center justify-between gap-2 text-[12px] font-mono">
              <div className="min-w-0">
                <span className="text-fg font-medium">{a.action}</span>
                {a.resource && <span className="text-fg-dim"> · {a.resource}</span>}
                {a.actor_email && <span className="text-fg-muted"> by {a.actor_email}</span>}
              </div>
              <span className="text-fg-dim text-[11px]">{formatRelative(a.created_at)}</span>
            </div>
          ))}
          {!auditLogs.length && (
            <div className="py-8 text-center text-[12px] text-fg-muted">No audit events recorded yet.</div>
          )}
        </div>
      </div>
    </div>
  );
}

function MetricMini({ label, value }: { label: string; value: string }) {
  return (
    <div className="rounded-md border border-line bg-bg px-3 py-2">
      <div className="text-[11px] text-fg-dim">{label}</div>
      <div className="font-mono text-[14px] font-semibold text-fg tabular-nums mt-0.5">{value}</div>
    </div>
  );
}
