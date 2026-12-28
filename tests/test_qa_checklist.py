from __future__ import annotations

import json
import math
import os
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "sdk"))
sys.path.insert(0, str(ROOT / "backend"))

from savestate import SavestateClient, StepExhaustedError, TransientError  # noqa: E402


def test_qa_empty_none_unicode_and_large_payloads(tmp_path: Path):
    client = SavestateClient(local_db_path=tmp_path / "edge.db", sleep_fn=lambda _: None)
    calls = {"none": 0, "empty_dict": 0, "empty_list": 0, "unicode": 0, "large": 0}
    large_blob = {"chunks": [f"token_{i}_" + ("x" * 160) for i in range(420)]}
    assert len(json.dumps(large_blob)) > 65_000  # ~70KB+ real LLM payload

    @client.durable_step(name="ret_none")
    def ret_none():
        calls["none"] += 1
        return None

    @client.durable_step(name="ret_dict")
    def ret_dict():
        calls["empty_dict"] += 1
        return {}

    @client.durable_step(name="ret_list")
    def ret_list():
        calls["empty_list"] += 1
        return []

    @client.durable_step(name="ret_unicode")
    def ret_unicode():
        calls["unicode"] += 1
        return {"text": 'Invoice ₹4,800.00 🚀\n"quoted" — café naïve 日本語'}

    @client.durable_step(name="ret_large", is_llm_step=True, estimated_cost_usd=0.12, llm_tokens=18000)
    def ret_large():
        calls["large"] += 1
        return large_blob

    def run_all():
        with client.run("edge_case_job", run_id="run_edge_1"):
            return (ret_none(), ret_dict(), ret_list(), ret_unicode(), ret_large())

    out1 = run_all()
    assert out1 == (None, {}, [], {"text": 'Invoice ₹4,800.00 🚀\n"quoted" — café naïve 日本語'}, large_blob)

    # Re-run exact same run_id: all 5 must serve cleanly from cache (including None/{}/[])
    out2 = run_all()
    assert out2 == out1
    assert calls == {"none": 1, "empty_dict": 1, "empty_list": 1, "unicode": 1, "large": 1}


def test_qa_idempotency_and_value_error_fail_fast(tmp_path: Path):
    client = SavestateClient(local_db_path=tmp_path / "idem.db", sleep_fn=lambda _: None)
    charges = 0

    @client.durable_step(name="charge_card", idempotency_key="order_9001_charge")
    def charge_card() -> dict:
        nonlocal charges
        charges += 1
        return {"charge_id": "ch_9001"}

    @client.durable_step(name="bad_value", max_retries=3)
    def bad_value() -> None:
        raise ValueError("Invalid currency code")

    # Rapid duplicate triggers for the same run_id & idempotency_key
    with client.run("dup_job", run_id="run_dup_9001"):
        r1 = charge_card()
        r2 = charge_card()
    assert r1 == r2 == {"charge_id": "ch_9001"}
    assert charges == 1

    # ValueError fails fast without burning retries
    with pytest.raises(StepExhaustedError) as exc:
        with client.run("val_err_job", run_id="run_val_1"):
            bad_value()
    assert exc.value.permanent is True
    assert exc.value.attempts == 1


def test_qa_security_require_auth_and_roi_integrity(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("SAVESTATE_DB_PATH", str(tmp_path / "sec.db"))
    monkeypatch.setenv("SAVESTATE_REQUIRE_AUTH", "false")
    from app.main import app  # noqa: E402

    with TestClient(app) as tc:
        # Bootstrap one API key while initializing workspace
        key = tc.post("/api-keys", json={"name": "qa-key"}).json()["secret"]
        headers = {"X-API-Key": key}

        # Enable strict production auth
        monkeypatch.setenv("SAVESTATE_REQUIRE_AUTH", "true")

        # Unauthenticated protected calls (including /api-keys and /runs reads) MUST return 401
        assert tc.get("/runs").status_code == 401
        assert tc.post("/api-keys", json={"name": "evil"}).status_code == 401
        assert tc.post("/runs", json={"name": "unauth"}).status_code == 401
        assert tc.post("/runs/run_inv_8842/replay", json={"from_step": "charge_stripe_card"}).status_code == 401
        assert tc.delete("/runs/run_inv_8842").status_code == 401

        # Authenticated replay works and ROI stays valid/non-negative
        res = tc.post(
            "/runs/run_inv_8842/replay",
            json={"from_step": "charge_stripe_card", "outcome": "succeed"},
            headers=headers,
        )
        assert res.status_code == 200
        summary = tc.get("/runs", headers=headers).json()["summary"]
        assert not math.isnan(summary["saved_cost_usd"])
        assert summary["saved_cost_usd"] >= 0
        assert summary["saved_llm_calls"] >= 0
        assert summary["saved_tokens"] >= 0

        # Ensure transient 429 simulation + Unicode output round-trip cleanly
        demo = tc.post(
            "/runs/demo",
            json={"failure_mode": "rate_limit_429", "customer_email": "₹test@example.com", "amount_usd": 480},
            headers=headers,
        )
        assert demo.status_code == 200
        assert demo.json()["status"] == "retrying"

        monkeypatch.setenv("SAVESTATE_REQUIRE_AUTH", "false")
