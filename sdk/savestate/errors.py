from __future__ import annotations

from typing import Optional

TRANSIENT_HTTP_CODES = {408, 425, 429, 500, 502, 503, 504}
PERMANENT_HTTP_CODES = {400, 401, 403, 404, 405, 409, 422}

DEFAULT_BACKOFF_SCHEDULE_SECONDS = (5.0, 30.0, 120.0)


class SavestateError(Exception):
    """Base exception for the Savestate SDK."""


class TransientError(SavestateError):
    """Explicitly signals a temporary, retryable error (429, 502, timeout)."""

    def __init__(self, message: str, status_code: Optional[int] = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class PermanentError(SavestateError):
    """Explicitly signals a non-retryable error (400, invalid API key)."""

    def __init__(self, message: str, status_code: Optional[int] = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class IdempotencyViolationError(SavestateError):
    """Raised when an identical idempotency key is already executing."""


class StepExhaustedError(SavestateError):
    """Raised when a step exhausts all retries or hits a permanent error."""

    def __init__(
        self,
        step_name: str,
        original_error: BaseException,
        attempts: int,
        permanent: bool,
    ) -> None:
        kind = "permanent" if permanent else f"exhausted after {attempts} attempt(s)"
        super().__init__(f"Step '{step_name}' failed ({kind}): {original_error}")
        self.step_name = step_name
        self.original_error = original_error
        self.attempts = attempts
        self.permanent = permanent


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


def classify_error(exc: BaseException) -> tuple[bool, str]:
    """Return (is_permanent, reason) for an exception."""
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
) -> float:
    """Compute retry delay for 0-based failed attempt index (default: 5s -> 30s -> 120s)."""
    if base_delay is not None:
        return round(base_delay * (multiplier ** attempt_index), 3)
    if attempt_index < len(schedule):
        return float(schedule[attempt_index])
    return float(schedule[-1] * (2 ** (attempt_index - len(schedule) + 1)))
