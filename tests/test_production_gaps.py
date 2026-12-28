from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "sdk"))
sys.path.insert(0, str(ROOT / "backend"))

from savestate import (  # noqa: E402
    SavestateClient,
    SavestateWorker,
    StepExhaustedError,
    TransientError,
    current_idempotency_key,
)


def test_gap1_and_gap5_durable_retry_and_worker_executes_real_function(tmp_path: Path):
    """
    Proves BOTH:
    - execute_retries_inline=False does NOT sleep in memory; it durably enqueues a replay job.
    - SavestateWorker independently claims the job and executes the ACTUAL customer Python function,
      skipping Steps 1-2 via checkpoint cache and completing Step 3!
    """
    client = SavestateClient(local_db_path=tmp_path / "worker.db", sleep_fn=lambda _: (_ for _ in ()).throw(AssertionError("Must not sleep inline!")))
    calls = {"pull": 0, "llm": 0, "charge": 0}
    seen_keys: list[str] = []
    fail_once = {"flag": True}

    @client.durable_step(name="pull_customer")
    def pull_customer(cid: str) -> dict:
        calls["pull"] += 1
        return {"id": cid}

    @client.durable_step(name="call_llm", is_llm_step=True, estimated_cost_usd=0.08, llm_tokens=2000)
    def call_llm(cust: dict) -> dict:
        calls["llm"] += 1
        return {"memo": f"ok:{cust['id']}"}

    @client.durable_step(
        name="charge_stripe",
        max_retries=2,
        backoff_schedule=(0.0, 0.0),  # Immediate claimable retry for fast test
        execute_retries_inline=False,
    )
    def charge_stripe(memo: dict) -> dict:
        calls["charge"] += 1
        key = current_idempotency_key()
        assert key is not None
        seen_keys.append(key)
        if fail_once["flag"]:
            raise TransientError("Stripe 502 timeout", status_code=502)
        return {"charge_id": "ch_real_ok", "idem_key": key}

    def invoice_workflow() -> None:
        c = pull_customer("cus_42")
        m = call_llm(c)
        charge_stripe(m)

    # Attempt 1: crashes at Step 3, enqueues durable retry job (NO inline sleep!)
    with pytest.raises(StepExhaustedError):
        with client.run("real_invoice_job", run_id="run_worker_1"):
            invoice_workflow()

    assert calls == {"pull": 1, "llm": 1, "charge": 1}

    # Simulate process restart: a fresh SavestateWorker claims and executes the real workflow!
    fail_once["flag"] = False
    worker = SavestateWorker(client, worker_id="worker-node-2")
    worker.register("real_invoice_job", invoice_workflow)
    ran = worker.run_once()
    assert ran is True

    # Steps 1 & 2 MUST NOT have re-run; Step 3 executed with the EXACT SAME idempotency key!
    assert calls == {"pull": 1, "llm": 1, "charge": 2}
    assert len(seen_keys) == 2
    assert seen_keys[0] == seen_keys[1]


def test_gap3_postgres_driver_detection(monkeypatch: pytest.MonkeyPatch):
    from app import db  # noqa: E402

    monkeypatch.delenv("DATABASE_URL", raising=False)
    assert db.storage_driver() == "sqlite"

    monkeypatch.setenv("DATABASE_URL", "postgresql://user:pass@localhost:5432/savestate")
    assert db.storage_driver() == "postgresql"


def test_gap4_tenant_isolation_and_ssrf_webhook_blocking(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("SAVESTATE_DB_PATH", str(tmp_path / "tenant.db"))
    monkeypatch.setenv("SAVESTATE_REQUIRE_AUTH", "false")
    from app.main import app  # noqa: E402

    with TestClient(app) as tc:
        # Mint two isolated tenants' API keys
        key_a = tc.post("/api-keys", json={"name": "tenant-a-key", "tenant_id": "tenant_a"}).json()["secret"]
        key_b = tc.post("/api-keys", json={"name": "tenant-b-key", "tenant_id": "tenant_b"}).json()["secret"]
        ha = {"X-API-Key": key_a}
        hb = {"X-API-Key": key_b}

        # Tenant A creates a workflow run
        r = tc.post("/runs", json={"id": "run_priv_a", "name": "secret_job"}, headers=ha)
        assert r.status_code == 200
        assert r.json()["tenant_id"] == "tenant_a"

        # Tenant B CANNOT read, delete, or replay Tenant A's run!
        assert tc.get("/runs/run_priv_a", headers=hb).status_code == 404
        assert tc.delete("/runs/run_priv_a", headers=hb).status_code == 404
        assert tc.post("/runs/run_priv_a/replay", json={"mode": "queue"}, headers=hb).status_code == 404

        # Tenant B's run list does NOT contain Tenant A's run
        b_runs = [x["id"] for x in tc.get("/runs", headers=hb).json()["runs"]]
        assert "run_priv_a" not in b_runs

        # Real queued replay mode (for worker execution) returns queued_for_worker + job row
        tc.post(
            "/runs/run_priv_a/steps/step_one/checkpoint",
            json={"action": "start", "step_index": 0, "idempotency_key": "k1"},
            headers=ha,
        )
        tc.post(
            "/runs/run_priv_a/steps/step_one/checkpoint",
            json={"action": "fail", "error_message": "boom", "will_retry": False},
            headers=ha,
        )
        q_resp = tc.post("/runs/run_priv_a/replay", json={"from_step": "step_one", "mode": "queue"}, headers=ha)
        assert q_resp.status_code == 200
        assert q_resp.json()["execution_mode"] == "queued_for_worker"
        assert q_resp.json()["job"]["status"] == "queued"

        # SSRF protection blocks internal / loopback / metadata / non-HTTP URLs
        for evil_url in (
            "http://127.0.0.1:8000/health",
            "http://localhost/admin",
            "http://169.254.169.254/latest/meta-data/",
            "http://10.0.0.5/internal",
            "file:///etc/passwd",
        ):
            bad = tc.post("/webhooks", json={"name": "evil", "provider": "generic", "url": evil_url}, headers=ha)
            assert bad.status_code == 400, f"Expected 400 SSRF block for {evil_url}, got {bad.status_code}"
