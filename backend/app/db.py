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
from urllib.parse import quote, unquote

DEFAULT_DB_PATH = Path(__file__).resolve().parent.parent / "savestate.db"


def normalize_database_url(url: str) -> str:
    """
    Safely percent-encode special characters (like an unescaped `@` or `#`)
    inside the password component of a PostgreSQL connection string by splitting
    userinfo/host on the LAST `@` and username/password on the FIRST `:`.
    """
    cleaned = (url or "").strip()
    if not cleaned or "://" not in cleaned:
        return cleaned
    scheme, rest = cleaned.split("://", 1)
    if scheme.lower() not in ("postgres", "postgresql"):
        return cleaned
    if "@" not in rest:
        return cleaned
    userinfo, host_and_path = rest.rsplit("@", 1)
    if ":" not in userinfo:
        return cleaned
    user, password = userinfo.split(":", 1)
    encoded_user = quote(unquote(user), safe=".")
    encoded_pw = quote(unquote(password), safe="")
    return f"{scheme}://{encoded_user}:{encoded_pw}@{host_and_path}"


def get_database_url() -> str:
    return normalize_database_url(os.environ.get("DATABASE_URL", ""))


def is_postgres() -> bool:
    url = get_database_url().lower()
    return url.startswith("postgres://") or url.startswith("postgresql://")


def storage_driver() -> str:
    return "postgresql" if is_postgres() else "sqlite"


def get_db_path() -> Path:
    custom = os.environ.get("SAVESTATE_DB_PATH")
    return Path(custom) if custom else DEFAULT_DB_PATH


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def utc_now_iso() -> str:
    return utc_now().isoformat()


def current_month_bucket() -> str:
    return utc_now().strftime("%Y-%m")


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


class _HybridRow(dict):
    """Dict row that also supports positional indexing (row[0]) like sqlite3.Row."""

    def __init__(self, mapping: dict[str, Any]) -> None:
        super().__init__(mapping)
        self._values = tuple(mapping.values())

    def __getitem__(self, key: Any) -> Any:
        if isinstance(key, int):
            return self._values[key]
        return super().__getitem__(key)


class _PGCursorWrapper:
    def __init__(self, cursor: Any) -> None:
        self._cur = cursor

    @property
    def rowcount(self) -> int:
        return int(self._cur.rowcount or 0)

    def fetchone(self) -> Any:
        row = self._cur.fetchone()
        return _HybridRow(row) if isinstance(row, dict) else row

    def fetchall(self) -> list[Any]:
        return [_HybridRow(r) if isinstance(r, dict) else r for r in self._cur.fetchall()]


class _PGConnectionWrapper:
    """Thin psycopg v3 wrapper offering SQLite-compatible `?` placeholders and row semantics."""

    def __init__(self, raw_conn: Any) -> None:
        self._conn = raw_conn

    def execute(self, sql: str, params: tuple[Any, ...] | list[Any] = ()) -> _PGCursorWrapper:
        pg_sql = sql.replace("?", "%s")
        # Translate SQLite INSERT OR IGNORE safely
        if pg_sql.lstrip().upper().startswith("INSERT OR IGNORE INTO"):
            pg_sql = pg_sql.replace("INSERT OR IGNORE INTO", "INSERT INTO", 1) + " ON CONFLICT DO NOTHING"
        # Translate common SQLite boolean literal comparisons/assignments for Postgres BOOLEAN columns
        for col in ("revoked", "enabled", "is_permanent_error", "is_llm_step", "delivered"):
            pg_sql = pg_sql.replace(f"{col} = 1", f"{col} = TRUE").replace(f"{col} = 0", f"{col} = FALSE")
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
        raw = psycopg.connect(get_database_url(), row_factory=dict_row, prepare_threshold=None)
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
    conn = sqlite3.connect(str(path), check_same_thread=False, timeout=15.0)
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


def run_postgres_migrations() -> list[str]:
    mig_dir = Path(__file__).resolve().parent.parent / "migrations"
    applied: list[str] = []
    with connect() as conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations (version TEXT PRIMARY KEY, applied_at TIMESTAMPTZ NOT NULL DEFAULT NOW())"
        )
        done = {r["version"] for r in conn.execute("SELECT version FROM schema_migrations").fetchall()}
        for sql_file in sorted(mig_dir.glob("*.sql")):
            if sql_file.name in done:
                continue
            conn.executescript(sql_file.read_text(encoding="utf-8"))
            conn.execute("INSERT INTO schema_migrations (version) VALUES (?)", (sql_file.name,))
            applied.append(sql_file.name)
    return applied


def init_db() -> None:
    if is_postgres():
        run_postgres_migrations()
        return

    with connect() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS schema_migrations (
                version TEXT PRIMARY KEY,
                applied_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS organizations (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                slug TEXT UNIQUE,
                plan_id TEXT NOT NULL DEFAULT 'free',
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS users (
                id TEXT PRIMARY KEY,
                email TEXT NOT NULL UNIQUE,
                name TEXT NOT NULL,
                password_hash TEXT NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS org_memberships (
                id TEXT PRIMARY KEY,
                org_id TEXT NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
                user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                role TEXT NOT NULL,
                created_at TEXT NOT NULL,
                UNIQUE(org_id, user_id)
            );

            CREATE TABLE IF NOT EXISTS projects (
                id TEXT PRIMARY KEY,
                tenant_id TEXT NOT NULL DEFAULT 'default',
                name TEXT NOT NULL,
                slug TEXT NOT NULL,
                created_at TEXT NOT NULL,
                UNIQUE(tenant_id, slug)
            );

            CREATE TABLE IF NOT EXISTS api_keys (
                id TEXT PRIMARY KEY,
                tenant_id TEXT NOT NULL DEFAULT 'default',
                project_id TEXT,
                name TEXT NOT NULL,
                key_prefix TEXT NOT NULL,
                key_hash TEXT NOT NULL UNIQUE,
                created_at TEXT NOT NULL,
                last_used_at TEXT,
                rotated_from_id TEXT,
                revoked INTEGER NOT NULL DEFAULT 0
            );

            CREATE TABLE IF NOT EXISTS workflows (
                id TEXT PRIMARY KEY,
                tenant_id TEXT NOT NULL DEFAULT 'default',
                project_id TEXT,
                name TEXT NOT NULL,
                workflow_version TEXT NOT NULL DEFAULT 'v1',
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
                lease_owner TEXT,
                lease_expires_at TEXT,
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
                lease_expires_at TEXT,
                claimed_at TEXT,
                finished_at TEXT,
                error_message TEXT,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS workers (
                id TEXT PRIMARY KEY,
                tenant_id TEXT NOT NULL DEFAULT 'default',
                hostname TEXT,
                workflow_names_json TEXT NOT NULL DEFAULT '[]',
                status TEXT NOT NULL DEFAULT 'online',
                last_heartbeat_at TEXT NOT NULL,
                started_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS execution_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                tenant_id TEXT NOT NULL DEFAULT 'default',
                workflow_id TEXT NOT NULL REFERENCES workflows(id) ON DELETE CASCADE,
                step_name TEXT,
                level TEXT NOT NULL DEFAULT 'info',
                message TEXT NOT NULL,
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

            CREATE TABLE IF NOT EXISTS audit_logs (
                id TEXT PRIMARY KEY,
                tenant_id TEXT NOT NULL DEFAULT 'default',
                actor_id TEXT,
                actor_email TEXT,
                action TEXT NOT NULL,
                resource TEXT,
                detail_json TEXT NOT NULL DEFAULT '{}',
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS usage_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                tenant_id TEXT NOT NULL DEFAULT 'default',
                month_bucket TEXT NOT NULL,
                event_type TEXT NOT NULL,
                quantity INTEGER NOT NULL DEFAULT 1,
                bytes_stored INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            );
            """
        )
        # Forward-compatible column migrations for existing SQLite databases
        for tbl, col, ddl in (
            ("api_keys", "tenant_id", "TEXT NOT NULL DEFAULT 'default'"),
            ("api_keys", "project_id", "TEXT"),
            ("api_keys", "rotated_from_id", "TEXT"),
            ("workflows", "tenant_id", "TEXT NOT NULL DEFAULT 'default'"),
            ("workflows", "project_id", "TEXT"),
            ("workflows", "workflow_version", "TEXT NOT NULL DEFAULT 'v1'"),
            ("steps", "lease_owner", "TEXT"),
            ("steps", "lease_expires_at", "TEXT"),
            ("replay_jobs", "lease_expires_at", "TEXT"),
            ("webhooks", "tenant_id", "TEXT NOT NULL DEFAULT 'default'"),
            ("alert_logs", "tenant_id", "TEXT NOT NULL DEFAULT 'default'"),
        ):
            _ensure_sqlite_column(conn, tbl, col, ddl)

        # Ensure default org & project exist
        now = utc_now_iso()
        conn.execute(
            "INSERT OR IGNORE INTO organizations (id, name, slug, plan_id, created_at) VALUES (?, ?, ?, ?, ?)",
            ("default", "Default Workspace", "default", "pro", now),
        )
        conn.execute(
            "INSERT OR IGNORE INTO projects (id, tenant_id, name, slug, created_at) VALUES (?, ?, ?, ?, ?)",
            ("proj_default", "default", "Production", "production", now),
        )
        conn.execute(
            "INSERT OR IGNORE INTO schema_migrations (version, applied_at) VALUES (?, ?)",
            ("001_initial_v3.sql", now),
        )


def record_audit(
    tenant_id: str,
    action: str,
    *,
    resource: Optional[str] = None,
    actor_id: Optional[str] = None,
    actor_email: Optional[str] = None,
    detail: Optional[dict[str, Any]] = None,
) -> None:
    with connect() as conn:
        conn.execute(
            """
            INSERT INTO audit_logs (id, tenant_id, actor_id, actor_email, action, resource, detail_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                f"aud_{secrets.token_hex(5)}",
                tenant_id,
                actor_id,
                actor_email,
                action,
                resource,
                json_dumps(detail or {}),
                utc_now_iso(),
            ),
        )


def record_usage(tenant_id: str, event_type: str, quantity: int = 1, bytes_stored: int = 0) -> None:
    with connect() as conn:
        conn.execute(
            """
            INSERT INTO usage_events (tenant_id, month_bucket, event_type, quantity, bytes_stored, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (tenant_id, current_month_bucket(), event_type, max(0, quantity), max(0, bytes_stored), utc_now_iso()),
        )


def claim_replay_job(
    tenant_id: str,
    worker_id: str,
    workflow_names: Optional[list[str]] = None,
    lease_seconds: float = 120.0,
) -> Optional[dict[str, Any]]:
    now_dt = utc_now()
    now = now_dt.isoformat()
    lease_exp = (now_dt + timedelta(seconds=lease_seconds)).isoformat()
    if is_postgres():
        with connect() as conn:
            filter_sql = ""
            params: list[Any] = [tenant_id]
            if workflow_names:
                filter_sql = " AND workflow_name = ANY(%s)"
                params.append(workflow_names)
            params.extend([worker_id, lease_exp])
            sql = f"""
                WITH next_job AS (
                    SELECT id FROM replay_jobs
                    WHERE status = 'queued' AND run_after <= NOW() AND tenant_id = %s{filter_sql}
                    ORDER BY run_after ASC, created_at ASC
                    LIMIT 1
                    FOR UPDATE SKIP LOCKED
                )
                UPDATE replay_jobs
                SET status = 'claimed', worker_id = %s, claimed_at = NOW(), lease_expires_at = %s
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
            """
            UPDATE replay_jobs
            SET status = 'claimed', worker_id = ?, claimed_at = ?, lease_expires_at = ?
            WHERE id = ? AND status = 'queued'
            """,
            (worker_id, now, lease_exp, row["id"]),
        )
        if cur.rowcount == 0:
            return None
        updated = conn.execute("SELECT * FROM replay_jobs WHERE id = ?", (row["id"],)).fetchone()
        return serialize_job(updated) if updated else None


def reclaim_expired_leases(tenant_id: str) -> dict[str, int]:
    now = utc_now_iso()
    with connect() as conn:
        j_cur = conn.execute(
            """
            UPDATE replay_jobs
            SET status = 'queued', worker_id = NULL, claimed_at = NULL, lease_expires_at = NULL
            WHERE tenant_id = ? AND status = 'claimed' AND lease_expires_at IS NOT NULL AND lease_expires_at <= ?
            """,
            (tenant_id, now),
        )
        s_cur = conn.execute(
            """
            UPDATE steps
            SET status = 'retrying', lease_owner = NULL, lease_expires_at = NULL
            WHERE workflow_id IN (SELECT id FROM workflows WHERE tenant_id = ?)
              AND status = 'running' AND lease_expires_at IS NOT NULL AND lease_expires_at <= ?
            """,
            (tenant_id, now),
        )
        return {"jobs_reclaimed": int(j_cur.rowcount or 0), "steps_reclaimed": int(s_cur.rowcount or 0)}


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
        "lease_expires_at": str(row["lease_expires_at"]) if "lease_expires_at" in row.keys() and row["lease_expires_at"] else None,
        "claimed_at": str(row["claimed_at"]) if row["claimed_at"] else None,
        "finished_at": str(row["finished_at"]) if row["finished_at"] else None,
        "error_message": row["error_message"],
        "created_at": str(row["created_at"]) if row["created_at"] else None,
    }


def serialize_step(row: Any) -> dict[str, Any]:
    keys = row.keys()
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
        "lease_owner": row["lease_owner"] if "lease_owner" in keys else None,
        "lease_expires_at": str(row["lease_expires_at"]) if "lease_expires_at" in keys and row["lease_expires_at"] else None,
        "started_at": str(row["started_at"]) if row["started_at"] else None,
        "finished_at": str(row["finished_at"]) if row["finished_at"] else None,
        "duration_ms": row["duration_ms"],
        "estimated_cost_usd": round(float(row["estimated_cost_usd"] or 0), 4),
        "llm_tokens": int(row["llm_tokens"] or 0),
        "is_llm_step": bool(row["is_llm_step"]),
        "cache_hits": int(row["cache_hits"] or 0),
    }


def serialize_workflow(row: Any, steps: Optional[list[dict[str, Any]]] = None) -> dict[str, Any]:
    keys = row.keys()
    item: dict[str, Any] = {
        "id": row["id"],
        "tenant_id": row["tenant_id"] if "tenant_id" in keys else "default",
        "project_id": row["project_id"] if "project_id" in keys else "proj_default",
        "name": row["name"],
        "workflow_version": row["workflow_version"] if "workflow_version" in keys else "v1",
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
