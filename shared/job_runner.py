from __future__ import annotations

import contextlib
import os
import subprocess
import threading
from collections.abc import Callable
from typing import Any

from shared.logging_setup import get_logger
from shared.security import resolve_system_binary

logger = get_logger(__name__)
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class JobCancelledError(RuntimeError):
    """Raised when an active job is cancelled by the user."""


class ProcessRegistry:
    """Thread-safe registry of active child subprocesses for clean cancellation and shutdown."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._procs: set[subprocess.Popen[Any]] = set()

    def register(self, proc: subprocess.Popen[Any]) -> None:
        with self._lock:
            self._procs.add(proc)

    def unregister(self, proc: subprocess.Popen[Any]) -> None:
        with self._lock:
            self._procs.discard(proc)

    def snapshot(self) -> list[subprocess.Popen[Any]]:
        with self._lock:
            return list(self._procs)

    def terminate_all(self) -> None:
        for proc in self.snapshot():
            if proc.poll() is None:
                with contextlib.suppress(OSError):
                    proc.terminate()

    def kill_all_sync(self, wait_timeout: float = 1.5) -> None:
        """Terminates all registered processes, waits briefly, and force-kills any survivors."""
        procs = self.snapshot()
        for proc in procs:
            if proc.poll() is None:
                with contextlib.suppress(OSError):
                    proc.terminate()

        for proc in procs:
            if proc.poll() is not None:
                self.unregister(proc)
                continue
            try:
                proc.wait(timeout=wait_timeout)
            except subprocess.TimeoutExpired:
                self._force_kill_proc(proc)
            finally:
                self.unregister(proc)

    @staticmethod
    def _force_kill_proc(proc: subprocess.Popen[Any]) -> None:
        if os.name == "nt":
            try:
                taskkill = resolve_system_binary("taskkill.exe")
                subprocess.run(
                    [taskkill, "/F", "/T", "/PID", str(proc.pid)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=3,
                    creationflags=_NO_WINDOW,
                )
            except Exception:
                pass
        if proc.poll() is None:
            with contextlib.suppress(OSError):
                proc.kill()


class JobRunner:
    """Coordinates background job execution, cancellation, and graceful shutdown."""

    def __init__(self) -> None:
        self.cancel_event = threading.Event()
        self.process_registry = ProcessRegistry()
        self._state_lock = threading.Lock()
        self._worker_thread: threading.Thread | None = None
        self._running = False

    @property
    def is_running(self) -> bool:
        with self._state_lock:
            return self._running

    def start(
        self,
        work_fn: Callable[[threading.Event, ProcessRegistry], Any],
        *,
        on_done: Callable[[Any], None],
        on_cancelled: Callable[[], None],
        on_error: Callable[[Exception], None],
        on_finally: Callable[[], None] | None = None,
    ) -> bool:
        with self._state_lock:
            if self._running:
                return False
            self._running = True
            self.cancel_event.clear()

        def _worker() -> None:
            try:
                result = work_fn(self.cancel_event, self.process_registry)
                if self.cancel_event.is_set():
                    on_cancelled()
                else:
                    on_done(result)
            except JobCancelledError:
                on_cancelled()
            except Exception as exc:
                if self.cancel_event.is_set():
                    on_cancelled()
                else:
                    logger.exception("Job execution failed: %s", exc)
                    on_error(exc)
            finally:
                self.process_registry.kill_all_sync(wait_timeout=0.3)
                with self._state_lock:
                    self._running = False
                if on_finally is not None:
                    on_finally()

        thread = threading.Thread(target=_worker, daemon=True, name="MediaUtilJobWorker")
        with self._state_lock:
            self._worker_thread = thread
        thread.start()
        return True

    def cancel(self) -> None:
        if not self.is_running or self.cancel_event.is_set():
            return
        self.cancel_event.set()
        self.process_registry.terminate_all()

    def shutdown(self, wait_timeout: float = 2.0) -> None:
        """Signals cancellation, synchronously kills child process trees, and waits briefly for worker cleanup."""
        self.cancel_event.set()
        self.process_registry.kill_all_sync(wait_timeout=1.0)
        with self._state_lock:
            thread = self._worker_thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=wait_timeout)
