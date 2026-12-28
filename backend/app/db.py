from __future__ import annotations

import hashlib
import json
import os
import secrets
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator, Optional

DEFAULT_DB_PATH = Path(__file__).resolve().parent.parent / "savestate.db"


def get_database_url() -> str:
    return os.environ.get("DATABASE_URL", "").strip()


def is_postgres() -> bool:
    url = get_database_url().lower()
    return url.startswith("postgres://") or url.startswith("postgresql://")


def storage_driver() -> str:
    return "postgresql" if is_postgres() else "sqlite"


def get_db_path() -> Path:
    custom = os.environ.get("SAVESTATE_DB_PATH")
    return Path(custom) if custom else DEFAULT_DB_PATH


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def hash_api_key(plaintext: str) -> str:
    return hashlib.sha256(plaintext.encode("utf-8")).hexdigest()


def generate_api_key() -> tuple[str, str, str]:
    token = secrets.token_urlsafe(24)
    plaintext = f"sv_live_{token}"
    prefix = plaintext[:16]
    return plaintext, prefix, hash_api_key(plaintext)


def json_dumps(val: Any) -> str:
    return json.dumps(val, default=str)


def json_loads(val: Any, fallback: Any = None) -> Any:
    if val is None:
        return fallback
    if isinstance(val, (dict, list)):
        return val
    try:
        return json.loads(val)
    except (TypeError, json.JSONDecodeError):
        return fallback


class _PGCursorWrapper:
    def __init__(self, cursor: Any) -> None:
        self._cur = cursor

    @property
    def rowcount(self) -> int:
        return int(self._cur.rowcount or 0)

    def fetchone(self) -> Any:
        return self._cur.fetchone()

    def fetchall(self) -> list[Any]:
        return list(self._cur.fetchall())


class _PGConnectionWrapper:
    """Thin psycopg v3 wrapper offering SQLite-compatible `?` placeholder translation."""

    def __init__(self, raw_conn: Any) -> None:
        self._conn = raw_conn

    def execute(self, sql: str, params: tuple[Any, ...] | list[Any] = ()) -> _PGCursorWrapper:
        pg_sql = sql.replace("?", "%s")
        # Translate SQLite INSERT OR IGNORE safely when used in seed
        if pg_sql.lstrip().upper().startswith("INSERT OR IGNORE INTO"):
            pg_sql = pg_sql.replace("INSERT OR IGNORE INTO", "INSERT INTO", 1) + " ON CONFLICT DO NOTHING"
        cur = self._conn.cursor()
        cur.execute(pg_sql, params or None)
        return _PGCursorWrapper(cur)

    def executescript(self, script: str) -> None:
        with self._conn.cursor() as cur:
            cur.execute(script)

    def commit(self) -> None:
        self._conn.commit()

    def rollback(self) -> None:
        self._conn.rollback()


@contextmanager
def connect() -> Iterator[Any]:
    if is_postgres():
        try:
            import psycopg  # type: ignore[import-not-found]
            from psycopg.rows import dict_row  # type: ignore[import-not-found]
        except ImportError as exc:
            raise RuntimeError(
                "DATABASE_URL points to PostgreSQL but psycopg is not installed. "
                "Install it with: pip install 'psycopg[binary]>=3.2.0'"
            ) from exc
        raw = psycopg.connect(get_database_url(), row_factory=dict_row)
        wrapper = _PGConnectionWrapper(raw)
        try:
            yield wrapper
            raw.commit()
        except Exception:
            raw.rollback()
            raise
        finally:
            raw.close()
        return

    path = get_db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), check_same_thread=False, timeout=10.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _ensure_sqlite_column(conn: sqlite3.Connection, table: str, column: str, ddl: str) -> None:
    cols = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    if column not in cols:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")


def init_db() -> None:
    if is_postgres():
        schema_path = Path(__file__).resolve().parent.parent / "schema.sql"
        ddl = schema_path.read_text(encoding="utf-8")
        with connect() as conn:
            conn.executescript(ddl)
        return

    with connect() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS api_keys (
                id TEXT PRIMARY KEY,
                tenant_id TEXT NOT NULL DEFAULT 'default',
                name TEXT NOT NULL,
                key_prefix TEXT NOT NULL,
                key_hash TEXT NOT NULL UNIQUE,
                created_at TEXT NOT NULL,
                last_used_at TEXT,
                revoked INTEGER NOT NULL DEFAULT 0
            );

            CREATE TABLE IF NOT EXISTS workflows (
                id TEXT PRIMARY KEY,
                tenant_id TEXT NOT NULL DEFAULT 'default',
                name TEXT NOT NULL,
                status TEXT NOT NULL,
                trigger_source TEXT NOT NULL DEFAULT 'python_sdk',
                started_at TEXT NOT NULL,
                finished_at TEXT,
                duration_ms INTEGER NOT NULL DEFAULT 0,
                saved_cost_usd REAL NOT NULL DEFAULT 0,
                saved_llm_calls INTEGER NOT NULL DEFAULT 0,
                saved_tokens INTEGER NOT NULL DEFAULT 0,
                saved_ms INTEGER NOT NULL DEFAULT 0,
                replay_count INTEGER NOT NULL DEFAULT 0,
                resumed_from_step TEXT,
                metadata_json TEXT NOT NULL DEFAULT '{}'
            );

            CREATE TABLE IF NOT EXISTS steps (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                workflow_id TEXT NOT NULL REFERENCES workflows(id) ON DELETE CASCADE,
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
                started_at TEXT,
                finished_at TEXT,
                duration_ms INTEGER NOT NULL DEFAULT 0,
                estimated_cost_usd REAL NOT NULL DEFAULT 0,
                llm_tokens INTEGER NOT NULL DEFAULT 0,
                is_llm_step INTEGER NOT NULL DEFAULT 0,
                cache_hits INTEGER NOT NULL DEFAULT 0,
                UNIQUE(workflow_id, step_name),
                UNIQUE(workflow_id, idempotency_key)
            );

            CREATE TABLE IF NOT EXISTS replay_jobs (
                id TEXT PRIMARY KEY,
                tenant_id TEXT NOT NULL DEFAULT 'default',
                workflow_id TEXT NOT NULL REFERENCES workflows(id) ON DELETE CASCADE,
                workflow_name TEXT NOT NULL,
                from_step TEXT,
                reason TEXT NOT NULL DEFAULT 'replay',
                status TEXT NOT NULL DEFAULT 'queued',
                payload_json TEXT NOT NULL DEFAULT '{}',
                run_after TEXT NOT NULL,
                worker_id TEXT,
                claimed_at TEXT,
                finished_at TEXT,
                error_message TEXT,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS webhooks (
                id TEXT PRIMARY KEY,
                tenant_id TEXT NOT NULL DEFAULT 'default',
                name TEXT NOT NULL,
                provider TEXT NOT NULL,
                url TEXT NOT NULL,
                events_json TEXT NOT NULL DEFAULT '["workflow.failed","step.permanent_error"]',
                enabled INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS alert_logs (
                id TEXT PRIMARY KEY,
                tenant_id TEXT NOT NULL DEFAULT 'default',
                webhook_id TEXT,
                workflow_id TEXT,
                step_name TEXT,
                event_type TEXT NOT NULL,
                status_code INTEGER,
                delivered INTEGER NOT NULL DEFAULT 0,
                payload_json TEXT NOT NULL,
                response_excerpt TEXT,
                created_at TEXT NOT NULL
            );
            """
        )
        # Forward-compatible migration for existing local SQLite databases
        for tbl in ("api_keys", "workflows", "webhooks", "alert_logs"):
            _ensure_sqlite_column(conn, tbl, "tenant_id", "TEXT NOT NULL DEFAULT 'default'")


def claim_replay_job(
    tenant_id: str,
    worker_id: str,
    workflow_names: Optional[list[str]] = None,
) -> Optional[dict[str, Any]]:
    """
    Atomically claim the next due job from `replay_jobs`.
    - PostgreSQL: uses true `FOR UPDATE SKIP LOCKED` for multi-worker concurrency safety.
    - SQLite: uses `BEGIN IMMEDIATE` + conditional `UPDATE ... WHERE status='queued'`.
    """
    now = utc_now_iso()
    if is_postgres():
        with connect() as conn:
            filter_sql = ""
            params: list[Any] = [tenant_id]
            if workflow_names:
                filter_sql = " AND workflow_name = ANY(%s)"
                params.append(workflow_names)
            params.append(worker_id)
            sql = f"""
                WITH next_job AS (
                    SELECT id FROM replay_jobs
                    WHERE status = 'queued' AND run_after <= NOW() AND tenant_id = %s{filter_sql}
                    ORDER BY run_after ASC, created_at ASC
                    LIMIT 1
                    FOR UPDATE SKIP LOCKED
                )
                UPDATE replay_jobs
                SET status = 'claimed', worker_id = %s, claimed_at = NOW()
                FROM next_job
                WHERE replay_jobs.id = next_job.id
                RETURNING replay_jobs.*;
            """
            cur = conn._conn.cursor()  # noqa: SLF001
            cur.execute(sql, params)
            row = cur.fetchone()
            return serialize_job(row) if row else None

    with connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        sql = "SELECT * FROM replay_jobs WHERE status = 'queued' AND run_after <= ? AND tenant_id = ?"
        params_sq: list[Any] = [now, tenant_id]
        if workflow_names:
            placeholders = ",".join("?" for _ in workflow_names)
            sql += f" AND workflow_name IN ({placeholders})"
            params_sq.extend(workflow_names)
        sql += " ORDER BY run_after ASC, created_at ASC LIMIT 1"
        row = conn.execute(sql, params_sq).fetchone()
        if row is None:
            return None
        cur = conn.execute(
            "UPDATE replay_jobs SET status = 'claimed', worker_id = ?, claimed_at = ? WHERE id = ? AND status = 'queued'",
            (worker_id, now, row["id"]),
        )
        if cur.rowcount == 0:
            return None
        updated = conn.execute("SELECT * FROM replay_jobs WHERE id = ?", (row["id"],)).fetchone()
        return serialize_job(updated) if updated else None


def serialize_job(row: Any) -> dict[str, Any]:
    return {
        "id": row["id"],
        "tenant_id": row["tenant_id"],
        "workflow_id": row["workflow_id"],
        "workflow_name": row["workflow_name"],
        "from_step": row["from_step"],
        "reason": row["reason"],
        "status": row["status"],
        "payload": json_loads(row["payload_json"], {}),
        "run_after": str(row["run_after"]) if row["run_after"] else None,
        "worker_id": row["worker_id"],
        "claimed_at": str(row["claimed_at"]) if row["claimed_at"] else None,
        "finished_at": str(row["finished_at"]) if row["finished_at"] else None,
        "error_message": row["error_message"],
        "created_at": str(row["created_at"]) if row["created_at"] else None,
    }


def serialize_step(row: Any) -> dict[str, Any]:
    return {
        "id": row["id"],
        "workflow_id": row["workflow_id"],
        "step_index": row["step_index"],
        "step_name": row["step_name"],
        "status": row["status"],
        "input": json_loads(row["input_json"]),
        "output": json_loads(row["output_json"]),
        "input_json": row["input_json"],
        "output_json": row["output_json"],
        "error_message": row["error_message"],
        "error_type": row["error_type"],
        "error_trace": row["error_trace"],
        "is_permanent_error": bool(row["is_permanent_error"]),
        "attempt_count": row["attempt_count"],
        "max_retries": row["max_retries"],
        "next_retry_at": str(row["next_retry_at"]) if row["next_retry_at"] else None,
        "retry_schedule": json_loads(row["retry_schedule_json"], []),
        "idempotency_key": row["idempotency_key"],
        "started_at": str(row["started_at"]) if row["started_at"] else None,
        "finished_at": str(row["finished_at"]) if row["finished_at"] else None,
        "duration_ms": row["duration_ms"],
        "estimated_cost_usd": round(float(row["estimated_cost_usd"] or 0), 4),
        "llm_tokens": int(row["llm_tokens"] or 0),
        "is_llm_step": bool(row["is_llm_step"]),
        "cache_hits": int(row["cache_hits"] or 0),
    }


def serialize_workflow(row: Any, steps: Optional[list[dict[str, Any]]] = None) -> dict[str, Any]:
    item: dict[str, Any] = {
        "id": row["id"],
        "tenant_id": row["tenant_id"] if "tenant_id" in row.keys() else "default",
        "name": row["name"],
        "status": row["status"],
        "trigger_source": row["trigger_source"],
        "started_at": str(row["started_at"]) if row["started_at"] else None,
        "finished_at": str(row["finished_at"]) if row["finished_at"] else None,
        "duration_ms": int(row["duration_ms"] or 0),
        "saved_cost_usd": round(max(0.0, float(row["saved_cost_usd"] or 0)), 4),
        "saved_llm_calls": max(0, int(row["saved_llm_calls"] or 0)),
        "saved_tokens": max(0, int(row["saved_tokens"] or 0)),
        "saved_ms": max(0, int(row["saved_ms"] or 0)),
        "replay_count": int(row["replay_count"] or 0),
        "resumed_from_step": row["resumed_from_step"],
        "metadata": json_loads(row["metadata_json"], {}),
    }
    if steps is not None:
        item["steps"] = steps
    return item
