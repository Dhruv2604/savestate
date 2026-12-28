import { useState } from "react";
import { Check, Copy, Terminal } from "lucide-react";

const INSTALL_CMD = `pip install -e ./sdk`;

const API_URL =
  (import.meta.env.VITE_API_URL as string | undefined)?.replace(/\/$/, "") || "http://127.0.0.1:8000";

const PYTHON_SNIPPET = `from savestate import SavestateClient, SavestateWorker, current_idempotency_key, durable_step

client = SavestateClient(
    api_url="${API_URL}",
    api_key="sv_live_YOUR_KEY_HERE",
)

@durable_step(name="call_llm_summary", is_llm_step=True, estimated_cost_usd=0.085, llm_tokens=3420)
def call_llm_summary(customer: dict) -> dict:
    return openai_call(customer)  # Checkpointed! Skipped on replay.

@durable_step(name="charge_stripe_card", max_retries=3, execute_retries_inline=False)
def charge_stripe_card(customer: dict) -> dict:
    # At-least-once checkpoints: ALWAYS forward Savestate's deterministic key
    # to external side-effect APIs (Stripe, Resend, SQL unique constraints).
    return stripe.PaymentIntent.create(
        amount=customer["amount_cents"],
        currency="usd",
        idempotency_key=current_idempotency_key(),
    )

def ai_invoice_pipeline(customer_id: str) -> None:
    customer = pull_customer_data(customer_id)
    summary  = call_llm_summary(customer)
    invoice  = update_database(customer, summary)
    charge   = charge_stripe_card(customer)
    send_confirmation_email(customer, charge)

# Run directly:
with client.run("ai_invoice_pipeline", run_id="run_customer_42"):
    ai_invoice_pipeline("cus_Q9x7K2")

# Run a durable worker to execute queued replays & retries (even after process crashes):
worker = SavestateWorker(client, worker_id="billing-worker-1")
worker.register("ai_invoice_pipeline", ai_invoice_pipeline)
worker.run_forever()`;

const POSTGRES_SNIPPET = `-- Atomic multi-worker claim query (PostgreSQL SKIP LOCKED — backend/app/db.py)
WITH next_job AS (
    SELECT id FROM replay_jobs
    WHERE status = 'queued'
      AND run_after <= NOW()
      AND tenant_id = %s
    ORDER BY run_after ASC, created_at ASC
    LIMIT 1
    FOR UPDATE SKIP LOCKED
)
UPDATE replay_jobs
SET status = 'claimed', worker_id = %s, claimed_at = NOW()
FROM next_job
WHERE replay_jobs.id = next_job.id
RETURNING replay_jobs.*;`;

function CodeCard({ title, code }: { title: string; code: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <div className="rounded-md border border-line bg-panel overflow-hidden">
      <div className="px-4 py-2 border-b border-line bg-elevated/40 flex items-center justify-between">
        <span className="inline-flex items-center gap-1.5 text-[11px] font-medium text-fg-muted">
          <Terminal className="w-3.5 h-3.5" /> {title}
        </span>
        <button
          type="button"
          onClick={() => {
            navigator.clipboard?.writeText(code);
            setCopied(true);
            setTimeout(() => setCopied(false), 1200);
          }}
          className="h-6 px-2 rounded-[4px] inline-flex items-center gap-1 text-[11px] font-medium btn-ghost"
        >
          {copied ? <Check className="w-3 h-3 text-status-green" /> : <Copy className="w-3 h-3" />}
          {copied ? "Copied" : "Copy"}
        </button>
      </div>
      <pre className="p-4 bg-[#0A0B0C] text-[#D7DBE2] font-mono text-[12px] leading-relaxed overflow-x-auto">
        {code}
      </pre>
    </div>
  );
}

export function SdkView() {
  return (
    <div className="max-w-4xl space-y-5">
      <div className="rounded-md border border-line bg-panel p-5">
        <h2 className="text-[16px] font-semibold tracking-tight text-fg">
          Python SDK & Durable Worker
        </h2>
        <p className="mt-1 text-[13px] text-fg-muted max-w-2xl">
          Add at-least-once step checkpoints with{" "}
          <code className="font-mono text-[12px] text-fg-secondary bg-elevated px-1.5 py-0.5 rounded border border-line">
            @durable_step
          </code>
          , forward{" "}
          <code className="font-mono text-[12px] text-fg-secondary bg-elevated px-1.5 py-0.5 rounded border border-line">
            current_idempotency_key()
          </code>{" "}
          to external APIs, and run{" "}
          <code className="font-mono text-[12px] text-fg-secondary bg-elevated px-1.5 py-0.5 rounded border border-line">
            SavestateWorker
          </code>{" "}
          to execute queued replays and durable retries.
        </p>

        <div className="mt-4 grid grid-cols-1 md:grid-cols-3 gap-2.5">
          {[
            {
              title: "At-Least-Once Checkpoints",
              desc: "Outputs persist as JSON; crashes resume from the failed step without re-running prior LLM calls.",
            },
            {
              title: "External Idempotency Keys",
              desc: "Deterministic keys passed via current_idempotency_key() protect Stripe & email calls on crash-before-save.",
            },
            {
              title: "Durable Retry Queue",
              desc: "execute_retries_inline=False persists jobs to Postgres SKIP LOCKED so workers survive process crashes.",
            },
          ].map((c) => (
            <div key={c.title} className="p-3 rounded-md border border-line bg-bg">
              <div className="text-[12px] font-medium text-fg">{c.title}</div>
              <p className="mt-1 text-[12px] text-fg-muted leading-relaxed">{c.desc}</p>
            </div>
          ))}
        </div>
      </div>

      <CodeCard title="Install (zero external dependencies)" code={INSTALL_CMD} />
      <CodeCard title="Python / FastAPI + SavestateWorker" code={PYTHON_SNIPPET} />
      <CodeCard title="Production Postgres SKIP LOCKED claim query" code={POSTGRES_SNIPPET} />
    </div>
  );
}
