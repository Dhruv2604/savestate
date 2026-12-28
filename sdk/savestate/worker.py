from __future__ import annotations

import logging
import signal
import threading
import time
from typing import Any, Callable, Optional

from .client import SavestateClient
from .errors import StepExhaustedError

logger = logging.getLogger("savestate.worker")

WorkflowHandler = Callable[..., Any]


class SavestateWorker:
    """
    Production durable worker that polls Savestate's job queue (backed by
    PostgreSQL FOR UPDATE SKIP LOCKED or SQLite atomic claims) and executes
    actual customer Python workflow functions for queued replays and retries.

    Even if an earlier process crashed during a 30s/2m backoff wait, any healthy
    SavestateWorker claims the due job and resumes from the saved checkpoints.
    """

    def __init__(
        self,
        client: SavestateClient,
        *,
        worker_id: str = "worker-default",
        poll_interval_seconds: float = 2.0,
    ) -> None:
        self.client = client
        self.worker_id = worker_id
        self.poll_interval_seconds = poll_interval_seconds
        self._handlers: dict[str, WorkflowHandler] = {}
        self._stop_event = threading.Event()

    def register(self, workflow_name: str, fn: Optional[WorkflowHandler] = None) -> Any:
        """Register a workflow callable by name (works as decorator or direct call)."""
        if fn is not None:
            self._handlers[workflow_name] = fn
            return fn

        def decorator(target: WorkflowHandler) -> WorkflowHandler:
            self._handlers[workflow_name] = target
            return target

        return decorator

    def stop(self) -> None:
        self._stop_event.set()

    def run_once(self) -> bool:
        """Claim and execute at most one due durable job. Returns True if a job ran."""
        if not self._handlers:
            return False

        job = self.client.backend.claim_job(
            worker_id=self.worker_id,
            workflow_names=list(self._handlers.keys()),
        )
        if not job:
            return False

        job_id = job["id"]
        wf_id = job["workflow_id"]
        wf_name = job["workflow_name"]
        payload = job.get("payload") or {}
        args = payload.get("args", [])
        kwargs = payload.get("kwargs", {})

        handler = self._handlers.get(wf_name)
        if handler is None:
            self.client.backend.complete_job(
                job_id=job_id,
                status="failed",
                error_message=f"No handler registered for workflow '{wf_name}'",
            )
            return True

        logger.info("Worker %s claimed job %s (%s / %s)", self.worker_id, job_id, wf_name, wf_id)
        try:
            with self.client.run(wf_name, run_id=wf_id, metadata=payload.get("metadata")):
                handler(*args, **kwargs)
            self.client.backend.complete_job(job_id=job_id, status="completed")
            return True
        except StepExhaustedError as exc:
            self.client.backend.complete_job(job_id=job_id, status="failed", error_message=str(exc))
            return True
        except BaseException as exc:  # noqa: BLE001
            self.client.backend.complete_job(job_id=job_id, status="failed", error_message=str(exc))
            return True

    def run_forever(self, max_iterations: Optional[int] = None) -> None:
        """Start the durable polling loop until stopped."""
        def _handle_sig(_signum: int, _frame: Any) -> None:
            self.stop()

        if threading.current_thread() is threading.main_thread():
            signal.signal(signal.SIGINT, _handle_sig)
            signal.signal(signal.SIGTERM, _handle_sig)

        iterations = 0
        while not self._stop_event.is_set():
            ran = self.run_once()
            iterations += 1
            if max_iterations is not None and iterations >= max_iterations:
                break
            if not ran:
                self._stop_event.wait(self.poll_interval_seconds)
