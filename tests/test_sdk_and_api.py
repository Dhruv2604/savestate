from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "sdk"))
sys.path.insert(0, str(ROOT / "backend"))

from savestate import (  # noqa: E402
    PermanentError,
    SavestateClient,
    StepExhaustedError,
    TransientError,
    classify_error,
    compute_backoff_seconds,
)


def test_backoff_schedule_and_error_classification():
    assert compute_backoff_seconds(0) == 5.0
    assert compute_backoff_seconds(1) == 30.0
    assert compute_backoff_seconds(2) == 120.0

    is_perm, _ = classify_error(TransientError("rate limit", status_code=429))
    assert is_perm is False
    is_perm, _ = classify_error(TransientError("bad gateway", status_code=502))
    assert is_perm is False
    is_perm, _ = classify_error(PermanentError("bad request", status_code=400))
    assert is_perm is True
    is_perm, _ = classify_error(PermanentError("invalid key", status_code=401))
    assert is_perm is True


def test_sdk_checkpoint_resume_never_reruns_completed_steps(tmp_path: Path):
    sleeps: list[float] = []
    client = SavestateClient(
        local_db_path=tmp_path / "test.db",
        sleep_fn=lambda s: sleeps.append(s),
        default_backoff_schedule=(5.0, 30.0, 120.0),
    )

    calls = {"pull": 0, "llm": 0, "db": 0, "charge": 0, "email": 0}
    should_fail = {"charge": True}

    @client.durable_step(name="pull_customer")
    def pull_customer(cid: str) -> dict:
        calls["pull"] += 1
        return {"id": cid}

    @client.durable_step(name="call_llm", is_llm_step=True, estimated_cost_usd=0.09, llm_tokens=3000)
    def call_llm(cust: dict) -> dict:
        calls["llm"] += 1
        return {"summary": f"ok:{cust['id']}"}

    @client.durable_step(name="update_db")
    def update_db(summary: dict) -> dict:
        calls["db"] += 1
        return {"row": 1, **summary}

    @client.durable_step(name="charge_stripe", max_retries=2)
    def charge_stripe(row: dict) -> dict:
        calls["charge"] += 1
        if should_fail["charge"]:
            raise TransientError("502 timeout", status_code=502)
        return {"charge_id": "ch_123"}

    @client.durable_step(name="send_email")
    def send_email(charge: dict) -> dict:
        calls["email"] += 1
        return {"sent": True, "charge": charge["charge_id"]}

    def execute():
        with client.run("billing_job", run_id="run_test_resume"):
            c = pull_customer("c_1")
            s = call_llm(c)
            r = update_db(s)
            ch = charge_stripe(r)
            return send_email(ch)

    with pytest.raises(StepExhaustedError):
        execute()

    assert calls == {"pull": 1, "llm": 1, "db": 1, "charge": 3, "email": 0}
    assert sleeps == [5.0, 30.0]

    # Recover and replay the exact same run_id
    should_fail["charge"] = False
    result = execute()

    assert result == {"sent": True, "charge": "ch_123"}
    # Steps 1-3 MUST NOT have re-run!
    assert calls["pull"] == 1
    assert calls["llm"] == 1
    assert calls["db"] == 1
    assert calls["charge"] == 4
    assert calls["email"] == 1


def test_sdk_permanent_error_halts_immediately(tmp_path: Path):
    sleeps: list[float] = []
    client = SavestateClient(local_db_path=tmp_path / "perm.db", sleep_fn=lambda s: sleeps.append(s))
    attempts = 0

    @client.durable_step(name="bad_auth", max_retries=3)
    def bad_auth() -> str:
        nonlocal attempts
        attempts += 1
        raise PermanentError("Invalid API key", status_code=401)

    with pytest.raises(StepExhaustedError) as exc_info:
        with client.run("auth_job", run_id="run_perm_1"):
            bad_auth()

    assert exc_info.value.permanent is True
    assert attempts == 1
    assert sleeps == []


def test_fastapi_endpoints_replay_keys_and_webhooks(tmp_path: Path):
    os.environ["SAVESTATE_DB_PATH"] = str(tmp_path / "api.db")
    from app.main import app  # noqa: E402

    with TestClient(app) as tc:
        # Health & seeded runs
        assert tc.get("/health").status_code == 200
        runs_resp = tc.get("/runs")
        assert runs_resp.status_code == 200
        data = runs_resp.json()
        assert len(data["runs"]) >= 4

        # Demo crash at Step 4 (502)
        demo = tc.post("/runs/demo", json={"failure_mode": "timeout_502", "customer_email": "test@acme.ai", "amount_usd": 199})
        assert demo.status_code == 200
        run = demo.json()
        assert run["status"] == "failed"
        assert run["steps"][3]["status"] == "failed"
        assert run["steps"][1]["status"] == "succeeded"

        # Replay from Step 4 — earlier LLM step cached and savings recorded!
        replayed = tc.post(f"/runs/{run['id']}/replay", json={"from_step": "charge_stripe_card", "outcome": "succeed"})
        assert replayed.status_code == 200
        rep = replayed.json()
        assert rep["status"] == "completed"
        assert rep["saved_llm_calls"] == 1
        assert rep["saved_cost_usd"] > 0
        assert rep["steps"][1]["status"] == "cached"
        assert rep["steps"][3]["status"] == "succeeded"
        assert rep["steps"][4]["status"] == "succeeded"

        # API Key creation & auth check
        key_res = tc.post("/api-keys", json={"name": "pytest-worker"})
        assert key_res.status_code == 200
        secret = key_res.json()["secret"]
        assert secret.startswith("sv_live_")
        assert tc.post("/runs", json={"name": "authed_job"}, headers={"X-API-Key": secret}).status_code == 200
        assert tc.post("/runs", json={"name": "bad_job"}, headers={"X-API-Key": "sv_live_invalid"}).status_code == 401

        # Webhook creation + test ping + alert log recorded
        wh_res = tc.post("/webhooks", json={"name": "Demo Slack", "provider": "slack", "url": "https://hooks.slack.com/services/DEMO/123/456"})
        assert wh_res.status_code == 200
        wh_id = wh_res.json()["id"]
        ping = tc.post(f"/webhooks/{wh_id}/test")
        assert ping.status_code == 200
        assert ping.json()["delivery"]["delivered"] is True
        assert len(tc.get("/alerts").json()["alerts"]) >= 1
