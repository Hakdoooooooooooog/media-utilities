from __future__ import annotations

import logging
import queue
import subprocess
import sys
import threading

from shared.job_runner import JobCancelledError, JobRunner, ProcessRegistry
from shared.logging_setup import LOG_LEVEL_OK, QueueLogHandler, UiLogRecord


def test_queue_log_handler_levels_and_overflow() -> None:
    q: queue.Queue[UiLogRecord] = queue.Queue(maxsize=2)
    handler = QueueLogHandler(q)
    lgr = logging.getLogger("test_queue_log_handler")
    lgr.handlers.clear()
    lgr.setLevel(logging.DEBUG)
    lgr.addHandler(handler)

    lgr.info("first")
    lgr.warning("second")
    lgr.log(LOG_LEVEL_OK, "third")
    lgr.error("fourth")

    items = [q.get_nowait(), q.get_nowait()]
    assert [it.level for it in items] == ["OK", "ERR"]
    assert [it.message for it in items] == ["third", "fourth"]


def test_process_registry_kill_sync() -> None:
    reg = ProcessRegistry()
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(10)"])
    reg.register(proc)
    assert proc in reg.snapshot()
    reg.kill_all_sync(wait_timeout=0.2)
    assert proc.poll() is not None
    assert reg.snapshot() == []


def test_job_runner_done_cancel_and_error() -> None:
    runner = JobRunner()
    done_ev = threading.Event()
    got: list[object] = []

    assert runner.start(
        lambda _ce, _pr: "ok",
        on_done=lambda res: (got.append(res), done_ev.set()),
        on_cancelled=lambda: done_ev.set(),
        on_error=lambda _e: done_ev.set(),
    )
    assert done_ev.wait(timeout=3)
    assert got == ["ok"]

    cancel_ev = threading.Event()
    started_ev = threading.Event()

    def _cancellable(ce: threading.Event, _pr: ProcessRegistry):
        started_ev.set()
        ce.wait(timeout=3)
        raise JobCancelledError("stopped")

    cancelled_flag: list[bool] = []
    assert runner.start(
        _cancellable,
        on_done=lambda _r: cancel_ev.set(),
        on_cancelled=lambda: (cancelled_flag.append(True), cancel_ev.set()),
        on_error=lambda _e: cancel_ev.set(),
    )
    assert started_ev.wait(timeout=2)
    runner.cancel()
    assert cancel_ev.wait(timeout=3)
    assert cancelled_flag == [True]
