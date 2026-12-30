from __future__ import annotations

import hashlib
import inspect
import os
import random
import re
import uuid
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from fastapi import FastAPI, Header, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from . import db
from .alerts import dispatch_alerts, validate_webhook_url
from .plans import get_plan, list_plans
from .security import (
    has_role,
    hash_password,
    issue_access_token,
    rate_limiter,
    redact_sensitive,
    verify_access_token,
    verify_password,
)
from .seed import seed_if_empty

ALLOWED_STATES = {
    "pending", "queued", "running", "retrying", "paused", "completed", "failed", "cancelled"
}
TRANSITIONS: dict[str, set[str]] = {
    "pending": {"queued", "running", "paused", "cancelled"},
    "queued": {"running", "paused", "cancelled", "failed"},
    "running": {"completed", "failed", "retrying", "paused", "cancelled", "queued", "running"},
    "retrying": {"queued", "running", "paused", "failed", "cancelled"},
    "paused": {"queued", "running", "cancelled", "failed"},
    "failed": {"queued", "running", "cancelled", "paused"},
    "cancelled": {"queued", "running"},
    "completed": {"queued", "running"},
}


@asynccontextmanager
async def lifespan(_: FastAPI):
    db.init_db()
    seed_if_empty()
    yield


_fastapi_kwargs: dict[str, Any] = {
    "title": "SaveState Engine",
    "description": (
        "Production-oriented durable execution & recovery platform: versioned checkpoints, "
        "PostgreSQL SKIP LOCKED worker queue, leases & heartbeats, org/project multi-tenancy, "
        "RBAC, audit logs, SSRF-safe webhooks, and usage tracking."
    ),
    "version": "0.3.0",
    "lifespan": lifespan,
}
if "telemetry" in inspect.signature(FastAPI.__init__).parameters:
    _fastapi_kwargs["telemetry"] = {"tracing": False, "metrics": False, "logs": False, "operation_spans": False}

app = FastAPI(**_fastapi_kwargs)

_default_origins = [
    "http://127.0.0.1:5173",
    "http://localhost:5173",
    "http://127.0.0.1:4173",
    "https://savestatee.vercel.app",
    "https://dhruv-dhruv2604s-projects.vercel.app",
]
_env_origins = [o.strip() for o in os.environ.get("SAVESTATE_CORS_ORIGINS", "").split(",") if o.strip()]
app.add_middleware(
    CORSMiddleware,
    allow_origins=_env_origins or _default_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def rate_limit_middleware(request: Request, call_next: Any) -> Any:
    limit = int(os.environ.get("SAVESTATE_RATE_LIMIT_PER_MIN", "300"))
    if request.url.path != "/health" and limit > 0:
        client_id = request.headers.get("x-api-key") or (request.client.host if request.client else "anon")
        allowed, retry_after = rate_limiter.allow(client_id[:32], limit)
        if not allowed:
            return JSONResponse(
                status_code=429,
                headers={"Retry-After": str(retry_after)},
                content={"detail": f"Rate limit exceeded ({limit}/min). Retry in {retry_after}s."},
            )
    return await call_next(request)


# ── Auth Context ─────────────────────────────────────────────────────────────

@dataclass
class AuthContext:
    tenant_id: str
    user_id: Optional[str] = None
    email: Optional[str] = None
    role: str = "owner"
    project_id: Optional[str] = None
    auth_type: str = "anonymous"


def _auth_required() -> bool:
    return os.environ.get("SAVESTATE_REQUIRE_AUTH", "false").lower() in ("1", "true", "yes")


def _slugify(val: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", val.lower()).strip("-") or "workspace"


def _resolve_auth(
    x_api_key: Optional[str] = None,
    authorization: Optional[str] = None,
    required_role: str = "viewer",
) -> AuthContext:
    # 1. Bearer session token (Dashboard login)
    if authorization and authorization.lower().startswith("bearer "):
        token = authorization.split(" ", 1)[1].strip()
        claims = verify_access_token(token)
        if not claims:
            raise HTTPException(status_code=401, detail="Invalid or expired session token")
        role = str(claims.get("role") or "member")
        if not has_role(role, required_role):
            raise HTTPException(status_code=403, detail=f"Requires '{required_role}' role (you have '{role}')")
        return AuthContext(
            tenant_id=str(claims["org"]),
            user_id=str(claims["sub"]),
            email=str(claims.get("email") or ""),
            role=role,
            auth_type="bearer",
        )

    # 2. Project/Org API Key (SDK / Worker / CLI)
    if x_api_key:
        h = db.hash_api_key(x_api_key)
        with db.connect() as conn:
            row = conn.execute(
                "SELECT id, tenant_id, project_id, revoked FROM api_keys WHERE key_hash = ?",
                (h,),
            ).fetchone()
            if row is None or row["revoked"]:
                raise HTTPException(status_code=401, detail="Invalid or revoked SaveState API key")
            conn.execute("UPDATE api_keys SET last_used_at = ? WHERE id = ?", (db.utc_now_iso(), row["id"]))
            return AuthContext(
                tenant_id=str(row["tenant_id"] or "default"),
                project_id=row["project_id"],
                role="member",
                auth_type="api_key",
            )

    # 3. Anonymous fallback only allowed when SAVESTATE_REQUIRE_AUTH=false
    if _auth_required():
        raise HTTPException(status_code=401, detail="Authentication required (provide X-API-Key or Bearer token)")
    return AuthContext(tenant_id="default", role="owner", auth_type="anonymous")


def _enforce_monthly_quota(tenant_id: str) -> None:
    month = db.current_month_bucket()
    with db.connect() as conn:
        org = conn.execute("SELECT plan_id FROM organizations WHERE id = ?", (tenant_id,)).fetchone()
        plan = get_plan(org["plan_id"] if org else "free")
        limit = int(plan["monthly_executions"])
        used = conn.execute(
            "SELECT COALESCE(SUM(quantity), 0) FROM usage_events WHERE tenant_id = ? AND month_bucket = ? AND event_type = 'execution'",
            (tenant_id, month),
        ).fetchone()[0]
        if int(used) >= limit:
            raise HTTPException(
                status_code=402,
                detail=f"Monthly execution quota reached for {plan['name']} plan ({used}/{limit}). Upgrade plan to continue.",
            )


def _fetch_run_with_steps(run_id: str, tenant_id: str) -> dict[str, Any]:
    with db.connect() as conn:
        wf = conn.execute(
            "SELECT * FROM workflows WHERE id = ? AND tenant_id = ?",
            (run_id, tenant_id),
        ).fetchone()
        if wf is None:
            raise HTTPException(status_code=404, detail=f"Execution '{run_id}' not found")
        step_rows = conn.execute(
            "SELECT * FROM steps WHERE workflow_id = ? ORDER BY step_index ASC, id ASC",
            (run_id,),
        ).fetchall()
        return db.serialize_workflow(wf, [db.serialize_step(s) for s in step_rows])


def _recompute_summary(conn: Any, tenant_id: str) -> dict[str, Any]:
    total_runs = conn.execute("SELECT COUNT(*) FROM workflows WHERE tenant_id = ?", (tenant_id,)).fetchone()[0]
    failed_count = conn.execute("SELECT COUNT(*) FROM workflows WHERE tenant_id = ? AND status = 'failed'", (tenant_id,)).fetchone()[0]
    retrying_count = conn.execute("SELECT COUNT(*) FROM workflows WHERE tenant_id = ? AND status IN ('retrying', 'queued')", (tenant_id,)).fetchone()[0]
    paused_count = conn.execute("SELECT COUNT(*) FROM workflows WHERE tenant_id = ? AND status = 'paused'", (tenant_id,)).fetchone()[0]
    cancelled_count = conn.execute("SELECT COUNT(*) FROM workflows WHERE tenant_id = ? AND status = 'cancelled'", (tenant_id,)).fetchone()[0]
    running_count = conn.execute("SELECT COUNT(*) FROM workflows WHERE tenant_id = ? AND status = 'running'", (tenant_id,)).fetchone()[0]
    completed_count = conn.execute("SELECT COUNT(*) FROM workflows WHERE tenant_id = ? AND status = 'completed'", (tenant_id,)).fetchone()[0]
    recovered_count = conn.execute("SELECT COUNT(*) FROM workflows WHERE tenant_id = ? AND replay_count > 0", (tenant_id,)).fetchone()[0]
    sums = conn.execute(
        """
        SELECT
            COALESCE(SUM(saved_cost_usd), 0) AS saved_cost,
            COALESCE(SUM(saved_llm_calls), 0) AS saved_llm,
            COALESCE(SUM(saved_tokens), 0) AS saved_tokens,
            COALESCE(SUM(saved_ms), 0) AS saved_ms,
            COALESCE(AVG(NULLIF(duration_ms, 0)), 0) AS avg_dur
        FROM workflows
        WHERE tenant_id = ?
        """,
        (tenant_id,),
    ).fetchone()
    step_agg = conn.execute(
        """
        SELECT
            COALESCE(SUM(s.cache_hits), 0) AS cache_hits,
            COALESCE(SUM(CASE WHEN s.attempt_count > 1 THEN s.attempt_count - 1 ELSE 0 END), 0) AS retries
        FROM steps s
        JOIN workflows w ON w.id = s.workflow_id
        WHERE w.tenant_id = ?
        """,
        (tenant_id,),
    ).fetchone()
    queued_jobs = conn.execute(
        "SELECT COUNT(*) FROM replay_jobs WHERE tenant_id = ? AND status = 'queued'",
        (tenant_id,),
    ).fetchone()[0]
    finished = int(completed_count) + int(failed_count)
    success_rate = round((int(completed_count) / finished) * 100, 1) if finished > 0 else 100.0
    return {
        "total_runs": int(total_runs),
        "failed_count": int(failed_count),
        "retrying_count": int(retrying_count),
        "paused_count": int(paused_count),
        "cancelled_count": int(cancelled_count),
        "running_count": int(running_count),
        "completed_count": int(completed_count),
        "recovered_count": int(recovered_count),
        "success_rate_pct": success_rate,
        "avg_duration_ms": int(float(sums["avg_dur"] or 0)),
        "total_retries": int(step_agg["retries"] or 0),
        "queued_jobs": int(queued_jobs),
        "saved_cost_usd": round(max(0.0, float(sums["saved_cost"] or 0)), 4),
        "saved_llm_calls": max(0, int(sums["saved_llm"] or 0)),
        "saved_tokens": max(0, int(sums["saved_tokens"] or 0)),
        "saved_ms": max(0, int(sums["saved_ms"] or 0)),
        "duplicates_blocked": max(0, int(step_agg["cache_hits"] or 0)),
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


# ── Models ───────────────────────────────────────────────────────────────────

class RegisterRequest(BaseModel):
    email: str
    password: str = Field(min_length=8)
    name: str
    org_name: Optional[str] = None


class LoginRequest(BaseModel):
    email: str
    password: str


class CreateProjectRequest(BaseModel):
    name: str


class AddMemberRequest(BaseModel):
    email: str
    role: str = "member"  # admin | member | viewer


class CreateRunRequest(BaseModel):
    id: Optional[str] = None
    name: str
    workflow_version: str = "v1"
    on_version_mismatch: str = "error"  # error | reset
    project_id: Optional[str] = None
    trigger_source: str = "python_sdk"
    metadata: dict[str, Any] = Field(default_factory=dict)


class UpdateRunRequest(BaseModel):
    status: str


class CreateLogRequest(BaseModel):
    step_name: Optional[str] = None
    level: str = "info"
    message: str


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
    lease_owner: Optional[str] = None
    lease_seconds: float = 120.0


class ReplayRequest(BaseModel):
    from_step: Optional[str] = None
    outcome: str = "succeed"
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
    lease_seconds: float = 120.0


class CompleteJobRequest(BaseModel):
    status: str
    error_message: Optional[str] = None


class WorkerHeartbeatRequest(BaseModel):
    worker_id: str
    hostname: Optional[str] = None
    workflow_names: list[str] = Field(default_factory=list)


class DemoRunRequest(BaseModel):
    pipeline_name: str = "ai_invoice_pipeline"
    failure_mode: str = "timeout_502"
    customer_email: str = "alex@meridian.ai"
    amount_usd: float = 299.0


class CreateApiKeyRequest(BaseModel):
    name: str
    project_id: Optional[str] = None
    tenant_id: Optional[str] = None


class CreateWebhookRequest(BaseModel):
    name: str
    provider: str = "slack"
    url: str
    events: list[str] = Field(default_factory=lambda: ["workflow.failed", "step.permanent_error"])


class UpdateWebhookRequest(BaseModel):
    enabled: Optional[bool] = None
    url: Optional[str] = None
    name: Optional[str] = None


# ── Health ───────────────────────────────────────────────────────────────────

@app.get("/health")
def health() -> dict[str, Any]:
    return {
        "status": "ok",
        "service": "savestate-engine",
        "version": "0.3.0",
        "storage": db.storage_driver(),
        "auth_required": _auth_required(),
    }


# ── Authentication & Organisations ───────────────────────────────────────────

@app.post("/auth/register")
def register(payload: RegisterRequest) -> dict[str, Any]:
    email = payload.email.strip().lower()
    if "@" not in email:
        raise HTTPException(status_code=400, detail="Valid email address required")
    user_id = f"usr_{uuid.uuid4().hex[:10]}"
    org_id = f"org_{uuid.uuid4().hex[:8]}"
    org_name = (payload.org_name or f"{payload.name.strip()}'s Workspace").strip()
    slug = f"{_slugify(org_name)}-{uuid.uuid4().hex[:4]}"
    now = db.utc_now_iso()
    pw_hash = hash_password(payload.password)

    with db.connect() as conn:
        existing = conn.execute("SELECT id FROM users WHERE email = ?", (email,)).fetchone()
        if existing:
            raise HTTPException(status_code=409, detail="An account with that email already exists")
        conn.execute(
            "INSERT INTO organizations (id, name, slug, plan_id, created_at) VALUES (?, ?, ?, 'free', ?)",
            (org_id, org_name, slug, now),
        )
        conn.execute(
            "INSERT INTO users (id, email, name, password_hash, created_at) VALUES (?, ?, ?, ?, ?)",
            (user_id, email, payload.name.strip(), pw_hash, now),
        )
        conn.execute(
            "INSERT INTO org_memberships (id, org_id, user_id, role, created_at) VALUES (?, ?, ?, 'owner', ?)",
            (f"mem_{uuid.uuid4().hex[:8]}", org_id, user_id, now),
        )
        proj_id = f"proj_{uuid.uuid4().hex[:8]}"
        conn.execute(
            "INSERT INTO projects (id, tenant_id, name, slug, created_at) VALUES (?, ?, 'Production', 'production', ?)",
            (proj_id, org_id, now),
        )

    token = issue_access_token(user_id=user_id, email=email, org_id=org_id, role="owner")
    db.record_audit(org_id, "auth.register", resource=user_id, actor_id=user_id, actor_email=email)
    return {
        "access_token": token,
        "token_type": "bearer",
        "user": {"id": user_id, "email": email, "name": payload.name.strip()},
        "organization": {"id": org_id, "name": org_name, "slug": slug, "plan_id": "free", "role": "owner"},
        "default_project_id": proj_id,
    }


@app.post("/auth/login")
def login(payload: LoginRequest) -> dict[str, Any]:
    email = payload.email.strip().lower()
    with db.connect() as conn:
        user = conn.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
        if user is None or not verify_password(payload.password, user["password_hash"]):
            raise HTTPException(status_code=401, detail="Invalid email or password")
        mem = conn.execute(
            "SELECT m.org_id, m.role, o.name AS org_name, o.slug, o.plan_id FROM org_memberships m JOIN organizations o ON o.id = m.org_id WHERE m.user_id = ? LIMIT 1",
            (user["id"],),
        ).fetchone()
        if mem is None:
            raise HTTPException(status_code=403, detail="User does not belong to any organisation")

    token = issue_access_token(user_id=user["id"], email=email, org_id=mem["org_id"], role=mem["role"])
    db.record_audit(mem["org_id"], "auth.login", resource=user["id"], actor_id=user["id"], actor_email=email)
    return {
        "access_token": token,
        "token_type": "bearer",
        "user": {"id": user["id"], "email": email, "name": user["name"]},
        "organization": {
            "id": mem["org_id"],
            "name": mem["org_name"],
            "slug": mem["slug"],
            "plan_id": mem["plan_id"],
            "role": mem["role"],
        },
    }


@app.get("/auth/me")
def auth_me(x_api_key: Optional[str] = Header(default=None), authorization: Optional[str] = Header(default=None)) -> dict[str, Any]:
    ctx = _resolve_auth(x_api_key, authorization)
    with db.connect() as conn:
        org = conn.execute("SELECT id, name, slug, plan_id FROM organizations WHERE id = ?", (ctx.tenant_id,)).fetchone()
        user = None
        if ctx.user_id:
            u = conn.execute("SELECT id, email, name FROM users WHERE id = ?", (ctx.user_id,)).fetchone()
            user = dict(u) if u else None
    return {
        "authenticated": ctx.auth_type != "anonymous",
        "auth_type": ctx.auth_type,
        "role": ctx.role,
        "user": user,
        "organization": dict(org) if org else {"id": ctx.tenant_id, "name": "Default Workspace", "plan_id": "free"},
    }


@app.get("/orgs")
def list_orgs(x_api_key: Optional[str] = Header(default=None), authorization: Optional[str] = Header(default=None)) -> dict[str, Any]:
    ctx = _resolve_auth(x_api_key, authorization)
    with db.connect() as conn:
        row = conn.execute("SELECT id, name, slug, plan_id, created_at FROM organizations WHERE id = ?", (ctx.tenant_id,)).fetchone()
        return {"organizations": [dict(row)] if row else []}


@app.get("/orgs/{org_id}/members")
def list_org_members(
    org_id: str,
    x_api_key: Optional[str] = Header(default=None),
    authorization: Optional[str] = Header(default=None),
) -> dict[str, Any]:
    ctx = _resolve_auth(x_api_key, authorization)
    if org_id != ctx.tenant_id:
        raise HTTPException(status_code=404, detail="Organisation not found")
    with db.connect() as conn:
        rows = conn.execute(
            """
            SELECT m.id, m.role, m.created_at, u.id AS user_id, u.email, u.name
            FROM org_memberships m
            JOIN users u ON u.id = m.user_id
            WHERE m.org_id = ?
            """,
            (org_id,),
        ).fetchall()
        return {"members": [dict(r) for r in rows]}


@app.post("/orgs/{org_id}/members")
def add_org_member(
    org_id: str,
    payload: AddMemberRequest,
    x_api_key: Optional[str] = Header(default=None),
    authorization: Optional[str] = Header(default=None),
) -> dict[str, Any]:
    ctx = _resolve_auth(x_api_key, authorization, required_role="admin")
    if org_id != ctx.tenant_id:
        raise HTTPException(status_code=404, detail="Organisation not found")
    if payload.role not in ("admin", "member", "viewer"):
        raise HTTPException(status_code=400, detail="Role must be admin, member, or viewer")
    with db.connect() as conn:
        user = conn.execute("SELECT id, email, name FROM users WHERE email = ?", (payload.email.strip().lower(),)).fetchone()
        if not user:
            raise HTTPException(status_code=404, detail="No registered user with that email")
        mem_id = f"mem_{uuid.uuid4().hex[:8]}"
        conn.execute(
            "INSERT OR IGNORE INTO org_memberships (id, org_id, user_id, role, created_at) VALUES (?, ?, ?, ?, ?)",
            (mem_id, org_id, user["id"], payload.role, db.utc_now_iso()),
        )
    db.record_audit(org_id, "org.member_added", resource=user["email"], actor_id=ctx.user_id, actor_email=ctx.email, detail={"role": payload.role})
    return {"added": True, "email": user["email"], "role": payload.role}


# ── Projects ─────────────────────────────────────────────────────────────────

@app.get("/projects")
def list_projects(x_api_key: Optional[str] = Header(default=None), authorization: Optional[str] = Header(default=None)) -> dict[str, Any]:
    ctx = _resolve_auth(x_api_key, authorization)
    with db.connect() as conn:
        rows = conn.execute("SELECT * FROM projects WHERE tenant_id = ? ORDER BY created_at ASC", (ctx.tenant_id,)).fetchall()
        return {"projects": [dict(r) for r in rows]}


@app.post("/projects")
def create_project(
    payload: CreateProjectRequest,
    x_api_key: Optional[str] = Header(default=None),
    authorization: Optional[str] = Header(default=None),
) -> dict[str, Any]:
    ctx = _resolve_auth(x_api_key, authorization, required_role="member")
    name = payload.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="Project name is required")
    proj_id = f"proj_{uuid.uuid4().hex[:8]}"
    slug = f"{_slugify(name)}-{uuid.uuid4().hex[:3]}"
    now = db.utc_now_iso()
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO projects (id, tenant_id, name, slug, created_at) VALUES (?, ?, ?, ?, ?)",
            (proj_id, ctx.tenant_id, name, slug, now),
        )
    db.record_audit(ctx.tenant_id, "project.created", resource=proj_id, actor_id=ctx.user_id, actor_email=ctx.email, detail={"name": name})
    return {"id": proj_id, "tenant_id": ctx.tenant_id, "name": name, "slug": slug, "created_at": now}


# ── Runs & Steps ─────────────────────────────────────────────────────────────

@app.post("/runs")
def create_run(
    payload: CreateRunRequest,
    x_api_key: Optional[str] = Header(default=None),
    authorization: Optional[str] = Header(default=None),
) -> dict[str, Any]:
    ctx = _resolve_auth(x_api_key, authorization, required_role="member")
    run_id = payload.id or f"run_{uuid.uuid4().hex[:10]}"
    project_id = payload.project_id or ctx.project_id or "proj_default"
    safe_meta = redact_sensitive(payload.metadata)
    now = db.utc_now_iso()

    with db.connect() as conn:
        existing = conn.execute("SELECT * FROM workflows WHERE id = ?", (run_id,)).fetchone()
        if existing is None:
            _enforce_monthly_quota(ctx.tenant_id)
            conn.execute(
                """
                INSERT INTO workflows (
                    id, tenant_id, project_id, name, workflow_version, status, trigger_source, started_at, metadata_json
                ) VALUES (?, ?, ?, ?, ?, 'running', ?, ?, ?)
                """,
                (run_id, ctx.tenant_id, project_id, payload.name, payload.workflow_version, payload.trigger_source, now, db.json_dumps(safe_meta)),
            )
            created_new = True
        else:
            if existing["tenant_id"] != ctx.tenant_id:
                raise HTTPException(status_code=404, detail=f"Execution '{run_id}' not found")
            stored_ver = existing["workflow_version"] or "v1"
            if stored_ver != payload.workflow_version:
                if payload.on_version_mismatch == "reset":
                    conn.execute("DELETE FROM steps WHERE workflow_id = ?", (run_id,))
                    conn.execute(
                        "UPDATE workflows SET workflow_version = ?, status = 'running', finished_at = NULL WHERE id = ? AND tenant_id = ?",
                        (payload.workflow_version, run_id, ctx.tenant_id),
                    )
                else:
                    raise HTTPException(
                        status_code=409,
                        detail=f"Workflow version mismatch for '{run_id}': stored '{stored_ver}', requested '{payload.workflow_version}'.",
                    )
            else:
                conn.execute(
                    "UPDATE workflows SET status = 'running', finished_at = NULL WHERE id = ? AND tenant_id = ?",
                    (run_id, ctx.tenant_id),
                )
            created_new = False

    if created_new:
        db.record_usage(ctx.tenant_id, "execution", 1)
    return _fetch_run_with_steps(run_id, ctx.tenant_id)


@app.patch("/runs/{run_id}")
def update_run(
    run_id: str,
    payload: UpdateRunRequest,
    x_api_key: Optional[str] = Header(default=None),
    authorization: Optional[str] = Header(default=None),
) -> dict[str, Any]:
    ctx = _resolve_auth(x_api_key, authorization, required_role="member")
    if payload.status not in ALLOWED_STATES:
        raise HTTPException(status_code=400, detail=f"Invalid state '{payload.status}'")
    with db.connect() as conn:
        row = conn.execute(
            "SELECT * FROM workflows WHERE id = ? AND tenant_id = ?",
            (run_id, ctx.tenant_id),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Execution not found")
        cur_status = row["status"]
        if cur_status != payload.status and payload.status not in TRANSITIONS.get(cur_status, set()):
            raise HTTPException(
                status_code=409,
                detail=f"Invalid state transition: '{cur_status}' -> '{payload.status}'",
            )
        duration = conn.execute(
            "SELECT COALESCE(SUM(duration_ms), 0) FROM steps WHERE workflow_id = ?",
            (run_id,),
        ).fetchone()[0]
        finished = db.utc_now_iso() if payload.status in ("completed", "failed", "cancelled") else None
        conn.execute(
            "UPDATE workflows SET status = ?, finished_at = ?, duration_ms = ? WHERE id = ? AND tenant_id = ?",
            (payload.status, finished, int(duration), run_id, ctx.tenant_id),
        )
    return _fetch_run_with_steps(run_id, ctx.tenant_id)


@app.post("/runs/{run_id}/pause")
def pause_run(
    run_id: str,
    x_api_key: Optional[str] = Header(default=None),
    authorization: Optional[str] = Header(default=None),
) -> dict[str, Any]:
    ctx = _resolve_auth(x_api_key, authorization, required_role="member")
    with db.connect() as conn:
        cur = conn.execute(
            "UPDATE workflows SET status = 'paused' WHERE id = ? AND tenant_id = ?",
            (run_id, ctx.tenant_id),
        )
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Execution not found")
    db.record_audit(ctx.tenant_id, "execution.paused", resource=run_id, actor_id=ctx.user_id, actor_email=ctx.email)
    return _fetch_run_with_steps(run_id, ctx.tenant_id)


@app.post("/runs/{run_id}/cancel")
def cancel_run(
    run_id: str,
    x_api_key: Optional[str] = Header(default=None),
    authorization: Optional[str] = Header(default=None),
) -> dict[str, Any]:
    ctx = _resolve_auth(x_api_key, authorization, required_role="member")
    now = db.utc_now_iso()
    with db.connect() as conn:
        cur = conn.execute(
            "UPDATE workflows SET status = 'cancelled', finished_at = ? WHERE id = ? AND tenant_id = ?",
            (now, run_id, ctx.tenant_id),
        )
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Execution not found")
        conn.execute(
            "UPDATE replay_jobs SET status = 'cancelled', finished_at = ? WHERE workflow_id = ? AND status = 'queued'",
            (now, run_id),
        )
    db.record_audit(ctx.tenant_id, "execution.cancelled", resource=run_id, actor_id=ctx.user_id, actor_email=ctx.email)
    return _fetch_run_with_steps(run_id, ctx.tenant_id)


@app.post("/runs/{run_id}/resume")
def resume_run(
    run_id: str,
    payload: Optional[ReplayRequest] = None,
    x_api_key: Optional[str] = Header(default=None),
    authorization: Optional[str] = Header(default=None),
) -> dict[str, Any]:
    req = payload or ReplayRequest(mode="queue")
    return replay_run(run_id, ReplayRequest(from_step=req.from_step, outcome=req.outcome, mode="queue"), x_api_key, authorization)


@app.get("/runs")
def list_runs(
    status: Optional[str] = Query(default=None),
    project_id: Optional[str] = Query(default=None),
    q: Optional[str] = Query(default=None),
    since: Optional[str] = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    x_api_key: Optional[str] = Header(default=None),
    authorization: Optional[str] = Header(default=None),
) -> dict[str, Any]:
    ctx = _resolve_auth(x_api_key, authorization)
    with db.connect() as conn:
        sql = "SELECT * FROM workflows WHERE tenant_id = ?"
        params: list[Any] = [ctx.tenant_id]
        if status and status != "all":
            sql += " AND status = ?"
            params.append(status)
        if project_id and project_id != "all":
            sql += " AND project_id = ?"
            params.append(project_id)
        if since:
            sql += " AND started_at >= ?"
            params.append(since)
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

        return {"runs": runs, "summary": _recompute_summary(conn, ctx.tenant_id)}


@app.get("/runs/{run_id}")
def get_run(
    run_id: str,
    x_api_key: Optional[str] = Header(default=None),
    authorization: Optional[str] = Header(default=None),
) -> dict[str, Any]:
    ctx = _resolve_auth(x_api_key, authorization)
    return _fetch_run_with_steps(run_id, ctx.tenant_id)


@app.get("/runs/{run_id}/steps")
def get_run_steps(
    run_id: str,
    x_api_key: Optional[str] = Header(default=None),
    authorization: Optional[str] = Header(default=None),
) -> dict[str, Any]:
    ctx = _resolve_auth(x_api_key, authorization)
    run = _fetch_run_with_steps(run_id, ctx.tenant_id)
    return {"workflow_id": run_id, "status": run["status"], "steps": run["steps"]}


@app.get("/runs/{run_id}/logs")
def get_run_logs(
    run_id: str,
    x_api_key: Optional[str] = Header(default=None),
    authorization: Optional[str] = Header(default=None),
) -> dict[str, Any]:
    ctx = _resolve_auth(x_api_key, authorization)
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT id, workflow_id, step_name, level, message, created_at FROM execution_logs WHERE workflow_id = ? AND tenant_id = ? ORDER BY id DESC LIMIT 200",
            (run_id, ctx.tenant_id),
        ).fetchall()
        return {"logs": [dict(r) for r in rows]}


@app.post("/runs/{run_id}/logs")
def create_run_log(
    run_id: str,
    payload: CreateLogRequest,
    x_api_key: Optional[str] = Header(default=None),
    authorization: Optional[str] = Header(default=None),
) -> dict[str, Any]:
    ctx = _resolve_auth(x_api_key, authorization, required_role="member")
    with db.connect() as conn:
        wf = conn.execute("SELECT id FROM workflows WHERE id = ? AND tenant_id = ?", (run_id, ctx.tenant_id)).fetchone()
        if wf is None:
            raise HTTPException(status_code=404, detail="Execution not found")
        conn.execute(
            "INSERT INTO execution_logs (tenant_id, workflow_id, step_name, level, message, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (ctx.tenant_id, run_id, payload.step_name, payload.level, payload.message[:2000], db.utc_now_iso()),
        )
    return {"ok": True}


@app.delete("/runs/{run_id}")
def delete_run(
    run_id: str,
    x_api_key: Optional[str] = Header(default=None),
    authorization: Optional[str] = Header(default=None),
) -> dict[str, Any]:
    ctx = _resolve_auth(x_api_key, authorization, required_role="member")
    with db.connect() as conn:
        cur = conn.execute(
            "DELETE FROM workflows WHERE id = ? AND tenant_id = ?",
            (run_id, ctx.tenant_id),
        )
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Execution not found")
    db.record_audit(ctx.tenant_id, "execution.deleted", resource=run_id, actor_id=ctx.user_id, actor_email=ctx.email)
    return {"deleted": True, "id": run_id}


@app.post("/runs/{run_id}/steps/{step_name}/checkpoint")
def step_checkpoint(
    run_id: str,
    step_name: str,
    payload: CheckpointRequest,
    x_api_key: Optional[str] = Header(default=None),
    authorization: Optional[str] = Header(default=None),
) -> dict[str, Any]:
    ctx = _resolve_auth(x_api_key, authorization, required_role="member")
    now_dt = db.utc_now()
    now = now_dt.isoformat()

    with db.connect() as conn:
        wf = conn.execute(
            "SELECT * FROM workflows WHERE id = ? AND tenant_id = ?",
            (run_id, ctx.tenant_id),
        ).fetchone()
        if wf is None:
            raise HTTPException(status_code=404, detail=f"Execution '{run_id}' not found")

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
                (max(0.0, payload.estimated_cost_usd), 1 if payload.is_llm_step else 0, max(0, payload.llm_tokens), max(0, dur), run_id, ctx.tenant_id),
            )
            return {"ok": True}

        if action == "start":
            idem = payload.idempotency_key or f"idem_{step_name}_{run_id}"
            safe_input = db.json_dumps(redact_sensitive(payload.input))
            lease_exp = (now_dt + timedelta(seconds=max(5.0, payload.lease_seconds))).isoformat()
            existing = conn.execute(
                "SELECT id, status, attempt_count, lease_owner, lease_expires_at FROM steps WHERE workflow_id = ? AND step_name = ?",
                (run_id, step_name),
            ).fetchone()
            if existing is None:
                conn.execute(
                    """
                    INSERT INTO steps (
                        workflow_id, step_index, step_name, status, input_json,
                        attempt_count, max_retries, idempotency_key, lease_owner, lease_expires_at,
                        started_at, estimated_cost_usd, llm_tokens, is_llm_step
                    ) VALUES (?, ?, ?, 'running', ?, 1, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        run_id, payload.step_index, step_name, safe_input,
                        payload.max_retries, idem, payload.lease_owner or "sdk", lease_exp,
                        now, payload.estimated_cost_usd, payload.llm_tokens, bool(payload.is_llm_step),
                    ),
                )
                return {"attempt_count": 1}

            if (
                existing["status"] == "running"
                and existing["lease_expires_at"]
                and str(existing["lease_expires_at"]) > now
                and existing["lease_owner"]
                and payload.lease_owner
                and existing["lease_owner"] != payload.lease_owner
            ):
                raise HTTPException(
                    status_code=409,
                    detail=f"Step '{step_name}' is currently leased by active worker '{existing['lease_owner']}'",
                )

            next_attempt = int(existing["attempt_count"]) + 1
            conn.execute(
                """
                UPDATE steps
                SET status = 'running', input_json = ?, attempt_count = ?,
                    error_message = NULL, error_type = NULL, error_trace = NULL, next_retry_at = NULL,
                    lease_owner = ?, lease_expires_at = ?, started_at = ?
                WHERE id = ?
                """,
                (safe_input, next_attempt, payload.lease_owner or "sdk", lease_exp, now, existing["id"]),
            )
            if next_attempt > 1:
                conn.execute(
                    "INSERT INTO usage_events (tenant_id, month_bucket, event_type, quantity, bytes_stored, created_at) VALUES (?, ?, 'retry', 1, 0, ?)",
                    (ctx.tenant_id, db.current_month_bucket(), now),
                )
            return {"attempt_count": next_attempt}

        if action == "succeed":
            safe_output = db.json_dumps(redact_sensitive(payload.output))
            conn.execute(
                """
                UPDATE steps
                SET status = 'succeeded', output_json = ?, duration_ms = ?,
                    error_message = NULL, error_type = NULL, error_trace = NULL,
                    next_retry_at = NULL, lease_owner = NULL, lease_expires_at = NULL, finished_at = ?
                WHERE workflow_id = ? AND step_name = ?
                """,
                (safe_output, payload.duration_ms, now, run_id, step_name),
            )
            conn.execute(
                "INSERT INTO usage_events (tenant_id, month_bucket, event_type, quantity, bytes_stored, created_at) VALUES (?, ?, 'step_completed', 1, ?, ?)",
                (ctx.tenant_id, db.current_month_bucket(), len(safe_output), now),
            )
            return {"ok": True}

        if action == "fail":
            step_status = "retrying" if payload.will_retry else "failed"
            conn.execute(
                """
                UPDATE steps
                SET status = ?, error_message = ?, error_type = ?, error_trace = ?,
                    is_permanent_error = ?, next_retry_at = ?, retry_schedule_json = ?,
                    duration_ms = ?, lease_owner = NULL, lease_expires_at = NULL, finished_at = ?
                WHERE workflow_id = ? AND step_name = ?
                """,
                (
                    step_status, payload.error_message, payload.error_type, payload.error_trace,
                    bool(payload.is_permanent_error), payload.next_retry_at,
                    db.json_dumps(payload.retry_schedule), payload.duration_ms,
                    None if payload.will_retry else now, run_id, step_name,
                ),
            )
            attempt_row = conn.execute(
                "SELECT attempt_count FROM steps WHERE workflow_id = ? AND step_name = ?",
                (run_id, step_name),
            ).fetchone()
            attempts = int(attempt_row["attempt_count"]) if attempt_row else 1
            if payload.will_retry:
                conn.execute("UPDATE workflows SET status = 'retrying' WHERE id = ? AND tenant_id = ?", (run_id, ctx.tenant_id))
            else:
                conn.execute("UPDATE workflows SET status = 'failed', finished_at = ? WHERE id = ? AND tenant_id = ?", (now, run_id, ctx.tenant_id))
            wf_name = wf["name"]
        else:
            raise HTTPException(status_code=400, detail=f"Unknown checkpoint action: {action}")

    if action == "fail" and not payload.will_retry:
        db.record_usage(ctx.tenant_id, "step_failed", 1)
        event_type = "step.permanent_error" if payload.is_permanent_error else "workflow.failed"
        dispatch_alerts(
            event_type=event_type,
            workflow_id=run_id,
            workflow_name=wf_name,
            step_name=step_name,
            error_message=payload.error_message,
            attempts=attempts,
            is_permanent=payload.is_permanent_error,
            tenant_id=ctx.tenant_id,
        )
    return {"ok": True}


# ── Workers, Heartbeats, Leases & Durable Job Queue ──────────────────────────

@app.post("/workers/heartbeat")
def worker_heartbeat(
    payload: WorkerHeartbeatRequest,
    x_api_key: Optional[str] = Header(default=None),
    authorization: Optional[str] = Header(default=None),
) -> dict[str, Any]:
    ctx = _resolve_auth(x_api_key, authorization, required_role="member")
    now = db.utc_now_iso()
    with db.connect() as conn:
        existing = conn.execute("SELECT id FROM workers WHERE id = ?", (payload.worker_id,)).fetchone()
        if existing:
            conn.execute(
                "UPDATE workers SET status = 'online', last_heartbeat_at = ?, hostname = COALESCE(?, hostname) WHERE id = ?",
                (now, payload.hostname, payload.worker_id),
            )
        else:
            conn.execute(
                """
                INSERT INTO workers (id, tenant_id, hostname, workflow_names_json, status, last_heartbeat_at, started_at)
                VALUES (?, ?, ?, ?, 'online', ?, ?)
                """,
                (payload.worker_id, ctx.tenant_id, payload.hostname or "remote", db.json_dumps(payload.workflow_names), now, now),
            )
    return {"ok": True, "worker_id": payload.worker_id, "heartbeat_at": now}


@app.get("/workers")
def list_workers(
    x_api_key: Optional[str] = Header(default=None),
    authorization: Optional[str] = Header(default=None),
) -> dict[str, Any]:
    ctx = _resolve_auth(x_api_key, authorization)
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT * FROM workers WHERE tenant_id = ? ORDER BY last_heartbeat_at DESC",
            (ctx.tenant_id,),
        ).fetchall()
        return {
            "workers": [
                {
                    "id": r["id"],
                    "hostname": r["hostname"],
                    "workflow_names": db.json_loads(r["workflow_names_json"], []),
                    "status": r["status"],
                    "last_heartbeat_at": str(r["last_heartbeat_at"]),
                    "started_at": str(r["started_at"]),
                }
                for r in rows
            ]
        }


@app.post("/workers/reclaim-leases")
def reclaim_leases_route(
    x_api_key: Optional[str] = Header(default=None),
    authorization: Optional[str] = Header(default=None),
) -> dict[str, Any]:
    ctx = _resolve_auth(x_api_key, authorization, required_role="member")
    result = db.reclaim_expired_leases(ctx.tenant_id)
    return {"reclaimed": result["jobs_reclaimed"] + result["steps_reclaimed"], **result}


@app.post("/jobs/enqueue")
def enqueue_job(
    payload: EnqueueJobRequest,
    x_api_key: Optional[str] = Header(default=None),
    authorization: Optional[str] = Header(default=None),
) -> dict[str, Any]:
    ctx = _resolve_auth(x_api_key, authorization, required_role="member")
    job_id = f"job_{uuid.uuid4().hex[:10]}"
    now = db.utc_now()
    run_after = (now + timedelta(seconds=max(0.0, payload.delay_seconds))).isoformat()
    with db.connect() as conn:
        wf = conn.execute("SELECT id FROM workflows WHERE id = ? AND tenant_id = ?", (payload.workflow_id, ctx.tenant_id)).fetchone()
        if wf is None:
            raise HTTPException(status_code=404, detail=f"Execution '{payload.workflow_id}' not found")
        conn.execute(
            """
            INSERT INTO replay_jobs (
                id, tenant_id, workflow_id, workflow_name, from_step, reason,
                status, payload_json, run_after, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, 'queued', ?, ?, ?)
            """,
            (job_id, ctx.tenant_id, payload.workflow_id, payload.workflow_name, payload.from_step, payload.reason, db.json_dumps(payload.payload), run_after, now.isoformat()),
        )
        row = conn.execute("SELECT * FROM replay_jobs WHERE id = ?", (job_id,)).fetchone()
        return {"job": db.serialize_job(row)}


@app.post("/jobs/claim")
def claim_job(
    payload: ClaimJobRequest,
    x_api_key: Optional[str] = Header(default=None),
    authorization: Optional[str] = Header(default=None),
) -> dict[str, Any]:
    ctx = _resolve_auth(x_api_key, authorization, required_role="member")
    job = db.claim_replay_job(
        tenant_id=ctx.tenant_id,
        worker_id=payload.worker_id,
        workflow_names=payload.workflow_names or None,
        lease_seconds=payload.lease_seconds,
    )
    return {"job": job, "storage": db.storage_driver()}


@app.post("/jobs/{job_id}/complete")
def complete_job(
    job_id: str,
    payload: CompleteJobRequest,
    x_api_key: Optional[str] = Header(default=None),
    authorization: Optional[str] = Header(default=None),
) -> dict[str, Any]:
    ctx = _resolve_auth(x_api_key, authorization, required_role="member")
    if payload.status not in ("completed", "failed"):
        raise HTTPException(status_code=400, detail="status must be 'completed' or 'failed'")
    with db.connect() as conn:
        cur = conn.execute(
            "UPDATE replay_jobs SET status = ?, finished_at = ?, lease_expires_at = NULL, error_message = ? WHERE id = ? AND tenant_id = ?",
            (payload.status, db.utc_now_iso(), payload.error_message, job_id, ctx.tenant_id),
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
    authorization: Optional[str] = Header(default=None),
) -> dict[str, Any]:
    ctx = _resolve_auth(x_api_key, authorization)
    with db.connect() as conn:
        sql = "SELECT * FROM replay_jobs WHERE tenant_id = ?"
        params: list[Any] = [ctx.tenant_id]
        if status and status != "all":
            sql += " AND status = ?"
            params.append(status)
        sql += " ORDER BY created_at DESC LIMIT ?"
        params.append(limit)
        rows = conn.execute(sql, params).fetchall()
        return {"jobs": [db.serialize_job(r) for r in rows]}


# ── Replay from Step X ───────────────────────────────────────────────────────

@app.post("/runs/{run_id}/replay")
def replay_run(
    run_id: str,
    payload: ReplayRequest,
    x_api_key: Optional[str] = Header(default=None),
    authorization: Optional[str] = Header(default=None),
) -> dict[str, Any]:
    ctx = _resolve_auth(x_api_key, authorization, required_role="member")
    now = db.utc_now_iso()
    should_alert = False
    alert_step: Optional[str] = None
    alert_msg: Optional[str] = None
    alert_attempts = 1
    alert_permanent = False
    wf_name = ""

    with db.connect() as conn:
        wf = conn.execute("SELECT * FROM workflows WHERE id = ? AND tenant_id = ?", (run_id, ctx.tenant_id)).fetchone()
        if wf is None:
            raise HTTPException(status_code=404, detail=f"Execution '{run_id}' not found")
        wf_name = wf["name"]
        meta = db.json_loads(wf["metadata_json"], {})
        steps = conn.execute("SELECT * FROM steps WHERE workflow_id = ? ORDER BY step_index ASC, id ASC", (run_id,)).fetchall()
        if not steps:
            raise HTTPException(status_code=400, detail="Execution has no recorded steps")

        if payload.from_step:
            matched = [s for s in steps if s["step_name"] == payload.from_step]
            if not matched:
                raise HTTPException(status_code=404, detail=f"Step '{payload.from_step}' not found")
            start_idx = int(matched[0]["step_index"])
        else:
            first_bad = next((s for s in steps if s["status"] in ("failed", "retrying", "pending")), None)
            start_idx = int(first_bad["step_index"]) if first_bad else 0

        resumed_step_name = next((s["step_name"] for s in steps if int(s["step_index"]) == start_idx), steps[0]["step_name"])

        resolved_mode = payload.mode
        if resolved_mode == "auto":
            resolved_mode = "simulate" if wf["trigger_source"] == "live_simulator" else "simulate"

        if resolved_mode == "queue":
            for s in steps:
                if int(s["step_index"]) >= start_idx:
                    conn.execute(
                        "UPDATE steps SET status = 'pending', error_message = NULL, error_type = NULL, error_trace = NULL, next_retry_at = NULL, lease_owner = NULL, lease_expires_at = NULL, finished_at = NULL WHERE id = ?",
                        (s["id"],),
                    )
            job_id = f"job_{uuid.uuid4().hex[:10]}"
            conn.execute(
                """
                INSERT INTO replay_jobs (id, tenant_id, workflow_id, workflow_name, from_step, reason, status, payload_json, run_after, created_at)
                VALUES (?, ?, ?, ?, ?, 'manual_replay', 'queued', ?, ?, ?)
                """,
                (job_id, ctx.tenant_id, run_id, wf_name, resumed_step_name, db.json_dumps({"metadata": meta, "from_step": resumed_step_name, "version": wf["workflow_version"]}), now, now),
            )
            conn.execute(
                "UPDATE workflows SET status = 'queued', finished_at = NULL, replay_count = replay_count + 1, resumed_from_step = ? WHERE id = ? AND tenant_id = ?",
                (resumed_step_name, run_id, ctx.tenant_id),
            )
            job_row = conn.execute("SELECT * FROM replay_jobs WHERE id = ?", (job_id,)).fetchone()
            queued_job_serialized = db.serialize_job(job_row)
            queued_return = True
        else:
            queued_job_serialized = None
            queued_return = False

        if not queued_return:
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
                    conn.execute("UPDATE steps SET status = 'cached', cache_hits = cache_hits + 1 WHERE id = ?", (s["id"],))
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
                        err_msg = "Invalid API key (HTTP 400)" if is_perm else "Stripe API Timeout (502)"
                        conn.execute(
                            "UPDATE steps SET status = 'failed', attempt_count = ?, error_message = ?, error_type = ?, is_permanent_error = ?, retry_schedule_json = ?, duration_ms = 1420, finished_at = ? WHERE id = ?",
                            (attempts, err_msg, "PermanentError" if is_perm else "TransientError", bool(is_perm), db.json_dumps([] if is_perm else [5.0, 30.0, 120.0]), now, s["id"]),
                        )
                        total_duration += 1420
                        should_alert = True
                        alert_step, alert_msg, alert_attempts, alert_permanent = s["step_name"], err_msg, attempts, is_perm
                        conn.execute(
                            "UPDATE workflows SET status = 'failed', finished_at = ?, duration_ms = ?, saved_cost_usd = saved_cost_usd + ?, saved_llm_calls = saved_llm_calls + ?, saved_tokens = saved_tokens + ?, saved_ms = saved_ms + ?, replay_count = replay_count + 1, resumed_from_step = ? WHERE id = ? AND tenant_id = ?",
                            (now, total_duration, added_cost, added_llm, added_tokens, added_ms, resumed_step_name, run_id, ctx.tenant_id),
                        )
                        break

                    attempts = int(s["attempt_count"] or 0) + 1
                    step_dur = random.randint(140, 620) if not s["is_llm_step"] else random.randint(1400, 2300)
                    existing_out = db.json_loads(s["output_json"])
                    out_obj = existing_out if (existing_out and s["status"] == "succeeded") else _demo_step_output(s["step_name"], customer_email, amount_usd)
                    existing_in = db.json_loads(s["input_json"]) or {"replayed_from": resumed_step_name}
                    conn.execute(
                        "UPDATE steps SET status = 'succeeded', input_json = ?, output_json = ?, error_message = NULL, error_type = NULL, error_trace = NULL, is_permanent_error = 0, attempt_count = ?, next_retry_at = NULL, started_at = ?, finished_at = ?, duration_ms = ? WHERE id = ?",
                        (db.json_dumps(existing_in), db.json_dumps(out_obj), attempts, now, now, step_dur, s["id"]),
                    )
                    total_duration += step_dur
            else:
                conn.execute(
                    "UPDATE workflows SET status = 'completed', finished_at = ?, duration_ms = ?, saved_cost_usd = saved_cost_usd + ?, saved_llm_calls = saved_llm_calls + ?, saved_tokens = saved_tokens + ?, saved_ms = saved_ms + ?, replay_count = replay_count + 1, resumed_from_step = ? WHERE id = ? AND tenant_id = ?",
                    (now, total_duration, added_cost, added_llm, added_tokens, added_ms, resumed_step_name, run_id, ctx.tenant_id),
                )

    if queued_return:
        db.record_audit(ctx.tenant_id, "execution.replay_queued", resource=run_id, actor_id=ctx.user_id, actor_email=ctx.email, detail={"from_step": resumed_step_name, "job_id": queued_job_serialized["id"] if queued_job_serialized else None})
        out = _fetch_run_with_steps(run_id, ctx.tenant_id)
        out["execution_mode"] = "queued_for_worker"
        out["job"] = queued_job_serialized
        return out

    if should_alert:
        dispatch_alerts(event_type="step.permanent_error" if alert_permanent else "workflow.failed", workflow_id=run_id, workflow_name=wf_name, step_name=alert_step, error_message=alert_msg, attempts=alert_attempts, is_permanent=alert_permanent, tenant_id=ctx.tenant_id)

    db.record_audit(ctx.tenant_id, "execution.simulated_replay", resource=run_id, actor_id=ctx.user_id, actor_email=ctx.email, detail={"from_step": resumed_step_name})
    result = _fetch_run_with_steps(run_id, ctx.tenant_id)
    result["execution_mode"] = "simulated"
    result["replay_savings"] = {
        "resumed_from_step": resumed_step_name,
        "saved_cost_usd": round(added_cost, 4),
        "saved_llm_calls": added_llm,
        "saved_tokens": added_tokens,
        "saved_ms": added_ms,
    }
    return result


# ── Demo Simulator ───────────────────────────────────────────────────────────

@app.post("/runs/demo")
def trigger_demo_run(
    payload: DemoRunRequest,
    x_api_key: Optional[str] = Header(default=None),
    authorization: Optional[str] = Header(default=None),
) -> dict[str, Any]:
    ctx = _resolve_auth(x_api_key, authorization, required_role="member")
    run_id = f"run_demo_{uuid.uuid4().hex[:6]}"
    now = db.utc_now()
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
            "INSERT INTO workflows (id, tenant_id, project_id, name, workflow_version, status, trigger_source, started_at, metadata_json) VALUES (?, ?, 'proj_default', ?, 'v1', 'running', 'live_simulator', ?, ?)",
            (run_id, ctx.tenant_id, payload.pipeline_name, t_iso(0), db.json_dumps({"customer_email": payload.customer_email, "amount_usd": payload.amount_usd, "model": "gpt-4o", "simulated_mode": mode})),
        )
        cursor_ms = 0
        halted = False
        for idx, (s_name, dur, cost, tokens, is_llm, s_in) in enumerate(steps_spec):
            idem = f"idem_{s_name}_{run_id}"
            if halted:
                conn.execute("INSERT INTO steps (workflow_id, step_index, step_name, status, input_json, attempt_count, max_retries, idempotency_key, estimated_cost_usd, llm_tokens, is_llm_step) VALUES (?, ?, ?, 'pending', ?, 0, 3, ?, ?, ?, ?)", (run_id, idx, s_name, db.json_dumps(s_in), idem, cost, tokens, bool(is_llm)))
                continue
            if mode == "permanent_400" and idx == 1:
                err_msg = "Invalid OpenAI API Key (HTTP 401 Unauthorized) — halted immediately at attempt 1"
                conn.execute("INSERT INTO steps (workflow_id, step_index, step_name, status, input_json, error_message, error_type, error_trace, is_permanent_error, attempt_count, max_retries, retry_schedule_json, idempotency_key, started_at, finished_at, duration_ms, estimated_cost_usd, llm_tokens, is_llm_step) VALUES (?, ?, ?, 'failed', ?, ?, 'PermanentError · HTTP 401', ?, TRUE, 1, 3, '[]', ?, ?, ?, 640, ?, ?, ?)", (run_id, idx, s_name, db.json_dumps(s_in), err_msg, f"PermanentError: {err_msg}", idem, t_iso(cursor_ms), t_iso(cursor_ms + 640), cost, tokens, bool(is_llm)))
                cursor_ms += 640
                wf_status = "failed"
                halted = True
                alert_info = ("step.permanent_error", s_name, err_msg, 1, True)
                continue
            if mode == "timeout_502" and idx == 3:
                err_msg = "Stripe API Gateway Timeout (502 Bad Gateway) — paused at Step 4. Steps 1–3 checkpointed."
                conn.execute("INSERT INTO steps (workflow_id, step_index, step_name, status, input_json, error_message, error_type, error_trace, is_permanent_error, attempt_count, max_retries, retry_schedule_json, idempotency_key, started_at, finished_at, duration_ms, estimated_cost_usd, llm_tokens, is_llm_step) VALUES (?, ?, ?, 'failed', ?, ?, 'TransientError · HTTP 502', ?, FALSE, 4, 3, '[5.0, 30.0, 120.0]', ?, ?, ?, ?, ?, ?, ?)", (run_id, idx, s_name, db.json_dumps(s_in), err_msg, f"TransientError: {err_msg}", idem, t_iso(cursor_ms), t_iso(cursor_ms + dur), dur, cost, tokens, bool(is_llm)))
                cursor_ms += dur
                wf_status = "failed"
                halted = True
                alert_info = ("workflow.failed", s_name, err_msg, 4, False)
                continue
            if mode == "rate_limit_429" and idx == 1:
                err_msg = "OpenAI 429 Rate Limit — retrying with exponential backoff (next attempt in 30s)"
                conn.execute("INSERT INTO steps (workflow_id, step_index, step_name, status, input_json, error_message, error_type, error_trace, is_permanent_error, attempt_count, max_retries, next_retry_at, retry_schedule_json, idempotency_key, started_at, duration_ms, estimated_cost_usd, llm_tokens, is_llm_step) VALUES (?, ?, ?, 'retrying', ?, ?, 'TransientError · HTTP 429', ?, FALSE, 2, 3, ?, '[5.0, 30.0]', ?, ?, 910, ?, ?, ?)", (run_id, idx, s_name, db.json_dumps(s_in), err_msg, "RateLimitError: 429 TPM quota reached.", t_iso(cursor_ms + 30000), idem, t_iso(cursor_ms), cost, tokens, bool(is_llm)))
                cursor_ms += 910
                wf_status = "retrying"
                halted = True
                continue
            out = _demo_step_output(s_name, payload.customer_email, payload.amount_usd)
            conn.execute("INSERT INTO steps (workflow_id, step_index, step_name, status, input_json, output_json, attempt_count, max_retries, idempotency_key, started_at, finished_at, duration_ms, estimated_cost_usd, llm_tokens, is_llm_step) VALUES (?, ?, ?, 'succeeded', ?, ?, 1, 3, ?, ?, ?, ?, ?, ?, ?)", (run_id, idx, s_name, db.json_dumps(s_in), db.json_dumps(out), idem, t_iso(cursor_ms), t_iso(cursor_ms + dur), dur, cost, tokens, bool(is_llm)))
            cursor_ms += dur

        conn.execute("UPDATE workflows SET status = ?, finished_at = ?, duration_ms = ? WHERE id = ? AND tenant_id = ?", (wf_status, None if wf_status == "retrying" else t_iso(cursor_ms), cursor_ms, run_id, ctx.tenant_id))

    if alert_info:
        dispatch_alerts(event_type=alert_info[0], workflow_id=run_id, workflow_name=payload.pipeline_name, step_name=alert_info[1], error_message=alert_info[2], attempts=alert_info[3], is_permanent=alert_info[4], tenant_id=ctx.tenant_id)
    return _fetch_run_with_steps(run_id, ctx.tenant_id)


# ── API Keys (create, rotate, revoke) ────────────────────────────────────────

@app.get("/api-keys")
def list_api_keys(
    x_api_key: Optional[str] = Header(default=None),
    authorization: Optional[str] = Header(default=None),
) -> dict[str, Any]:
    ctx = _resolve_auth(x_api_key, authorization)
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT id, tenant_id, project_id, name, key_prefix, created_at, last_used_at, revoked FROM api_keys WHERE tenant_id = ? ORDER BY created_at DESC",
            (ctx.tenant_id,),
        ).fetchall()
        return {"api_keys": [{**dict(r), "revoked": bool(r["revoked"]), "created_at": str(r["created_at"]), "last_used_at": str(r["last_used_at"]) if r["last_used_at"] else None} for r in rows]}


@app.post("/api-keys")
def create_api_key(
    payload: CreateApiKeyRequest,
    x_api_key: Optional[str] = Header(default=None),
    authorization: Optional[str] = Header(default=None),
) -> dict[str, Any]:
    ctx = _resolve_auth(x_api_key, authorization, required_role="admin")
    target_tenant = payload.tenant_id.strip() if (payload.tenant_id and ctx.auth_type == "anonymous" and not _auth_required()) else ctx.tenant_id
    name = payload.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="API key name is required")
    plaintext, prefix, key_hash = db.generate_api_key()
    key_id = f"key_{uuid.uuid4().hex[:8]}"
    now = db.utc_now_iso()
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO api_keys (id, tenant_id, project_id, name, key_prefix, key_hash, created_at, revoked) VALUES (?, ?, ?, ?, ?, ?, ?, FALSE)",
            (key_id, target_tenant, payload.project_id, name, prefix, key_hash, now),
        )
    db.record_audit(target_tenant, "api_key.created", resource=key_id, actor_id=ctx.user_id, actor_email=ctx.email, detail={"name": name})
    return {"id": key_id, "tenant_id": target_tenant, "project_id": payload.project_id, "name": name, "key_prefix": prefix, "secret": plaintext, "created_at": now, "revoked": False}


@app.post("/api-keys/{key_id}/rotate")
def rotate_api_key(
    key_id: str,
    x_api_key: Optional[str] = Header(default=None),
    authorization: Optional[str] = Header(default=None),
) -> dict[str, Any]:
    ctx = _resolve_auth(x_api_key, authorization, required_role="admin")
    plaintext, prefix, key_hash = db.generate_api_key()
    new_id = f"key_{uuid.uuid4().hex[:8]}"
    now = db.utc_now_iso()
    with db.connect() as conn:
        old = conn.execute("SELECT * FROM api_keys WHERE id = ? AND tenant_id = ?", (key_id, ctx.tenant_id)).fetchone()
        if old is None:
            raise HTTPException(status_code=404, detail="API key not found")
        conn.execute("UPDATE api_keys SET revoked = 1 WHERE id = ?", (key_id,))
        conn.execute(
            "INSERT INTO api_keys (id, tenant_id, project_id, name, key_prefix, key_hash, created_at, rotated_from_id, revoked) VALUES (?, ?, ?, ?, ?, ?, ?, ?, FALSE)",
            (new_id, ctx.tenant_id, old["project_id"], old["name"], prefix, key_hash, now, key_id),
        )
    db.record_audit(ctx.tenant_id, "api_key.rotated", resource=new_id, actor_id=ctx.user_id, actor_email=ctx.email, detail={"replaced": key_id})
    return {"id": new_id, "tenant_id": ctx.tenant_id, "project_id": old["project_id"], "name": old["name"], "key_prefix": prefix, "secret": plaintext, "created_at": now, "revoked": False}


@app.delete("/api-keys/{key_id}")
def revoke_api_key(
    key_id: str,
    x_api_key: Optional[str] = Header(default=None),
    authorization: Optional[str] = Header(default=None),
) -> dict[str, Any]:
    ctx = _resolve_auth(x_api_key, authorization, required_role="admin")
    with db.connect() as conn:
        cur = conn.execute("UPDATE api_keys SET revoked = 1 WHERE id = ? AND tenant_id = ?", (key_id, ctx.tenant_id))
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="API key not found")
    db.record_audit(ctx.tenant_id, "api_key.revoked", resource=key_id, actor_id=ctx.user_id, actor_email=ctx.email)
    return {"revoked": True, "id": key_id}


# ── Webhooks & Alerts ────────────────────────────────────────────────────────

@app.get("/webhooks")
def list_webhooks(
    x_api_key: Optional[str] = Header(default=None),
    authorization: Optional[str] = Header(default=None),
) -> dict[str, Any]:
    ctx = _resolve_auth(x_api_key, authorization)
    with db.connect() as conn:
        rows = conn.execute("SELECT * FROM webhooks WHERE tenant_id = ? ORDER BY created_at DESC", (ctx.tenant_id,)).fetchall()
        return {"webhooks": [{"id": r["id"], "name": r["name"], "provider": r["provider"], "url": r["url"], "events": db.json_loads(r["events_json"], []), "enabled": bool(r["enabled"]), "created_at": str(r["created_at"])} for r in rows]}


@app.post("/webhooks")
def create_webhook(
    payload: CreateWebhookRequest,
    x_api_key: Optional[str] = Header(default=None),
    authorization: Optional[str] = Header(default=None),
) -> dict[str, Any]:
    ctx = _resolve_auth(x_api_key, authorization, required_role="member")
    safe, reason = validate_webhook_url(payload.url)
    if not safe:
        raise HTTPException(status_code=400, detail=f"Invalid webhook URL (SSRF check failed): {reason}")
    wh_id = f"wh_{uuid.uuid4().hex[:8]}"
    now = db.utc_now_iso()
    with db.connect() as conn:
        conn.execute("INSERT INTO webhooks (id, tenant_id, name, provider, url, events_json, enabled, created_at) VALUES (?, ?, ?, ?, ?, ?, TRUE, ?)", (wh_id, ctx.tenant_id, payload.name.strip(), payload.provider, payload.url.strip(), db.json_dumps(payload.events), now))
    db.record_audit(ctx.tenant_id, "webhook.created", resource=wh_id, actor_id=ctx.user_id, actor_email=ctx.email)
    return {"id": wh_id, "name": payload.name.strip(), "provider": payload.provider, "url": payload.url.strip(), "events": payload.events, "enabled": True, "created_at": now}


@app.patch("/webhooks/{webhook_id}")
def update_webhook(
    webhook_id: str,
    payload: UpdateWebhookRequest,
    x_api_key: Optional[str] = Header(default=None),
    authorization: Optional[str] = Header(default=None),
) -> dict[str, Any]:
    ctx = _resolve_auth(x_api_key, authorization, required_role="member")
    if payload.url is not None:
        safe, reason = validate_webhook_url(payload.url)
        if not safe:
            raise HTTPException(status_code=400, detail=f"Invalid webhook URL (SSRF check failed): {reason}")
    with db.connect() as conn:
        row = conn.execute("SELECT * FROM webhooks WHERE id = ? AND tenant_id = ?", (webhook_id, ctx.tenant_id)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Webhook not found")
        conn.execute("UPDATE webhooks SET enabled = ?, url = ?, name = ? WHERE id = ? AND tenant_id = ?", (bool(row["enabled"]) if payload.enabled is None else bool(payload.enabled), row["url"] if payload.url is None else payload.url.strip(), row["name"] if payload.name is None else payload.name.strip(), webhook_id, ctx.tenant_id))
        updated = conn.execute("SELECT * FROM webhooks WHERE id = ?", (webhook_id,)).fetchone()
        return {"id": updated["id"], "name": updated["name"], "provider": updated["provider"], "url": updated["url"], "events": db.json_loads(updated["events_json"], []), "enabled": bool(updated["enabled"]), "created_at": str(updated["created_at"])}


@app.delete("/webhooks/{webhook_id}")
def delete_webhook(
    webhook_id: str,
    x_api_key: Optional[str] = Header(default=None),
    authorization: Optional[str] = Header(default=None),
) -> dict[str, Any]:
    ctx = _resolve_auth(x_api_key, authorization, required_role="member")
    with db.connect() as conn:
        cur = conn.execute("DELETE FROM webhooks WHERE id = ? AND tenant_id = ?", (webhook_id, ctx.tenant_id))
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Webhook not found")
    return {"deleted": True, "id": webhook_id}


@app.post("/webhooks/{webhook_id}/test")
def test_webhook(
    webhook_id: str,
    x_api_key: Optional[str] = Header(default=None),
    authorization: Optional[str] = Header(default=None),
) -> dict[str, Any]:
    ctx = _resolve_auth(x_api_key, authorization, required_role="member")
    logs = dispatch_alerts(event_type="webhook.test", workflow_id="run_test_ping", workflow_name="savestate_healthcheck", step_name="ping_alert_channel", error_message="Test notification triggered from SaveState dashboard.", attempts=1, is_permanent=False, target_webhook_id=webhook_id, tenant_id=ctx.tenant_id)
    if not logs:
        raise HTTPException(status_code=404, detail="Webhook not found")
    return {"delivery": logs[0]}


@app.get("/alerts")
def list_alerts(
    limit: int = Query(default=40, ge=1, le=200),
    x_api_key: Optional[str] = Header(default=None),
    authorization: Optional[str] = Header(default=None),
) -> dict[str, Any]:
    ctx = _resolve_auth(x_api_key, authorization)
    with db.connect() as conn:
        rows = conn.execute("SELECT * FROM alert_logs WHERE tenant_id = ? ORDER BY created_at DESC LIMIT ?", (ctx.tenant_id, limit)).fetchall()
        return {"alerts": [{"id": r["id"], "webhook_id": r["webhook_id"], "workflow_id": r["workflow_id"], "step_name": r["step_name"], "event_type": r["event_type"], "status_code": r["status_code"], "delivered": bool(r["delivered"]), "payload": db.json_loads(r["payload_json"], {}), "response_excerpt": r["response_excerpt"], "created_at": str(r["created_at"])} for r in rows]}


# ── Usage, Plans & Audit Logs ────────────────────────────────────────────────

@app.get("/plans")
def get_plans() -> dict[str, Any]:
    return {"plans": list_plans()}


@app.get("/usage")
def get_usage(
    x_api_key: Optional[str] = Header(default=None),
    authorization: Optional[str] = Header(default=None),
) -> dict[str, Any]:
    ctx = _resolve_auth(x_api_key, authorization)
    month = db.current_month_bucket()
    with db.connect() as conn:
        org = conn.execute("SELECT id, name, plan_id FROM organizations WHERE id = ?", (ctx.tenant_id,)).fetchone()
        plan = get_plan(org["plan_id"] if org else "free")
        rows = conn.execute(
            "SELECT event_type, COALESCE(SUM(quantity), 0) AS qty, COALESCE(SUM(bytes_stored), 0) AS bytes FROM usage_events WHERE tenant_id = ? AND month_bucket = ? GROUP BY event_type",
            (ctx.tenant_id, month),
        ).fetchall()
        agg = {r["event_type"]: {"quantity": int(r["qty"]), "bytes": int(r["bytes"])} for r in rows}
        storage_bytes = sum(v["bytes"] for v in agg.values())
        return {
            "month": month,
            "plan": plan,
            "executions": agg.get("execution", {}).get("quantity", 0),
            "steps_completed": agg.get("step_completed", {}).get("quantity", 0),
            "steps_failed": agg.get("step_failed", {}).get("quantity", 0),
            "retries": agg.get("retry", {}).get("quantity", 0),
            "storage_bytes": storage_bytes,
            "execution_limit": plan["monthly_executions"],
        }


@app.get("/audit-logs")
def get_audit_logs(
    limit: int = Query(default=50, ge=1, le=200),
    x_api_key: Optional[str] = Header(default=None),
    authorization: Optional[str] = Header(default=None),
) -> dict[str, Any]:
    ctx = _resolve_auth(x_api_key, authorization, required_role="admin")
    with db.connect() as conn:
        rows = conn.execute("SELECT * FROM audit_logs WHERE tenant_id = ? ORDER BY created_at DESC LIMIT ?", (ctx.tenant_id, limit)).fetchall()
        return {"audit_logs": [{**dict(r), "detail": db.json_loads(r["detail_json"], {}), "created_at": str(r["created_at"])} for r in rows]}
