from __future__ import annotations

from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Optional

TRANSIENT_HTTP_CODES = {408, 425, 429, 500, 502, 503, 504}
PERMANENT_HTTP_CODES = {400, 401, 403, 404, 405, 409, 422}

DEFAULT_BACKOFF_SCHEDULE_SECONDS = (5.0, 30.0, 120.0)


class SavestateError(Exception):
    """Base exception for the SaveState SDK."""


class TransientError(SavestateError):
    """Explicitly signals a temporary, retryable error (429, 502, timeout)."""

    def __init__(
        self,
        message: str,
        status_code: Optional[int] = None,
        retry_after: Optional[float] = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.retry_after = retry_after


class PermanentError(SavestateError):
    """Explicitly signals a non-retryable error (400, invalid API key)."""

    def __init__(self, message: str, status_code: Optional[int] = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class IdempotencyViolationError(SavestateError):
    """Raised when an identical idempotency key is already executing under an active lease."""


class WorkflowVersionMismatchError(SavestateError):
    """Raised when resuming an execution whose stored workflow_version differs from the caller's."""

    def __init__(self, execution_id: str, stored_version: str, requested_version: str) -> None:
        super().__init__(
            f"Workflow version mismatch for execution '{execution_id}': "
            f"stored checkpoint version is '{stored_version}', caller requested '{requested_version}'. "
            "Pass matching `version=...`, start a new `execution_id`, or set `on_version_mismatch='reset'`."
        )
        self.execution_id = execution_id
        self.stored_version = stored_version
        self.requested_version = requested_version


class InvalidStateTransitionError(SavestateError):
    """Raised when attempting an illegal workflow state transition."""


class StepExhaustedError(SavestateError):
    """Raised when a step exhausts all retries, hits a permanent error, or schedules a durable retry."""

    def __init__(
        self,
        step_name: str,
        original_error: BaseException,
        attempts: int,
        permanent: bool,
        scheduled_retry: bool = False,
        retry_after_seconds: Optional[float] = None,
    ) -> None:
        if scheduled_retry:
            kind = f"durable retry scheduled in {retry_after_seconds:.1f}s after attempt {attempts}" if retry_after_seconds is not None else "durable retry scheduled"
        elif permanent:
            kind = "permanent"
        else:
            kind = f"exhausted after {attempts} attempt(s)"
        super().__init__(f"Step '{step_name}' failed ({kind}): {original_error}")
        self.step_name = step_name
        self.original_error = original_error
        self.attempts = attempts
        self.permanent = permanent
        self.scheduled_retry = scheduled_retry
        self.retry_after_seconds = retry_after_seconds


def _extract_status_code(exc: BaseException) -> Optional[int]:
    for attr in ("status_code", "code", "http_status"):
        val = getattr(exc, attr, None)
        if isinstance(val, int) and 100 <= val <= 599:
            return val
    resp = getattr(exc, "response", None)
    if resp is not None:
        val = getattr(resp, "status_code", None)
        if isinstance(val, int) and 100 <= val <= 599:
            return val
    return None


def extract_retry_after_seconds(exc: BaseException) -> Optional[float]:
    """Extract numeric or HTTP-date Retry-After hint (seconds) from an exception or its response."""
    direct = getattr(exc, "retry_after", None)
    if isinstance(direct, (int, float)) and direct >= 0:
        return float(direct)

    headers = getattr(exc, "headers", None)
    if headers is None:
        resp = getattr(exc, "response", None)
        headers = getattr(resp, "headers", None) if resp is not None else None
    if not headers:
        return None

    raw = None
    for key in ("Retry-After", "retry-after", "X-Retry-After"):
        if hasattr(headers, "get"):
            raw = headers.get(key)
            if raw is not None:
                break
    if raw is None:
        return None

    raw_str = str(raw).strip()
    try:
        return max(0.0, float(raw_str))
    except ValueError:
        pass
    try:
        dt = parsedate_to_datetime(raw_str)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return max(0.0, (dt - datetime.now(timezone.utc)).total_seconds())
    except Exception:
        return None


def classify_error(
    exc: BaseException,
    *,
    retry_on: Optional[tuple[type[BaseException], ...]] = None,
    permanent_on: Optional[tuple[type[BaseException], ...]] = None,
) -> tuple[bool, str]:
    """Return (is_permanent, reason) for an exception."""
    if permanent_on and isinstance(exc, permanent_on):
        return True, f"Configured non-retryable ({type(exc).__name__})"
    if retry_on and isinstance(exc, retry_on):
        return False, f"Configured retryable ({type(exc).__name__})"

    if isinstance(exc, PermanentError):
        return True, f"PermanentError (HTTP {exc.status_code})" if exc.status_code else "PermanentError"
    if isinstance(exc, TransientError):
        return False, f"TransientError (HTTP {exc.status_code})" if exc.status_code else "TransientError"

    status_code = _extract_status_code(exc)
    if status_code is not None:
        if status_code in PERMANENT_HTTP_CODES:
            return True, f"Permanent HTTP {status_code}"
        if status_code in TRANSIENT_HTTP_CODES:
            return False, f"Transient HTTP {status_code}"

    if isinstance(exc, (TimeoutError, ConnectionError, OSError)):
        return False, f"Network/Timeout ({type(exc).__name__})"

    if isinstance(exc, (ValueError, KeyError, TypeError, AssertionError, ZeroDivisionError)):
        return True, f"Non-retryable {type(exc).__name__}"

    msg = str(exc).lower()
    if any(tok in msg for tok in ("400", "401", "403", "404", "invalid api key", "bad request", "unauthorized")):
        return True, "Permanent error detected in message"
    if any(tok in msg for tok in ("429", "502", "503", "504", "timeout", "timed out", "rate limit", "temporarily unavailable")):
        return False, "Transient error detected in message"

    return False, f"Default retryable ({type(exc).__name__})"


def compute_backoff_seconds(
    attempt_index: int,
    schedule: tuple[float, ...] = DEFAULT_BACKOFF_SCHEDULE_SECONDS,
    base_delay: Optional[float] = None,
    multiplier: float = 6.0,
    retry_after_hint: Optional[float] = None,
) -> float:
    """Compute retry delay respecting Retry-After hints if provided (default: 5s -> 30s -> 120s)."""
    if retry_after_hint is not None and retry_after_hint >= 0:
        return round(float(retry_after_hint), 3)
    if base_delay is not None:
        return round(base_delay * (multiplier ** attempt_index), 3)
    if attempt_index < len(schedule):
        return float(schedule[attempt_index])
    return float(schedule[-1] * (2 ** (attempt_index - len(schedule) + 1)))
