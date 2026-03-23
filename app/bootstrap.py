from __future__ import annotations

from pathlib import Path
from typing import Optional

from app.config import load_settings
from app.logger import setup_logger
from app.pipeline import ContentPipeline, PipelineContext
from app.services.git_service import GitService
from app.services.state_store import StateStore
from app.services.wechat_publisher import WeChatPublisher
from app.sources.github_source import GitHubSource
from app.sources.x_official_source import XOfficialSource
from app.sources.x_unofficial_impl import XUnofficialImpl


def create_state_store(settings) -> StateStore:
    """
    Build persistent state store used for dedup/cache/run history.
    """
    state_dir = Path(settings.state.state_dir)
    run_history_file = state_dir / "run_history.json"

    return StateStore(
        posted_state_file=settings.state.posted_state_file,
        run_history_file=run_history_file,
        raw_cache_file=settings.state.raw_cache_file,
        max_posted_ids=settings.state.max_posted_ids,
    )


def create_github_source(settings):
    """
    Build GitHub source collector.
    """
    import os

    github_token = os.getenv("GITHUB_TOKEN", "").strip()
    return GitHubSource(
        github_token=github_token,
        language=settings.runtime.language,
        per_page=max(settings.runtime.max_items * 2, 20),
        timeout_sec=20,
    )


def create_x_official_source(settings, logger):
    """
    Build official X API source collector.
    """
    return XOfficialSource(settings=settings, logger=logger)


def create_x_unofficial_source(settings, logger):
    """
    Build unofficial X crawler source collector (Playwright + local Chrome profile).
    """
    return XUnofficialImpl(settings=settings, logger_=logger)


def create_wechat_publisher(settings):
    """
    Build WeChat publisher service.
    """
    return WeChatPublisher(
        app_id=settings.wechat.app_id,
        app_secret=settings.wechat.app_secret,
        timeout_sec=30,
    )


def create_git_service(settings, repo_dir: str | Path = ".") -> GitService:
    """
    Build Git automation service for commit/push.
    """
    return GitService(
        repo_dir=repo_dir,
        branch=settings.git.branch,
        default_commit_message=settings.git.commit_message,
        enable_push=settings.git.enable_push,
        remote=settings.git.remote,
    )


def create_pipeline_context(
    env_file: Optional[str | Path] = ".env",
    repo_dir: str | Path = ".",
) -> PipelineContext:
    """
    Build and wire the full PipelineContext (settings + logger + sources + services).

    This is the central factory for application bootstrap.
    """
    settings = load_settings(env_file=env_file)

    # logging first, so all downstream initialization can log consistently
    setup_logger(log_level=settings.runtime.log_level)
    from loguru import logger

    logger.info("Bootstrapping application context...")
    logger.info(
        "Config loaded | source={} auto_publish={} scheduler={}",
        settings.runtime.content_source,
        settings.runtime.auto_publish,
        settings.scheduler.enable_scheduler,
    )

    # core state
    state_store = create_state_store(settings)

    # source collectors (created lazily by mode, but wired here for simplicity)
    github_source = None
    x_official_source = None
    x_unofficial_source = None

    content_source = str(settings.runtime.content_source).strip().lower()

    # github
    if content_source in {"github", "mix"}:
        try:
            github_source = create_github_source(settings)
            logger.info("GitHub source initialized.")
        except Exception as e:
            logger.warning("GitHub source init failed: {}", e)

    # x official
    if content_source in {"x_official", "mix"}:
        try:
            x_official_source = create_x_official_source(settings, logger)
            logger.info("X official source initialized.")
        except Exception as e:
            logger.warning("X official source init failed: {}", e)

    # x unofficial (required for x_unofficial mode, optional fallback for x_official/mix)
    if content_source == "x_unofficial" or bool(settings.x_unofficial.enabled_fallback):
        try:
            x_unofficial_source = create_x_unofficial_source(settings, logger)
            logger.info("X unofficial source initialized.")
        except Exception as e:
            logger.warning("X unofficial source init failed: {}", e)
            if content_source == "x_unofficial":
                raise RuntimeError(
                    "CONTENT_SOURCE=x_unofficial but unofficial source initialization failed."
                ) from e

    # publisher (optional when AUTO_PUBLISH=false)
    wechat_publisher = None
    if bool(settings.runtime.auto_publish):
        try:
            wechat_publisher = create_wechat_publisher(settings)
            logger.info("WeChat publisher initialized.")
        except Exception as e:
            raise RuntimeError(
                "AUTO_PUBLISH=true but WeChat publisher initialization failed."
            ) from e
    else:
        logger.info("AUTO_PUBLISH=false, WeChat publisher not required.")

    # git service (optional behavior in pipeline)
    git_service = None
    try:
        git_service = create_git_service(settings, repo_dir=repo_dir)
        logger.info("Git service initialized.")
    except Exception as e:
        logger.warning("Git service init failed: {}", e)

    return PipelineContext(
        settings=settings,
        logger=logger,
        state_store=state_store,
        github_source=github_source,
        x_official_source=x_official_source,
        x_unofficial_source=x_unofficial_source,
        wechat_publisher=wechat_publisher,
        git_service=git_service,
    )


def create_pipeline(
    env_file: Optional[str | Path] = ".env",
    repo_dir: str | Path = ".",
) -> ContentPipeline:
    """
    Factory for a fully wired `ContentPipeline`.
    """
    ctx = create_pipeline_context(env_file=env_file, repo_dir=repo_dir)
    return ContentPipeline(ctx)


__all__ = [
    "create_state_store",
    "create_github_source",
    "create_x_official_source",
    "create_x_unofficial_source",
    "create_wechat_publisher",
    "create_git_service",
    "create_pipeline_context",
    "create_pipeline",
]
