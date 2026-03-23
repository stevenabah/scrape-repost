from __future__ import annotations

import os
import signal
import sys
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Optional

from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.cron import CronTrigger
from loguru import logger

from app.config import load_settings
from app.logger import setup_logger
from app.pipeline import ContentPipeline, PipelineContext
from app.services.git_service import GitService
from app.services.state_store import StateStore
from app.services.wechat_publisher import WeChatPublisher
from app.sources.github_source import GitHubSource
from app.sources.x_official_source import XOfficialSource
from app.sources.x_unofficial_impl import XUnofficialImpl


class SingleInstanceLock:
    """
    File-based lock to prevent duplicate scheduler instances.
    """

    def __init__(self, lock_path: Path):
        self.lock_path = lock_path
        self._fd: Optional[int] = None

    def acquire(self) -> bool:
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
        try:
            self._fd = os.open(str(self.lock_path), flags)
            os.write(
                self._fd, f"{os.getpid()} {datetime.now().isoformat()}".encode("utf-8")
            )
            return True
        except FileExistsError:
            return False

    def release(self) -> None:
        try:
            if self._fd is not None:
                os.close(self._fd)
                self._fd = None
            if self.lock_path.exists():
                self.lock_path.unlink(missing_ok=True)
        except Exception:
            # best effort cleanup
            pass


@contextmanager
def process_lock(lock_path: Path):
    lock = SingleInstanceLock(lock_path)
    if not lock.acquire():
        logger.error("Another scheduler/process is already running. lock={}", lock_path)
        yield False
        return
    try:
        yield True
    finally:
        lock.release()


def build_pipeline():
    settings = load_settings(".env")
    setup_logger(log_level=settings.runtime.log_level)

    # Core services
    state_store = StateStore(
        posted_state_file=settings.state.posted_state_file,
        raw_cache_file=settings.state.raw_cache_file,
        run_history_file=Path(settings.state.state_dir) / "run_history.json",
        max_posted_ids=settings.state.max_posted_ids,
    )

    git_service = GitService(
        repo_dir=".",
        branch=settings.git.branch,
        default_commit_message=settings.git.commit_message,
        enable_push=settings.git.enable_push,
        remote=settings.git.remote,
    )

    # Sources (instantiate lazily where possible)
    github_source = GitHubSource(
        github_token=os.getenv("GITHUB_TOKEN", "").strip(),
        language=settings.runtime.language,
        per_page=max(10, settings.runtime.max_items * 3),
    )

    x_official_source = None
    if (
        settings.runtime.content_source in {"x_official", "mix"}
        or settings.x_unofficial.enabled_fallback
    ):
        try:
            x_official_source = XOfficialSource(settings=settings, logger=logger)
        except Exception as e:
            logger.warning("X official source unavailable: {}", e)

    x_unofficial_source = None
    if (
        settings.runtime.content_source in {"x_unofficial", "mix"}
        or settings.x_unofficial.enabled_fallback
    ):
        try:
            x_unofficial_source = XUnofficialImpl(settings=settings, logger_=logger)
        except Exception as e:
            logger.warning("X unofficial source unavailable: {}", e)

    wechat_publisher = None
    if settings.runtime.auto_publish:
        wechat_publisher = WeChatPublisher(
            app_id=settings.wechat.app_id,
            app_secret=settings.wechat.app_secret,
        )

    ctx = PipelineContext(
        settings=settings,
        logger=logger,
        state_store=state_store,
        github_source=github_source,
        x_official_source=x_official_source,
        x_unofficial_source=x_unofficial_source,
        wechat_publisher=wechat_publisher,
        git_service=git_service,
    )
    return settings, ContentPipeline(ctx)


def run_once(pipeline: ContentPipeline) -> int:
    record = pipeline.run_once()
    if record.errors:
        logger.error("Run finished with errors: {}", record.errors)
        return 1
    logger.info("Run finished successfully.")
    return 0


def _parse_cron(expr: str) -> CronTrigger:
    """
    Accepts 5-field cron: minute hour day month day_of_week
    Example: '0 8 * * *'
    """
    parts = [p.strip() for p in expr.split() if p.strip()]
    if len(parts) != 5:
        raise ValueError(f"Invalid SCHEDULE_CRON '{expr}', expected 5 fields.")
    minute, hour, day, month, day_of_week = parts
    return CronTrigger(
        minute=minute,
        hour=hour,
        day=day,
        month=month,
        day_of_week=day_of_week,
    )


def run_scheduler(settings, pipeline: ContentPipeline) -> int:
    trigger = _parse_cron(settings.scheduler.schedule_cron)
    lock_file = Path(settings.scheduler.lock_file)

    scheduler = BlockingScheduler(timezone=settings.runtime.timezone)

    def job():
        logger.info("Scheduled job triggered.")
        pipeline.run_once()

    scheduler.add_job(
        job,
        trigger=trigger,
        id="content_pipeline_job",
        max_instances=1,
        coalesce=True,
        misfire_grace_time=300,
        replace_existing=True,
    )

    stop_flag = {"stop": False}

    def _handle_stop(signum, frame):
        stop_flag["stop"] = True
        logger.warning("Received signal {}, shutting down scheduler...", signum)
        try:
            scheduler.shutdown(wait=False)
        except Exception:
            pass

    signal.signal(signal.SIGINT, _handle_stop)
    signal.signal(signal.SIGTERM, _handle_stop)

    with process_lock(lock_file) as acquired:
        if not acquired:
            return 2

        logger.info(
            "Scheduler started. cron='{}' timezone='{}'",
            settings.scheduler.schedule_cron,
            settings.runtime.timezone,
        )
        logger.info("Press Ctrl+C to stop.")
        try:
            scheduler.start()
        except (KeyboardInterrupt, SystemExit):
            logger.info("Scheduler stopped by user/system.")
        except Exception as e:
            logger.exception("Scheduler crashed: {}", e)
            return 1

    # give a tiny buffer for logs flush
    time.sleep(0.1)
    return 0 if not stop_flag["stop"] else 0


def main() -> int:
    """
    Entry point:
    - ENABLE_SCHEDULER=true  -> run cron scheduler
    - ENABLE_SCHEDULER=false -> run once and exit
    """
    try:
        settings, pipeline = build_pipeline()
    except Exception as e:
        print(f"[FATAL] Initialization failed: {e}", file=sys.stderr)
        return 1

    logger.info("Content source mode: {}", settings.runtime.content_source)
    logger.info("Auto publish: {}", settings.runtime.auto_publish)
    logger.info("Scheduler enabled: {}", settings.scheduler.enable_scheduler)

    if settings.scheduler.enable_scheduler:
        return run_scheduler(settings, pipeline)
    return run_once(pipeline)


if __name__ == "__main__":
    raise SystemExit(main())
