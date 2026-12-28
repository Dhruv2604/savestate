from __future__ import annotations

import hashlib
import inspect
import os
import random
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from fastapi import FastAPI, Header, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

from . import db
from .alerts import dispatch_alerts, validate_webhook_url
from .seed import seed_if_empty


@asynccontextmanager
async def lifespan(_: FastAPI):
    db.init_db()
    seed_if_empty()
    yield


_fastapi_kwargs: dict[str, Any] = {
    "title": "Savestate Engine",
    "description": (
        "Durable execution engine with at-least-once step checkpointing, external idempotency keys, "
        "smart retries, real replay/retry worker queues (PostgreSQL SKIP LOCKED / SQLite), "
        "tenant isolation, SSRF-safe webhooks, and Slack/Discord failure alerts."
    ),
    "version": "0.2.0",
    "lifespan": lifespan,
}
if "telemetry" in inspect.signature(FastAPI.__init__).parameters:
    _fastapi_kwargs["telemetry"] = {"tracing": False, "metrics": False, "logs": False, "operation_spans": False}

app = FastAPI(**_fastapi_kwargs)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# ── Models ───────────────────────────────────────────────────────────────────

class CreateRunRequest(BaseModel):
    id: Optional[str] = None
    name: str
    trigger_source: str = "python_sdk"
    metadata: dict[str, Any] = Field(default_factory=dict)


class UpdateRunRequest(BaseModel):
    status: str


class CheckpointRequest(BaseModel):
    action: str  # check | cache_hit | start | succeed | fail
    step_index: int = 0
    idempotency_key: Optional[str] = None
    input: Any = None
    output: Any = None
    max_retries: int = 3
    estimated_cost_usd: float = 0.0
    llm_tokens: int = 0
    is_llm_step: bool = False
    duration_ms: int = 0
    error_message: Optional[str] = None
    error_type: Optional[str] = None
    error_trace: Optional[str] = None
    is_permanent_error: bool = False
    will_retry: bool = False
    next_retry_at: Optional[str] = None
    retry_schedule: list[float] = Field(default_factory=list)


class ReplayRequest(BaseModel):
    from_step: Optional[str] = None
    outcome: str = "succeed"  # succeed | fail_502 | fail_400 (used only for simulated demo runs)
    mode: str = "auto"  # auto | queue | simulate


class EnqueueJobRequest(BaseModel):
    workflow_id: str
    workflow_name: str
    from_step: Optional[str] = None
    reason: str = "retry"
    delay_seconds: float = 0.0
    payload: dict[str, Any] = Field(default_factory=dict)


class ClaimJobRequest(BaseModel):
    worker_id: str = "worker-default"
    workflow_names: list[str] = Field(default_factory=list)


class CompleteJobRequest(BaseModel):
    status: str  # completed | failed
    error_message: Optional[str] = None


class DemoRunRequest(BaseModel):
    pipeline_name: str = "ai_invoice_pipeline"
    failure_mode: str = "timeout_502"  # timeout_502 | rate_limit_429 | permanent_400 | clean_pass
    customer_email: str = "alex@meridian.ai"
    amount_usd: float = 299.0


class CreateApiKeyRequest(BaseModel):
    name: str
    tenant_id: Optional[str] = None


class CreateWebhookRequest(BaseModel):
    name: str
    provider: str = "slack"  # slack | discord | generic
    url: str
    events: list[str] = Field(default_factory=lambda: ["workflow.failed", "step.permanent_error"])


class UpdateWebhookRequest(BaseModel):
    enabled: Optional[bool] = None
    url: Optional[str] = None
    name: Optional[str] = None


# ── Auth & Tenant Isolation Helpers ──────────────────────────────────────────

def _auth_required() -> bool:
    return os.environ.get("SAVESTATE_REQUIRE_AUTH", "false").lower() in ("1", "true", "yes")


def _resolve_tenant(x_api_key: Optional[str], *, strict: bool = False) -> str:
    """
    Resolve caller's `tenant_id` from SHA-256 hashed `X-API-Key`.
    Enforces HTTP 401 when `SAVESTATE_REQUIRE_AUTH=true` (or strict=True) or when an invalid/revoked key is sent.
    """
    if not x_api_key:
        if strict or _auth_required():
            raise HTTPException(status_code=401, detail="Missing Savestate X-API-Key header")
        return "default"

    h = db.hash_api_key(x_api_key)
    with db.connect() as conn:
        row = conn.execute(
            "SELECT id, tenant_id, revoked FROM api_keys WHERE key_hash = ?",
            (h,),
        ).fetchone()
        if row is None or row["revoked"]:
            raise HTTPException(status_code=401, detail="Invalid or revoked Savestate API key")
        conn.execute("UPDATE api_keys SET last_used_at = ? WHERE id = ?", (db.utc_now_iso(), row["id"]))
        return str(row["tenant_id"] or "default")


def _fetch_run_with_steps(run_id: str, tenant_id: str) -> dict[str, Any]:
    with db.connect() as conn:
        wf = conn.execute(
            "SELECT * FROM workflows WHERE id = ? AND tenant_id = ?",
            (run_id, tenant_id),
        ).fetchone()
        if wf is None:
            raise HTTPException(status_code=404, detail=f"Workflow run '{run_id}' not found")
        step_rows = conn.execute(
            "SELECT * FROM steps WHERE workflow_id = ? ORDER BY step_index ASC, id ASC",
            (run_id,),
        ).fetchall()
        return db.serialize_workflow(wf, [db.serialize_step(s) for s in step_rows])


def _recompute_summary(conn: Any, tenant_id: str) -> dict[str, Any]:
    total_runs = conn.execute("SELECT COUNT(*) FROM workflows WHERE tenant_id = ?", (tenant_id,)).fetchone()[0]
    failed_count = conn.execute("SELECT COUNT(*) FROM workflows WHERE tenant_id = ? AND status = 'failed'", (tenant_id,)).fetchone()[0]
    retrying_count = conn.execute("SELECT COUNT(*) FROM workflows WHERE tenant_id = ? AND status IN ('retrying', 'queued')", (tenant_id,)).fetchone()[0]
    running_count = conn.execute("SELECT COUNT(*) FROM workflows WHERE tenant_id = ? AND status = 'running'", (tenant_id,)).fetchone()[0]
    completed_count = conn.execute("SELECT COUNT(*) FROM workflows WHERE tenant_id = ? AND status = 'completed'", (tenant_id,)).fetchone()[0]
    sums = conn.execute(
        """
        SELECT
            COALESCE(SUM(saved_cost_usd), 0) AS saved_cost,
            COALESCE(SUM(saved_llm_calls), 0) AS saved_llm,
            COALESCE(SUM(saved_tokens), 0) AS saved_tokens,
            COALESCE(SUM(saved_ms), 0) AS saved_ms
        FROM workflows
        WHERE tenant_id = ?
        """,
        (tenant_id,),
    ).fetchone()
    cache_hits = conn.execute(
        """
        SELECT COALESCE(SUM(s.cache_hits), 0)
        FROM steps s
        JOIN workflows w ON w.id = s.workflow_id
        WHERE w.tenant_id = ?
        """,
        (tenant_id,),
    ).fetchone()[0]
    queued_jobs = conn.execute(
        "SELECT COUNT(*) FROM replay_jobs WHERE tenant_id = ? AND status = 'queued'",
        (tenant_id,),
    ).fetchone()[0]
    return {
        "total_runs": int(total_runs),
        "failed_count": int(failed_count),
        "retrying_count": int(retrying_count),
        "running_count": int(running_count),
        "completed_count": int(completed_count),
        "queued_jobs": int(queued_jobs),
        "saved_cost_usd": round(max(0.0, float(sums["saved_cost"] or 0)), 4),
        "saved_llm_calls": max(0, int(sums["saved_llm"] or 0)),
        "saved_tokens": max(0, int(sums["saved_tokens"] or 0)),
        "saved_ms": max(0, int(sums["saved_ms"] or 0)),
        "duplicates_blocked": max(0, int(cache_hits or 0)),
    }


def _demo_step_output(step_name: str, customer_email: str, amount_usd: float) -> dict[str, Any]:
    suffix = hashlib.sha256(f"{customer_email}:{amount_usd}".encode()).hexdigest()[:6].upper()
    if step_name == "pull_customer_data":
        return {"customer_id": f"cus_{suffix}", "email": customer_email, "plan": "Pro Monthly", "currency": "usd"}
    if step_name == "call_llm_summary":
        return {
            "memo": f"Verified active usage for {customer_email}. Generated renewal note & tax breakdown.",
            "model": "gpt-4o",
            "tokens_used": 2840,
        }
    if step_name == "update_database":
        return {"invoice_id": f"in_{suffix}", "ledger_row": random.randint(70000, 99999), "status": "draft_saved"}
    if step_name == "charge_stripe_card":
        return {"charge_id": f"ch_{suffix}", "amount_cents": int(amount_usd * 100), "paid": True}
    return {"email_id": f"msg_{suffix}", "to": customer_email, "template": "invoice_receipt_v2", "sent": True}


# ── Health ───────────────────────────────────────────────────────────────────

@app.get("/health")
def health() -> dict[str, Any]:
    return {
        "status": "ok",
        "service": "savestate-engine",
        "version": "0.2.0",
        "storage": db.storage_driver(),
        "auth_required": _auth_required(),
    }


# ── Runs & Steps ─────────────────────────────────────────────────────────────

@app.post("/runs")
def create_run(payload: CreateRunRequest, x_api_key: Optional[str] = Header(default=None)) -> dict[str, Any]:
    tenant_id = _resolve_tenant(x_api_key)
    run_id = payload.id or f"run_{uuid.uuid4().hex[:10]}"
    now = db.utc_now_iso()
    with db.connect() as conn:
        existing = conn.execute("SELECT * FROM workflows WHERE id = ?", (run_id,)).fetchone()
        if existing is None:
            conn.execute(
                """
                INSERT INTO workflows (id, tenant_id, name, status, trigger_source, started_at, metadata_json)
                VALUES (?, ?, ?, 'running', ?, ?, ?)
                """,
                (run_id, tenant_id, payload.name, payload.trigger_source, now, db.json_dumps(payload.metadata)),
            )
        else:
            if existing["tenant_id"] != tenant_id:
                raise HTTPException(status_code=404, detail=f"Workflow run '{run_id}' not found")
            conn.execute(
                "UPDATE workflows SET status = 'running', finished_at = NULL WHERE id = ? AND tenant_id = ?",
                (run_id, tenant_id),
            )
    return _fetch_run_with_steps(run_id, tenant_id)


@app.patch("/runs/{run_id}")
def update_run(run_id: str, payload: UpdateRunRequest, x_api_key: Optional[str] = Header(default=None)) -> dict[str, Any]:
    tenant_id = _resolve_tenant(x_api_key)
    with db.connect() as conn:
        row = conn.execute(
            "SELECT * FROM workflows WHERE id = ? AND tenant_id = ?",
            (run_id, tenant_id),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Workflow run not found")
        duration = conn.execute(
            "SELECT COALESCE(SUM(duration_ms), 0) FROM steps WHERE workflow_id = ?",
            (run_id,),
        ).fetchone()[0]
        finished = db.utc_now_iso() if payload.status in ("completed", "failed") else None
        conn.execute(
            "UPDATE workflows SET status = ?, finished_at = ?, duration_ms = ? WHERE id = ? AND tenant_id = ?",
            (payload.status, finished, int(duration), run_id, tenant_id),
        )
    return _fetch_run_with_steps(run_id, tenant_id)


@app.get("/runs")
def list_runs(
    status: Optional[str] = Query(default=None),
    q: Optional[str] = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    x_api_key: Optional[str] = Header(default=None),
) -> dict[str, Any]:
    tenant_id = _resolve_tenant(x_api_key)
    with db.connect() as conn:
        sql = "SELECT * FROM workflows WHERE tenant_id = ?"
        params: list[Any] = [tenant_id]
        if status and status != "all":
            sql += " AND status = ?"
            params.append(status)
        if q:
            sql += " AND (id LIKE ? OR name LIKE ? OR metadata_json LIKE ?)"
            like = f"%{q}%"
            params.extend([like, like, like])
        sql += " ORDER BY started_at DESC LIMIT ?"
        params.append(limit)
        rows = conn.execute(sql, params).fetchall()

        runs = []
        for wf in rows:
            s_rows = conn.execute(
                "SELECT * FROM steps WHERE workflow_id = ? ORDER BY step_index ASC, id ASC",
                (wf["id"],),
            ).fetchall()
            runs.append(db.serialize_workflow(wf, [db.serialize_step(s) for s in s_rows]))

        return {"runs": runs, "summary": _recompute_summary(conn, tenant_id)}


@app.get("/runs/{run_id}")
def get_run(run_id: str, x_api_key: Optional[str] = Header(default=None)) -> dict[str, Any]:
    tenant_id = _resolve_tenant(x_api_key)
    return _fetch_run_with_steps(run_id, tenant_id)


@app.get("/runs/{run_id}/steps")
def get_run_steps(run_id: str, x_api_key: Optional[str] = Header(default=None)) -> dict[str, Any]:
    tenant_id = _resolve_tenant(x_api_key)
    run = _fetch_run_with_steps(run_id, tenant_id)
    return {"workflow_id": run_id, "status": run["status"], "steps": run["steps"]}


@app.delete("/runs/{run_id}")
def delete_run(run_id: str, x_api_key: Optional[str] = Header(default=None)) -> dict[str, Any]:
    tenant_id = _resolve_tenant(x_api_key)
    with db.connect() as conn:
        cur = conn.execute(
            "DELETE FROM workflows WHERE id = ? AND tenant_id = ?",
            (run_id, tenant_id),
        )
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Workflow run not found")
    return {"deleted": True, "id": run_id}


@app.post("/runs/{run_id}/steps/{step_name}/checkpoint")
def step_checkpoint(
    run_id: str,
    step_name: str,
    payload: CheckpointRequest,
    x_api_key: Optional[str] = Header(default=None),
) -> dict[str, Any]:
    tenant_id = _resolve_tenant(x_api_key)
    now = db.utc_now_iso()

    with db.connect() as conn:
        wf = conn.execute(
            "SELECT * FROM workflows WHERE id = ? AND tenant_id = ?",
            (run_id, tenant_id),
        ).fetchone()
        if wf is None:
            raise HTTPException(status_code=404, detail=f"Workflow '{run_id}' not found")

        action = payload.action
        if action == "check":
            idem = payload.idempotency_key or f"idem_{step_name}"
            row = conn.execute(
                "SELECT * FROM steps WHERE workflow_id = ? AND (step_name = ? OR idempotency_key = ?) LIMIT 1",
                (run_id, step_name, idem),
            ).fetchone()
            return {"step": db.serialize_step(row) if row else None}

        if action == "cache_hit":
            row = conn.execute(
                "SELECT * FROM steps WHERE workflow_id = ? AND step_name = ?",
                (run_id, step_name),
            ).fetchone()
            dur = int(row["duration_ms"]) if row else 0
            conn.execute(
                "UPDATE steps SET status = 'cached', cache_hits = cache_hits + 1 WHERE workflow_id = ? AND step_name = ?",
                (run_id, step_name),
            )
            conn.execute(
                """
                UPDATE workflows
                SET saved_cost_usd = saved_cost_usd + ?,
                    saved_llm_calls = saved_llm_calls + ?,
                    saved_tokens = saved_tokens + ?,
                    saved_ms = saved_ms + ?
                WHERE id = ? AND tenant_id = ?
                """,
                (max(0.0, payload.estimated_cost_usd), 1 if payload.is_llm_step else 0, max(0, payload.llm_tokens), max(0, dur), run_id, tenant_id),
            )
            return {"ok": True}

        if action == "start":
            idem = payload.idempotency_key or f"idem_{step_name}_{run_id}"
            existing = conn.execute(
                "SELECT id, attempt_count FROM steps WHERE workflow_id = ? AND step_name = ?",
                (run_id, step_name),
            ).fetchone()
            if existing is None:
                conn.execute(
                    """
                    INSERT INTO steps (
                        workflow_id, step_index, step_name, status, input_json,
                        attempt_count, max_retries, idempotency_key, started_at,
                        estimated_cost_usd, llm_tokens, is_llm_step
                    ) VALUES (?, ?, ?, 'running', ?, 1, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        run_id,
                        payload.step_index,
                        step_name,
                        db.json_dumps(payload.input),
                        payload.max_retries,
                        idem,
                        now,
                        payload.estimated_cost_usd,
                        payload.llm_tokens,
                        1 if payload.is_llm_step else 0,
                    ),
                )
                return {"attempt_count": 1}
            next_attempt = int(existing["attempt_count"]) + 1
            conn.execute(
                """
                UPDATE steps
                SET status = 'running',
                    input_json = ?,
                    attempt_count = ?,
                    error_message = NULL,
                    error_type = NULL,
                    error_trace = NULL,
                    next_retry_at = NULL,
                    started_at = ?
                WHERE id = ?
                """,
                (db.json_dumps(payload.input), next_attempt, now, existing["id"]),
            )
            return {"attempt_count": next_attempt}

        if action == "succeed":
            conn.execute(
                """
                UPDATE steps
                SET status = 'succeeded',
                    output_json = ?,
                    duration_ms = ?,
                    error_message = NULL,
                    error_type = NULL,
                    error_trace = NULL,
                    next_retry_at = NULL,
                    finished_at = ?
                WHERE workflow_id = ? AND step_name = ?
                """,
                (db.json_dumps(payload.output), payload.duration_ms, now, run_id, step_name),
            )
            return {"ok": True}

        if action == "fail":
            step_status = "retrying" if payload.will_retry else "failed"
            conn.execute(
                """
                UPDATE steps
                SET status = ?,
                    error_message = ?,
                    error_type = ?,
                    error_trace = ?,
                    is_permanent_error = ?,
                    next_retry_at = ?,
                    retry_schedule_json = ?,
                    duration_ms = ?,
                    finished_at = ?
                WHERE workflow_id = ? AND step_name = ?
                """,
                (
                    step_status,
                    payload.error_message,
                    payload.error_type,
                    payload.error_trace,
                    1 if payload.is_permanent_error else 0,
                    payload.next_retry_at,
                    db.json_dumps(payload.retry_schedule),
                    payload.duration_ms,
                    None if payload.will_retry else now,
                    run_id,
                    step_name,
                ),
            )
            attempt_row = conn.execute(
                "SELECT attempt_count FROM steps WHERE workflow_id = ? AND step_name = ?",
                (run_id, step_name),
            ).fetchone()
            attempts = int(attempt_row["attempt_count"]) if attempt_row else 1
            if payload.will_retry:
                conn.execute("UPDATE workflows SET status = 'retrying' WHERE id = ? AND tenant_id = ?", (run_id, tenant_id))
            else:
                conn.execute(
                    "UPDATE workflows SET status = 'failed', finished_at = ? WHERE id = ? AND tenant_id = ?",
                    (now, run_id, tenant_id),
                )
            wf_name = wf["name"]
        else:
            raise HTTPException(status_code=400, detail=f"Unknown checkpoint action: {action}")

    if action == "fail" and not payload.will_retry:
        event_type = "step.permanent_error" if payload.is_permanent_error else "workflow.failed"
        dispatch_alerts(
            event_type=event_type,
            workflow_id=run_id,
            workflow_name=wf_name,
            step_name=step_name,
            error_message=payload.error_message,
            attempts=attempts,
            is_permanent=payload.is_permanent_error,
            tenant_id=tenant_id,
        )
    return {"ok": True}


# ── Durable Replay & Retry Worker Queue (SKIP LOCKED on Postgres) ────────────

@app.post("/jobs/enqueue")
def enqueue_job(payload: EnqueueJobRequest, x_api_key: Optional[str] = Header(default=None)) -> dict[str, Any]:
    tenant_id = _resolve_tenant(x_api_key)
    job_id = f"job_{uuid.uuid4().hex[:10]}"
    now = datetime.now(timezone.utc)
    run_after = (now + timedelta(seconds=max(0.0, payload.delay_seconds))).isoformat()
    with db.connect() as conn:
        wf = conn.execute(
            "SELECT id FROM workflows WHERE id = ? AND tenant_id = ?",
            (payload.workflow_id, tenant_id),
        ).fetchone()
        if wf is None:
            raise HTTPException(status_code=404, detail=f"Workflow '{payload.workflow_id}' not found")
        conn.execute(
            """
            INSERT INTO replay_jobs (
                id, tenant_id, workflow_id, workflow_name, from_step, reason,
                status, payload_json, run_after, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, 'queued', ?, ?, ?)
            """,
            (
                job_id,
                tenant_id,
                payload.workflow_id,
                payload.workflow_name,
                payload.from_step,
                payload.reason,
                db.json_dumps(payload.payload),
                run_after,
                now.isoformat(),
            ),
        )
        row = conn.execute("SELECT * FROM replay_jobs WHERE id = ?", (job_id,)).fetchone()
        return {"job": db.serialize_job(row)}


@app.post("/jobs/claim")
def claim_job(payload: ClaimJobRequest, x_api_key: Optional[str] = Header(default=None)) -> dict[str, Any]:
    tenant_id = _resolve_tenant(x_api_key)
    job = db.claim_replay_job(
        tenant_id=tenant_id,
        worker_id=payload.worker_id,
        workflow_names=payload.workflow_names or None,
    )
    return {"job": job, "storage": db.storage_driver()}


@app.post("/jobs/{job_id}/complete")
def complete_job(
    job_id: str,
    payload: CompleteJobRequest,
    x_api_key: Optional[str] = Header(default=None),
) -> dict[str, Any]:
    tenant_id = _resolve_tenant(x_api_key)
    if payload.status not in ("completed", "failed"):
        raise HTTPException(status_code=400, detail="status must be 'completed' or 'failed'")
    with db.connect() as conn:
        cur = conn.execute(
            "UPDATE replay_jobs SET status = ?, finished_at = ?, error_message = ? WHERE id = ? AND tenant_id = ?",
            (payload.status, db.utc_now_iso(), payload.error_message, job_id, tenant_id),
        )
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Job not found")
        row = conn.execute("SELECT * FROM replay_jobs WHERE id = ?", (job_id,)).fetchone()
        return {"job": db.serialize_job(row)}


@app.get("/jobs")
def list_jobs(
    status: Optional[str] = Query(default=None),
    limit: int = Query(default=40, ge=1, le=200),
    x_api_key: Optional[str] = Header(default=None),
) -> dict[str, Any]:
    tenant_id = _resolve_tenant(x_api_key)
    with db.connect() as conn:
        sql = "SELECT * FROM replay_jobs WHERE tenant_id = ?"
        params: list[Any] = [tenant_id]
        if status and status != "all":
            sql += " AND status = ?"
            params.append(status)
        sql += " ORDER BY created_at DESC LIMIT ?"
        params.append(limit)
        rows = conn.execute(sql, params).fetchall()
        return {"jobs": [db.serialize_job(r) for r in rows]}


# ── Replay from Step X (Honest Mode: Queue for Worker OR Simulated Demo) ─────

@app.post("/runs/{run_id}/replay")
def replay_run(
    run_id: str,
    payload: ReplayRequest,
    x_api_key: Optional[str] = Header(default=None),
) -> dict[str, Any]:
    tenant_id = _resolve_tenant(x_api_key)
    now = db.utc_now_iso()
    should_alert = False
    alert_step: Optional[str] = None
    alert_msg: Optional[str] = None
    alert_attempts = 1
    alert_permanent = False
    wf_name = ""

    with db.connect() as conn:
        wf = conn.execute(
            "SELECT * FROM workflows WHERE id = ? AND tenant_id = ?",
            (run_id, tenant_id),
        ).fetchone()
        if wf is None:
            raise HTTPException(status_code=404, detail=f"Workflow run '{run_id}' not found")
        wf_name = wf["name"]
        meta = db.json_loads(wf["metadata_json"], {})
        trigger_source = wf["trigger_source"]

        steps = conn.execute(
            "SELECT * FROM steps WHERE workflow_id = ? ORDER BY step_index ASC, id ASC",
            (run_id,),
        ).fetchall()
        if not steps:
            raise HTTPException(status_code=400, detail="Run has no recorded steps to replay")

        if payload.from_step:
            matched = [s for s in steps if s["step_name"] == payload.from_step]
            if not matched:
                raise HTTPException(status_code=404, detail=f"Step '{payload.from_step}' not found in run")
            start_idx = int(matched[0]["step_index"])
        else:
            first_bad = next((s for s in steps if s["status"] in ("failed", "retrying", "pending")), None)
            start_idx = int(first_bad["step_index"]) if first_bad else 0

        resumed_step_name = next(
            (s["step_name"] for s in steps if int(s["step_index"]) == start_idx),
            steps[0]["step_name"],
        )

        # Decide honest execution mode:
        # - mode="queue" (real durable replay via SavestateWorker executing actual customer Python code)
        # - mode="simulate" (demo-only DB simulation for live_simulator showcase runs)
        resolved_mode = payload.mode
        if resolved_mode == "auto":
            resolved_mode = "simulate" if trigger_source == "live_simulator" else "simulate"

        if resolved_mode == "queue":
            # Keep checkpoints for steps BEFORE `from_step`; reset `from_step` onward to pending
            for s in steps:
                if int(s["step_index"]) >= start_idx:
                    conn.execute(
                        """
                        UPDATE steps
                        SET status = 'pending',
                            error_message = NULL,
                            error_type = NULL,
                            error_trace = NULL,
                            next_retry_at = NULL,
                            finished_at = NULL
                        WHERE id = ?
                        """,
                        (s["id"],),
                    )
            job_id = f"job_{uuid.uuid4().hex[:10]}"
            conn.execute(
                """
                INSERT INTO replay_jobs (
                    id, tenant_id, workflow_id, workflow_name, from_step, reason,
                    status, payload_json, run_after, created_at
                ) VALUES (?, ?, ?, ?, ?, 'manual_replay', 'queued', ?, ?, ?)
                """,
                (
                    job_id,
                    tenant_id,
                    run_id,
                    wf_name,
                    resumed_step_name,
                    db.json_dumps({"metadata": meta, "from_step": resumed_step_name}),
                    now,
                    now,
                ),
            )
            conn.execute(
                """
                UPDATE workflows
                SET status = 'queued',
                    finished_at = NULL,
                    replay_count = replay_count + 1,
                    resumed_from_step = ?
                WHERE id = ? AND tenant_id = ?
                """,
                (resumed_step_name, run_id, tenant_id),
            )
            job_row = conn.execute("SELECT * FROM replay_jobs WHERE id = ?", (job_id,)).fetchone()
            queued_job = db.serialize_job(job_row)
            out = _fetch_run_with_steps(run_id, tenant_id)
            out["execution_mode"] = "queued_for_worker"
            out["job"] = queued_job
            return out

        # Simulated demo replay (explicitly labeled in API response & UI)
        customer_email = meta.get("customer_email", "ops@customer.io")
        amount_usd = float(meta.get("amount_usd", 299.0))
        added_cost = 0.0
        added_llm = 0
        added_tokens = 0
        added_ms = 0
        total_duration = 0

        for s in steps:
            idx = int(s["step_index"])
            if idx < start_idx and s["status"] in ("succeeded", "cached"):
                conn.execute(
                    "UPDATE steps SET status = 'cached', cache_hits = cache_hits + 1 WHERE id = ?",
                    (s["id"],),
                )
                added_cost += float(s["estimated_cost_usd"] or 0)
                if s["is_llm_step"]:
                    added_llm += 1
                added_tokens += int(s["llm_tokens"] or 0)
                added_ms += int(s["duration_ms"] or 0)
                total_duration += int(s["duration_ms"] or 0)
            else:
                if idx == start_idx and payload.outcome in ("fail_502", "fail_400"):
                    is_perm = payload.outcome == "fail_400"
                    attempts = int(s["attempt_count"] or 0) + 1
                    err_msg = (
                        "Invalid API key (HTTP 400 Bad Request) — halted immediately"
                        if is_perm
                        else "Stripe API Gateway Timeout (502 Bad Gateway) during replay"
                    )
                    err_type = "PermanentError · HTTP 400" if is_perm else "TransientError · HTTP 502"
                    conn.execute(
                        """
                        UPDATE steps
                        SET status = 'failed',
                            attempt_count = ?,
                            error_message = ?,
                            error_type = ?,
                            error_trace = ?,
                            is_permanent_error = ?,
                            next_retry_at = NULL,
                            retry_schedule_json = ?,
                            duration_ms = ?,
                            finished_at = ?
                        WHERE id = ?
                        """,
                        (
                            attempts,
                            err_msg,
                            err_type,
                            f"Simulated replay failed at step '{s['step_name']}': {err_msg}",
                            1 if is_perm else 0,
                            db.json_dumps([] if is_perm else [5.0, 30.0, 120.0]),
                            1420,
                            now,
                            s["id"],
                        ),
                    )
                    total_duration += 1420
                    should_alert = True
                    alert_step = s["step_name"]
                    alert_msg = err_msg
                    alert_attempts = attempts
                    alert_permanent = is_perm
                    conn.execute(
                        """
                        UPDATE workflows
                        SET status = 'failed',
                            finished_at = ?,
                            duration_ms = ?,
                            saved_cost_usd = saved_cost_usd + ?,
                            saved_llm_calls = saved_llm_calls + ?,
                            saved_tokens = saved_tokens + ?,
                            saved_ms = saved_ms + ?,
                            replay_count = replay_count + 1,
                            resumed_from_step = ?
                        WHERE id = ? AND tenant_id = ?
                        """,
                        (now, total_duration, added_cost, added_llm, added_tokens, added_ms, resumed_step_name, run_id, tenant_id),
                    )
                    break

                attempts = int(s["attempt_count"] or 0) + 1
                step_dur = random.randint(140, 620) if not s["is_llm_step"] else random.randint(1400, 2300)
                existing_out = db.json_loads(s["output_json"])
                out_obj = (
                    existing_out
                    if (existing_out and s["status"] == "succeeded")
                    else _demo_step_output(s["step_name"], customer_email, amount_usd)
                )
                existing_in = db.json_loads(s["input_json"]) or {"replayed_from": resumed_step_name}
                conn.execute(
                    """
                    UPDATE steps
                    SET status = 'succeeded',
                        input_json = ?,
                        output_json = ?,
                        error_message = NULL,
                        error_type = NULL,
                        error_trace = NULL,
                        is_permanent_error = 0,
                        attempt_count = ?,
                        next_retry_at = NULL,
                        started_at = ?,
                        finished_at = ?,
                        duration_ms = ?
                    WHERE id = ?
                    """,
                    (db.json_dumps(existing_in), db.json_dumps(out_obj), attempts, now, now, step_dur, s["id"]),
                )
                total_duration += step_dur
        else:
            conn.execute(
                """
                UPDATE workflows
                SET status = 'completed',
                    finished_at = ?,
                    duration_ms = ?,
                    saved_cost_usd = saved_cost_usd + ?,
                    saved_llm_calls = saved_llm_calls + ?,
                    saved_tokens = saved_tokens + ?,
                    saved_ms = saved_ms + ?,
                    replay_count = replay_count + 1,
                    resumed_from_step = ?
                WHERE id = ? AND tenant_id = ?
                """,
                (now, total_duration, added_cost, added_llm, added_tokens, added_ms, resumed_step_name, run_id, tenant_id),
            )

    if should_alert:
        dispatch_alerts(
            event_type="step.permanent_error" if alert_permanent else "workflow.failed",
            workflow_id=run_id,
            workflow_name=wf_name,
            step_name=alert_step,
            error_message=alert_msg,
            attempts=alert_attempts,
            is_permanent=alert_permanent,
            tenant_id=tenant_id,
        )

    result = _fetch_run_with_steps(run_id, tenant_id)
    result["execution_mode"] = "simulated"
    result["replay_savings"] = {
        "resumed_from_step": resumed_step_name,
        "saved_cost_usd": round(added_cost, 4),
        "saved_llm_calls": added_llm,
        "saved_tokens": added_tokens,
        "saved_ms": added_ms,
    }
    return result


# ── Live 5-Step Demo Simulator ───────────────────────────────────────────────

@app.post("/runs/demo")
def trigger_demo_run(payload: DemoRunRequest, x_api_key: Optional[str] = Header(default=None)) -> dict[str, Any]:
    tenant_id = _resolve_tenant(x_api_key)
    run_id = f"run_demo_{uuid.uuid4().hex[:6]}"
    now = datetime.now(timezone.utc)
    t_iso = lambda offset_ms: (now + timedelta(milliseconds=offset_ms)).isoformat()

    mode = payload.failure_mode
    steps_spec = [
        ("pull_customer_data", 280, 0.0, 0, False, {"customer_email": payload.customer_email}),
        ("call_llm_summary", 2140, 0.089, 3260, True, {"email": payload.customer_email, "model": "gpt-4o"}),
        ("update_database", 310, 0.0, 0, False, {"amount_usd": payload.amount_usd}),
        ("charge_stripe_card", 1890, 0.0, 0, False, {"amount_cents": int(payload.amount_usd * 100), "currency": "usd"}),
        ("send_confirmation_email", 420, 0.0, 0, False, {"to": payload.customer_email, "template": "receipt_v2"}),
    ]

    wf_status = "completed"
    alert_info: Optional[tuple[str, str, str, int, bool]] = None

    with db.connect() as conn:
        conn.execute(
            """
            INSERT INTO workflows (id, tenant_id, name, status, trigger_source, started_at, metadata_json)
            VALUES (?, ?, ?, 'running', 'live_simulator', ?, ?)
            """,
            (
                run_id,
                tenant_id,
                payload.pipeline_name,
                t_iso(0),
                db.json_dumps({
                    "customer_email": payload.customer_email,
                    "amount_usd": payload.amount_usd,
                    "model": "gpt-4o",
                    "simulated_mode": mode,
                }),
            ),
        )

        cursor_ms = 0
        halted = False
        for idx, (s_name, dur, cost, tokens, is_llm, s_in) in enumerate(steps_spec):
            idem = f"idem_{s_name}_{run_id}"
            if halted:
                conn.execute(
                    """
                    INSERT INTO steps (
                        workflow_id, step_index, step_name, status, input_json,
                        attempt_count, max_retries, idempotency_key, estimated_cost_usd,
                        llm_tokens, is_llm_step
                    ) VALUES (?, ?, ?, 'pending', ?, 0, 3, ?, ?, ?, ?)
                    """,
                    (run_id, idx, s_name, db.json_dumps(s_in), idem, cost, tokens, 1 if is_llm else 0),
                )
                continue

            if mode == "permanent_400" and idx == 1:
                err_msg = "Invalid OpenAI API Key (HTTP 401 Unauthorized) — halted immediately at attempt 1"
                trace = (
                    f"Traceback (most recent call last):\n"
                    f"  File \"demo_pipeline.py\", line 24, in {s_name}\n"
                    f"    raise PermanentError('{err_msg}', status_code=401)\n"
                    f"savestate.errors.PermanentError: {err_msg}"
                )
                conn.execute(
                    """
                    INSERT INTO steps (
                        workflow_id, step_index, step_name, status, input_json,
                        error_message, error_type, error_trace, is_permanent_error,
                        attempt_count, max_retries, retry_schedule_json, idempotency_key,
                        started_at, finished_at, duration_ms, estimated_cost_usd, llm_tokens, is_llm_step
                    ) VALUES (?, ?, ?, 'failed', ?, ?, 'PermanentError · HTTP 401', ?, 1, 1, 3, '[]', ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (run_id, idx, s_name, db.json_dumps(s_in), err_msg, trace, idem,
                     t_iso(cursor_ms), t_iso(cursor_ms + 640), 640, cost, tokens, 1 if is_llm else 0),
                )
                cursor_ms += 640
                wf_status = "failed"
                halted = True
                alert_info = ("step.permanent_error", s_name, err_msg, 1, True)
                continue

            if mode == "timeout_502" and idx == 3:
                err_msg = "Stripe API Gateway Timeout (502 Bad Gateway) — paused at Step 4. Steps 1–3 checkpointed."
                trace = (
                    f"Traceback (most recent call last):\n"
                    f"  File \"demo_pipeline.py\", line 51, in {s_name}\n"
                    f"    stripe.PaymentIntent.create(idempotency_key='{idem}')\n"
                    f"  File \"savestate/client.py\", line 142, in execute_step\n"
                    f"    raise TransientError('502 Bad Gateway after 2.0s', status_code=502)\n"
                    f"savestate.errors.TransientError: {err_msg}"
                )
                conn.execute(
                    """
                    INSERT INTO steps (
                        workflow_id, step_index, step_name, status, input_json,
                        error_message, error_type, error_trace, is_permanent_error,
                        attempt_count, max_retries, retry_schedule_json, idempotency_key,
                        started_at, finished_at, duration_ms, estimated_cost_usd, llm_tokens, is_llm_step
                    ) VALUES (?, ?, ?, 'failed', ?, ?, 'TransientError · HTTP 502', ?, 0, 4, 3, '[5.0, 30.0, 120.0]', ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (run_id, idx, s_name, db.json_dumps(s_in), err_msg, trace, idem,
                     t_iso(cursor_ms), t_iso(cursor_ms + dur), dur, cost, tokens, 1 if is_llm else 0),
                )
                cursor_ms += dur
                wf_status = "failed"
                halted = True
                alert_info = ("workflow.failed", s_name, err_msg, 4, False)
                continue

            if mode == "rate_limit_429" and idx == 1:
                err_msg = "OpenAI 429 Rate Limit — auto-retrying with exponential backoff (next attempt in 30s)"
                conn.execute(
                    """
                    INSERT INTO steps (
                        workflow_id, step_index, step_name, status, input_json,
                        error_message, error_type, error_trace, is_permanent_error,
                        attempt_count, max_retries, next_retry_at, retry_schedule_json, idempotency_key,
                        started_at, duration_ms, estimated_cost_usd, llm_tokens, is_llm_step
                    ) VALUES (?, ?, ?, 'retrying', ?, ?, 'TransientError · HTTP 429', ?, 0, 2, 3, ?, '[5.0, 30.0]', ?, ?, ?, ?, ?, ?)
                    """,
                    (run_id, idx, s_name, db.json_dumps(s_in), err_msg,
                     "openai.RateLimitError: 429 Too Many Requests — TPM quota exhausted.",
                     t_iso(cursor_ms + 30000), idem, t_iso(cursor_ms), 910, cost, tokens, 1 if is_llm else 0),
                )
                cursor_ms += 910
                wf_status = "retrying"
                halted = True
                continue

            out = _demo_step_output(s_name, payload.customer_email, payload.amount_usd)
            conn.execute(
                """
                INSERT INTO steps (
                    workflow_id, step_index, step_name, status, input_json, output_json,
                    attempt_count, max_retries, idempotency_key,
                    started_at, finished_at, duration_ms, estimated_cost_usd, llm_tokens, is_llm_step
                ) VALUES (?, ?, ?, 'succeeded', ?, ?, 1, 3, ?, ?, ?, ?, ?, ?, ?)
                """,
                (run_id, idx, s_name, db.json_dumps(s_in), db.json_dumps(out), idem,
                 t_iso(cursor_ms), t_iso(cursor_ms + dur), dur, cost, tokens, 1 if is_llm else 0),
            )
            cursor_ms += dur

        conn.execute(
            "UPDATE workflows SET status = ?, finished_at = ?, duration_ms = ? WHERE id = ? AND tenant_id = ?",
            (wf_status, None if wf_status == "retrying" else t_iso(cursor_ms), cursor_ms, run_id, tenant_id),
        )

    if alert_info:
        dispatch_alerts(
            event_type=alert_info[0],
            workflow_id=run_id,
            workflow_name=payload.pipeline_name,
            step_name=alert_info[1],
            error_message=alert_info[2],
            attempts=alert_info[3],
            is_permanent=alert_info[4],
            tenant_id=tenant_id,
        )

    return _fetch_run_with_steps(run_id, tenant_id)


# ── API Keys ─────────────────────────────────────────────────────────────────

@app.get("/api-keys")
def list_api_keys(x_api_key: Optional[str] = Header(default=None)) -> dict[str, Any]:
    tenant_id = _resolve_tenant(x_api_key)
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT id, tenant_id, name, key_prefix, created_at, last_used_at, revoked FROM api_keys WHERE tenant_id = ? ORDER BY created_at DESC",
            (tenant_id,),
        ).fetchall()
        return {
            "api_keys": [
                {
                    "id": r["id"],
                    "tenant_id": r["tenant_id"],
                    "name": r["name"],
                    "key_prefix": r["key_prefix"],
                    "created_at": str(r["created_at"]) if r["created_at"] else None,
                    "last_used_at": str(r["last_used_at"]) if r["last_used_at"] else None,
                    "revoked": bool(r["revoked"]),
                }
                for r in rows
            ]
        }


@app.post("/api-keys")
def create_api_key(payload: CreateApiKeyRequest, x_api_key: Optional[str] = Header(default=None)) -> dict[str, Any]:
    caller_tenant = _resolve_tenant(x_api_key)
    target_tenant = payload.tenant_id.strip() if (payload.tenant_id and not x_api_key and not _auth_required()) else caller_tenant
    name = payload.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="API key name is required")
    plaintext, prefix, key_hash = db.generate_api_key()
    key_id = f"key_{uuid.uuid4().hex[:8]}"
    now = db.utc_now_iso()
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO api_keys (id, tenant_id, name, key_prefix, key_hash, created_at, revoked) VALUES (?, ?, ?, ?, ?, ?, 0)",
            (key_id, target_tenant, name, prefix, key_hash, now),
        )
    return {
        "id": key_id,
        "tenant_id": target_tenant,
        "name": name,
        "key_prefix": prefix,
        "secret": plaintext,  # Shown exactly once
        "created_at": now,
        "revoked": False,
    }


@app.delete("/api-keys/{key_id}")
def revoke_api_key(key_id: str, x_api_key: Optional[str] = Header(default=None)) -> dict[str, Any]:
    tenant_id = _resolve_tenant(x_api_key)
    with db.connect() as conn:
        cur = conn.execute(
            "UPDATE api_keys SET revoked = 1 WHERE id = ? AND tenant_id = ?",
            (key_id, tenant_id),
        )
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="API key not found")
    return {"revoked": True, "id": key_id}


# ── Webhooks & Alerts (SSRF-protected) ───────────────────────────────────────

@app.get("/webhooks")
def list_webhooks(x_api_key: Optional[str] = Header(default=None)) -> dict[str, Any]:
    tenant_id = _resolve_tenant(x_api_key)
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT * FROM webhooks WHERE tenant_id = ? ORDER BY created_at DESC",
            (tenant_id,),
        ).fetchall()
        return {
            "webhooks": [
                {
                    "id": r["id"],
                    "name": r["name"],
                    "provider": r["provider"],
                    "url": r["url"],
                    "events": db.json_loads(r["events_json"], []),
                    "enabled": bool(r["enabled"]),
                    "created_at": str(r["created_at"]) if r["created_at"] else None,
                }
                for r in rows
            ]
        }


@app.post("/webhooks")
def create_webhook(payload: CreateWebhookRequest, x_api_key: Optional[str] = Header(default=None)) -> dict[str, Any]:
    tenant_id = _resolve_tenant(x_api_key)
    safe, reason = validate_webhook_url(payload.url)
    if not safe:
        raise HTTPException(status_code=400, detail=f"Invalid webhook URL (SSRF check failed): {reason}")

    wh_id = f"wh_{uuid.uuid4().hex[:8]}"
    now = db.utc_now_iso()
    with db.connect() as conn:
        conn.execute(
            """
            INSERT INTO webhooks (id, tenant_id, name, provider, url, events_json, enabled, created_at)
            VALUES (?, ?, ?, ?, ?, ?, 1, ?)
            """,
            (wh_id, tenant_id, payload.name.strip(), payload.provider, payload.url.strip(), db.json_dumps(payload.events), now),
        )
    return {
        "id": wh_id,
        "name": payload.name.strip(),
        "provider": payload.provider,
        "url": payload.url.strip(),
        "events": payload.events,
        "enabled": True,
        "created_at": now,
    }


@app.patch("/webhooks/{webhook_id}")
def update_webhook(
    webhook_id: str,
    payload: UpdateWebhookRequest,
    x_api_key: Optional[str] = Header(default=None),
) -> dict[str, Any]:
    tenant_id = _resolve_tenant(x_api_key)
    if payload.url is not None:
        safe, reason = validate_webhook_url(payload.url)
        if not safe:
            raise HTTPException(status_code=400, detail=f"Invalid webhook URL (SSRF check failed): {reason}")
    with db.connect() as conn:
        row = conn.execute(
            "SELECT * FROM webhooks WHERE id = ? AND tenant_id = ?",
            (webhook_id, tenant_id),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Webhook not found")
        enabled = row["enabled"] if payload.enabled is None else (1 if payload.enabled else 0)
        url = row["url"] if payload.url is None else payload.url.strip()
        name = row["name"] if payload.name is None else payload.name.strip()
        conn.execute(
            "UPDATE webhooks SET enabled = ?, url = ?, name = ? WHERE id = ? AND tenant_id = ?",
            (enabled, url, name, webhook_id, tenant_id),
        )
        updated = conn.execute("SELECT * FROM webhooks WHERE id = ?", (webhook_id,)).fetchone()
        return {
            "id": updated["id"],
            "name": updated["name"],
            "provider": updated["provider"],
            "url": updated["url"],
            "events": db.json_loads(updated["events_json"], []),
            "enabled": bool(updated["enabled"]),
            "created_at": str(updated["created_at"]) if updated["created_at"] else None,
        }


@app.delete("/webhooks/{webhook_id}")
def delete_webhook(webhook_id: str, x_api_key: Optional[str] = Header(default=None)) -> dict[str, Any]:
    tenant_id = _resolve_tenant(x_api_key)
    with db.connect() as conn:
        cur = conn.execute(
            "DELETE FROM webhooks WHERE id = ? AND tenant_id = ?",
            (webhook_id, tenant_id),
        )
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Webhook not found")
    return {"deleted": True, "id": webhook_id}


@app.post("/webhooks/{webhook_id}/test")
def test_webhook(webhook_id: str, x_api_key: Optional[str] = Header(default=None)) -> dict[str, Any]:
    tenant_id = _resolve_tenant(x_api_key)
    logs = dispatch_alerts(
        event_type="webhook.test",
        workflow_id="run_test_ping",
        workflow_name="savestate_healthcheck",
        step_name="ping_alert_channel",
        error_message="Test notification triggered from Savestate dashboard.",
        attempts=1,
        is_permanent=False,
        target_webhook_id=webhook_id,
        tenant_id=tenant_id,
    )
    if not logs:
        raise HTTPException(status_code=404, detail="Webhook not found")
    return {"delivery": logs[0]}


@app.get("/alerts")
def list_alerts(
    limit: int = Query(default=40, ge=1, le=200),
    x_api_key: Optional[str] = Header(default=None),
) -> dict[str, Any]:
    tenant_id = _resolve_tenant(x_api_key)
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT * FROM alert_logs WHERE tenant_id = ? ORDER BY created_at DESC LIMIT ?",
            (tenant_id, limit),
        ).fetchall()
        return {
            "alerts": [
                {
                    "id": r["id"],
                    "webhook_id": r["webhook_id"],
                    "workflow_id": r["workflow_id"],
                    "step_name": r["step_name"],
                    "event_type": r["event_type"],
                    "status_code": r["status_code"],
                    "delivered": bool(r["delivered"]),
                    "payload": db.json_loads(r["payload_json"], {}),
                    "response_excerpt": r["response_excerpt"],
                    "created_at": str(r["created_at"]) if r["created_at"] else None,
                }
                for r in rows
            ]
        }
