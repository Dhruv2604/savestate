from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional
import urllib.error
import urllib.request

from .errors import WorkflowVersionMismatchError
from .state import can_transition


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def utc_now_iso() -> str:
    return utc_now().isoformat()


def safe_json_dumps(value: Any) -> str:
    return json.dumps(value, default=str, sort_keys=True)


class LocalSQLiteBackend:
    """Zero-infrastructure local SQLite checkpoint, lease, worker & durable job store."""

    def __init__(self, db_path: str | Path = "savestate_local.db") -> None:
        self.db_path = str(db_path)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS workflows (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    workflow_version TEXT NOT NULL DEFAULT 'v1',
                    status TEXT NOT NULL,
                    started_at TEXT NOT NULL,
                    finished_at TEXT,
                    saved_cost_usd REAL NOT NULL DEFAULT 0,
                    saved_llm_calls INTEGER NOT NULL DEFAULT 0,
                    saved_tokens INTEGER NOT NULL DEFAULT 0,
                    metadata_json TEXT NOT NULL DEFAULT '{}'
                );

                CREATE TABLE IF NOT EXISTS steps (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    workflow_id TEXT NOT NULL,
                    step_index INTEGER NOT NULL DEFAULT 0,
                    step_name TEXT NOT NULL,
                    status TEXT NOT NULL,
                    input_json TEXT,
                    output_json TEXT,
                    error_message TEXT,
                    error_type TEXT,
                    error_trace TEXT,
                    is_permanent_error INTEGER NOT NULL DEFAULT 0,
                    attempt_count INTEGER NOT NULL DEFAULT 0,
                    max_retries INTEGER NOT NULL DEFAULT 3,
                    next_retry_at TEXT,
                    retry_schedule_json TEXT NOT NULL DEFAULT '[]',
                    idempotency_key TEXT NOT NULL,
                    estimated_cost_usd REAL NOT NULL DEFAULT 0,
                    llm_tokens INTEGER NOT NULL DEFAULT 0,
                    is_llm_step INTEGER NOT NULL DEFAULT 0,
                    duration_ms INTEGER NOT NULL DEFAULT 0,
                    cache_hits INTEGER NOT NULL DEFAULT 0,
                    lease_owner TEXT,
                    lease_expires_at TEXT,
                    started_at TEXT,
                    finished_at TEXT,
                    UNIQUE(workflow_id, step_name),
                    UNIQUE(workflow_id, idempotency_key)
                );

                CREATE TABLE IF NOT EXISTS replay_jobs (
                    id TEXT PRIMARY KEY,
                    workflow_id TEXT NOT NULL,
                    workflow_name TEXT NOT NULL,
                    from_step TEXT,
                    reason TEXT NOT NULL DEFAULT 'replay',
                    status TEXT NOT NULL DEFAULT 'queued',
                    payload_json TEXT NOT NULL DEFAULT '{}',
                    run_after TEXT NOT NULL,
                    worker_id TEXT,
                    lease_expires_at TEXT,
                    claimed_at TEXT,
                    finished_at TEXT,
                    error_message TEXT,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS workers (
                    id TEXT PRIMARY KEY,
                    hostname TEXT,
                    workflow_names_json TEXT NOT NULL DEFAULT '[]',
                    status TEXT NOT NULL DEFAULT 'online',
                    last_heartbeat_at TEXT NOT NULL,
                    started_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS execution_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    workflow_id TEXT NOT NULL,
                    step_name TEXT,
                    level TEXT NOT NULL DEFAULT 'info',
                    message TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                """
            )
            # Lightweight migrations for older local DBs
            for tbl, col, ddl in (
                ("workflows", "workflow_version", "TEXT NOT NULL DEFAULT 'v1'"),
                ("steps", "lease_owner", "TEXT"),
                ("steps", "lease_expires_at", "TEXT"),
                ("replay_jobs", "lease_expires_at", "TEXT"),
            ):
                cols = {r["name"] for r in conn.execute(f"PRAGMA table_info({tbl})").fetchall()}
                if col not in cols:
                    conn.execute(f"ALTER TABLE {tbl} ADD COLUMN {col} {ddl}")

    def ensure_workflow(
        self,
        workflow_id: str,
        name: str,
        metadata: Optional[dict[str, Any]] = None,
        workflow_version: str = "v1",
        on_version_mismatch: str = "error",
    ) -> dict[str, Any]:
        now = utc_now_iso()
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM workflows WHERE id = ?", (workflow_id,)).fetchone()
            if row is None:
                conn.execute(
                    """
                    INSERT INTO workflows (id, name, workflow_version, status, started_at, metadata_json)
                    VALUES (?, ?, ?, 'running', ?, ?)
                    """,
                    (workflow_id, name, workflow_version, now, safe_json_dumps(metadata or {})),
                )
            else:
                stored_ver = row["workflow_version"] or "v1"
                if stored_ver != workflow_version:
                    if on_version_mismatch == "reset":
                        conn.execute("DELETE FROM steps WHERE workflow_id = ?", (workflow_id,))
                        conn.execute(
                            "UPDATE workflows SET workflow_version = ?, status = 'running', finished_at = NULL WHERE id = ?",
                            (workflow_version, workflow_id),
                        )
                    else:
                        raise WorkflowVersionMismatchError(workflow_id, stored_ver, workflow_version)
                else:
                    conn.execute(
                        "UPDATE workflows SET status = 'running', finished_at = NULL WHERE id = ?",
                        (workflow_id,),
                    )
            row = conn.execute("SELECT * FROM workflows WHERE id = ?", (workflow_id,)).fetchone()
            return dict(row)

    def finish_workflow(self, workflow_id: str, status: str) -> None:
        with self._connect() as conn:
            row = conn.execute("SELECT status FROM workflows WHERE id = ?", (workflow_id,)).fetchone()
            if row and not can_transition(row["status"], status):
                return
            finished = utc_now_iso() if status in ("completed", "failed", "cancelled") else None
            conn.execute(
                "UPDATE workflows SET status = ?, finished_at = ? WHERE id = ?",
                (status, finished, workflow_id),
            )

    def get_step(
        self,
        workflow_id: str,
        step_name: str,
        idempotency_key: str,
    ) -> Optional[dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM steps
                WHERE workflow_id = ? AND (step_name = ? OR idempotency_key = ?)
                LIMIT 1
                """,
                (workflow_id, step_name, idempotency_key),
            ).fetchone()
            return dict(row) if row else None

    def record_cache_hit(
        self,
        workflow_id: str,
        step_name: str,
        estimated_cost_usd: float,
        llm_tokens: int,
        is_llm_step: bool,
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE steps
                SET cache_hits = cache_hits + 1
                WHERE workflow_id = ? AND step_name = ?
                """,
                (workflow_id, step_name),
            )
            conn.execute(
                """
                UPDATE workflows
                SET saved_cost_usd = saved_cost_usd + ?,
                    saved_llm_calls = saved_llm_calls + ?,
                    saved_tokens = saved_tokens + ?
                WHERE id = ?
                """,
                (max(0.0, estimated_cost_usd), 1 if is_llm_step else 0, max(0, llm_tokens), workflow_id),
            )

    def start_step(
        self,
        workflow_id: str,
        step_name: str,
        step_index: int,
        idempotency_key: str,
        input_payload_raw: str,
        max_retries: int,
        estimated_cost_usd: float,
        llm_tokens: int,
        is_llm_step: bool,
        lease_owner: Optional[str] = None,
        lease_seconds: float = 120.0,
    ) -> int:
        now_dt = utc_now()
        now = now_dt.isoformat()
        lease_exp = (now_dt + timedelta(seconds=lease_seconds)).isoformat()
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            existing = conn.execute(
                "SELECT id, status, attempt_count, lease_owner, lease_expires_at FROM steps WHERE workflow_id = ? AND step_name = ?",
                (workflow_id, step_name),
            ).fetchone()
            if existing is None:
                conn.execute(
                    """
                    INSERT INTO steps (
                        workflow_id, step_index, step_name, status, input_json, attempt_count,
                        max_retries, idempotency_key, estimated_cost_usd, llm_tokens,
                        is_llm_step, lease_owner, lease_expires_at, started_at
                    ) VALUES (?, ?, ?, 'running', ?, 1, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        workflow_id,
                        step_index,
                        step_name,
                        input_payload_raw,
                        max_retries,
                        idempotency_key,
                        estimated_cost_usd,
                        llm_tokens,
                        1 if is_llm_step else 0,
                        lease_owner or "local",
                        lease_exp,
                        now,
                    ),
                )
                return 1
            # Reject concurrent execution if another active worker holds an unexpired lease
            if (
                existing["status"] == "running"
                and existing["lease_expires_at"]
                and existing["lease_expires_at"] > now
                and existing["lease_owner"]
                and existing["lease_owner"] != (lease_owner or "local")
            ):
                from .errors import IdempotencyViolationError

                raise IdempotencyViolationError(
                    f"Step '{step_name}' in execution '{workflow_id}' is currently leased by worker '{existing['lease_owner']}'"
                )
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
                    lease_owner = ?,
                    lease_expires_at = ?,
                    started_at = ?
                WHERE id = ?
                """,
                (input_payload_raw, next_attempt, lease_owner or "local", lease_exp, now, existing["id"]),
            )
            return next_attempt

    def succeed_step(
        self,
        workflow_id: str,
        step_name: str,
        output_payload_raw: str,
        duration_ms: int,
    ) -> None:
        with self._connect() as conn:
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
                    lease_owner = NULL,
                    lease_expires_at = NULL,
                    finished_at = ?
                WHERE workflow_id = ? AND step_name = ?
                """,
                (output_payload_raw, duration_ms, utc_now_iso(), workflow_id, step_name),
            )

    def fail_step(
        self,
        workflow_id: str,
        step_name: str,
        error_message: str,
        error_type: str,
        error_trace: str,
        is_permanent: bool,
        will_retry: bool,
        next_retry_at: Optional[str],
        retry_schedule: list[float],
        duration_ms: int,
    ) -> None:
        status = "retrying" if will_retry else "failed"
        with self._connect() as conn:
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
                    lease_owner = NULL,
                    lease_expires_at = NULL,
                    finished_at = ?
                WHERE workflow_id = ? AND step_name = ?
                """,
                (
                    status,
                    error_message,
                    error_type,
                    error_trace,
                    1 if is_permanent else 0,
                    next_retry_at,
                    safe_json_dumps(retry_schedule),
                    duration_ms,
                    utc_now_iso() if not will_retry else None,
                    workflow_id,
                    step_name,
                ),
            )

    def append_log(self, workflow_id: str, message: str, *, step_name: Optional[str] = None, level: str = "info") -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO execution_logs (workflow_id, step_name, level, message, created_at) VALUES (?, ?, ?, ?, ?)",
                (workflow_id, step_name, level, message, utc_now_iso()),
            )

    def register_worker(self, worker_id: str, workflow_names: list[str], hostname: str = "local") -> None:
        now = utc_now_iso()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO workers (id, hostname, workflow_names_json, status, last_heartbeat_at, started_at)
                VALUES (?, ?, ?, 'online', ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    hostname = excluded.hostname,
                    workflow_names_json = excluded.workflow_names_json,
                    status = 'online',
                    last_heartbeat_at = excluded.last_heartbeat_at
                """,
                (worker_id, hostname, safe_json_dumps(workflow_names), now, now),
            )

    def heartbeat_worker(self, worker_id: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE workers SET status = 'online', last_heartbeat_at = ? WHERE id = ?",
                (utc_now_iso(), worker_id),
            )

    def reclaim_expired_leases(self) -> int:
        now = utc_now_iso()
        with self._connect() as conn:
            cur = conn.execute(
                """
                UPDATE replay_jobs
                SET status = 'queued', worker_id = NULL, claimed_at = NULL, lease_expires_at = NULL
                WHERE status = 'claimed' AND lease_expires_at IS NOT NULL AND lease_expires_at <= ?
                """,
                (now,),
            )
            conn.execute(
                """
                UPDATE steps
                SET status = 'retrying', lease_owner = NULL, lease_expires_at = NULL
                WHERE status = 'running' AND lease_expires_at IS NOT NULL AND lease_expires_at <= ?
                """,
                (now,),
            )
            return int(cur.rowcount or 0)

    def enqueue_job(
        self,
        workflow_id: str,
        workflow_name: str,
        from_step: Optional[str] = None,
        reason: str = "retry",
        delay_seconds: float = 0.0,
        payload: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        job_id = f"job_{uuid.uuid4().hex[:10]}"
        now = utc_now()
        run_after = (now + timedelta(seconds=max(0.0, delay_seconds))).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO replay_jobs (
                    id, workflow_id, workflow_name, from_step, reason,
                    status, payload_json, run_after, created_at
                ) VALUES (?, ?, ?, ?, ?, 'queued', ?, ?, ?)
                """,
                (
                    job_id,
                    workflow_id,
                    workflow_name,
                    from_step,
                    reason,
                    safe_json_dumps(payload or {}),
                    run_after,
                    now.isoformat(),
                ),
            )
        return {"id": job_id, "workflow_id": workflow_id, "workflow_name": workflow_name, "run_after": run_after}

    def claim_job(
        self,
        worker_id: str,
        workflow_names: Optional[list[str]] = None,
        lease_seconds: float = 120.0,
    ) -> Optional[dict[str, Any]]:
        now_dt = utc_now()
        now = now_dt.isoformat()
        lease_exp = (now_dt + timedelta(seconds=lease_seconds)).isoformat()
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            sql = "SELECT * FROM replay_jobs WHERE status = 'queued' AND run_after <= ?"
            params: list[Any] = [now]
            if workflow_names:
                placeholders = ",".join("?" for _ in workflow_names)
                sql += f" AND workflow_name IN ({placeholders})"
                params.extend(workflow_names)
            sql += " ORDER BY run_after ASC, created_at ASC LIMIT 1"
            row = conn.execute(sql, params).fetchone()
            if row is None:
                return None
            cur = conn.execute(
                """
                UPDATE replay_jobs
                SET status = 'claimed', worker_id = ?, claimed_at = ?, lease_expires_at = ?
                WHERE id = ? AND status = 'queued'
                """,
                (worker_id, now, lease_exp, row["id"]),
            )
            if cur.rowcount == 0:
                return None
            d = dict(row)
            d["lease_expires_at"] = lease_exp
            d["payload"] = json.loads(d.get("payload_json") or "{}")
            return d

    def complete_job(
        self,
        job_id: str,
        status: str,
        error_message: Optional[str] = None,
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE replay_jobs SET status = ?, finished_at = ?, lease_expires_at = NULL, error_message = ? WHERE id = ?",
                (status, utc_now_iso(), error_message, job_id),
            )


class HttpServerBackend:
    """Connects the Python SDK & SavestateWorker to the SaveState FastAPI server."""

    def __init__(self, api_url: str, api_key: Optional[str] = None, timeout: float = 10.0) -> None:
        self.api_url = api_url.rstrip("/")
        self.api_key = api_key
        self.timeout = timeout

    def _request(self, method: str, path: str, body: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        url = f"{self.api_url}{path}"
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["X-API-Key"] = self.api_key
        data = safe_json_dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read().decode("utf-8")
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            if exc.code == 409 and "version mismatch" in detail.lower():
                raise WorkflowVersionMismatchError("remote", "stored", "requested") from exc
            raise RuntimeError(f"SaveState server HTTP {exc.code} on {method} {path}: {detail}") from exc

    def ensure_workflow(
        self,
        workflow_id: str,
        name: str,
        metadata: Optional[dict[str, Any]] = None,
        workflow_version: str = "v1",
        on_version_mismatch: str = "error",
    ) -> dict[str, Any]:
        return self._request(
            "POST",
            "/runs",
            {
                "id": workflow_id,
                "name": name,
                "workflow_version": workflow_version,
                "on_version_mismatch": on_version_mismatch,
                "trigger_source": "python_sdk",
                "metadata": metadata or {},
            },
        )

    def finish_workflow(self, workflow_id: str, status: str) -> None:
        self._request("PATCH", f"/runs/{workflow_id}", {"status": status})

    def get_step(
        self,
        workflow_id: str,
        step_name: str,
        idempotency_key: str,
    ) -> Optional[dict[str, Any]]:
        res = self._request(
            "POST",
            f"/runs/{workflow_id}/steps/{step_name}/checkpoint",
            {"action": "check", "idempotency_key": idempotency_key},
        )
        return res.get("step")

    def record_cache_hit(
        self,
        workflow_id: str,
        step_name: str,
        estimated_cost_usd: float,
        llm_tokens: int,
        is_llm_step: bool,
    ) -> None:
        self._request(
            "POST",
            f"/runs/{workflow_id}/steps/{step_name}/checkpoint",
            {
                "action": "cache_hit",
                "estimated_cost_usd": estimated_cost_usd,
                "llm_tokens": llm_tokens,
                "is_llm_step": is_llm_step,
            },
        )

    def start_step(
        self,
        workflow_id: str,
        step_name: str,
        step_index: int,
        idempotency_key: str,
        input_payload_raw: str,
        max_retries: int,
        estimated_cost_usd: float,
        llm_tokens: int,
        is_llm_step: bool,
        lease_owner: Optional[str] = None,
        lease_seconds: float = 120.0,
    ) -> int:
        parsed_input = json.loads(input_payload_raw) if input_payload_raw else None
        res = self._request(
            "POST",
            f"/runs/{workflow_id}/steps/{step_name}/checkpoint",
            {
                "action": "start",
                "step_index": step_index,
                "idempotency_key": idempotency_key,
                "input": parsed_input,
                "max_retries": max_retries,
                "estimated_cost_usd": estimated_cost_usd,
                "llm_tokens": llm_tokens,
                "is_llm_step": is_llm_step,
                "lease_owner": lease_owner,
                "lease_seconds": lease_seconds,
            },
        )
        return int(res.get("attempt_count", 1))

    def succeed_step(
        self,
        workflow_id: str,
        step_name: str,
        output_payload_raw: str,
        duration_ms: int,
    ) -> None:
        parsed_output = json.loads(output_payload_raw) if output_payload_raw else None
        self._request(
            "POST",
            f"/runs/{workflow_id}/steps/{step_name}/checkpoint",
            {
                "action": "succeed",
                "output": parsed_output,
                "duration_ms": duration_ms,
            },
        )

    def fail_step(
        self,
        workflow_id: str,
        step_name: str,
        error_message: str,
        error_type: str,
        error_trace: str,
        is_permanent: bool,
        will_retry: bool,
        next_retry_at: Optional[str],
        retry_schedule: list[float],
        duration_ms: int,
    ) -> None:
        self._request(
            "POST",
            f"/runs/{workflow_id}/steps/{step_name}/checkpoint",
            {
                "action": "fail",
                "error_message": error_message,
                "error_type": error_type,
                "error_trace": error_trace,
                "is_permanent_error": is_permanent,
                "will_retry": will_retry,
                "next_retry_at": next_retry_at,
                "retry_schedule": retry_schedule,
                "duration_ms": duration_ms,
            },
        )

    def append_log(self, workflow_id: str, message: str, *, step_name: Optional[str] = None, level: str = "info") -> None:
        try:
            self._request(
                "POST",
                f"/runs/{workflow_id}/logs",
                {"step_name": step_name, "level": level, "message": message},
            )
        except Exception:
            pass

    def register_worker(self, worker_id: str, workflow_names: list[str], hostname: str = "remote") -> None:
        self._request(
            "POST",
            "/workers/heartbeat",
            {"worker_id": worker_id, "workflow_names": workflow_names, "hostname": hostname},
        )

    def heartbeat_worker(self, worker_id: str) -> None:
        self._request("POST", "/workers/heartbeat", {"worker_id": worker_id})

    def reclaim_expired_leases(self) -> int:
        res = self._request("POST", "/workers/reclaim-leases", {})
        return int(res.get("reclaimed", 0))

    def enqueue_job(
        self,
        workflow_id: str,
        workflow_name: str,
        from_step: Optional[str] = None,
        reason: str = "retry",
        delay_seconds: float = 0.0,
        payload: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        return self._request(
            "POST",
            "/jobs/enqueue",
            {
                "workflow_id": workflow_id,
                "workflow_name": workflow_name,
                "from_step": from_step,
                "reason": reason,
                "delay_seconds": delay_seconds,
                "payload": payload or {},
            },
        )

    def claim_job(
        self,
        worker_id: str,
        workflow_names: Optional[list[str]] = None,
        lease_seconds: float = 120.0,
    ) -> Optional[dict[str, Any]]:
        res = self._request(
            "POST",
            "/jobs/claim",
            {
                "worker_id": worker_id,
                "workflow_names": workflow_names or [],
                "lease_seconds": lease_seconds,
            },
        )
        return res.get("job")

    def complete_job(
        self,
        job_id: str,
        status: str,
        error_message: Optional[str] = None,
    ) -> None:
        self._request(
            "POST",
            f"/jobs/{job_id}/complete",
            {"status": status, "error_message": error_message},
        )
