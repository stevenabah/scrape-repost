from __future__ import annotations

import atexit
import fcntl
import os
import signal
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional

from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.cron import CronTrigger


class SchedulerLockError(RuntimeError):
    """Raised when scheduler lock acquisition fails."""


class FileLock:
    """
    Lightweight file lock using fcntl, suitable for single-host scheduling.

    Prevents multiple scheduler processes from running the same job concurrently.
    """

    def __init__(self, lock_file: str | Path) -> None:
        self.lock_file = Path(lock_file)
        self.lock_file.parent.mkdir(parents=True, exist_ok=True)
        self._fh = None

    def acquire(self, blocking: bool = False) -> None:
        mode = fcntl.LOCK_EX
        if not blocking:
            mode |= fcntl.LOCK_NB

        self._fh = self.lock_file.open("a+", encoding="utf-8")
        try:
            fcntl.flock(self._fh.fileno(), mode)
            self._write_lock_metadata()
        except BlockingIOError as e:
            self._safe_close()
            raise SchedulerLockError(
                f"Lock already held by another process: {self.lock_file}"
            ) from e
        except Exception:
            self._safe_close()
            raise

    def release(self) -> None:
        if not self._fh:
            return
        try:
            fcntl.flock(self._fh.fileno(), fcntl.LOCK_UN)
        finally:
            self._safe_close()

    def _write_lock_metadata(self) -> None:
        if not self._fh:
            return
        self._fh.seek(0)
        self._fh.truncate(0)
        self._fh.write(
            f"pid={os.getpid()}\n"
            f"acquired_at={datetime.now(timezone.utc).isoformat()}\n"
            f"lock_file={self.lock_file}\n"
        )
        self._fh.flush()

    def _safe_close(self) -> None:
        if self._fh:
            try:
                self._fh.close()
            except Exception:
                pass
            self._fh = None


@contextmanager
def scheduler_lock(lock_file: str | Path):
    lock = FileLock(lock_file)
    lock.acquire(blocking=False)
    try:
        yield lock
    finally:
        lock.release()


class PipelineScheduler:
    """
    APScheduler runner with:
    - cron trigger support
    - process-level file lock protection
    - in-process run mutex (avoid overlapping runs)
    """

    def __init__(
        self,
        job_func: Callable[[], object],
        cron_expr: str,
        timezone: str = "Asia/Shanghai",
        lock_file: str | Path = "./data/scheduler.lock",
        logger: Optional[object] = None,
        job_name: str = "content_pipeline_job",
    ) -> None:
        self.job_func = job_func
        self.cron_expr = cron_expr
        self.timezone = timezone
        self.lock_file = Path(lock_file)
        self.logger = logger
        self.job_name = job_name

        self._scheduler = BlockingScheduler(timezone=self.timezone)
        self._run_mutex = threading.Lock()
        self._process_lock: Optional[FileLock] = None
        self._started = False

        self._register_signal_handlers()
        atexit.register(self._cleanup)

    # ---------------------------
    # Public API
    # ---------------------------
    def start(self) -> None:
        """
        Start scheduler loop.
        """
        self._acquire_process_lock()

        trigger = self._build_cron_trigger(self.cron_expr)
        self._scheduler.add_job(
            func=self._safe_run_job,
            trigger=trigger,
            id=self.job_name,
            name=self.job_name,
            max_instances=1,
            coalesce=True,
            replace_existing=True,
            misfire_grace_time=300,
        )

        self._started = True
        self._log_info(
            "Scheduler started | cron='{}' timezone='{}' lock='{}'",
            self.cron_expr,
            self.timezone,
            str(self.lock_file),
        )
        self._scheduler.start()

    def run_once_now(self) -> object:
        """
        Execute the pipeline immediately once (still protected by in-process mutex).
        Useful for manual bootstrapping or debug mode.
        """
        return self._safe_run_job()

    def shutdown(self, wait: bool = True) -> None:
        if self._started and self._scheduler.running:
            self._log_info("Scheduler shutting down...")
            self._scheduler.shutdown(wait=wait)
        self._cleanup()

    # ---------------------------
    # Internal logic
    # ---------------------------
    def _safe_run_job(self):
        if not self._run_mutex.acquire(blocking=False):
            self._log_warning("Previous job run still active, skip this cycle.")
            return None

        started = datetime.now(timezone.utc)
        self._log_info("Job started at {}", started.isoformat())
        try:
            result = self.job_func()
            finished = datetime.now(timezone.utc)
            elapsed = (finished - started).total_seconds()
            self._log_info("Job finished in {:.2f}s", elapsed)
            return result
        except Exception as e:
            self._log_exception("Job execution failed: {}", e)
            return None
        finally:
            self._run_mutex.release()

    def _acquire_process_lock(self) -> None:
        if self._process_lock is not None:
            return
        lock = FileLock(self.lock_file)
        lock.acquire(blocking=False)
        self._process_lock = lock
        self._log_info("Process lock acquired: {}", str(self.lock_file))

    def _release_process_lock(self) -> None:
        if self._process_lock is None:
            return
        try:
            self._process_lock.release()
            self._log_info("Process lock released: {}", str(self.lock_file))
        finally:
            self._process_lock = None

    @staticmethod
    def _build_cron_trigger(cron_expr: str) -> CronTrigger:
        """
        Parse a standard 5-field cron expression:
            minute hour day month day_of_week
        Example:
            "0 8 * * *"
        """
        parts = [p.strip() for p in str(cron_expr).split() if p.strip()]
        if len(parts) != 5:
            raise ValueError(
                f"Invalid cron expression '{cron_expr}'. Expected 5 fields."
            )

        minute, hour, day, month, day_of_week = parts
        return CronTrigger(
            minute=minute,
            hour=hour,
            day=day,
            month=month,
            day_of_week=day_of_week,
        )

    def _register_signal_handlers(self) -> None:
        def _handler(signum, _frame):
            self._log_warning("Received signal {}, shutting down scheduler...", signum)
            self.shutdown(wait=False)

        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                signal.signal(sig, _handler)
            except Exception:
                # Some runtime contexts may not allow setting signal handlers.
                pass

    def _cleanup(self) -> None:
        self._release_process_lock()

    # ---------------------------
    # Logging helpers
    # ---------------------------
    def _log_info(self, msg: str, *args) -> None:
        if self.logger:
            try:
                self.logger.info(msg, *args)
                return
            except Exception:
                pass
        print(msg.format(*args))

    def _log_warning(self, msg: str, *args) -> None:
        if self.logger:
            try:
                self.logger.warning(msg, *args)
                return
            except Exception:
                pass
        print("[WARN] " + msg.format(*args))

    def _log_exception(self, msg: str, *args) -> None:
        if self.logger:
            try:
                self.logger.exception(msg, *args)
                return
            except Exception:
                pass
        print("[ERROR] " + msg.format(*args))
