"""
Savestate 5-Step AI Billing Pipeline Example.

Run #1: Crashes at Step 4 (simulated 502 Stripe timeout).
        Steps 1-3 are permanently saved in the database.
Run #2: Resumes instantly at Step 4!
        Steps 1-3 return cached JSON immediately (0 LLM tokens wasted).
        Customer is never double-charged or emailed twice.

Usage:
    # Local zero-infra SQLite mode:
    python examples/demo_pipeline.py

    # Or connect directly to your running FastAPI dashboard server:
    SAVESTATE_API_URL=http://127.0.0.1:8000 python examples/demo_pipeline.py
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "sdk"))

from savestate import SavestateClient, StepExhaustedError, TransientError, durable_step

API_URL = os.environ.get("SAVESTATE_API_URL")
client = SavestateClient(
    api_url=API_URL or None,
    api_key=os.environ.get("SAVESTATE_API_KEY"),
    local_db_path=str(Path(__file__).resolve().parent / "demo_checkpoints.db"),
    sleep_fn=lambda _: None,  # Instant backoff for the demo script
)

SIMULATE_STRIPE_OUTAGE = True


@durable_step(name="pull_customer_data", client=client)
def pull_customer_data(customer_id: str) -> dict:
    print(f"  [EXEC] Step 1: Pulling customer {customer_id} from CRM...")
    return {"customer_id": customer_id, "name": "Northstar Labs", "email": "maya@northstarlabs.io", "amount_cents": 48000}


@durable_step(
    name="call_llm_summary",
    client=client,
    is_llm_step=True,
    estimated_cost_usd=0.085,
    llm_tokens=3420,
)
def call_llm_summary(customer: dict) -> dict:
    print(f"  [EXEC] Step 2: Calling GPT-4o for {customer['name']} ($$$ tokens)...")
    return {"memo": f"Annual renewal for {customer['name']} — usage +28% MoM.", "tokens_used": 3420}


@durable_step(name="update_database", client=client)
def update_database(customer: dict, summary: dict) -> dict:
    print("  [EXEC] Step 3: Writing draft invoice to Postgres...")
    return {"invoice_id": "in_9014", "customer_id": customer["customer_id"], "memo": summary["memo"]}


@durable_step(name="charge_stripe_card", client=client, max_retries=2, backoff_schedule=(5.0, 30.0))
def charge_stripe_card(customer: dict, invoice: dict) -> dict:
    print(f"  [EXEC] Step 4: Charging ${customer['amount_cents'] / 100:.2f} via Stripe...")
    if SIMULATE_STRIPE_OUTAGE:
        raise TransientError("Stripe API Gateway Timeout (502 Bad Gateway)", status_code=502)
    return {"charge_id": "ch_8842OK", "amount_cents": customer["amount_cents"], "paid": True}


@durable_step(name="send_confirmation_email", client=client)
def send_confirmation_email(customer: dict, charge: dict) -> dict:
    print(f"  [EXEC] Step 5: Sending receipt email to {customer['email']}...")
    return {"message_id": "msg_7719", "to": customer["email"], "charge_id": charge["charge_id"]}


def run_job(run_id: str) -> None:
    with client.run("ai_invoice_pipeline", run_id=run_id, metadata={"env": "demo"}):
        customer = pull_customer_data("cus_Q9x7K2")
        summary = call_llm_summary(customer)
        invoice = update_database(customer, summary)
        charge = charge_stripe_card(customer, invoice)
        send_confirmation_email(customer, charge)


if __name__ == "__main__":
    run_id = "run_example_demo_01"

    print("\n=== ATTEMPT 1: Stripe API times out at Step 4 ===")
    try:
        run_job(run_id)
    except StepExhaustedError as exc:
        print(f"  [PAUSED] {exc}\n")

    print("=== ATTEMPT 2: API recovers — Savestate resumes at Step 4 ===")
    SIMULATE_STRIPE_OUTAGE = False
    run_job(run_id)
    print("\n[DONE] Steps 1-3 were skipped via saved checkpoints. Zero wasted LLM tokens, zero double-charges!\n")
