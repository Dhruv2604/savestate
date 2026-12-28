from __future__ import annotations

import ipaddress
import socket
import uuid
from typing import Any, Optional
from urllib.parse import urlparse

import httpx

from . import db

_BLOCKED_HOSTNAMES = {"localhost", "metadata.google.internal", "metadata"}
_DEMO_URL_PREFIXES = (
    "https://hooks.slack.com/services/DEMO",
    "https://discord.com/api/webhooks/DEMO",
)


def validate_webhook_url(url: str, *, allow_demo_urls: bool = True) -> tuple[bool, str]:
    """
    SSRF protection for outbound webhook URLs.
    Blocks non-HTTP(S) schemes, loopback, RFC1918 private ranges, link-local,
    and cloud metadata endpoints (169.254.169.254).
    """
    cleaned = (url or "").strip()
    if allow_demo_urls and cleaned.startswith(_DEMO_URL_PREFIXES):
        return True, "ok (demo)"

    parsed = urlparse(cleaned)
    if parsed.scheme not in ("https", "http"):
        return False, "Only http:// and https:// webhook URLs are allowed"
    if not parsed.hostname:
        return False, "Webhook URL is missing a hostname"

    host = parsed.hostname.lower().rstrip(".")
    if host in _BLOCKED_HOSTNAMES or host.endswith(".localhost") or host.endswith(".local"):
        return False, f"Blocked internal/loopback hostname: {host}"

    # Reject direct IP literals pointing to non-public ranges
    try:
        ip = ipaddress.ip_address(host)
        if not ip.is_global:
            return False, f"Blocked non-public IP address: {ip}"
        return True, "ok"
    except ValueError:
        pass

    # Resolve DNS and ensure no record points to private/loopback/link-local space
    try:
        infos = socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == "https" else 80), proto=socket.IPPROTO_TCP)
    except socket.gaierror:
        # Reject unresolvable hosts only if needed; allow explicit failure at delivery time?
        # Safer to fail closed for SSRF-sensitive targets.
        return False, f"Could not resolve webhook hostname: {host}"

    for info in infos:
        addr = info[4][0]
        try:
            ip = ipaddress.ip_address(addr)
            if not ip.is_global:
                return False, f"Hostname '{host}' resolves to blocked non-public IP: {ip}"
        except ValueError:
            continue

    return True, "ok"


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
                    "color": 15881562,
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
    tenant_id: str = "default",
) -> list[dict[str, Any]]:
    logs: list[dict[str, Any]] = []
    with db.connect() as conn:
        if target_webhook_id:
            rows = conn.execute(
                "SELECT * FROM webhooks WHERE id = ? AND tenant_id = ?",
                (target_webhook_id, tenant_id),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM webhooks WHERE enabled = 1 AND tenant_id = ?",
                (tenant_id,),
            ).fetchall()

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

            if url.startswith(_DEMO_URL_PREFIXES):
                status_code = 200
                delivered = True
                excerpt = f"Simulated {wh['provider']} delivery recorded (demo webhook URL)"
            else:
                safe, reason = validate_webhook_url(url, allow_demo_urls=False)
                if not safe:
                    status_code = None
                    delivered = False
                    excerpt = f"Blocked by SSRF guard: {reason}"[:220]
                else:
                    try:
                        # follow_redirects=False prevents redirect-based SSRF bypasses
                        with httpx.Client(timeout=3.5, follow_redirects=False) as client:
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
                    id, tenant_id, webhook_id, workflow_id, step_name, event_type,
                    status_code, delivered, payload_json, response_excerpt, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    log_id,
                    tenant_id,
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
