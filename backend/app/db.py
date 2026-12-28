from __future__ import annotations

import hashlib
import json
import os
import secrets
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

DEFAULT_DB_PATH = Path(__file__).resolve().parent.parent / "savestate.db"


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


def connect() -> sqlite3.Connection:
    path = get_db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    return conn


def init_db() -> None:
    with connect() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS api_keys (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                key_prefix TEXT NOT NULL,
                key_hash TEXT NOT NULL UNIQUE,
                created_at TEXT NOT NULL,
                last_used_at TEXT,
                revoked INTEGER NOT NULL DEFAULT 0
            );

            CREATE TABLE IF NOT EXISTS workflows (
                id TEXT PRIMARY KEY,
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

            CREATE TABLE IF NOT EXISTS webhooks (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                provider TEXT NOT NULL,
                url TEXT NOT NULL,
                events_json TEXT NOT NULL DEFAULT '["workflow.failed","step.permanent_error"]',
                enabled INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS alert_logs (
                id TEXT PRIMARY KEY,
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


def serialize_step(row: sqlite3.Row) -> dict[str, Any]:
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
        "next_retry_at": row["next_retry_at"],
        "retry_schedule": json_loads(row["retry_schedule_json"], []),
        "idempotency_key": row["idempotency_key"],
        "started_at": row["started_at"],
        "finished_at": row["finished_at"],
        "duration_ms": row["duration_ms"],
        "estimated_cost_usd": round(float(row["estimated_cost_usd"] or 0), 4),
        "llm_tokens": int(row["llm_tokens"] or 0),
        "is_llm_step": bool(row["is_llm_step"]),
        "cache_hits": int(row["cache_hits"] or 0),
    }


def serialize_workflow(row: sqlite3.Row, steps: Optional[list[dict[str, Any]]] = None) -> dict[str, Any]:
    item: dict[str, Any] = {
        "id": row["id"],
        "name": row["name"],
        "status": row["status"],
        "trigger_source": row["trigger_source"],
        "started_at": row["started_at"],
        "finished_at": row["finished_at"],
        "duration_ms": int(row["duration_ms"] or 0),
        "saved_cost_usd": round(float(row["saved_cost_usd"] or 0), 4),
        "saved_llm_calls": int(row["saved_llm_calls"] or 0),
        "saved_tokens": int(row["saved_tokens"] or 0),
        "saved_ms": int(row["saved_ms"] or 0),
        "replay_count": int(row["replay_count"] or 0),
        "resumed_from_step": row["resumed_from_step"],
        "metadata": json_loads(row["metadata_json"], {}),
    }
    if steps is not None:
        item["steps"] = steps
    return item
