# SaveState : https://bill-detective-psi.vercel.app/

**Production-oriented durable execution and recovery for Python & AI pipelines.**

When a multi-step Python workflow fails (LLM rate limit, Stripe 502 timeout, worker crash), **SaveState** lets your application resume from the last successfully completed checkpoint—without unnecessarily re-running expensive LLM calls.

Developers run their own Python code on their own infrastructure. SaveState provides cloud checkpoint storage, versioned execution tracking, durable retry queues, worker leases & heartbeats, multi-tenant auth, alerts, and a Linear-style developer dashboard.

---

## Architecture

```mermaid
flowchart LR
    App["Customer Python App<br/>@durable_step + SaveState"] -->|"Checkpoints, Logs & Idempotency Keys"| API["FastAPI Engine<br/>Auth · RBAC · Rate Limit · Redaction"]
    Worker["Customer SavestateWorker<br/>Heartbeats & Leases"] -->|"POST /jobs/claim"| API
    API --> DB["PostgreSQL (prod) / SQLite (dev)<br/>FOR UPDATE SKIP LOCKED"]
    API --> Alerts["Slack / Discord Webhooks<br/>SSRF-Protected"]
    UI["React Dashboard<br/>Overview · Waterfall · Recovery · Settings"] -->|"Bearer JWT / API Key"| API
```

---

## 5-Minute Quick Start

### Option A: Zero-config local mode
```bash
pip install -e ./sdk
python3 examples/demo_pipeline.py
```

### Option B: Full stack with PostgreSQL (Docker Compose)
```bash
docker compose up --build
```
- **Dashboard:** `http://localhost:5173`
- **API & Swagger Docs:** `http://localhost:8000/docs`
- **PostgreSQL:** `localhost:5432` (auto-initialized from `backend/migrations/001_initial_v3.sql`)

---

## Python SDK Usage

```python
from savestate import SaveState, SavestateWorker, current_idempotency_key, durable_step

client = SaveState(api_url="http://localhost:8000", api_key="sv_live_YOUR_KEY")

@durable_step(name="extract_document")
def extract_document(file_path: str) -> dict:
    return {"file": file_path, "text": "..."}

@durable_step(name="analyse_document", is_llm_step=True, estimated_cost_usd=0.06, llm_tokens=2400)
def analyse_document(doc: dict) -> dict:
    return call_llm(doc["text"])  # Saved checkpoint — skipped on resume!

@durable_step(name="charge_customer", max_retries=3, execute_retries_inline=False)
def charge_customer(analysis: dict) -> dict:
    # Always forward SaveState's deterministic key to external side-effect APIs!
    return stripe.PaymentIntent.create(
        amount=4900,
        currency="usd",
        idempotency_key=current_idempotency_key(),
    )

def process_document(file_path: str, execution_id: str):
    with client.workflow("document-processing", execution_id=execution_id, version="v1"):
        doc = extract_document(file_path)
        analysis = analyse_document(doc)
        return charge_customer(analysis)
```

### Important: At-Least-Once Execution Semantics
SaveState checkpoints provide **at-least-once** step execution—not magically guaranteed "exactly-once" external side effects. If your process charges Stripe and crashes *before* saving the checkpoint, the retry will invoke your step function again. Always forward `current_idempotency_key()` to Stripe, email providers, or unique DB constraints.

---

## Key Capabilities

- **Versioned Checkpoints:** Pass `version="v1"` to `client.workflow(...)`. Resuming with a different version raises `WorkflowVersionMismatchError` (HTTP `409`) unless `on_version_mismatch="reset"` is explicitly passed.
- **Custom Serialization:** Pluggable `Serializer` protocol (`JsonSerializer` default handles dicts, lists, dataclasses, dates, and Pydantic models).
- **Worker Leases & Recovery:** `SavestateWorker` runs heartbeats, claims queued replay/retry jobs via PostgreSQL `FOR UPDATE SKIP LOCKED`, prevents duplicate step execution via active leases, and reclaims expired leases from crashed workers.
- **Durable Retry Scheduling:** Set `execute_retries_inline=False` to persist retry jobs (`run_after = NOW() + backoff`) instead of blocking with `time.sleep()`. Supports HTTP `Retry-After` headers and custom `retry_on` / `permanent_on` exception tuples.
- **Security & Multi-Tenancy:**
  - `scrypt` password hashing + HMAC-SHA256 signed session tokens (`POST /auth/register`, `POST /auth/login`, `GET /auth/me`).
  - Organisations, projects, RBAC (`owner` > `admin` > `member` > `viewer`), project-scoped API keys with rotation & revocation.
  - Strict tenant isolation on every DB query (`WHERE tenant_id = ?`).
  - Automatic recursive secret redaction before storing/displaying payloads.
  - SSRF validation on outbound webhook URLs (`follow_redirects=False`, blocks loopback/RFC1918/metadata IPs).
  - Sliding-window rate limiting (`SAVESTATE_RATE_LIMIT_PER_MIN`) and configurable CORS (`SAVESTATE_CORS_ORIGINS`).
  - Audit logging (`GET /audit-logs`) and monthly plan quota enforcement (`FREE`, `PRO`, `TEAM` — billing-ready for Stripe/Razorpay).

---

## Environment Variables

| Variable | Default | Purpose |
|---|---|---|
| `DATABASE_URL` | *(empty → SQLite)* | PostgreSQL connection string (`postgresql://...`) |
| `SAVESTATE_DB_PATH` | `backend/savestate.db` | Local SQLite path when `DATABASE_URL` is unset |
| `SAVESTATE_REQUIRE_AUTH` | `false` | Set `true` in production to require Bearer JWT or `X-API-Key` |
| `SAVESTATE_AUTH_SECRET` | *(random ephemeral)* | Stable signing secret for session JWTs (required in prod!) |
| `SAVESTATE_CORS_ORIGINS` | local + vercel URL | Comma-separated allowed CORS origins |
| `SAVESTATE_RATE_LIMIT_PER_MIN` | `300` | Per-client sliding-window request limit |
| `VITE_API_URL` | `/api` (Vite proxy) | Backend API URL used by the dashboard |

---

## Running Tests

```bash
pytest -v tests/
cd dashboard && npm run build
```

Includes real **cross-process crash recovery** (`os._exit(1)` inside a subprocess followed by resume in a separate Python process), lease conflict & expiration recovery, version mismatch checks, custom serialization, async SDK tests, RBAC/tenant isolation, key rotation, SSRF blocking, secret redaction, and AI integration tests.

---

## Cloud Deployment
- **PostgreSQL:** Supabase or Neon — run `backend/migrations/001_initial_v3.sql` (or let `init_db()` auto-apply it on startup).
- **Backend:** Render / Railway using `render.yaml` or `backend/Dockerfile`. Set `DATABASE_URL`, `SAVESTATE_AUTH_SECRET`, `SAVESTATE_REQUIRE_AUTH=true`, and `SAVESTATE_CORS_ORIGINS`.
- **Dashboard:** Vercel (Root Directory: `dashboard`, env var `VITE_API_URL`).
- **Worker:** Run `SavestateWorker` alongside your Python application on your own infra.

---

## Honest Architectural Note
SaveState does **not** execute arbitrary customer Python code inside its cloud backend. Customer applications execute their own functions (either by re-running the workflow with the same `execution_id` or running `SavestateWorker`). The dashboard's `Simulate Replay` button only exists for built-in `live_simulator` demo runs and is explicitly labeled as simulated.
