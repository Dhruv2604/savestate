"""
OpenAI API Workflow Integration Example (works with any OpenAI client).

Protects expensive LLM calls from unnecessary re-execution when a downstream
database write, billing charge, or notification fails.

Usage:
    python examples/openai_workflow.py
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any, Callable

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "sdk"))

from savestate import SaveState, current_idempotency_key, durable_step


def build_openai_pipeline(
    client: SaveState,
    llm_call: Callable[[str], dict[str, Any]],
    charge_fn: Callable[[str, str], dict[str, Any]],
):
    @durable_step(name="fetch_customer", client=client)
    def fetch_customer(customer_id: str) -> dict[str, Any]:
        return {"id": customer_id, "tier": "pro", "email": "ops@acme.dev"}

    @durable_step(
        name="openai_summarize",
        client=client,
        is_llm_step=True,
        estimated_cost_usd=0.06,
        llm_tokens=2400,
    )
    def openai_summarize(customer: dict[str, Any]) -> dict[str, Any]:
        # Saved as a checkpoint: if a later step crashes, OpenAI is NOT called again.
        return llm_call(f"Summarize renewal notes for {customer['id']} ({customer['tier']})")

    @durable_step(name="charge_billing_api", client=client, max_retries=3)
    def charge_billing_api(customer: dict[str, Any], summary: dict[str, Any]) -> dict[str, Any]:
        # At-least-once checkpoints: ALWAYS pass Savestate's deterministic key to Stripe/billing.
        idem_key = current_idempotency_key() or f"fallback_{customer['id']}"
        return charge_fn(customer["id"], idem_key)

    def run(customer_id: str, execution_id: str) -> dict[str, Any]:
        with client.workflow("openai-renewal", execution_id=execution_id, version="v1"):
            cust = fetch_customer(customer_id)
            summary = openai_summarize(cust)
            charge = charge_billing_api(cust, summary)
            return {"customer": cust, "summary": summary, "charge": charge}

    return run


if __name__ == "__main__":
    ss = SaveState(local_db_path=str(Path(__file__).resolve().parent / "openai_demo.db"))

    def fake_openai(prompt: str) -> dict[str, Any]:
        if os.environ.get("OPENAI_API_KEY"):
            from openai import OpenAI  # type: ignore[import-not-found]
            oai = OpenAI()
            resp = oai.chat.completions.create(model="gpt-4o-mini", messages=[{"role": "user", "content": prompt}])
            return {"text": resp.choices[0].message.content, "tokens": getattr(resp.usage, "total_tokens", 0)}
        return {"text": f"[demo summary] {prompt}", "tokens": 2400}

    pipeline = build_openai_pipeline(
        ss,
        llm_call=fake_openai,
        charge_fn=lambda cid, key: {"customer_id": cid, "idempotency_key": key, "status": "charged"},
    )
    print(pipeline("cus_123", execution_id="exec_openai_demo_01"))
