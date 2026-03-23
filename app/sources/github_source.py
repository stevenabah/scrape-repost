from __future__ import annotations

from datetime import datetime, timezone
from typing import Dict, List, Optional

import requests
from loguru import logger
from tenacity import (
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

from app.models import Author, ContentItem, FetchResult, Metrics, SourceType


class GitHubSourceError(RuntimeError):
    """Raised when GitHub source fetching/parsing fails."""


class GitHubSource:
    """
    GitHub content source collector.

    This source uses GitHub Search API to retrieve trending/high-star repositories
    and normalizes them into `ContentItem` objects for the pipeline.
    """

    def __init__(
        self,
        github_token: str = "",
        language: str = "javascript",
        per_page: int = 20,
        timeout_sec: int = 20,
    ) -> None:
        self.github_token = github_token.strip()
        self.language = (language or "").strip()
        self.per_page = max(1, min(per_page, 100))
        self.timeout_sec = timeout_sec

        self.base_url = "https://api.github.com"
        self.session = requests.Session()
        self.session.headers.update(self._build_headers())

    def _build_headers(self) -> Dict[str, str]:
        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "github-trending-wechat-python/1.0",
        }
        if self.github_token:
            headers["Authorization"] = f"Bearer {self.github_token}"
        return headers

    def _build_query(self) -> str:
        if self.language:
            # Pull high-star repos for a specific language
            return f"language:{self.language} stars:>1000"
        # Fallback broad query
        return "stars:>5000"

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=1, max=8),
        retry=retry_if_exception_type((requests.RequestException, GitHubSourceError)),
        reraise=True,
    )
    def _request_repositories(self) -> dict:
        url = f"{self.base_url}/search/repositories"
        params = {
            "q": self._build_query(),
            "sort": "stars",
            "order": "desc",
            "per_page": self.per_page,
            "page": 1,
        }

        logger.info(f"[GitHub] Fetching repositories with query: {params['q']}")
        resp = self.session.get(url, params=params, timeout=self.timeout_sec)

        # Raise on transport/http error (4xx/5xx)
        resp.raise_for_status()

        payload = resp.json()
        if "items" not in payload or not isinstance(payload["items"], list):
            raise GitHubSourceError(
                "Unexpected GitHub response format: missing `items`."
            )

        return payload

    @staticmethod
    def _safe_int(v: Optional[int], default: int = 0) -> int:
        try:
            return int(v) if v is not None else default
        except (TypeError, ValueError):
            return default

    @staticmethod
    def _parse_datetime(value: Optional[str]) -> datetime:
        if not value:
            return datetime.now(timezone.utc)
        try:
            # Example: "2024-06-20T08:22:13Z"
            return datetime.fromisoformat(value.replace("Z", "+00:00"))
        except Exception:
            return datetime.now(timezone.utc)

    def _normalize_repo(self, repo: dict) -> ContentItem:
        owner = repo.get("owner") or {}
        full_name = repo.get("full_name") or ""
        html_url = repo.get("html_url") or "https://github.com"
        language = repo.get("language") or ""

        title = full_name or (repo.get("name") or "Unknown Repository")
        summary = repo.get("description") or "暂无描述"

        stars = self._safe_int(repo.get("stargazers_count"))
        forks = self._safe_int(repo.get("forks_count"))
        watchers = self._safe_int(repo.get("watchers_count"))

        content_id = (
            f"gh:{full_name.lower()}"
            if full_name
            else f"gh:{repo.get('id', 'unknown')}"
        )

        return ContentItem(
            id=content_id,
            source=SourceType.GITHUB,
            title=title,
            summary=summary,
            url=html_url,
            author=Author(
                username=(owner.get("login") or "unknown"),
                display_name=owner.get("login"),
                profile_url=owner.get("html_url"),
                avatar_url=owner.get("avatar_url"),
            ),
            metrics=Metrics(
                stars=stars,
                forks=forks,
                likes=watchers,  # mapped as a weak proxy for engagement
                comments=0,
                reposts=0,
                bookmarks=0,
            ),
            created_at=self._parse_datetime(
                repo.get("updated_at") or repo.get("pushed_at")
            ),
            language=language,
            tags=[language.lower()] if language else [],
            raw={
                "id": repo.get("id"),
                "name": repo.get("name"),
                "full_name": full_name,
                "html_url": html_url,
                "description": repo.get("description"),
                "stargazers_count": stars,
                "forks_count": forks,
                "watchers_count": watchers,
                "open_issues_count": self._safe_int(repo.get("open_issues_count")),
                "updated_at": repo.get("updated_at"),
                "pushed_at": repo.get("pushed_at"),
                "license": (repo.get("license") or {}).get("spdx_id")
                if isinstance(repo.get("license"), dict)
                else None,
                "topics": repo.get("topics")
                if isinstance(repo.get("topics"), list)
                else [],
            },
            score=float(stars) + 0.3 * float(forks) + 0.1 * float(watchers),
        )

    def fetch(self, max_items: int = 8) -> FetchResult:
        """
        Fetch and normalize GitHub repositories.

        Args:
            max_items: maximum number of normalized items returned.

        Returns:
            FetchResult with normalized GitHub content items.
        """
        max_items = max(1, max_items)
        result = FetchResult(source=SourceType.GITHUB, items=[], errors=[])

        try:
            payload = self._request_repositories()
            repos = payload.get("items", [])[: max(max_items, self.per_page)]

            normalized: List[ContentItem] = []
            for repo in repos:
                try:
                    item = self._normalize_repo(repo)
                    normalized.append(item)
                except Exception as e:
                    logger.warning(f"[GitHub] Skip invalid repo item: {e}")

            # Rank then cut
            normalized.sort(key=lambda x: x.score, reverse=True)
            result.items = normalized[:max_items]

            logger.info(
                f"[GitHub] Fetched {len(result.items)} items "
                f"(requested={max_items}, raw={len(repos)})."
            )
            return result

        except requests.HTTPError as e:
            status = e.response.status_code if e.response is not None else "unknown"
            body = e.response.text[:500] if e.response is not None else str(e)
            msg = f"[GitHub] HTTP error ({status}): {body}"
            logger.error(msg)
            result.errors.append(msg)
            return result
        except Exception as e:
            msg = f"[GitHub] Fetch failed: {e}"
            logger.exception(msg)
            result.errors.append(msg)
            return result
