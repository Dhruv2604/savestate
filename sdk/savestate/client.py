from __future__ import annotations

import asyncio
import contextvars
import functools
import hashlib
import inspect
import json
import time
import traceback
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Optional, TypeVar

from .errors import (
    DEFAULT_BACKOFF_SCHEDULE_SECONDS,
    StepExhaustedError,
    classify_error,
    compute_backoff_seconds,
)
from .storage import HttpServerBackend, LocalSQLiteBackend, safe_json_dumps

F = TypeVar("F", bound=Callable[..., Any])

_active_run: contextvars.ContextVar[Optional["WorkflowRun"]] = contextvars.ContextVar(
    "savestate_active_run", default=None
)
_active_idempotency_key: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar(
    "savestate_active_idempotency_key", default=None
)
_default_client: Optional["SavestateClient"] = None


def current_idempotency_key() -> Optional[str]:
    """
    Returns the deterministic idempotency key for the currently executing @durable_step.

    CRITICAL FOR EXTERNAL SIDE EFFECTS (Stripe, Resend, SQL ledger writes):
    Savestate checkpoints provide *at-least-once* step execution. If your app calls
    Stripe, succeeds, and crashes *before* Savestate writes the checkpoint, the retry
    will invoke your function again. Always forward `current_idempotency_key()` as
    Stripe's `idempotency_key` (or equivalent external deduplication key).
    """
    return _active_idempotency_key.get()


def _derive_idempotency_key(
    workflow_id: str,
    step_name: str,
    explicit_key: Optional[str],
    args: tuple[Any, ...],
    kwargs: dict[str, Any],
) -> str:
    if explicit_key:
        return explicit_key
    digest = hashlib.sha256(
        f"{workflow_id}:{step_name}:{safe_json_dumps({'args': args, 'kwargs': kwargs})}".encode("utf-8")
    ).hexdigest()[:16]
    return f"idem_{step_name}_{digest}"


def _serialize_inputs(args: tuple[Any, ...], kwargs: dict[str, Any]) -> dict[str, Any]:
    return {"args": list(args), "kwargs": kwargs}


class WorkflowRun:
    """Active durable execution context that tracks step ordering and checkpoints."""

    def __init__(
        self,
        client: "SavestateClient",
        name: str,
        run_id: Optional[str] = None,
        metadata: Optional[dict[str, Any]] = None,
    ) -> None:
        self.client = client
        self.name = name
        self.run_id = run_id or f"run_{uuid.uuid4().hex[:10]}"
        self.metadata = metadata or {}
        self._step_counter = 0
        self._token: Optional[contextvars.Token[Optional["WorkflowRun"]]] = None
        self._failed = False
        self._retrying = False

    def next_step_index(self) -> int:
        idx = self._step_counter
        self._step_counter += 1
        return idx

    def mark_failed(self) -> None:
        self._failed = True

    def mark_retrying(self) -> None:
        self._retrying = True

    def __enter__(self) -> "WorkflowRun":
        self.client.backend.ensure_workflow(self.run_id, self.name, self.metadata)
        self._token = _active_run.set(self)
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        try:
            if self._retrying:
                final_status = "retrying"
            elif exc is not None or self._failed:
                final_status = "failed"
            else:
                final_status = "completed"
            self.client.backend.finish_workflow(self.run_id, final_status)
        finally:
            if self._token is not None:
                _active_run.reset(self._token)
                self._token = None
        return False


class SavestateClient:
    """Main entry point for running checkpointed Python workflows."""

    def __init__(
        self,
        api_url: Optional[str] = None,
        api_key: Optional[str] = None,
        local_db_path: str | Path = "savestate_local.db",
        sleep_fn: Callable[[float], None] = time.sleep,
        default_backoff_schedule: tuple[float, ...] = DEFAULT_BACKOFF_SCHEDULE_SECONDS,
    ) -> None:
        global _default_client
        self.api_url = api_url
        self.api_key = api_key
        self.sleep_fn = sleep_fn
        self.default_backoff_schedule = default_backoff_schedule
        if api_url:
            self.backend: LocalSQLiteBackend | HttpServerBackend = HttpServerBackend(
                api_url=api_url, api_key=api_key
            )
        else:
            self.backend = LocalSQLiteBackend(db_path=local_db_path)
        _default_client = self

    def run(
        self,
        name: str,
        run_id: Optional[str] = None,
        metadata: Optional[dict[str, Any]] = None,
    ) -> WorkflowRun:
        return WorkflowRun(client=self, name=name, run_id=run_id, metadata=metadata)

    def execute_step(
        self,
        fn: Callable[..., Any],
        *,
        step_name: str,
        args: tuple[Any, ...],
        kwargs: dict[str, Any],
        max_retries: int,
        backoff_schedule: Optional[tuple[float, ...]],
        base_delay: Optional[float],
        backoff_multiplier: float,
        idempotency_key: Optional[str],
        estimated_cost_usd: float,
        llm_tokens: int,
        is_llm_step: bool,
        execute_retries_inline: bool,
    ) -> Any:
        run = _active_run.get()
        if run is None:
            return fn(*args, **kwargs)

        step_index = run.next_step_index()
        idem_key = _derive_idempotency_key(run.run_id, step_name, idempotency_key, args, kwargs)
        cached = self.backend.get_step(run.run_id, step_name, idem_key)

        if cached and cached.get("status") in ("succeeded", "cached"):
            self.backend.record_cache_hit(
                run.run_id,
                step_name,
                estimated_cost_usd=estimated_cost_usd,
                llm_tokens=llm_tokens,
                is_llm_step=is_llm_step,
            )
            raw_out = cached.get("output_json")
            return json.loads(raw_out) if isinstance(raw_out, str) else raw_out

        schedule = backoff_schedule or self.default_backoff_schedule
        payload = _serialize_inputs(args, kwargs)
        prior_attempts = int(cached.get("attempt_count") or 0) if cached else 0
        retries_used = prior_attempts
        planned_delays: list[float] = (
            json.loads(cached.get("retry_schedule_json") or "[]")
            if cached and isinstance(cached.get("retry_schedule_json"), str)
            else list(cached.get("retry_schedule") or []) if cached else []
        )

        while True:
            self.backend.start_step(
                workflow_id=run.run_id,
                step_name=step_name,
                step_index=step_index,
                idempotency_key=idem_key,
                input_payload=payload,
                max_retries=max_retries,
                estimated_cost_usd=estimated_cost_usd,
                llm_tokens=llm_tokens,
                is_llm_step=is_llm_step,
            )
            key_token = _active_idempotency_key.set(idem_key)
            t0 = time.perf_counter()
            try:
                result = fn(*args, **kwargs)
                duration_ms = int((time.perf_counter() - t0) * 1000)
                self.backend.succeed_step(run.run_id, step_name, result, duration_ms)
                return result
            except BaseException as exc:
                duration_ms = int((time.perf_counter() - t0) * 1000)
                is_permanent, reason = classify_error(exc)
                can_retry = (not is_permanent) and (retries_used < max_retries)
                delay = (
                    compute_backoff_seconds(
                        retries_used,
                        schedule=schedule,
                        base_delay=base_delay,
                        multiplier=backoff_multiplier,
                    )
                    if can_retry
                    else 0.0
                )
                if can_retry:
                    planned_delays.append(delay)
                next_retry_at = (
                    (datetime.now(timezone.utc) + timedelta(seconds=delay)).isoformat()
                    if can_retry
                    else None
                )
                self.backend.fail_step(
                    workflow_id=run.run_id,
                    step_name=step_name,
                    error_message=str(exc),
                    error_type=f"{type(exc).__name__} · {reason}",
                    error_trace=traceback.format_exc(),
                    is_permanent=is_permanent,
                    will_retry=can_retry,
                    next_retry_at=next_retry_at,
                    retry_schedule=planned_delays,
                    duration_ms=duration_ms,
                )
                if not can_retry:
                    run.mark_failed()
                    raise StepExhaustedError(
                        step_name=step_name,
                        original_error=exc,
                        attempts=retries_used + 1,
                        permanent=is_permanent,
                    ) from exc

                if not execute_retries_inline:
                    # Durable retry mode: persist job to queue so ANY SavestateWorker picks it up
                    # even if this process crashes during the backoff delay.
                    self.backend.enqueue_job(
                        workflow_id=run.run_id,
                        workflow_name=run.name,
                        from_step=step_name,
                        reason="retry",
                        delay_seconds=delay,
                        payload={"metadata": run.metadata},
                    )
                    run.mark_retrying()
                    raise StepExhaustedError(
                        step_name=step_name,
                        original_error=exc,
                        attempts=retries_used + 1,
                        permanent=False,
                    ) from exc

                self.sleep_fn(delay)
                retries_used += 1
            finally:
                _active_idempotency_key.reset(key_token)

    def durable_step(
        self,
        name: Optional[str] = None,
        *,
        max_retries: int = 3,
        backoff_schedule: Optional[tuple[float, ...]] = None,
        base_delay: Optional[float] = None,
        backoff_multiplier: float = 6.0,
        idempotency_key: Optional[str] = None,
        estimated_cost_usd: float = 0.0,
        llm_tokens: int = 0,
        is_llm_step: bool = False,
        execute_retries_inline: bool = True,
    ) -> Callable[[F], F]:
        """Decorator that checkpoints a step's output, provides `current_idempotency_key()`, and retries smartly."""

        def decorator(fn: F) -> F:
            resolved_name = name or fn.__name__

            if inspect.iscoroutinefunction(fn):

                @functools.wraps(fn)
                async def async_wrapper(*args: Any, **kwargs: Any) -> Any:
                    run = _active_run.get()
                    if run is None:
                        return await fn(*args, **kwargs)
                    step_index = run.next_step_index()
                    idem_key = _derive_idempotency_key(run.run_id, resolved_name, idempotency_key, args, kwargs)
                    cached = self.backend.get_step(run.run_id, resolved_name, idem_key)
                    if cached and cached.get("status") in ("succeeded", "cached"):
                        self.backend.record_cache_hit(
                            run.run_id,
                            resolved_name,
                            estimated_cost_usd=estimated_cost_usd,
                            llm_tokens=llm_tokens,
                            is_llm_step=is_llm_step,
                        )
                        raw_out = cached.get("output_json")
                        return json.loads(raw_out) if isinstance(raw_out, str) else raw_out

                    schedule = backoff_schedule or self.default_backoff_schedule
                    payload = _serialize_inputs(args, kwargs)
                    retries_used = int(cached.get("attempt_count") or 0) if cached else 0
                    planned_delays: list[float] = []
                    while True:
                        self.backend.start_step(
                            workflow_id=run.run_id,
                            step_name=resolved_name,
                            step_index=step_index,
                            idempotency_key=idem_key,
                            input_payload=payload,
                            max_retries=max_retries,
                            estimated_cost_usd=estimated_cost_usd,
                            llm_tokens=llm_tokens,
                            is_llm_step=is_llm_step,
                        )
                        key_token = _active_idempotency_key.set(idem_key)
                        t0 = time.perf_counter()
                        try:
                            result = await fn(*args, **kwargs)
                            duration_ms = int((time.perf_counter() - t0) * 1000)
                            self.backend.succeed_step(run.run_id, resolved_name, result, duration_ms)
                            return result
                        except BaseException as exc:
                            duration_ms = int((time.perf_counter() - t0) * 1000)
                            is_permanent, reason = classify_error(exc)
                            can_retry = (not is_permanent) and (retries_used < max_retries)
                            delay = (
                                compute_backoff_seconds(
                                    retries_used,
                                    schedule=schedule,
                                    base_delay=base_delay,
                                    multiplier=backoff_multiplier,
                                )
                                if can_retry
                                else 0.0
                            )
                            if can_retry:
                                planned_delays.append(delay)
                            next_retry_at = (
                                (datetime.now(timezone.utc) + timedelta(seconds=delay)).isoformat()
                                if can_retry
                                else None
                            )
                            self.backend.fail_step(
                                workflow_id=run.run_id,
                                step_name=resolved_name,
                                error_message=str(exc),
                                error_type=f"{type(exc).__name__} · {reason}",
                                error_trace=traceback.format_exc(),
                                is_permanent=is_permanent,
                                will_retry=can_retry,
                                next_retry_at=next_retry_at,
                                retry_schedule=planned_delays,
                                duration_ms=duration_ms,
                            )
                            if not can_retry:
                                run.mark_failed()
                                raise StepExhaustedError(
                                    step_name=resolved_name,
                                    original_error=exc,
                                    attempts=retries_used + 1,
                                    permanent=is_permanent,
                                ) from exc
                            if not execute_retries_inline:
                                self.backend.enqueue_job(
                                    workflow_id=run.run_id,
                                    workflow_name=run.name,
                                    from_step=resolved_name,
                                    reason="retry",
                                    delay_seconds=delay,
                                    payload={"metadata": run.metadata},
                                )
                                run.mark_retrying()
                                raise StepExhaustedError(
                                    step_name=resolved_name,
                                    original_error=exc,
                                    attempts=retries_used + 1,
                                    permanent=False,
                                ) from exc
                            await asyncio.sleep(delay)
                            retries_used += 1
                        finally:
                            _active_idempotency_key.reset(key_token)

                return async_wrapper  # type: ignore[return-value]

            @functools.wraps(fn)
            def sync_wrapper(*args: Any, **kwargs: Any) -> Any:
                return self.execute_step(
                    fn,
                    step_name=resolved_name,
                    args=args,
                    kwargs=kwargs,
                    max_retries=max_retries,
                    backoff_schedule=backoff_schedule,
                    base_delay=base_delay,
                    backoff_multiplier=backoff_multiplier,
                    idempotency_key=idempotency_key,
                    estimated_cost_usd=estimated_cost_usd,
                    llm_tokens=llm_tokens,
                    is_llm_step=is_llm_step,
                    execute_retries_inline=execute_retries_inline,
                )

            return sync_wrapper  # type: ignore[return-value]

        return decorator

    step = durable_step


def durable_step(
    name: Optional[str] = None,
    *,
    client: Optional[SavestateClient] = None,
    max_retries: int = 3,
    backoff_schedule: Optional[tuple[float, ...]] = None,
    base_delay: Optional[float] = None,
    backoff_multiplier: float = 6.0,
    idempotency_key: Optional[str] = None,
    estimated_cost_usd: float = 0.0,
    llm_tokens: int = 0,
    is_llm_step: bool = False,
    execute_retries_inline: bool = True,
) -> Callable[[F], F]:
    """Module-level @durable_step decorator bound to the active or default SavestateClient."""

    def decorator(fn: F) -> F:
        resolved_name = name or fn.__name__

        @functools.wraps(fn)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            run = _active_run.get()
            target_client = client or (run.client if run else _default_client)
            if target_client is None:
                target_client = SavestateClient()
            decorated = target_client.durable_step(
                name=resolved_name,
                max_retries=max_retries,
                backoff_schedule=backoff_schedule,
                base_delay=base_delay,
                backoff_multiplier=backoff_multiplier,
                idempotency_key=idempotency_key,
                estimated_cost_usd=estimated_cost_usd,
                llm_tokens=llm_tokens,
                is_llm_step=is_llm_step,
                execute_retries_inline=execute_retries_inline,
            )(fn)
            return decorated(*args, **kwargs)

        return wrapper  # type: ignore[return-value]

    return decorator


step = durable_step
