import { useState } from "react";
import { Check, Copy, Terminal } from "lucide-react";

const INSTALL_CMD = `pip install -e ./sdk`;

const PYTHON_SNIPPET = `from savestate import SavestateClient, durable_step

client = SavestateClient(
    api_url="http://127.0.0.1:8000",
    api_key="sv_live_YOUR_KEY_HERE",
)

@durable_step(name="call_llm_summary", is_llm_step=True, estimated_cost_usd=0.085, llm_tokens=3420)
def call_llm_summary(customer: dict) -> dict:
    return openai_call(customer)  # Saved! Skipped on replay.

@durable_step(name="charge_stripe_card", max_retries=3, backoff_schedule=(5.0, 30.0, 120.0))
def charge_stripe_card(customer: dict) -> dict:
    # Auto-retries on 429/502/504. Halts immediately on 400/401.
    # Unique (workflow_id, idempotency_key) prevents double-charging.
    return stripe_charge(customer)

with client.run("ai_invoice_pipeline", run_id="run_customer_42"):
    customer = pull_customer_data("cus_Q9x7K2")
    summary  = call_llm_summary(customer)
    invoice  = update_database(customer, summary)
    charge   = charge_stripe_card(customer)
    send_confirmation_email(customer, charge)`;

const POSTGRES_SNIPPET = `-- Zero-Redis retry queue worker query (backend/schema.sql)
SELECT *
FROM steps
WHERE status = 'retrying'
  AND next_retry_at <= NOW()
ORDER BY next_retry_at ASC
LIMIT 10
FOR UPDATE SKIP LOCKED;`;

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
          Python SDK Quickstart
        </h2>
        <p className="mt-1 text-[13px] text-fg-muted max-w-2xl">
          Add durable checkpoints to any plain Python or FastAPI script with{" "}
          <code className="font-mono text-[12px] text-fg-secondary bg-elevated px-1.5 py-0.5 rounded border border-line">
            @durable_step
          </code>
          . Zero worker daemons required on Day 1.
        </p>

        <div className="mt-4 grid grid-cols-1 md:grid-cols-3 gap-2.5">
          {[
            {
              title: "Step Checkpointing",
              desc: "Outputs persist as JSON so crashes resume from the exact failed step.",
            },
            {
              title: "Idempotency Keys",
              desc: "Unique (workflow_id, idempotency_key) prevents double-charges and duplicate emails.",
            },
            {
              title: "Smart Backoff",
              desc: "5s → 30s → 120s on 429/502/504. Instant halt on 400/401 permanent errors.",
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
      <CodeCard title="Python / FastAPI integration" code={PYTHON_SNIPPET} />
      <CodeCard title="Production Postgres queue (no Redis needed)" code={POSTGRES_SNIPPET} />
    </div>
  );
}
