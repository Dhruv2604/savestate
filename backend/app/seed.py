from __future__ import annotations

from datetime import datetime, timedelta, timezone

from . import db


def _iso_ago(minutes: float) -> str:
    return (datetime.now(timezone.utc) - timedelta(minutes=minutes)).isoformat()


def _iso_ahead(seconds: float) -> str:
    return (datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat()


def seed_if_empty() -> None:
    with db.connect() as conn:
        count = conn.execute("SELECT COUNT(*) FROM workflows").fetchone()[0]
        if count > 0:
            return

        # Seed a default demo API key (prefix visible; raw secret only shown when generated)
        _, prefix, key_hash = db.generate_api_key()
        conn.execute(
            """
            INSERT OR IGNORE INTO api_keys (id, name, key_prefix, key_hash, created_at, last_used_at, revoked)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            ("key_demo_prod", "billing-worker-prod", prefix, key_hash, _iso_ago(620), _iso_ago(4), False),
        )
        _, p2, h2 = db.generate_api_key()
        conn.execute(
            """
            INSERT OR IGNORE INTO api_keys (id, name, key_prefix, key_hash, created_at, last_used_at, revoked)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            ("key_demo_stage", "ai-agents-staging", p2, h2, _iso_ago(1440), _iso_ago(38), False),
        )

        # Seed demo Slack & Discord webhook integrations
        conn.execute(
            """
            INSERT OR IGNORE INTO webhooks (id, name, provider, url, events_json, enabled, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "wh_slack_ops",
                "#ops-failures (Slack)",
                "slack",
                "https://hooks.slack.com/services/DEMO/B000SAVESTATE/0000",
                db.json_dumps(["workflow.failed", "step.permanent_error"]),
                True,
                _iso_ago(500),
            ),
        )
        conn.execute(
            """
            INSERT OR IGNORE INTO webhooks (id, name, provider, url, events_json, enabled, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "wh_discord_eng",
                "#backend-alerts (Discord)",
                "discord",
                "https://discord.com/api/webhooks/DEMO/savestate-alerts",
                db.json_dumps(["workflow.failed"]),
                True,
                _iso_ago(480),
            ),
        )

        # ── Run 1: FAILED at Step 4 (Stripe 502 Timeout) — Prime Replay showcase! ─────────
        conn.execute(
            """
            INSERT INTO workflows (
                id, name, status, trigger_source, started_at, finished_at, duration_ms,
                saved_cost_usd, saved_llm_calls, saved_tokens, saved_ms, replay_count,
                resumed_from_step, metadata_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "run_inv_8842",
                "ai_invoice_pipeline",
                "failed",
                "python_sdk",
                _iso_ago(6.5),
                _iso_ago(3.2),
                4820,
                0.0,
                0,
                0,
                0,
                0,
                None,
                db.json_dumps({
                    "customer_id": "cus_Q9x7K2",
                    "customer_email": "maya@northstarlabs.io",
                    "plan": "Growth Annual",
                    "amount_usd": 480.00,
                    "model": "gpt-4o",
                    "env": "production",
                }),
            ),
        )
        run1_steps = [
            (
                0, "pull_customer_data", "succeeded",
                {"customer_id": "cus_Q9x7K2"},
                {"id": "cus_Q9x7K2", "name": "Northstar Labs", "tier": "growth", "seats": 12, "tax_region": "US-CA"},
                None, None, None, 0, 1, 3, None, [],
                "idem_pull_8842_Q9x7K2", _iso_ago(6.5), _iso_ago(6.49), 340, 0.0, 0, 0, 0,
            ),
            (
                1, "call_llm_summary", "succeeded",
                {"customer": "Northstar Labs", "prompt": "Summarize usage delta & draft invoice memo", "seats": 12},
                {"memo": "Usage +28% MoM across 12 active seats. Applied 10% annual loyalty discount ($480 net).", "tokens_used": 3420, "model": "gpt-4o"},
                None, None, None, 0, 1, 3, None, [],
                "idem_llm_8842_summary", _iso_ago(6.49), _iso_ago(6.43), 2180, 0.085, 3420, 1, 0,
            ),
            (
                2, "update_database", "succeeded",
                {"customer_id": "cus_Q9x7K2", "invoice_draft": "in_draft_9014", "amount_cents": 48000},
                {"invoice_id": "in_9014", "ledger_row_id": 77412, "status": "draft_locked"},
                None, None, None, 0, 1, 3, None, [],
                "idem_db_8842_in_9014", _iso_ago(6.43), _iso_ago(6.42), 290, 0.0, 0, 0, 0,
            ),
            (
                3, "charge_stripe_card", "failed",
                {"customer_id": "cus_Q9x7K2", "amount_cents": 48000, "currency": "usd", "idempotency_key": "idem_stripe_8842_48000"},
                None,
                "Stripe API Gateway Timeout (502 Bad Gateway) — upstream did not respond within 2000ms",
                "TransientError · Transient HTTP 502",
                (
                    "Traceback (most recent call last):\n"
                    "  File \"/app/workers/invoice_job.py\", line 64, in run_pipeline\n"
                    "    charge = charge_stripe_card(customer, invoice)\n"
                    "  File \"savestate/client.py\", line 142, in execute_step\n"
                    "    result = fn(*args, **kwargs)\n"
                    "  File \"/app/workers/invoice_job.py\", line 41, in charge_stripe_card\n"
                    "    raise TransientError('Stripe API Gateway Timeout (502)', status_code=502)\n"
                    "savestate.errors.TransientError: Stripe API Gateway Timeout (502 Bad Gateway)"
                ),
                0, 4, 3, None, [5.0, 30.0, 120.0],
                "idem_stripe_8842_48000", _iso_ago(6.42), _iso_ago(3.2), 2010, 0.0, 0, 0, 0,
            ),
            (
                4, "send_confirmation_email", "pending",
                {"to": "maya@northstarlabs.io", "template": "invoice_paid_v2"},
                None, None, None, None, 0, 0, 3, None, [],
                "idem_email_8842_receipt", None, None, 0, 0.0, 0, 0, 0,
            ),
        ]
        for s in run1_steps:
            conn.execute(
                """
                INSERT INTO steps (
                    workflow_id, step_index, step_name, status, input_json, output_json,
                    error_message, error_type, error_trace, is_permanent_error,
                    attempt_count, max_retries, next_retry_at, retry_schedule_json,
                    idempotency_key, started_at, finished_at, duration_ms,
                    estimated_cost_usd, llm_tokens, is_llm_step, cache_hits
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                ("run_inv_8842", s[0], s[1], s[2], db.json_dumps(s[3]), db.json_dumps(s[4]) if s[4] is not None else None,
                 s[5], s[6], s[7], bool(s[8]), s[9], s[10], s[11], db.json_dumps(s[12]), s[13], s[14], s[15], s[16], s[17], s[18], bool(s[19]), s[20]),
            )

        # ── Run 2: COMPLETED AFTER REPLAY — saved 3 LLM calls / $0.14! ────────────────────
        conn.execute(
            """
            INSERT INTO workflows (
                id, name, status, trigger_source, started_at, finished_at, duration_ms,
                saved_cost_usd, saved_llm_calls, saved_tokens, saved_ms, replay_count,
                resumed_from_step, metadata_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "run_lead_7731",
                "ai_lead_enrichment",
                "completed",
                "fastapi_webhook",
                _iso_ago(24),
                _iso_ago(18),
                6410,
                0.142,
                3,
                5890,
                6120,
                1,
                "sync_crm_deal",
                db.json_dumps({
                    "domain": "latticeworks.dev",
                    "owner": "jordan@savestate.dev",
                    "env": "production",
                    "model": "claude-3.5-sonnet",
                }),
            ),
        )
        run2_steps = [
            (
                0, "scrape_company_signals", "cached",
                {"domain": "latticeworks.dev"},
                {"headcount": 48, "series": "Seed", "stack": ["Python", "FastAPI", "Postgres"]},
                None, None, None, 0, 1, 3, None, [],
                "idem_scrape_7731", _iso_ago(24), _iso_ago(23.95), 890, 0.018, 820, 1, 1,
            ),
            (
                1, "llm_icp_scoring", "cached",
                {"domain": "latticeworks.dev", "signals": "Python/FastAPI AI infra"},
                {"score": 94, "tier": "A+", "angle": "Replacing hand-rolled Celery retry loops"},
                None, None, None, 0, 1, 3, None, [],
                "idem_llm_score_7731", _iso_ago(23.95), _iso_ago(23.89), 2640, 0.068, 2810, 1, 1,
            ),
            (
                2, "llm_draft_outreach", "cached",
                {"score": 94, "recipient": "cto@latticeworks.dev"},
                {"subject": "Save game button for your FastAPI jobs", "tokens_used": 2260},
                None, None, None, 0, 1, 3, None, [],
                "idem_llm_draft_7731", _iso_ago(23.89), _iso_ago(23.84), 2590, 0.056, 2260, 1, 1,
            ),
            (
                3, "sync_crm_deal", "succeeded",
                {"company": "Latticeworks", "score": 94},
                {"hubspot_deal_id": "hs_552910", "stage": "qualified_lead"},
                None, None, None, 0, 2, 3, None, [5.0],
                "idem_crm_7731", _iso_ago(18.02), _iso_ago(18.01), 190, 0.0, 0, 0, 0,
            ),
            (
                4, "notify_sales_slack", "succeeded",
                {"channel": "#inbound-hot", "deal_id": "hs_552910"},
                {"ts": "1735387100.0042", "delivered": True},
                None, None, None, 0, 1, 3, None, [],
                "idem_slack_7731", _iso_ago(18.01), _iso_ago(18.0), 100, 0.0, 0, 0, 0,
            ),
        ]
        for s in run2_steps:
            conn.execute(
                """
                INSERT INTO steps (
                    workflow_id, step_index, step_name, status, input_json, output_json,
                    error_message, error_type, error_trace, is_permanent_error,
                    attempt_count, max_retries, next_retry_at, retry_schedule_json,
                    idempotency_key, started_at, finished_at, duration_ms,
                    estimated_cost_usd, llm_tokens, is_llm_step, cache_hits
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                ("run_lead_7731", s[0], s[1], s[2], db.json_dumps(s[3]), db.json_dumps(s[4]) if s[4] is not None else None,
                 s[5], s[6], s[7], bool(s[8]), s[9], s[10], s[11], db.json_dumps(s[12]), s[13], s[14], s[15], s[16], s[17], s[18], bool(s[19]), s[20]),
            )

        # ── Run 3: RETRYING (429 Rate Limit waiting on 30s backoff) ───────────────────────
        conn.execute(
            """
            INSERT INTO workflows (
                id, name, status, trigger_source, started_at, finished_at, duration_ms,
                saved_cost_usd, saved_llm_calls, saved_tokens, saved_ms, replay_count,
                resumed_from_step, metadata_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "run_rag_6419",
                "rag_document_indexer",
                "retrying",
                "cron_worker",
                _iso_ago(2.1),
                None,
                3120,
                0.0,
                0,
                0,
                0,
                0,
                None,
                db.json_dumps({"bucket": "s3://kb-docs/q4", "chunks": 184, "model": "text-embedding-3-large"}),
            ),
        )
        run3_steps = [
            (
                0, "fetch_pdf_bundle", "succeeded",
                {"bucket": "s3://kb-docs/q4"},
                {"files": 14, "bytes": 9418200},
                None, None, None, 0, 1, 3, None, [],
                "idem_fetch_6419", _iso_ago(2.1), _iso_ago(2.08), 520, 0.0, 0, 0, 0,
            ),
            (
                1, "chunk_markdown", "succeeded",
                {"files": 14, "max_tokens": 512},
                {"chunks": 184, "avg_tokens": 410},
                None, None, None, 0, 1, 3, None, [],
                "idem_chunk_6419", _iso_ago(2.08), _iso_ago(2.05), 760, 0.0, 0, 0, 0,
            ),
            (
                2, "embed_chunks_openai", "retrying",
                {"chunks": 184, "model": "text-embedding-3-large"},
                None,
                "RateLimitError (HTTP 429): Tokens per minute limit reached. Backing off 30s (attempt 2/3).",
                "TransientError · Transient HTTP 429",
                "openai.RateLimitError: Error code: 429 - Rate limit reached for text-embedding-3-large on tokens per min.",
                0, 2, 3, _iso_ahead(24), [5.0, 30.0],
                "idem_embed_6419", _iso_ago(2.05), None, 1840, 0.044, 14800, 1, 0,
            ),
            (
                3, "upsert_pgvector", "pending",
                {"namespace": "q4_docs"},
                None, None, None, None, 0, 0, 3, None, [],
                "idem_pgvec_6419", None, None, 0, 0.0, 0, 0, 0,
            ),
            (
                4, "publish_index_ready", "pending",
                {"version": "2026-12-28"},
                None, None, None, None, 0, 0, 3, None, [],
                "idem_pub_6419", None, None, 0, 0.0, 0, 0, 0,
            ),
        ]
        for s in run3_steps:
            conn.execute(
                """
                INSERT INTO steps (
                    workflow_id, step_index, step_name, status, input_json, output_json,
                    error_message, error_type, error_trace, is_permanent_error,
                    attempt_count, max_retries, next_retry_at, retry_schedule_json,
                    idempotency_key, started_at, finished_at, duration_ms,
                    estimated_cost_usd, llm_tokens, is_llm_step, cache_hits
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                ("run_rag_6419", s[0], s[1], s[2], db.json_dumps(s[3]), db.json_dumps(s[4]) if s[4] is not None else None,
                 s[5], s[6], s[7], bool(s[8]), s[9], s[10], s[11], db.json_dumps(s[12]), s[13], s[14], s[15], s[16], s[17], s[18], bool(s[19]), s[20]),
            )

        # ── Run 4: FAILED immediately on PERMANENT 400 error (zero wasted retries) ────────
        conn.execute(
            """
            INSERT INTO workflows (
                id, name, status, trigger_source, started_at, finished_at, duration_ms,
                saved_cost_usd, saved_llm_calls, saved_tokens, saved_ms, replay_count,
                resumed_from_step, metadata_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "run_inv_5512",
                "ai_invoice_pipeline",
                "failed",
                "python_sdk",
                _iso_ago(47),
                _iso_ago(46.9),
                1940,
                0.0,
                0,
                0,
                0,
                0,
                None,
                db.json_dumps({"customer_id": "cus_BADKEY", "env": "staging"}),
            ),
        )
        run4_steps = [
            (
                0, "pull_customer_data", "succeeded",
                {"customer_id": "cus_BADKEY"},
                {"id": "cus_BADKEY", "name": "Acme Sandbox", "currency": "usd"},
                None, None, None, 0, 1, 3, None, [],
                "idem_pull_5512", _iso_ago(47), _iso_ago(46.99), 210, 0.0, 0, 0, 0,
            ),
            (
                1, "call_llm_summary", "failed",
                {"customer": "Acme Sandbox"},
                None,
                "Invalid API key provided (HTTP 401 Unauthorized) — halted immediately without retrying",
                "PermanentError · Permanent HTTP 401",
                (
                    "Traceback (most recent call last):\n"
                    "  File \"/app/workers/invoice_job.py\", line 29, in call_llm_summary\n"
                    "    raise PermanentError('Invalid API key provided (HTTP 401)', status_code=401)\n"
                    "savestate.errors.PermanentError: Invalid API key provided (HTTP 401 Unauthorized)"
                ),
                1, 1, 3, None, [],
                "idem_llm_5512", _iso_ago(46.99), _iso_ago(46.96), 1730, 0.0, 0, 1, 0,
            ),
            (2, "update_database", "pending", None, None, None, None, None, 0, 0, 3, None, [], "idem_db_5512", None, None, 0, 0.0, 0, 0, 0),
            (3, "charge_stripe_card", "pending", None, None, None, None, None, 0, 0, 3, None, [], "idem_stripe_5512", None, None, 0, 0.0, 0, 0, 0),
            (4, "send_confirmation_email", "pending", None, None, None, None, None, 0, 0, 3, None, [], "idem_email_5512", None, None, 0, 0.0, 0, 0, 0),
        ]
        for s in run4_steps:
            conn.execute(
                """
                INSERT INTO steps (
                    workflow_id, step_index, step_name, status, input_json, output_json,
                    error_message, error_type, error_trace, is_permanent_error,
                    attempt_count, max_retries, next_retry_at, retry_schedule_json,
                    idempotency_key, started_at, finished_at, duration_ms,
                    estimated_cost_usd, llm_tokens, is_llm_step, cache_hits
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                ("run_inv_5512", s[0], s[1], s[2], db.json_dumps(s[3]) if s[3] else None, db.json_dumps(s[4]) if s[4] else None,
                 s[5], s[6], s[7], bool(s[8]), s[9], s[10], s[11], db.json_dumps(s[12]), s[13], s[14], s[15], s[16], s[17], s[18], bool(s[19]), s[20]),
            )

        # ── Run 5: COMPLETED cleanly ──────────────────────────────────────────────────────
        conn.execute(
            """
            INSERT INTO workflows (
                id, name, status, trigger_source, started_at, finished_at, duration_ms,
                saved_cost_usd, saved_llm_calls, saved_tokens, saved_ms, replay_count,
                resumed_from_step, metadata_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "run_tri_4098",
                "support_ticket_triage",
                "completed",
                "fastapi_webhook",
                _iso_ago(72),
                _iso_ago(71.9),
                3210,
                0.094,
                2,
                3910,
                2180,
                1,
                "post_linear_issue",
                db.json_dumps({"ticket": "ZEND-904", "priority": "P1"}),
            ),
        )
        run5_steps = [
            (0, "fetch_ticket_thread", "cached", {"ticket_id": "ZEND-904"}, {"messages": 6, "customer_tier": "pro"}, None, None, None, 0, 1, 3, None, [], "idem_tk_4098", _iso_ago(72), _iso_ago(71.99), 180, 0.0, 0, 0, 1),
            (1, "llm_classify_urgency", "cached", {"messages": 6}, {"severity": "P1", "category": "billing_webhook"}, None, None, None, 0, 1, 3, None, [], "idem_cls_4098", _iso_ago(71.99), _iso_ago(71.96), 1120, 0.039, 1710, 1, 1),
            (2, "llm_draft_reply", "cached", {"severity": "P1"}, {"draft_chars": 480}, None, None, None, 0, 1, 3, None, [], "idem_rep_4098", _iso_ago(71.96), _iso_ago(71.94), 1060, 0.055, 2200, 1, 1),
            (3, "post_linear_issue", "succeeded", {"title": "Webhook 502 spike"}, {"issue": "ENG-412"}, None, None, None, 0, 2, 3, None, [5.0], "idem_lin_4098", _iso_ago(71.94), _iso_ago(71.92), 540, 0.0, 0, 0, 0),
            (4, "send_ack_email", "succeeded", {"to": "ops@client.co"}, {"message_id": "msg_9914"}, None, None, None, 0, 1, 3, None, [], "idem_ack_4098", _iso_ago(71.92), _iso_ago(71.9), 310, 0.0, 0, 0, 0),
        ]
        for s in run5_steps:
            conn.execute(
                """
                INSERT INTO steps (
                    workflow_id, step_index, step_name, status, input_json, output_json,
                    error_message, error_type, error_trace, is_permanent_error,
                    attempt_count, max_retries, next_retry_at, retry_schedule_json,
                    idempotency_key, started_at, finished_at, duration_ms,
                    estimated_cost_usd, llm_tokens, is_llm_step, cache_hits
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                ("run_tri_4098", s[0], s[1], s[2], db.json_dumps(s[3]), db.json_dumps(s[4]),
                 s[5], s[6], s[7], bool(s[8]), s[9], s[10], s[11], db.json_dumps(s[12]), s[13], s[14], s[15], s[16], s[17], s[18], bool(s[19]), s[20]),
            )

        # Seed alert delivery logs for the two failed workflows
        conn.execute(
            """
            INSERT INTO alert_logs (id, webhook_id, workflow_id, step_name, event_type, status_code, delivered, payload_json, response_excerpt, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "alt_seed_1", "wh_slack_ops", "run_inv_8842", "charge_stripe_card", "workflow.failed",
                200, True, db.json_dumps({"text": "[SAVESTATE] RETRIES EXHAUSTED: ai_invoice_pipeline (run_inv_8842) — step charge_stripe_card failed (502)"}),
                "Simulated slack delivery recorded (ok)", _iso_ago(3.15),
            ),
        )
        conn.execute(
            """
            INSERT INTO alert_logs (id, webhook_id, workflow_id, step_name, event_type, status_code, delivered, payload_json, response_excerpt, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "alt_seed_2", "wh_discord_eng", "run_inv_5512", "call_llm_summary", "step.permanent_error",
                200, True, db.json_dumps({"title": "[SAVESTATE] PERMANENT ERROR — HALTED: ai_invoice_pipeline (run_inv_5512)"}),
                "Simulated discord delivery recorded (ok)", _iso_ago(46.85),
            ),
        )
