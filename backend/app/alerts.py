from __future__ import annotations

import uuid
from typing import Any, Optional

import httpx

from . import db


def build_webhook_payload(
    provider: str,
    event_type: str,
    workflow_id: str,
    workflow_name: str,
    step_name: Optional[str],
    error_message: Optional[str],
    attempts: Optional[int],
    is_permanent: bool,
) -> dict[str, Any]:
    tag = "PERMANENT ERROR — HALTED" if is_permanent else "RETRIES EXHAUSTED"
    headline = f"[SAVESTATE] {tag}: {workflow_name} ({workflow_id})"
    detail = f"Step `{step_name or 'unknown'}` failed after {attempts or 1} attempt(s): {error_message or 'Unknown error'}"

    if provider == "slack":
        return {
            "text": f"{headline}\n{detail}",
            "blocks": [
                {
                    "type": "section",
                    "text": {"type": "mrkdwn", "text": f"*{headline}*\n{detail}"},
                }
            ],
        }
    if provider == "discord":
        return {
            "username": "Savestate Alerts",
            "embeds": [
                {
                    "title": headline,
                    "description": detail,
                    "color": 14235678,  # Signal Vermilion #D9381E
                    "fields": [
                        {"name": "Event", "value": event_type, "inline": True},
                        {"name": "Step", "value": step_name or "n/a", "inline": True},
                        {"name": "Attempts", "value": str(attempts or 1), "inline": True},
                    ],
                }
            ],
        }
    return {
        "event": event_type,
        "workflow_id": workflow_id,
        "workflow_name": workflow_name,
        "step_name": step_name,
        "attempts": attempts,
        "is_permanent_error": is_permanent,
        "error_message": error_message,
        "timestamp": db.utc_now_iso(),
    }


def dispatch_alerts(
    event_type: str,
    workflow_id: str,
    workflow_name: str,
    step_name: Optional[str] = None,
    error_message: Optional[str] = None,
    attempts: Optional[int] = None,
    is_permanent: bool = False,
    target_webhook_id: Optional[str] = None,
) -> list[dict[str, Any]]:
    logs: list[dict[str, Any]] = []
    with db.connect() as conn:
        if target_webhook_id:
            rows = conn.execute("SELECT * FROM webhooks WHERE id = ?", (target_webhook_id,)).fetchall()
        else:
            rows = conn.execute("SELECT * FROM webhooks WHERE enabled = 1").fetchall()

        for wh in rows:
            events = db.json_loads(wh["events_json"], [])
            if not target_webhook_id and events and event_type not in events:
                continue

            payload = build_webhook_payload(
                provider=wh["provider"],
                event_type=event_type,
                workflow_id=workflow_id,
                workflow_name=workflow_name,
                step_name=step_name,
                error_message=error_message,
                attempts=attempts,
                is_permanent=is_permanent,
            )
            url: str = wh["url"]
            status_code: Optional[int] = None
            delivered = False
            excerpt = ""

            if url.startswith("http://example") or url.startswith("https://hooks.slack.com/services/DEMO") or url.startswith("https://discord.com/api/webhooks/DEMO"):
                status_code = 200
                delivered = True
                excerpt = f"Simulated {wh['provider']} delivery recorded (demo webhook URL)"
            else:
                try:
                    with httpx.Client(timeout=3.5) as client:
                        resp = client.post(url, json=payload)
                        status_code = resp.status_code
                        delivered = 200 <= resp.status_code < 300
                        excerpt = resp.text[:220] or f"HTTP {resp.status_code}"
                except Exception as exc:  # noqa: BLE001
                    status_code = None
                    delivered = False
                    excerpt = f"Delivery failed: {exc}"[:220]

            log_id = f"alt_{uuid.uuid4().hex[:10]}"
            now = db.utc_now_iso()
            conn.execute(
                """
                INSERT INTO alert_logs (
                    id, webhook_id, workflow_id, step_name, event_type,
                    status_code, delivered, payload_json, response_excerpt, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    log_id,
                    wh["id"],
                    workflow_id,
                    step_name,
                    event_type,
                    status_code,
                    1 if delivered else 0,
                    db.json_dumps(payload),
                    excerpt,
                    now,
                ),
            )
            logs.append(
                {
                    "id": log_id,
                    "webhook_id": wh["id"],
                    "workflow_id": workflow_id,
                    "step_name": step_name,
                    "event_type": event_type,
                    "status_code": status_code,
                    "delivered": delivered,
                    "response_excerpt": excerpt,
                    "created_at": now,
                }
            )
    return logs
