from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field, HttpUrl, field_validator


class SourceType(str, Enum):
    GITHUB = "github"
    X_OFFICIAL = "x_official"
    X_UNOFFICIAL = "x_unofficial"
    MIX = "mix"


class Author(BaseModel):
    username: str = Field(..., description="Unique username/handle, e.g. @openai")
    display_name: Optional[str] = Field(
        default=None, description="Human-friendly display name"
    )
    profile_url: Optional[HttpUrl] = Field(
        default=None, description="Author profile URL"
    )
    avatar_url: Optional[HttpUrl] = Field(default=None, description="Author avatar URL")


class Metrics(BaseModel):
    likes: int = 0
    comments: int = 0
    reposts: int = 0
    bookmarks: int = 0
    views: Optional[int] = None
    stars: Optional[int] = None  # For GitHub items
    forks: Optional[int] = None  # For GitHub items

    @field_validator(
        "likes", "comments", "reposts", "bookmarks", "stars", "forks", mode="before"
    )
    @classmethod
    def non_negative_int(cls, v: Any) -> int:
        if v is None:
            return 0
        iv = int(v)
        return max(iv, 0)


class ContentItem(BaseModel):
    """
    Normalized content model used across all sources (GitHub/X official/X unofficial).
    """

    id: str = Field(
        ..., description="Stable unique id for dedup, e.g. x:tweet_id or gh:owner/repo"
    )
    source: SourceType
    title: str = Field(..., min_length=1, max_length=300)
    summary: str = Field(default="", max_length=5000)
    url: HttpUrl
    author: Author
    metrics: Metrics = Field(default_factory=Metrics)
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    language: Optional[str] = None
    tags: List[str] = Field(default_factory=list)
    raw: Dict[str, Any] = Field(
        default_factory=dict, description="Original source payload (sanitized)"
    )
    score: float = Field(
        default=0.0, description="Ranking score for sorting in pipeline"
    )

    @field_validator("title", "summary", mode="before")
    @classmethod
    def normalize_text(cls, v: Any) -> str:
        if v is None:
            return ""
        text = str(v).replace("\r\n", "\n").replace("\r", "\n").strip()
        return text

    @field_validator("tags", mode="before")
    @classmethod
    def normalize_tags(cls, v: Any) -> List[str]:
        if v is None:
            return []
        if isinstance(v, str):
            v = [x.strip() for x in v.split(",") if x.strip()]
        if not isinstance(v, list):
            return []
        cleaned = []
        for item in v:
            s = str(item).strip().lower()
            if s and s not in cleaned:
                cleaned.append(s)
        return cleaned

    def to_digest_line(self) -> str:
        """Compact line for logs/notifications."""
        metric = (
            f"⭐{self.metrics.stars}"
            if self.source == SourceType.GITHUB and self.metrics.stars is not None
            else f"👍{self.metrics.likes} 🔁{self.metrics.reposts}"
        )
        return f"[{self.source.value}] {self.title} | {metric} | {self.url}"


class FetchResult(BaseModel):
    source: SourceType
    items: List[ContentItem] = Field(default_factory=list)
    fetched_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    errors: List[str] = Field(default_factory=list)

    @property
    def ok(self) -> bool:
        return len(self.items) > 0 and len(self.errors) == 0


class ArticleDraft(BaseModel):
    title: str
    author: str = "自动化内容助手"
    digest: str = ""
    content_html: str
    thumb_media_id: Optional[str] = None
    need_open_comment: int = 1

    @field_validator("need_open_comment", mode="before")
    @classmethod
    def comment_flag(cls, v: Any) -> int:
        iv = int(v) if v is not None else 1
        return 1 if iv else 0


class PublishResult(BaseModel):
    success: bool = False
    media_id: Optional[str] = None
    request_id: Optional[str] = None
    error_message: Optional[str] = None
    published_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class PipelineRunRecord(BaseModel):
    run_id: str
    started_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    finished_at: Optional[datetime] = None
    source_mode: SourceType = SourceType.MIX
    fetched_count: int = 0
    selected_count: int = 0
    published: bool = False
    publish_media_id: Optional[str] = None
    errors: List[str] = Field(default_factory=list)
