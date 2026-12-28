import { useState } from "react";
import { FolderPlus, Server, RefreshCw } from "lucide-react";
import type { JobItem, ProjectItem, WorkerItem } from "../types";
import { formatRelative } from "../utils";

interface WorkersViewProps {
  workers: WorkerItem[];
  jobs: JobItem[];
  onReclaimLeases: () => Promise<void>;
  onRefresh: () => Promise<void>;
}

export function WorkersView({ workers, jobs, onReclaimLeases, onRefresh }: WorkersViewProps) {
  const [reclaiming, setReclaiming] = useState(false);

  return (
    <div className="max-w-5xl space-y-5">
      <div className="rounded-md border border-line bg-panel p-5 flex flex-wrap items-start justify-between gap-4">
        <div>
          <h2 className="text-[15px] font-semibold text-fg flex items-center gap-2">
            <Server className="w-4 h-4 text-fg-muted" /> Durable Workers & Task Queue
          </h2>
          <p className="mt-1 text-[13px] text-fg-muted max-w-2xl">
            Workers run on your infrastructure via <code className="font-mono text-[12px] text-fg-secondary bg-elevated px-1 py-0.5 rounded border border-line">SavestateWorker</code>, send heartbeats, hold step leases, and claim queued retries/replays atomically via PostgreSQL <code className="font-mono text-[12px] text-fg-secondary bg-elevated px-1 py-0.5 rounded border border-line">FOR UPDATE SKIP LOCKED</code>.
          </p>
        </div>
        <div className="flex items-center gap-2">
          <button
            type="button"
            disabled={reclaiming}
            onClick={async () => {
              setReclaiming(true);
              try {
                await onReclaimLeases();
              } finally {
                setReclaiming(false);
              }
            }}
            className="h-8 px-3 rounded-[5px] text-[12px] font-medium btn-ghost"
          >
            {reclaiming ? "Reclaiming..." : "Reclaim expired leases"}
          </button>
          <button
            type="button"
            onClick={onRefresh}
            className="h-8 w-8 rounded-[5px] inline-flex items-center justify-center btn-ghost"
            title="Refresh workers"
          >
            <RefreshCw className="w-3.5 h-3.5" />
          </button>
        </div>
      </div>

      {/* Registered Workers */}
      <div className="rounded-md border border-line bg-panel overflow-hidden">
        <div className="px-4 py-2.5 border-b border-line bg-elevated/40 text-[11px] font-medium text-fg-muted">
          Registered Workers ({workers.length})
        </div>
        <div className="divide-y divide-line">
          {workers.map((w) => (
            <div key={w.id} className="px-4 py-3 flex flex-wrap items-center justify-between gap-3 text-[13px]">
              <div className="min-w-0">
                <div className="flex items-center gap-2">
                  <span className="w-2 h-2 rounded-full bg-status-green dot-pulse" />
                  <span className="font-mono text-[12px] font-medium text-fg">{w.id}</span>
                  <span className="text-[11px] text-fg-dim">({w.hostname || "host"})</span>
                </div>
                <div className="mt-1 flex flex-wrap gap-1.5">
                  {w.workflow_names.map((name) => (
                    <span key={name} className="px-1.5 py-0.5 rounded bg-elevated border border-line font-mono text-[10px] text-fg-muted">
                      {name}
                    </span>
                  ))}
                </div>
              </div>
              <span className="font-mono text-[11px] text-fg-muted tabular-nums">
                Heartbeat {formatRelative(w.last_heartbeat_at)}
              </span>
            </div>
          ))}
          {!workers.length && (
            <div className="py-10 text-center text-[13px] text-fg-muted">
              No external workers connected yet. Run <code className="font-mono text-[12px] text-fg-secondary">SavestateWorker(client).run_forever()</code> to register a worker.
            </div>
          )}
        </div>
      </div>

      {/* Queued & Claimed Replay Jobs */}
      <div className="rounded-md border border-line bg-panel overflow-hidden">
        <div className="px-4 py-2.5 border-b border-line bg-elevated/40 text-[11px] font-medium text-fg-muted">
          Durable Job Queue ({jobs.length})
        </div>
        <div className="overflow-x-auto">
          <table className="w-full text-left border-collapse">
            <thead>
              <tr className="border-b border-line text-[11px] font-medium text-fg-dim">
                <th className="py-2 px-4">Job ID</th>
                <th className="py-2 px-4">Workflow / Execution</th>
                <th className="py-2 px-4">From Step</th>
                <th className="py-2 px-4">Status</th>
                <th className="py-2 px-4">Worker</th>
                <th className="py-2 px-4 text-right">Created</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-line text-[12px] font-mono">
              {jobs.map((j) => (
                <tr key={j.id} className="hover:bg-hover/50">
                  <td className="py-2.5 px-4 text-fg-muted">{j.id}</td>
                  <td className="py-2.5 px-4 text-fg">
                    {j.workflow_name} <span className="text-fg-dim">({j.workflow_id})</span>
                  </td>
                  <td className="py-2.5 px-4 text-status-blue">{j.from_step || "start"}</td>
                  <td className="py-2.5 px-4 text-fg-secondary">{j.status}</td>
                  <td className="py-2.5 px-4 text-fg-dim">{j.worker_id || "—"}</td>
                  <td className="py-2.5 px-4 text-right text-fg-dim">{formatRelative(j.created_at)}</td>
                </tr>
              ))}
              {!jobs.length && (
                <tr>
                  <td colSpan={6} className="py-10 text-center font-sans text-[13px] text-fg-muted">
                    Queue is empty. Durable retries and queued replays appear here.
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

interface ProjectsViewProps {
  projects: ProjectItem[];
  onCreateProject: (name: string) => Promise<void>;
}

export function ProjectsView({ projects, onCreateProject }: ProjectsViewProps) {
  const [name, setName] = useState("");
  const [creating, setCreating] = useState(false);

  return (
    <div className="max-w-4xl space-y-5">
      <div className="rounded-md border border-line bg-panel p-5">
        <h2 className="text-[15px] font-semibold text-fg">Projects</h2>
        <p className="mt-1 text-[13px] text-fg-muted">
          Organise workflows and project-scoped API keys across staging, production, and AI agent services.
        </p>
        <form
          onSubmit={async (e) => {
            e.preventDefault();
            if (!name.trim()) return;
            setCreating(true);
            try {
              await onCreateProject(name.trim());
              setName("");
            } finally {
              setCreating(false);
            }
          }}
          className="mt-4 flex flex-wrap gap-2"
        >
          <input
            type="text"
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder="Project name (e.g. rag-ingestion)"
            className="flex-1 min-w-[220px] h-9 px-3 rounded-[5px] bg-bg border border-line-strong text-[13px] text-fg placeholder:text-fg-dim focus:outline-none focus:border-fg-muted"
          />
          <button
            type="submit"
            disabled={creating || !name.trim()}
            className="h-9 px-3.5 rounded-[5px] inline-flex items-center gap-1.5 text-[12px] font-medium btn-primary"
          >
            <FolderPlus className="w-3.5 h-3.5" /> {creating ? "Creating..." : "Create project"}
          </button>
        </form>
      </div>

      <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
        {projects.map((p) => (
          <div key={p.id} className="rounded-md border border-line bg-panel p-4">
            <div className="text-[14px] font-semibold text-fg">{p.name}</div>
            <div className="mt-1 font-mono text-[11px] text-fg-dim">
              id: {p.id} · slug: {p.slug}
            </div>
            <div className="mt-2 text-[11px] text-fg-muted">Created {formatRelative(p.created_at)}</div>
          </div>
        ))}
      </div>
    </div>
  );
}
