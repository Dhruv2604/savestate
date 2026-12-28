from __future__ import annotations

from typing import FrozenSet

PENDING = "pending"
QUEUED = "queued"
RUNNING = "running"
RETRYING = "retrying"
PAUSED = "paused"
COMPLETED = "completed"
FAILED = "failed"
CANCELLED = "cancelled"
CACHED = "cached"
SKIPPED = "skipped"

WORKFLOW_STATES: FrozenSet[str] = frozenset(
    {PENDING, QUEUED, RUNNING, RETRYING, PAUSED, COMPLETED, FAILED, CANCELLED}
)

# Explicit allowed state transition matrix for workflow executions.
ALLOWED_WORKFLOW_TRANSITIONS: dict[str, FrozenSet[str]] = {
    PENDING: frozenset({QUEUED, RUNNING, PAUSED, CANCELLED}),
    QUEUED: frozenset({RUNNING, PAUSED, CANCELLED, FAILED}),
    RUNNING: frozenset({COMPLETED, FAILED, RETRYING, PAUSED, CANCELLED, QUEUED, RUNNING}),
    RETRYING: frozenset({QUEUED, RUNNING, PAUSED, FAILED, CANCELLED}),
    PAUSED: frozenset({QUEUED, RUNNING, CANCELLED, FAILED}),
    FAILED: frozenset({QUEUED, RUNNING, CANCELLED, PAUSED}),
    CANCELLED: frozenset({QUEUED, RUNNING}),  # Explicit manual restart only
    COMPLETED: frozenset({QUEUED, RUNNING}),  # Explicit manual replay from step only
}


def can_transition(current: str, target: str) -> bool:
    if current == target:
        return True
    allowed = ALLOWED_WORKFLOW_TRANSITIONS.get(current)
    return bool(allowed and target in allowed)
