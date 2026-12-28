from __future__ import annotations

import logging
import signal
import socket
import threading
from typing import Any, Callable, Optional

from .client import SavestateClient
from .errors import StepExhaustedError

logger = logging.getLogger("savestate.worker")

WorkflowHandler = Callable[..., Any]


class SavestateWorker:
    """
    Durable worker that runs on the CUSTOMER's infrastructure.

    It registers Python workflow callables, sends heartbeats to SaveState,
    reclaims expired leases from crashed workers, atomically claims queued
    retry/replay jobs (via PostgreSQL SKIP LOCKED or SQLite transactions),
    and executes the customer's actual Python functions using saved checkpoints.
    """

    def __init__(
        self,
        client: SavestateClient,
        *,
        worker_id: Optional[str] = None,
        poll_interval_seconds: float = 2.0,
        heartbeat_interval_seconds: float = 15.0,
        lease_seconds: float = 120.0,
    ) -> None:
        self.client = client
        self.worker_id = worker_id or f"worker-{socket.gethostname()}"
        self.poll_interval_seconds = poll_interval_seconds
        self.heartbeat_interval_seconds = heartbeat_interval_seconds
        self.lease_seconds = lease_seconds
        self._handlers: dict[str, WorkflowHandler] = {}
        self._stop_event = threading.Event()
        self._hb_thread: Optional[threading.Thread] = None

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

    def _heartbeat_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                self.client.backend.heartbeat_worker(self.worker_id)
                self.client.backend.reclaim_expired_leases()
            except Exception as exc:  # noqa: BLE001
                logger.warning("Worker heartbeat failed: %s", exc)
            self._stop_event.wait(self.heartbeat_interval_seconds)

    def run_once(self) -> bool:
        """Reclaim expired leases, claim at most one due durable job, and execute it."""
        if not self._handlers:
            return False

        self.client.backend.register_worker(
            self.worker_id,
            list(self._handlers.keys()),
            hostname=socket.gethostname(),
        )
        self.client.backend.reclaim_expired_leases()

        job = self.client.backend.claim_job(
            worker_id=self.worker_id,
            workflow_names=list(self._handlers.keys()),
            lease_seconds=self.lease_seconds,
        )
        if not job:
            return False

        job_id = job["id"]
        wf_id = job["workflow_id"]
        wf_name = job["workflow_name"]
        payload = job.get("payload") or {}
        args = payload.get("args", [])
        kwargs = payload.get("kwargs", {})
        version = payload.get("version", "v1")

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
            with self.client.run(
                wf_name,
                run_id=wf_id,
                metadata=payload.get("metadata"),
                version=version,
                lease_owner=self.worker_id,
            ):
                handler(*args, **kwargs)
            self.client.backend.complete_job(job_id=job_id, status="completed")
            return True
        except StepExhaustedError as exc:
            status = "completed" if exc.scheduled_retry else "failed"
            self.client.backend.complete_job(
                job_id=job_id,
                status=status,
                error_message=None if exc.scheduled_retry else str(exc),
            )
            return True
        except BaseException as exc:  # noqa: BLE001
            self.client.backend.complete_job(job_id=job_id, status="failed", error_message=str(exc))
            return True

    def run_forever(self, max_iterations: Optional[int] = None) -> None:
        """Start the durable polling & heartbeat loops with graceful SIGINT/SIGTERM handling."""
        def _handle_sig(_signum: int, _frame: Any) -> None:
            self.stop()

        if threading.current_thread() is threading.main_thread():
            signal.signal(signal.SIGINT, _handle_sig)
            signal.signal(signal.SIGTERM, _handle_sig)

        self.client.backend.register_worker(
            self.worker_id,
            list(self._handlers.keys()),
            hostname=socket.gethostname(),
        )
        self._hb_thread = threading.Thread(target=self._heartbeat_loop, daemon=True)
        self._hb_thread.start()

        iterations = 0
        try:
            while not self._stop_event.is_set():
                ran = self.run_once()
                iterations += 1
                if max_iterations is not None and iterations >= max_iterations:
                    break
                if not ran:
                    self._stop_event.wait(self.poll_interval_seconds)
        finally:
            self.stop()
