"""
Application configuration loader and typed settings model.

This module centralizes environment variable parsing and validation.
It supports:
- Official X API source
- Unofficial X crawler fallback source
- WeChat publishing settings
- Scheduler settings
- Git automation settings
"""

from __future__ import annotations

from pathlib import Path
from typing import List, Literal, Optional

from dotenv import load_dotenv
from pydantic import BaseModel, Field, ValidationError, field_validator, model_validator


def _parse_bool(value: str | bool | None, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "on", "y"}


def _split_csv(value: str | List[str] | None) -> List[str]:
    if value is None:
        return []
    if isinstance(value, list):
        return [v.strip() for v in value if str(v).strip()]
    return [item.strip() for item in str(value).split(",") if item.strip()]


class WeChatSettings(BaseModel):
    app_id: str = Field(alias="WECHAT_APP_ID", default="")
    app_secret: str = Field(alias="WECHAT_APP_SECRET", default="")
    default_thumb_media_id: str = Field(
        alias="WECHAT_DEFAULT_THUMB_MEDIA_ID", default=""
    )
    default_cover_path: Path = Field(
        alias="WECHAT_DEFAULT_COVER_PATH", default=Path("./data/cover.jpg")
    )

    @field_validator("app_id", "app_secret")
    @classmethod
    def _strip_required(cls, v: str) -> str:
        return v.strip()


class RuntimeSettings(BaseModel):
    content_source: Literal["github", "x_official", "x_unofficial", "mix"] = Field(
        alias="CONTENT_SOURCE", default="x_official"
    )
    language: str = Field(alias="LANGUAGE", default="javascript")
    max_items: int = Field(alias="MAX_ITEMS", default=8)
    timezone: str = Field(alias="TIMEZONE", default="Asia/Shanghai")
    log_level: str = Field(alias="LOG_LEVEL", default="INFO")
    auto_publish: bool = Field(alias="AUTO_PUBLISH", default=True)

    @field_validator("max_items")
    @classmethod
    def _validate_max_items(cls, v: int) -> int:
        if v <= 0:
            raise ValueError("MAX_ITEMS must be > 0")
        return v


class SchedulerSettings(BaseModel):
    enable_scheduler: bool = Field(alias="ENABLE_SCHEDULER", default=True)
    schedule_cron: str = Field(alias="SCHEDULE_CRON", default="0 8 * * *")
    lock_file: Path = Field(
        alias="SCHEDULER_LOCK_FILE", default=Path("./data/scheduler.lock")
    )


class XOfficialSettings(BaseModel):
    bearer_token: str = Field(alias="X_BEARER_TOKEN", default="")
    users: List[str] = Field(
        alias="X_USERS", default_factory=lambda: ["OpenAI", "GoogleDeepMind", "vercel"]
    )
    include_replies: bool = Field(alias="X_INCLUDE_REPLIES", default=False)
    include_retweets: bool = Field(alias="X_INCLUDE_RETWEETS", default=False)
    mode: Literal["following", "curated"] = Field(
        alias="X_OFFICIAL_MODE", default="following"
    )
    max_tweets_per_user: int = Field(alias="X_MAX_TWEETS_PER_USER", default=20)

    @field_validator("users", mode="before")
    @classmethod
    def _parse_users(cls, v):
        return _split_csv(v)

    @field_validator("max_tweets_per_user")
    @classmethod
    def _validate_max_tweets(cls, v: int) -> int:
        if v <= 0:
            raise ValueError("X_MAX_TWEETS_PER_USER must be > 0")
        return v


class XUnofficialSettings(BaseModel):
    enabled_fallback: bool = Field(alias="ENABLE_X_UNOFFICIAL_FALLBACK", default=True)
    source_mode: Literal["following", "recommended", "mixed"] = Field(
        alias="X_UNOFFICIAL_SOURCE_MODE", default="following"
    )
    chrome_user_data_dir: str = Field(alias="CHROME_USER_DATA_DIR", default="")
    chrome_profile_dir: str = Field(alias="CHROME_PROFILE_DIR", default="Default")
    crawler_headless: bool = Field(alias="CRAWLER_HEADLESS", default=True)
    crawler_timeout_sec: int = Field(alias="CRAWLER_TIMEOUT_SEC", default=45)
    max_posts: int = Field(alias="X_UNOFFICIAL_MAX_POSTS", default=40)
    filter_keywords: List[str] = Field(alias="X_FILTER_KEYWORDS", default_factory=list)

    @field_validator("filter_keywords", mode="before")
    @classmethod
    def _parse_keywords(cls, v):
        return _split_csv(v)

    @field_validator("crawler_timeout_sec", "max_posts")
    @classmethod
    def _validate_positive(cls, v: int) -> int:
        if v <= 0:
            raise ValueError("crawler_timeout_sec and max_posts must be > 0")
        return v


class AISettings(BaseModel):
    enable_rewrite: bool = Field(alias="ENABLE_AI_REWRITE", default=False)
    openai_api_key: str = Field(alias="OPENAI_API_KEY", default="")
    openai_base_url: str = Field(alias="OPENAI_BASE_URL", default="")
    openai_model: str = Field(alias="OPENAI_MODEL", default="gpt-4o-mini")
    article_language: str = Field(alias="ARTICLE_LANGUAGE", default="zh-CN")
    article_tone: str = Field(alias="ARTICLE_TONE", default="professional")
    article_title_prefix: str = Field(
        alias="ARTICLE_TITLE_PREFIX", default="今日技术情报"
    )


class StateSettings(BaseModel):
    state_dir: Path = Field(alias="STATE_DIR", default=Path("./data"))
    posted_state_file: Path = Field(
        alias="POSTED_STATE_FILE", default=Path("./data/posted_ids.json")
    )
    raw_cache_file: Path = Field(
        alias="RAW_CACHE_FILE", default=Path("./data/raw_cache.json")
    )
    max_posted_ids: int = Field(alias="MAX_POSTED_IDS", default=5000)

    @field_validator("max_posted_ids")
    @classmethod
    def _validate_max_posted_ids(cls, v: int) -> int:
        if v <= 0:
            raise ValueError("MAX_POSTED_IDS must be > 0")
        return v


class GitSettings(BaseModel):
    enable_autocommit: bool = Field(alias="ENABLE_GIT_AUTOCOMMIT", default=True)
    branch: str = Field(alias="GIT_BRANCH", default="main")
    commit_message: str = Field(
        alias="GIT_COMMIT_MESSAGE",
        default="chore: auto update content pipeline artifacts",
    )
    enable_push: bool = Field(alias="ENABLE_GIT_PUSH", default=False)
    remote: str = Field(alias="GIT_REMOTE", default="origin")


class NotifySettings(BaseModel):
    enable_notify: bool = Field(alias="ENABLE_NOTIFY", default=False)
    webhook_url: str = Field(alias="NOTIFY_WEBHOOK_URL", default="")
    notify_on_success: bool = Field(alias="NOTIFY_ON_SUCCESS", default=True)
    notify_on_failure: bool = Field(alias="NOTIFY_ON_FAILURE", default=True)


class Settings(BaseModel):
    wechat: WeChatSettings
    runtime: RuntimeSettings
    scheduler: SchedulerSettings
    x_official: XOfficialSettings
    x_unofficial: XUnofficialSettings
    ai: AISettings
    state: StateSettings
    git: GitSettings
    notify: NotifySettings

    @model_validator(mode="after")
    def validate_cross_fields(self) -> "Settings":
        source = self.runtime.content_source

        if source in {"x_official", "mix"} and not self.x_official.bearer_token.strip():
            raise ValueError(
                "X_BEARER_TOKEN is required when CONTENT_SOURCE is x_official or mix"
            )

        if (
            source == "x_unofficial"
            and not self.x_unofficial.chrome_user_data_dir.strip()
        ):
            raise ValueError(
                "CHROME_USER_DATA_DIR is required when CONTENT_SOURCE is x_unofficial"
            )

        if self.runtime.auto_publish and (
            not self.wechat.app_id or not self.wechat.app_secret
        ):
            raise ValueError(
                "WECHAT_APP_ID and WECHAT_APP_SECRET are required when AUTO_PUBLISH=true"
            )

        return self


def _normalize_env(raw_env: dict[str, str]) -> dict:
    """
    Convert raw environment strings to strongly typed values expected by pydantic models.
    """
    env = dict(raw_env)

    bool_keys = [
        "AUTO_PUBLISH",
        "ENABLE_SCHEDULER",
        "X_INCLUDE_REPLIES",
        "X_INCLUDE_RETWEETS",
        "ENABLE_X_UNOFFICIAL_FALLBACK",
        "CRAWLER_HEADLESS",
        "ENABLE_AI_REWRITE",
        "ENABLE_GIT_AUTOCOMMIT",
        "ENABLE_GIT_PUSH",
        "ENABLE_NOTIFY",
        "NOTIFY_ON_SUCCESS",
        "NOTIFY_ON_FAILURE",
    ]
    int_keys = [
        "MAX_ITEMS",
        "X_MAX_TWEETS_PER_USER",
        "CRAWLER_TIMEOUT_SEC",
        "X_UNOFFICIAL_MAX_POSTS",
        "MAX_POSTED_IDS",
    ]

    for key in bool_keys:
        if key in env:
            env[key] = _parse_bool(env[key])

    for key in int_keys:
        if key in env and str(env[key]).strip() != "":
            env[key] = int(str(env[key]).strip())

    return env


def load_settings(env_file: Optional[str | Path] = ".env") -> Settings:
    """
    Load settings from environment and optional .env file.

    Usage:
        from app.config import load_settings
        settings = load_settings()
    """
    if env_file:
        load_dotenv(dotenv_path=env_file, override=False)

    import os

    raw_env = {k: v for k, v in os.environ.items()}
    env = _normalize_env(raw_env)

    try:
        settings = Settings(
            wechat=WeChatSettings(**env),
            runtime=RuntimeSettings(**env),
            scheduler=SchedulerSettings(**env),
            x_official=XOfficialSettings(**env),
            x_unofficial=XUnofficialSettings(**env),
            ai=AISettings(**env),
            state=StateSettings(**env),
            git=GitSettings(**env),
            notify=NotifySettings(**env),
        )
    except ValidationError as e:
        raise RuntimeError(f"Configuration validation failed:\n{e}") from e
    except ValueError as e:
        raise RuntimeError(f"Configuration validation failed: {e}") from e

    # Ensure state directories exist
    settings.state.state_dir.mkdir(parents=True, exist_ok=True)
    settings.scheduler.lock_file.parent.mkdir(parents=True, exist_ok=True)
    settings.wechat.default_cover_path.parent.mkdir(parents=True, exist_ok=True)

    return settings
