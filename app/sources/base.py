from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional

from app.models import ContentItem, FetchResult, SourceType


@dataclass(frozen=True)
class SourceMeta:
    """
    Lightweight metadata describing a source collector.
    """

    name: str
    source_type: SourceType
    version: str = "1.0.0"
    description: str = ""


class BaseSource(ABC):
    """
    Abstract base interface for all content collectors.

    Subclasses should:
    1. Implement `fetch()` and return a `FetchResult`.
    2. Normalize raw data into `ContentItem` instances.
    3. Keep source-specific API/crawler details encapsulated.
    """

    def __init__(self, meta: SourceMeta, settings: Any, logger: Any) -> None:
        self.meta = meta
        self.settings = settings
        self.logger = logger

    @property
    def source_type(self) -> SourceType:
        return self.meta.source_type

    @abstractmethod
    def fetch(self) -> FetchResult:
        """
        Collect and normalize items from upstream source.
        """
        raise NotImplementedError

    def build_result(
        self,
        items: Optional[List[ContentItem]] = None,
        errors: Optional[List[str]] = None,
        fetched_at: Optional[datetime] = None,
    ) -> FetchResult:
        """
        Helper to create a standard `FetchResult`.
        """
        return FetchResult(
            source=self.source_type,
            items=items or [],
            fetched_at=fetched_at or datetime.now(timezone.utc),
            errors=errors or [],
        )

    def normalize_items(self, items: Iterable[ContentItem]) -> List[ContentItem]:
        """
        Common post-processing hook:
        - drop invalid/empty titles
        - deduplicate by id
        - sort by score desc then created_at desc
        """
        seen = set()
        normalized: List[ContentItem] = []

        for item in items:
            if not item.title or not item.id:
                continue
            if item.id in seen:
                continue
            seen.add(item.id)
            normalized.append(item)

        normalized.sort(
            key=lambda x: (float(x.score or 0), x.created_at.timestamp()), reverse=True
        )
        return normalized

    def healthcheck(self) -> Dict[str, Any]:
        """
        Optional lightweight status probe for source readiness.
        """
        return {
            "name": self.meta.name,
            "source": self.meta.source_type.value,
            "version": self.meta.version,
            "ready": True,
        }

    def __repr__(self) -> str:
        return (
            f"{self.__class__.__name__}("
            f"name={self.meta.name!r}, source_type={self.meta.source_type.value!r})"
        )
