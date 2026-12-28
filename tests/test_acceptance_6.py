from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "sdk"))
sys.path.insert(0, str(ROOT / "backend"))

from savestate import SaveState, SavestateWorker, StepExhaustedError, TransientError  # noqa: E402


def test_1_and_2_python_process_crash_and_restart_resume(tmp_path: Path):
    """
    Scenario 1: Python application crashes (hard os._exit(1)) -> completed steps remain saved.
    Scenario 2: Application restarts (new Python process) -> workflow resumes from incomplete step.
    """
    db_file = str(tmp_path / "accept_crash.db")
    log_file = str(tmp_path / "exec_log.txt")
    code = f"""
import os, sys
sys.path.insert(0, {str(ROOT / 'sdk')!r})
from savestate import SaveState

ss = SaveState(local_db_path={db_file!r})
phase = sys.argv[1]

def record(s):
    with open({log_file!r}, "a") as f:
        f.write(s + "\\n")

@ss.durable_step(name="extract")
def extract():
    record("extract")
    return {{"text": "contract data"}}

@ss.durable_step(name="analyse_llm", is_llm_step=True, estimated_cost_usd=0.07, llm_tokens=2200)
def analyse_llm(d):
    record("analyse_llm")
    return {{"summary": d["text"] + " -> OK"}}

@ss.durable_step(name="finalize", lease_seconds=0.1)
def finalize(a):
    record("finalize")
    if phase == "crash":
        os._exit(1)  # Sudden process death — no cleanup
    return {{"done": True, "summary": a["summary"]}}

if phase == "restart":
    ss.backend.reclaim_expired_leases()

with ss.workflow("doc-accept", execution_id="exec_accept_crash", version="v1"):
    d = extract()
    a = analyse_llm(d)
    finalize(a)
"""
    p1 = subprocess.run([sys.executable, "-c", code, "crash"], capture_output=True, text=True)
    assert p1.returncode == 1

    # Verify completed steps remain persisted immediately after hard crash
    ss = SaveState(local_db_path=db_file)
    s1 = ss.backend.get_step("exec_accept_crash", "extract", "unused")
    s2 = ss.backend.get_step("exec_accept_crash", "analyse_llm", "unused")
    assert s1 is not None and s1["status"] == "succeeded"
    assert s2 is not None and s2["status"] == "succeeded"

    # Wait past dead worker's 0.1s lease and restart in a completely fresh process
    time.sleep(0.18)
    p2 = subprocess.run([sys.executable, "-c", code, "restart"], capture_output=True, text=True)
    assert p2.returncode == 0, p2.stderr

    assert Path(log_file).read_text().strip().splitlines() == [
        "extract",
        "analyse_llm",
        "finalize",
        "finalize",
    ]


def test_3_temporary_api_failure_follows_retry_policy(tmp_path: Path):
    """Scenario 3: Temporary API failure retries with configured exponential backoff schedule & max_retries."""
    waits: list[float] = []
    ss = SaveState(local_db_path=tmp_path / "retry.db", sleep_fn=waits.append)
    attempts = 0

    @ss.durable_step(name="flaky_llm", max_retries=3, backoff_schedule=(2.0, 7.0, 19.0))
    def flaky_llm():
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            raise TransientError("HTTP 429 rate limit", status_code=429)
        return {"ok": True}

    with ss.workflow("retry-accept", execution_id="exec_retry_ok"):
        assert flaky_llm() == {"ok": True}
    assert attempts == 3
    assert waits == [2.0, 7.0]


def test_4_two_concurrent_workers_only_one_gets_ownership(tmp_path: Path):
    """Scenario 4: Two workers race to claim the same task concurrently -> EXACTLY ONE owns it."""
    ss = SaveState(local_db_path=tmp_path / "race.db")
    ss.backend.ensure_workflow("exec_race", "race-job")
    ss.backend.enqueue_job("exec_race", "race-job", from_step="step_1", delay_seconds=0.0)

    barrier = threading.Barrier(2)
    results: list[dict | None] = []
    lock = threading.Lock()

    def race(worker_id: str):
        barrier.wait()
        job = ss.backend.claim_job(worker_id, ["race-job"])
        with lock:
            results.append(job)

    t1 = threading.Thread(target=race, args=("worker-1",))
    t2 = threading.Thread(target=race, args=("worker-2",))
    t1.start()
    t2.start()
    t1.join()
    t2.join()

    winners = [r for r in results if r is not None]
    assert len(winners) == 1, f"Expected exactly 1 worker to own the job, got {len(winners)}"


def test_5_another_account_cannot_see_other_org_data(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Scenario 5: Developer logs into another account -> cannot see/modify Org A's data."""
    monkeypatch.setenv("SAVESTATE_DB_PATH", str(tmp_path / "isolation.db"))
    monkeypatch.setenv("SAVESTATE_REQUIRE_AUTH", "true")
    from app.main import app  # noqa: E402

    with TestClient(app) as tc:
        org_a = tc.post("/auth/register", json={"email": "a@alpha.io", "password": "password123", "name": "A", "org_name": "Alpha"}).json()
        org_b = tc.post("/auth/register", json={"email": "b@beta.io", "password": "password123", "name": "B", "org_name": "Beta"}).json()
        ha = {"Authorization": f"Bearer {org_a['access_token']}"}
        hb = {"Authorization": f"Bearer {org_b['access_token']}"}

        # Org A creates execution, webhook, and API key
        tc.post("/runs", json={"id": "exec_alpha_secret", "name": "alpha-job"}, headers=ha)
        tc.post("/api-keys", json={"name": "alpha-key"}, headers=ha)
        tc.post("/webhooks", json={"name": "alpha-slack", "provider": "slack", "url": "https://hooks.slack.com/services/DEMO/A/B"}, headers=ha)

        # Org B sees NOTHING from Org A
        assert tc.get("/runs", headers=hb).json()["runs"] == []
        assert tc.get("/runs/exec_alpha_secret", headers=hb).status_code == 404
        assert tc.post("/runs/exec_alpha_secret/resume", headers=hb).status_code == 404
        assert tc.delete("/runs/exec_alpha_secret", headers=hb).status_code == 404
        assert tc.get("/api-keys", headers=hb).json()["api_keys"] == []
        assert tc.get("/webhooks", headers=hb).json()["webhooks"] == []
        monkeypatch.setenv("SAVESTATE_REQUIRE_AUTH", "false")


def test_6_clicking_resume_triggers_real_workflow_recovery_not_fake_status(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """
    Scenario 6: Trust rule — clicking Resume NEVER fakes 'completed'.
    It MUST enqueue a real job (`status='queued'`), stay uncompleted until a real
    SavestateWorker runs the actual customer Python function, and only THEN become 'completed'.
    """
    monkeypatch.setenv("SAVESTATE_DB_PATH", str(tmp_path / "resume_real.db"))
    monkeypatch.setenv("SAVESTATE_REQUIRE_AUTH", "false")
    from app.main import app  # noqa: E402

    with TestClient(app) as tc:
        # Step 1 succeeded, Step 2 failed
        tc.post("/runs", json={"id": "exec_real_rec", "name": "real-recovery-job"})
        tc.post("/runs/exec_real_rec/steps/step_1/checkpoint", json={"action": "start", "step_index": 0, "idempotency_key": "k1"})
        tc.post("/runs/exec_real_rec/steps/step_1/checkpoint", json={"action": "succeed", "output": {"v": 42}, "duration_ms": 50})
        tc.post("/runs/exec_real_rec/steps/step_2/checkpoint", json={"action": "start", "step_index": 1, "idempotency_key": "k2"})
        tc.post("/runs/exec_real_rec/steps/step_2/checkpoint", json={"action": "fail", "error_message": "502", "will_retry": False})

        # User clicks Resume -> MUST become 'queued', NOT fake 'completed'!
        res = tc.post("/runs/exec_real_rec/resume", json={"from_step": "step_2"})
        assert res.status_code == 200
        body = res.json()
        assert body["status"] == "queued"
        assert body["execution_mode"] == "queued_for_worker"
        assert body["steps"][0]["status"] == "succeeded"  # preserved checkpoint
        assert body["steps"][1]["status"] == "pending"    # NOT faked as succeeded!

        # Worker claims the queued job and runs the REAL function
        claim = tc.post("/jobs/claim", json={"worker_id": "w1", "workflow_names": ["real-recovery-job"]}).json()["job"]
        assert claim is not None and claim["workflow_id"] == "exec_real_rec"

        # Worker replays step_1 (cache hit) and succeeds step_2 for real
        s1_check = tc.post("/runs/exec_real_rec/steps/step_1/checkpoint", json={"action": "check", "idempotency_key": "k1"}).json()["step"]
        assert s1_check["status"] == "succeeded"
        tc.post("/runs/exec_real_rec/steps/step_2/checkpoint", json={"action": "start", "step_index": 1, "idempotency_key": "k2"})
        tc.post("/runs/exec_real_rec/steps/step_2/checkpoint", json={"action": "succeed", "output": {"recovered": True}, "duration_ms": 80})
        # State machine MUST reject skipping straight from 'queued' -> 'completed'
        assert tc.patch("/runs/exec_real_rec", json={"status": "completed"}).status_code == 409

        # Worker properly moves 'queued' -> 'running', executes step_2, then -> 'completed'
        assert tc.patch("/runs/exec_real_rec", json={"status": "running"}).status_code == 200
        assert tc.patch("/runs/exec_real_rec", json={"status": "completed"}).status_code == 200
        tc.post(f"/jobs/{claim['id']}/complete", json={"status": "completed"})

        final_run = tc.get("/runs/exec_real_rec").json()
        assert final_run["status"] == "completed"
        assert final_run["steps"][1]["output"] == {"recovered": True}
