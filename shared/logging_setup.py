from __future__ import annotations

import contextlib
import logging
import os
import queue
from dataclasses import dataclass
from datetime import datetime
from logging.handlers import RotatingFileHandler

ROOT_LOGGER_NAME = "media_utilities"
LOG_LEVEL_OK = 25
logging.addLevelName(LOG_LEVEL_OK, "OK")


@dataclass(frozen=True)
class UiLogRecord:
    timestamp: str
    level: str
    message: str


def _map_level_to_ui(levelno: int) -> str:
    if levelno >= logging.ERROR:
        return "ERR"
    if levelno >= logging.WARNING:
        return "WARN"
    if levelno == LOG_LEVEL_OK:
        return "OK"
    return "INFO"


class QueueLogHandler(logging.Handler):
    """Thread-safe logging handler pushing formatted UI records into a bounded queue."""

    def __init__(self, ui_queue: queue.Queue[UiLogRecord]):
        super().__init__(level=logging.INFO)
        self._queue = ui_queue

    def emit(self, record: logging.LogRecord) -> None:
        try:
            msg = record.getMessage()
            if record.exc_info and not record.exc_text:
                msg = f"{msg} ({record.exc_info[1]})"
            item = UiLogRecord(
                timestamp=datetime.fromtimestamp(record.created).strftime("%H:%M:%S"),
                level=_map_level_to_ui(record.levelno),
                message=msg,
            )
            try:
                self._queue.put_nowait(item)
            except queue.Full:
                with contextlib.suppress(queue.Empty):
                    self._queue.get_nowait()
                with contextlib.suppress(queue.Full):
                    self._queue.put_nowait(item)
        except Exception:
            self.handleError(record)


_UI_QUEUE: queue.Queue[UiLogRecord] = queue.Queue(maxsize=2000)
_ACTIVE_LOG_FILE: str | None = None
_CONFIGURED = False


def get_ui_log_queue() -> queue.Queue[UiLogRecord]:
    return _UI_QUEUE


def get_active_log_file() -> str | None:
    return _ACTIVE_LOG_FILE


def configure_logging(logs_dir: str | None = None) -> tuple[logging.Logger, queue.Queue[UiLogRecord], str | None]:
    """Configures rotating file logging + UI queue handler idempotently."""
    global _ACTIVE_LOG_FILE, _CONFIGURED

    logger = logging.getLogger(ROOT_LOGGER_NAME)
    logger.setLevel(logging.DEBUG)
    logger.propagate = False

    if _CONFIGURED:
        return logger, _UI_QUEUE, _ACTIVE_LOG_FILE

    for existing in list(logger.handlers):
        logger.removeHandler(existing)

    queue_handler = QueueLogHandler(_UI_QUEUE)
    logger.addHandler(queue_handler)

    log_file_path: str | None = None
    if logs_dir:
        try:
            os.makedirs(logs_dir, exist_ok=True)
            candidate = os.path.join(logs_dir, "app.log")
            file_handler = RotatingFileHandler(
                candidate,
                maxBytes=2 * 1024 * 1024,
                backupCount=3,
                encoding="utf-8",
            )
            file_handler.setLevel(logging.DEBUG)
            file_handler.setFormatter(
                logging.Formatter(
                    "%(asctime)s [%(levelname)s] %(name)s: %(message)s",
                    datefmt="%Y-%m-%d %H:%M:%S",
                )
            )
            logger.addHandler(file_handler)
            log_file_path = candidate
        except OSError as exc:
            logger.warning("Persistent file logging disabled (%s)", exc)

    _ACTIVE_LOG_FILE = log_file_path
    _CONFIGURED = True
    return logger, _UI_QUEUE, log_file_path


def get_logger(name: str) -> logging.Logger:
    """Returns a child logger under the application root logger."""
    suffix = name.removeprefix(f"{ROOT_LOGGER_NAME}.")
    return logging.getLogger(f"{ROOT_LOGGER_NAME}.{suffix}")
