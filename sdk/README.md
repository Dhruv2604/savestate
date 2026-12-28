# savestate-sdk

Lightweight durable execution for plain Python and FastAPI AI pipelines.

```python
from savestate import SavestateClient, durable_step

client = SavestateClient(api_url="http://localhost:8000", api_key="sv_live_...")

@durable_step(name="call_llm", is_llm_step=True, estimated_cost_usd=0.08, llm_tokens=2400)
def call_llm(customer: dict) -> dict:
    ...

with client.run("invoice_pipeline", run_id="run_customer_42"):
    customer = pull_customer(42)
    summary = call_llm(customer)       # Saved! Skipped on replay.
    db_row = update_db(summary)        # Saved! Skipped on replay.
    charge = charge_stripe(customer)   # Idempotent! Never double-charges.
    send_email(customer, charge)       # Idempotent! Never double-sends.
```
