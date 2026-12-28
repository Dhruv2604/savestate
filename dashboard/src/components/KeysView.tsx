import { useState } from "react";
import { Check, Copy, Plus, RefreshCw, ShieldOff } from "lucide-react";
import type { ApiKeyItem } from "../types";
import { formatRelative } from "../utils";

interface KeysViewProps {
  apiKeys: ApiKeyItem[];
  onCreate: (name: string) => Promise<ApiKeyItem>;
  onRotate: (id: string) => Promise<ApiKeyItem>;
  onRevoke: (id: string) => Promise<void>;
}

export function KeysView({ apiKeys, onCreate, onRotate, onRevoke }: KeysViewProps) {
  const [name, setName] = useState("");
  const [creating, setCreating] = useState(false);
  const [newlyCreated, setNewlyCreated] = useState<ApiKeyItem | null>(null);
  const [copied, setCopied] = useState(false);

  const handleCreate = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!name.trim()) return;
    setCreating(true);
    try {
      const created = await onCreate(name.trim());
      setNewlyCreated(created);
      setName("");
    } finally {
      setCreating(false);
    }
  };

  return (
    <div className="max-w-4xl space-y-5">
      <div className="rounded-md border border-line bg-panel p-5">
        <h2 className="text-[15px] font-semibold text-fg">API Keys</h2>
        <p className="mt-1 text-[13px] text-fg-muted">
          Authenticate Python or FastAPI workers via{" "}
          <code className="font-mono text-[12px] text-fg-secondary bg-elevated px-1.5 py-0.5 rounded border border-line">
            X-API-Key
          </code>
          . Secrets are SHA-256 hashed at rest.
        </p>

        <form onSubmit={handleCreate} className="mt-4 flex flex-wrap gap-2">
          <input
            type="text"
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder="Key label (e.g. prod-billing-worker)"
            className="flex-1 min-w-[220px] h-9 px-3 rounded-[5px] bg-bg border border-line-strong text-[13px] text-fg placeholder:text-fg-dim focus:outline-none focus:border-fg-muted"
          />
          <button
            type="submit"
            disabled={creating || !name.trim()}
            className="h-9 px-3.5 rounded-[5px] inline-flex items-center gap-1.5 text-[12px] font-medium btn-primary"
          >
            <Plus className="w-3.5 h-3.5" />
            {creating ? "Creating..." : "Create key"}
          </button>
        </form>

        {newlyCreated?.secret && (
          <div className="mt-4 p-3.5 rounded-md border border-status-green/30 bg-status-green-bg">
            <div className="text-[11px] font-medium text-status-green mb-2">
              Copy your new secret key now — it will not be shown again
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <code className="flex-1 min-w-[240px] px-3 py-1.5 rounded-[4px] bg-bg border border-line text-[12px] font-mono text-fg break-all">
                {newlyCreated.secret}
              </code>
              <button
                type="button"
                onClick={() => {
                  navigator.clipboard?.writeText(newlyCreated.secret || "");
                  setCopied(true);
                  setTimeout(() => setCopied(false), 1500);
                }}
                className="h-8 px-3 rounded-[4px] inline-flex items-center gap-1.5 text-[12px] font-medium btn-ghost"
              >
                {copied ? <Check className="w-3.5 h-3.5 text-status-green" /> : <Copy className="w-3.5 h-3.5" />}
                {copied ? "Copied" : "Copy"}
              </button>
            </div>
          </div>
        )}
      </div>

      <div className="rounded-md border border-line bg-panel overflow-hidden">
        <div className="px-4 py-2.5 border-b border-line bg-elevated/40 text-[11px] font-medium text-fg-muted">
          Active & Revoked Keys ({apiKeys.length})
        </div>
        <div className="overflow-x-auto">
          <table className="w-full text-left border-collapse">
            <thead>
              <tr className="border-b border-line text-[11px] font-medium text-fg-dim">
                <th className="py-2.5 px-4">Label</th>
                <th className="py-2.5 px-4">Prefix</th>
                <th className="py-2.5 px-4">Status</th>
                <th className="py-2.5 px-4">Last used</th>
                <th className="py-2.5 px-4">Created</th>
                <th className="py-2.5 px-4 text-right">Action</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-line text-[13px]">
              {apiKeys.map((k) => (
                <tr key={k.id} className="hover:bg-hover/60 transition-colors">
                  <td className="py-2.5 px-4 text-fg font-medium">{k.name}</td>
                  <td className="py-2.5 px-4 font-mono text-[12px] text-fg-muted">
                    {k.key_prefix}••••••••
                  </td>
                  <td className="py-2.5 px-4">
                    <span
                      className={`inline-flex items-center gap-1.5 px-2 py-0.5 rounded-full border text-[11px] ${
                        k.revoked
                          ? "border-line text-fg-dim bg-elevated line-through"
                          : "border-status-green/30 text-status-green bg-status-green-bg"
                      }`}
                    >
                      <span
                        className={`w-1.5 h-1.5 rounded-full ${
                          k.revoked ? "bg-fg-dim" : "bg-status-green"
                        }`}
                      />
                      {k.revoked ? "Revoked" : "Active"}
                    </span>
                  </td>
                  <td className="py-2.5 px-4 text-[12px] text-fg-muted tabular-nums">
                    {formatRelative(k.last_used_at)}
                  </td>
                  <td className="py-2.5 px-4 text-[12px] text-fg-muted tabular-nums">
                    {formatRelative(k.created_at)}
                  </td>
                  <td className="py-2.5 px-4 text-right whitespace-nowrap space-x-1.5">
                    {!k.revoked && (
                      <>
                        <button
                          type="button"
                          onClick={async () => {
                            const rotated = await onRotate(k.id);
                            setNewlyCreated(rotated);
                          }}
                          className="h-7 px-2.5 rounded-[4px] inline-flex items-center gap-1 text-[11px] font-medium btn-ghost"
                          title="Revoke old key and mint replacement"
                        >
                          <RefreshCw className="w-3 h-3" /> Rotate
                        </button>
                        <button
                          type="button"
                          onClick={() => onRevoke(k.id)}
                          className="h-7 px-2.5 rounded-[4px] inline-flex items-center gap-1 text-[11px] font-medium btn-ghost hover:text-status-red hover:border-status-red/40"
                        >
                          <ShieldOff className="w-3 h-3" /> Revoke
                        </button>
                      </>
                    )}
                  </td>
                </tr>
              ))}
              {!apiKeys.length && (
                <tr>
                  <td colSpan={6} className="py-10 text-center text-[13px] text-fg-muted">
                    No API keys yet. Create one above to connect your app.
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  );
}
