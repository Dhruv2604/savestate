# Savestate

**A "Save Game" button for Python background jobs and AI pipelines.**

Savestate wraps your functions in a lightweight `@durable_step` decorator. Every finished step is checkpointed as JSON. If Step 4 crashes with a 502 timeout, Savestate pauses, retries with smart exponential backoff (`5s → 30s → 2m`), halts immediately on permanent errors (`400`/`401`), alerts Slack/Discord on final failure, and lets you hit **Replay from Step 4**—never re-running Steps 1–3, never wasting LLM tokens, never double-charging.

## Structure

- `sdk/` — Lightweight zero-dependency Python package (`savestate-sdk`)
- `backend/` — FastAPI engine + SQLite local store + production `schema.sql` (PostgreSQL `SKIP LOCKED`)
- `dashboard/` — Industrial telemetry control deck (React + Vite + TypeScript + Tailwind CSS)
- `examples/demo_pipeline.py` — Runnable 5-step crash → checkpoint → resume demo
- `tests/test_sdk_and_api.py` — End-to-end SDK + API test suite

## Run Locally

```bash
# 1. Start the FastAPI backend
cd backend && python3 -m uvicorn app.main:app --reload --port 8000

# 2. Start the dashboard
cd dashboard && npm install && npm run dev

# 3. Run the 5-step Python demo against the live server
SAVESTATE_API_URL=http://127.0.0.1:8000 python3 examples/demo_pipeline.py
```

## Production Deploy

- **Postgres:** Run `backend/schema.sql` on Supabase or Neon.
- **Backend:** Deploy `backend/` to Render or Railway (`uvicorn app.main:app --host 0.0.0.0 --port $PORT`).
- **Dashboard:** Deploy `dashboard/` to Vercel with `VITE_API_URL` pointing to your backend URL.
