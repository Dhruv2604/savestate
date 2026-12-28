from __future__ import annotations

import asyncio
import dataclasses
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "sdk"))
sys.path.insert(0, str(ROOT / "backend"))

from savestate import (  # noqa: E402
    IdempotencyViolationError,
    JsonSerializer,
    SaveState,
    SavestateClient,
    SavestateWorker,
    SerializationError,
    StepExhaustedError,
    TransientError,
    WorkflowVersionMismatchError,
    can_transition,
    durable_step,
    extract_retry_after_seconds,
)


def test_v3_real_cross_process_crash_recovery(tmp_path: Path):
    """
    REAL crash-recovery test:
    Process 1 runs Steps 1 & 2, persists checkpoints, and terminates abruptly with os._exit(1).
    Process 2 (completely fresh Python interpreter) resumes the exact same execution_id,
    SKIPS Steps 1 & 2, and completes Step 3.
    """
    db_path = str(tmp_path / "crash.db")
    marker = str(tmp_path / "calls.log")
    script = f"""
import os, sys
sys.path.insert(0, {str(ROOT / 'sdk')!r})
from savestate import SaveState

ss = SaveState(local_db_path={db_path!r})
mode = sys.argv[1]

def log_call(name):
    with open({marker!r}, "a") as f:
        f.write(name + "\\n")

@ss.durable_step(name="step_1")
def step_1():
    log_call("step_1")
    return {{"ok": 1}}

@ss.durable_step(name="step_2", is_llm_step=True, estimated_cost_usd=0.05, llm_tokens=1500)
def step_2(x):
    log_call("step_2")
    return {{"ok": 2, "prev": x["ok"]}}

@ss.durable_step(name="step_3", lease_seconds=0.1)
def step_3(y):
    log_call("step_3")
    if mode == "crash":
        os._exit(1)  # Abrupt hard kill — no finally/cleanup!
    return {{"done": True, "val": y["ok"]}}

if mode == "recover":
    ss.backend.reclaim_expired_leases()

with ss.workflow("cross-proc-job", execution_id="exec_crash_99", version="v1"):
    a = step_1()
    b = step_2(a)
    step_3(b)
"""
    # Process 1 hard-crashes inside step_3 after steps 1 & 2 checkpointed
    p1 = subprocess.run([sys.executable, "-c", script, "crash"], capture_output=True, text=True)
    assert p1.returncode == 1

    # Wait briefly for crashed worker's lease to expire, then Process 2 reclaims & resumes
    import time
    time.sleep(0.2)
    p2 = subprocess.run([sys.executable, "-c", script, "recover"], capture_output=True, text=True)
    assert p2.returncode == 0, p2.stderr

    recorded = Path(marker).read_text().strip().splitlines()
    # step_1 and step_2 ran EXACTLY ONCE across two separate Python processes!
    assert recorded == ["step_1", "step_2", "step_3", "step_3"]


def test_v3_workflow_version_mismatch_and_reset(tmp_path: Path):
    client = SaveState(local_db_path=tmp_path / "ver.db")

    @client.durable_step(name="s1")
    def s1():
        return {"v": 1}

    with client.workflow("doc-flow", execution_id="exec_ver_1", version="v1"):
        s1()

    # Resuming with v2 MUST raise WorkflowVersionMismatchError
    with pytest.raises(WorkflowVersionMismatchError):
        with client.workflow("doc-flow", execution_id="exec_ver_1", version="v2"):
            s1()

    # Explicit opt-in reset clears incompatible checkpoints and runs v2
    with client.workflow("doc-flow", execution_id="exec_ver_1", version="v2", on_version_mismatch="reset"):
        assert s1() == {"v": 1}


def test_v3_custom_serialization_and_retry_after(tmp_path: Path):
    @dataclasses.dataclass
    class Report:
        title: str
        created: datetime

    client = SaveState(local_db_path=tmp_path / "ser.db", serializer=JsonSerializer())

    @client.durable_step(name="make_report")
    def make_report():
        return Report(title="Q4 Summary", created=datetime(2026, 12, 28, tzinfo=timezone.utc))

    with client.workflow("report-job", execution_id="exec_ser_1"):
        res = make_report()
    assert res.title == "Q4 Summary"

    # Re-reading returns serialized JSON-compatible dict
    with client.workflow("report-job", execution_id="exec_ser_1"):
        cached = make_report()
    assert cached["title"] == "Q4 Summary"

    # Non-serializable object fails loudly with SerializationError
    with pytest.raises(SerializationError):
        JsonSerializer(strict=True).dumps(object())

    # Retry-After header parsing
    class Fake429(Exception):
        status_code = 429
        headers = {"Retry-After": "12"}

    assert extract_retry_after_seconds(Fake429()) == 12.0
    assert extract_retry_after_seconds(TransientError("429", status_code=429, retry_after=7.5)) == 7.5


def test_v3_async_sdk_and_state_transitions(tmp_path: Path):
    assert can_transition("running", "paused") is True
    assert can_transition("paused", "cancelled") is True
    assert can_transition("completed", "paused") is False

    client = SaveState(local_db_path=tmp_path / "async.db")
    calls = {"a": 0, "b": 0}

    @client.durable_step(name="async_a")
    async def async_a(x: int) -> int:
        calls["a"] += 1
        await asyncio.sleep(0)
        return x * 10

    @client.durable_step(name="async_b")
    async def async_b(y: int) -> int:
        calls["b"] += 1
        await asyncio.sleep(0)
        return y + 5

    async def go():
        with client.workflow("async-job", execution_id="exec_async_1"):
            return await async_b(await async_a(3))

    assert asyncio.run(go()) == 35
    assert asyncio.run(go()) == 35
    assert calls == {"a": 1, "b": 1}


def test_v3_lease_prevention_and_expired_lease_recovery(tmp_path: Path):
    client = SaveState(local_db_path=tmp_path / "lease.db")
    client.backend.ensure_workflow("exec_lease", "lease-job")
    # Worker A holds active lease on step_x
    client.backend.start_step(
        "exec_lease", "step_x", 0, "idem_x", "{}", 3, 0.0, 0, False, lease_owner="worker-A", lease_seconds=60.0
    )
    # Worker B MUST be blocked while Worker A's lease is active
    with pytest.raises(IdempotencyViolationError):
        client.backend.start_step(
            "exec_lease", "step_x", 0, "idem_x", "{}", 3, 0.0, 0, False, lease_owner="worker-B", lease_seconds=60.0
        )

    # Expire a claimed replay job lease and verify automatic reclaim
    job = client.backend.enqueue_job("exec_lease", "lease-job", from_step="step_x")
    claimed = client.backend.claim_job("worker-dead", ["lease-job"], lease_seconds=0.0)
    assert claimed is not None and claimed["id"] == job["id"]
    with client.backend._connect() as conn:  # noqa: SLF001
        past = (datetime.now(timezone.utc) - timedelta(seconds=10)).isoformat()
        conn.execute("UPDATE replay_jobs SET lease_expires_at = ? WHERE id = ?", (past, job["id"]))

    reclaimed = client.backend.reclaim_expired_leases()
    assert reclaimed == 1
    reclaimed_job = client.backend.claim_job("worker-healthy", ["lease-job"])
    assert reclaimed_job is not None and reclaimed_job["id"] == job["id"]


def test_v3_auth_rbac_projects_rotation_redaction_and_quotas(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("SAVESTATE_DB_PATH", str(tmp_path / "saas.db"))
    monkeypatch.setenv("SAVESTATE_REQUIRE_AUTH", "true")
    from app.main import app  # noqa: E402
    from app.security import redact_sensitive  # noqa: E402

    # Sensitive data redaction check
    redacted = redact_sensitive({"api_key": "sk-1234567890", "nested": {"password": "pw", "safe": "ok"}})
    assert redacted["api_key"] == "[REDACTED]"
    assert redacted["nested"]["password"] == "[REDACTED]"
    assert redacted["nested"]["safe"] == "ok"

    with TestClient(app) as tc:
        # Register Org A (owner) and Org B (owner)
        reg_a = tc.post("/auth/register", json={"email": "alice@orga.dev", "password": "strongpassword1", "name": "Alice", "org_name": "Org A"}).json()
        reg_b = tc.post("/auth/register", json={"email": "bob@orgb.dev", "password": "strongpassword2", "name": "Bob", "org_name": "Org B"}).json()
        ha = {"Authorization": f"Bearer {reg_a['access_token']}"}
        hb = {"Authorization": f"Bearer {reg_b['access_token']}"}

        # Login works with scrypt password verification
        login_res = tc.post("/auth/login", json={"email": "alice@orga.dev", "password": "strongpassword1"})
        assert login_res.status_code == 200
        assert tc.post("/auth/login", json={"email": "alice@orga.dev", "password": "wrong"}).status_code == 401

        # Create project & rotate API key
        proj = tc.post("/projects", json={"name": "AI Pipelines"}, headers=ha).json()
        key = tc.post("/api-keys", json={"name": "worker-1", "project_id": proj["id"]}, headers=ha).json()
        rotated = tc.post(f"/api-keys/{key['id']}/rotate", headers=ha).json()
        assert rotated["secret"] != key["secret"]
        # Old key is revoked immediately
        assert tc.get("/runs", headers={"X-API-Key": key["secret"]}).status_code == 401
        assert tc.get("/runs", headers={"X-API-Key": rotated["secret"]}).status_code == 200

        # Org A creates a run; Org B CANNOT access it
        r = tc.post("/runs", json={"id": "run_org_a", "name": "doc-job", "project_id": proj["id"], "metadata": {"api_key": "sk-secret"}}, headers=ha)
        assert r.status_code == 200
        assert r.json()["metadata"]["api_key"] == "[REDACTED]"
        assert tc.get("/runs/run_org_a", headers=hb).status_code == 404

        # Pause & cancel controls work cleanly
        assert tc.post("/runs/run_org_a/pause", headers=ha).json()["status"] == "paused"
        assert tc.post("/runs/run_org_a/cancel", headers=ha).json()["status"] == "cancelled"

        # Usage & audit logs populated
        usage = tc.get("/usage", headers=ha).json()
        assert usage["executions"] == 1
        assert len(tc.get("/audit-logs", headers=ha).json()["audit_logs"]) >= 4

        monkeypatch.setenv("SAVESTATE_REQUIRE_AUTH", "false")


def test_v3_postgres_url_password_escaping():
    from app.db import normalize_database_url  # noqa: E402

    raw = "postgresql://postgres.abc:my@pass#1!@aws-0-ap-south-1.pooler.supabase.com:6543/postgres"
    fixed = normalize_database_url(raw)
    assert "@aws-0-ap-south-1.pooler.supabase.com:6543/postgres" in fixed
    assert "my%40pass%231%21" in fixed
    # Idempotent if already percent-encoded
    assert normalize_database_url(fixed) == fixed


def test_v3_ai_integration_examples(tmp_path: Path):
    sys.path.insert(0, str(ROOT / "examples"))
    from openai_workflow import build_openai_pipeline  # noqa: E402
    from document_rag_pipeline import build_document_pipeline  # noqa: E402

    ss = SaveState(local_db_path=tmp_path / "ai.db")
    llm_hits = 0

    def counting_llm(prompt: str):
        nonlocal llm_hits
        llm_hits += 1
        return {"text": prompt, "tokens": 100}

    pipe = build_openai_pipeline(ss, counting_llm, lambda cid, k: {"cid": cid, "key": k})
    out1 = pipe("c1", "exec_oai_1")
    out2 = pipe("c1", "exec_oai_1")
    assert out1 == out2
    assert llm_hits == 1

    doc_pipe = build_document_pipeline(ss)
    assert doc_pipe("a.pdf", "exec_doc_1")["upserted"] == 24
