from __future__ import annotations

import hashlib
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
from .alerts import dispatch_alerts
from .seed import seed_if_empty


@asynccontextmanager
async def lifespan(_: FastAPI):
    db.init_db()
    seed_if_empty()
    yield


import inspect

_fastapi_kwargs: dict[str, Any] = {
    "title": "Savestate Engine",
    "description": "Durable execution engine: step checkpointing, idempotency keys, smart retries, replay & webhook alerts.",
    "version": "0.1.0",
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
    outcome: str = "succeed"  # succeed | fail_502 | fail_400


class DemoRunRequest(BaseModel):
    pipeline_name: str = "ai_invoice_pipeline"
    failure_mode: str = "timeout_502"  # timeout_502 | rate_limit_429 | permanent_400 | clean_pass
    customer_email: str = "alex@meridian.ai"
    amount_usd: float = 299.0


class CreateApiKeyRequest(BaseModel):
    name: str


class CreateWebhookRequest(BaseModel):
    name: str
    provider: str = "slack"  # slack | discord | generic
    url: str
    events: list[str] = Field(default_factory=lambda: ["workflow.failed", "step.permanent_error"])


class UpdateWebhookRequest(BaseModel):
    enabled: Optional[bool] = None
    url: Optional[str] = None
    name: Optional[str] = None


# ── Helpers ──────────────────────────────────────────────────────────────────

def _touch_api_key_if_present(x_api_key: Optional[str]) -> None:
    require_auth = os.environ.get("SAVESTATE_REQUIRE_AUTH", "false").lower() in ("1", "true", "yes")
    if not x_api_key:
        if require_auth:
            raise HTTPException(status_code=401, detail="Missing Savestate X-API-Key header")
        return
    h = db.hash_api_key(x_api_key)
    with db.connect() as conn:
        row = conn.execute("SELECT id, revoked FROM api_keys WHERE key_hash = ?", (h,)).fetchone()
        if row is None or row["revoked"]:
            raise HTTPException(status_code=401, detail="Invalid or revoked Savestate API key")
        conn.execute("UPDATE api_keys SET last_used_at = ? WHERE id = ?", (db.utc_now_iso(), row["id"]))


def _fetch_run_with_steps(run_id: str) -> dict[str, Any]:
    with db.connect() as conn:
        wf = conn.execute("SELECT * FROM workflows WHERE id = ?", (run_id,)).fetchone()
        if wf is None:
            raise HTTPException(status_code=404, detail=f"Workflow run '{run_id}' not found")
        step_rows = conn.execute(
            "SELECT * FROM steps WHERE workflow_id = ? ORDER BY step_index ASC, id ASC",
            (run_id,),
        ).fetchall()
        return db.serialize_workflow(wf, [db.serialize_step(s) for s in step_rows])


def _recompute_summary(conn: Any) -> dict[str, Any]:
    total_runs = conn.execute("SELECT COUNT(*) FROM workflows").fetchone()[0]
    failed_count = conn.execute("SELECT COUNT(*) FROM workflows WHERE status = 'failed'").fetchone()[0]
    retrying_count = conn.execute("SELECT COUNT(*) FROM workflows WHERE status = 'retrying'").fetchone()[0]
    running_count = conn.execute("SELECT COUNT(*) FROM workflows WHERE status = 'running'").fetchone()[0]
    completed_count = conn.execute("SELECT COUNT(*) FROM workflows WHERE status = 'completed'").fetchone()[0]
    sums = conn.execute(
        """
        SELECT
            COALESCE(SUM(saved_cost_usd), 0) AS saved_cost,
            COALESCE(SUM(saved_llm_calls), 0) AS saved_llm,
            COALESCE(SUM(saved_tokens), 0) AS saved_tokens,
            COALESCE(SUM(saved_ms), 0) AS saved_ms
        FROM workflows
        """
    ).fetchone()
    cache_hits = conn.execute("SELECT COALESCE(SUM(cache_hits), 0) FROM steps").fetchone()[0]
    return {
        "total_runs": int(total_runs),
        "failed_count": int(failed_count),
        "retrying_count": int(retrying_count),
        "running_count": int(running_count),
        "completed_count": int(completed_count),
        "saved_cost_usd": round(float(sums["saved_cost"]), 4),
        "saved_llm_calls": int(sums["saved_llm"]),
        "saved_tokens": int(sums["saved_tokens"]),
        "saved_ms": int(sums["saved_ms"]),
        "duplicates_blocked": int(cache_hits),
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
def health() -> dict[str, str]:
    return {"status": "ok", "service": "savestate-engine", "storage": "sqlite"}


# ── Runs & Steps ─────────────────────────────────────────────────────────────

@app.post("/runs")
def create_run(payload: CreateRunRequest, x_api_key: Optional[str] = Header(default=None)) -> dict[str, Any]:
    _touch_api_key_if_present(x_api_key)
    run_id = payload.id or f"run_{uuid.uuid4().hex[:10]}"
    now = db.utc_now_iso()
    with db.connect() as conn:
        existing = conn.execute("SELECT * FROM workflows WHERE id = ?", (run_id,)).fetchone()
        if existing is None:
            conn.execute(
                """
                INSERT INTO workflows (id, name, status, trigger_source, started_at, metadata_json)
                VALUES (?, ?, 'running', ?, ?, ?)
                """,
                (run_id, payload.name, payload.trigger_source, now, db.json_dumps(payload.metadata)),
            )
        else:
            conn.execute(
                "UPDATE workflows SET status = 'running', finished_at = NULL WHERE id = ?",
                (run_id,),
            )
    return _fetch_run_with_steps(run_id)


@app.patch("/runs/{run_id}")
def update_run(run_id: str, payload: UpdateRunRequest, x_api_key: Optional[str] = Header(default=None)) -> dict[str, Any]:
    _touch_api_key_if_present(x_api_key)
    with db.connect() as conn:
        row = conn.execute("SELECT * FROM workflows WHERE id = ?", (run_id,)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Workflow run not found")
        duration = conn.execute(
            "SELECT COALESCE(SUM(duration_ms), 0) FROM steps WHERE workflow_id = ?",
            (run_id,),
        ).fetchone()[0]
        finished = db.utc_now_iso() if payload.status in ("completed", "failed") else None
        conn.execute(
            "UPDATE workflows SET status = ?, finished_at = ?, duration_ms = ? WHERE id = ?",
            (payload.status, finished, int(duration), run_id),
        )
    return _fetch_run_with_steps(run_id)


@app.get("/runs")
def list_runs(
    status: Optional[str] = Query(default=None),
    q: Optional[str] = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
) -> dict[str, Any]:
    with db.connect() as conn:
        sql = "SELECT * FROM workflows"
        clauses: list[str] = []
        params: list[Any] = []
        if status and status != "all":
            clauses.append("status = ?")
            params.append(status)
        if q:
            clauses.append("(id LIKE ? OR name LIKE ? OR metadata_json LIKE ?)")
            like = f"%{q}%"
            params.extend([like, like, like])
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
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

        return {"runs": runs, "summary": _recompute_summary(conn)}


@app.get("/runs/{run_id}")
def get_run(run_id: str) -> dict[str, Any]:
    return _fetch_run_with_steps(run_id)


@app.get("/runs/{run_id}/steps")
def get_run_steps(run_id: str) -> dict[str, Any]:
    run = _fetch_run_with_steps(run_id)
    return {"workflow_id": run_id, "status": run["status"], "steps": run["steps"]}


@app.delete("/runs/{run_id}")
def delete_run(run_id: str, x_api_key: Optional[str] = Header(default=None)) -> dict[str, Any]:
    _touch_api_key_if_present(x_api_key)
    with db.connect() as conn:
        cur = conn.execute("DELETE FROM workflows WHERE id = ?", (run_id,))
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
    _touch_api_key_if_present(x_api_key)
    now = db.utc_now_iso()

    with db.connect() as conn:
        wf = conn.execute("SELECT * FROM workflows WHERE id = ?", (run_id,)).fetchone()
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
                WHERE id = ?
                """,
                (payload.estimated_cost_usd, 1 if payload.is_llm_step else 0, payload.llm_tokens, dur, run_id),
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
                conn.execute("UPDATE workflows SET status = 'retrying' WHERE id = ?", (run_id,))
            else:
                conn.execute(
                    "UPDATE workflows SET status = 'failed', finished_at = ? WHERE id = ?",
                    (now, run_id),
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
        )
    return {"ok": True}


# ── Replay from Step X ───────────────────────────────────────────────────────

@app.post("/runs/{run_id}/replay")
def replay_run(
    run_id: str,
    payload: ReplayRequest,
    x_api_key: Optional[str] = Header(default=None),
) -> dict[str, Any]:
    _touch_api_key_if_present(x_api_key)
    now = db.utc_now_iso()
    should_alert = False
    alert_step: Optional[str] = None
    alert_msg: Optional[str] = None
    alert_attempts = 1
    alert_permanent = False
    wf_name = ""

    with db.connect() as conn:
        wf = conn.execute("SELECT * FROM workflows WHERE id = ?", (run_id,)).fetchone()
        if wf is None:
            raise HTTPException(status_code=404, detail=f"Workflow run '{run_id}' not found")
        wf_name = wf["name"]
        meta = db.json_loads(wf["metadata_json"], {})
        customer_email = meta.get("customer_email", "ops@customer.io")
        amount_usd = float(meta.get("amount_usd", 299.0))

        steps = conn.execute(
            "SELECT * FROM steps WHERE workflow_id = ? ORDER BY step_index ASC, id ASC",
            (run_id,),
        ).fetchall()
        if not steps:
            raise HTTPException(status_code=400, detail="Run has no recorded steps to replay")

        # Determine starting index
        start_idx = 0
        if payload.from_step:
            matched = [s for s in steps if s["step_name"] == payload.from_step]
            if not matched:
                raise HTTPException(status_code=404, detail=f"Step '{payload.from_step}' not found in run")
            start_idx = int(matched[0]["step_index"])
        else:
            first_bad = next((s for s in steps if s["status"] in ("failed", "retrying", "pending")), None)
            start_idx = int(first_bad["step_index"]) if first_bad else 0

        resumed_step_name = next((s["step_name"] for s in steps if int(s["step_index"]) == start_idx), steps[0]["step_name"])

        added_cost = 0.0
        added_llm = 0
        added_tokens = 0
        added_ms = 0
        total_duration = 0

        for s in steps:
            idx = int(s["step_index"])
            if idx < start_idx and s["status"] in ("succeeded", "cached"):
                # Checkpoint hit! Never re-run, never double-charge.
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
                            f"Replay failed at step '{s['step_name']}': {err_msg}",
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
                        WHERE id = ?
                        """,
                        (now, total_duration, added_cost, added_llm, added_tokens, added_ms, resumed_step_name, run_id),
                    )
                    break

                # Step succeeds on replay!
                attempts = int(s["attempt_count"] or 0) + 1
                step_dur = random.randint(140, 620) if not s["is_llm_step"] else random.randint(1400, 2300)
                existing_out = db.json_loads(s["output_json"])
                out_obj = existing_out if (existing_out and s["status"] == "succeeded") else _demo_step_output(s["step_name"], customer_email, amount_usd)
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
                WHERE id = ?
                """,
                (now, total_duration, added_cost, added_llm, added_tokens, added_ms, resumed_step_name, run_id),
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
        )

    result = _fetch_run_with_steps(run_id)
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
def trigger_demo_run(payload: DemoRunRequest) -> dict[str, Any]:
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
            INSERT INTO workflows (id, name, status, trigger_source, started_at, metadata_json)
            VALUES (?, ?, 'running', 'live_simulator', ?, ?)
            """,
            (
                run_id,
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
                err_msg = "Stripe API Gateway Timeout (502 Bad Gateway) — paused at Step 4. Steps 1–3 safely checkpointed."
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
            "UPDATE workflows SET status = ?, finished_at = ?, duration_ms = ? WHERE id = ?",
            (wf_status, None if wf_status == "retrying" else t_iso(cursor_ms), cursor_ms, run_id),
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
        )

    return _fetch_run_with_steps(run_id)


# ── API Keys ─────────────────────────────────────────────────────────────────

@app.get("/api-keys")
def list_api_keys() -> dict[str, Any]:
    with db.connect() as conn:
        rows = conn.execute("SELECT id, name, key_prefix, created_at, last_used_at, revoked FROM api_keys ORDER BY created_at DESC").fetchall()
        return {
            "api_keys": [
                {
                    "id": r["id"],
                    "name": r["name"],
                    "key_prefix": r["key_prefix"],
                    "created_at": r["created_at"],
                    "last_used_at": r["last_used_at"],
                    "revoked": bool(r["revoked"]),
                }
                for r in rows
            ]
        }


@app.post("/api-keys")
def create_api_key(payload: CreateApiKeyRequest) -> dict[str, Any]:
    name = payload.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="API key name is required")
    plaintext, prefix, key_hash = db.generate_api_key()
    key_id = f"key_{uuid.uuid4().hex[:8]}"
    now = db.utc_now_iso()
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO api_keys (id, name, key_prefix, key_hash, created_at, revoked) VALUES (?, ?, ?, ?, ?, 0)",
            (key_id, name, prefix, key_hash, now),
        )
    return {
        "id": key_id,
        "name": name,
        "key_prefix": prefix,
        "secret": plaintext,  # Shown exactly once
        "created_at": now,
        "revoked": False,
    }


@app.delete("/api-keys/{key_id}")
def revoke_api_key(key_id: str) -> dict[str, Any]:
    with db.connect() as conn:
        cur = conn.execute("UPDATE api_keys SET revoked = 1 WHERE id = ?", (key_id,))
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="API key not found")
    return {"revoked": True, "id": key_id}


# ── Webhooks & Alerts ────────────────────────────────────────────────────────

@app.get("/webhooks")
def list_webhooks() -> dict[str, Any]:
    with db.connect() as conn:
        rows = conn.execute("SELECT * FROM webhooks ORDER BY created_at DESC").fetchall()
        return {
            "webhooks": [
                {
                    "id": r["id"],
                    "name": r["name"],
                    "provider": r["provider"],
                    "url": r["url"],
                    "events": db.json_loads(r["events_json"], []),
                    "enabled": bool(r["enabled"]),
                    "created_at": r["created_at"],
                }
                for r in rows
            ]
        }


@app.post("/webhooks")
def create_webhook(payload: CreateWebhookRequest) -> dict[str, Any]:
    wh_id = f"wh_{uuid.uuid4().hex[:8]}"
    now = db.utc_now_iso()
    with db.connect() as conn:
        conn.execute(
            """
            INSERT INTO webhooks (id, name, provider, url, events_json, enabled, created_at)
            VALUES (?, ?, ?, ?, ?, 1, ?)
            """,
            (wh_id, payload.name.strip(), payload.provider, payload.url.strip(), db.json_dumps(payload.events), now),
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
def update_webhook(webhook_id: str, payload: UpdateWebhookRequest) -> dict[str, Any]:
    with db.connect() as conn:
        row = conn.execute("SELECT * FROM webhooks WHERE id = ?", (webhook_id,)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Webhook not found")
        enabled = row["enabled"] if payload.enabled is None else (1 if payload.enabled else 0)
        url = row["url"] if payload.url is None else payload.url.strip()
        name = row["name"] if payload.name is None else payload.name.strip()
        conn.execute(
            "UPDATE webhooks SET enabled = ?, url = ?, name = ? WHERE id = ?",
            (enabled, url, name, webhook_id),
        )
        updated = conn.execute("SELECT * FROM webhooks WHERE id = ?", (webhook_id,)).fetchone()
        return {
            "id": updated["id"],
            "name": updated["name"],
            "provider": updated["provider"],
            "url": updated["url"],
            "events": db.json_loads(updated["events_json"], []),
            "enabled": bool(updated["enabled"]),
            "created_at": updated["created_at"],
        }


@app.delete("/webhooks/{webhook_id}")
def delete_webhook(webhook_id: str) -> dict[str, Any]:
    with db.connect() as conn:
        cur = conn.execute("DELETE FROM webhooks WHERE id = ?", (webhook_id,))
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Webhook not found")
    return {"deleted": True, "id": webhook_id}


@app.post("/webhooks/{webhook_id}/test")
def test_webhook(webhook_id: str) -> dict[str, Any]:
    logs = dispatch_alerts(
        event_type="webhook.test",
        workflow_id="run_test_ping",
        workflow_name="savestate_healthcheck",
        step_name="ping_alert_channel",
        error_message="Test notification triggered from Savestate dashboard.",
        attempts=1,
        is_permanent=False,
        target_webhook_id=webhook_id,
    )
    if not logs:
        raise HTTPException(status_code=404, detail="Webhook not found")
    return {"delivery": logs[0]}


@app.get("/alerts")
def list_alerts(limit: int = Query(default=40, ge=1, le=200)) -> dict[str, Any]:
    with db.connect() as conn:
        rows = conn.execute("SELECT * FROM alert_logs ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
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
                    "created_at": r["created_at"],
                }
                for r in rows
            ]
        }
