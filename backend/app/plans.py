from __future__ import annotations

from typing import Any

# Configurable SaaS subscription plan definitions (billing-ready for Stripe / Razorpay).
# No real charges are executed until a payment provider webhook is wired.
PLANS: dict[str, dict[str, Any]] = {
    "free": {
        "id": "free",
        "name": "Free",
        "price_monthly_usd": 0,
        "monthly_executions": 500,
        "retention_days": 7,
        "max_projects": 2,
        "max_members": 2,
        "alerts_enabled": True,
        "team_permissions": False,
        "description": "Basic durable checkpointing, 7-day retention, and dashboard monitoring.",
    },
    "pro": {
        "id": "pro",
        "name": "Pro",
        "price_monthly_usd": 29,
        "monthly_executions": 25_000,
        "retention_days": 30,
        "max_projects": 10,
        "max_members": 5,
        "alerts_enabled": True,
        "team_permissions": True,
        "description": "Higher execution volume, 30-day retention, Slack/Discord alerts, and recovery insights.",
    },
    "team": {
        "id": "team",
        "name": "Team",
        "price_monthly_usd": 79,
        "monthly_executions": 200_000,
        "retention_days": 90,
        "max_projects": 50,
        "max_members": 25,
        "alerts_enabled": True,
        "team_permissions": True,
        "description": "Multiple projects, organisation RBAC permissions, audit logs, and high quotas.",
    },
}


def get_plan(plan_id: str) -> dict[str, Any]:
    return PLANS.get((plan_id or "free").lower(), PLANS["free"])


def list_plans() -> list[dict[str, Any]]:
    return [PLANS["free"], PLANS["pro"], PLANS["team"]]
