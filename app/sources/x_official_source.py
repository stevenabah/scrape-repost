from __future__ import annotations

from datetime import datetime, timezone
from typing import Dict, List, Optional

import tweepy
from tenacity import retry, stop_after_attempt, wait_exponential

from app.models import Author, ContentItem, FetchResult, Metrics, SourceType


class XOfficialSource:
    """
    Official X (Twitter) API source implemented with Tweepy.

    This class is intentionally standalone and does not depend on a shared
    abstract base class, so initialization is explicit and robust.
    """

    source_type = SourceType.X_OFFICIAL

    def __init__(self, settings, logger) -> None:
        self.settings = settings
        self.logger = logger
        self._cfg = settings.x_official
        self._runtime_cfg = settings.runtime
        self._client = self._build_client()
        self._user_cache: Dict[str, tweepy.User] = {}

    def _build_client(self) -> tweepy.Client:
        if not self._cfg.bearer_token:
            raise ValueError("X_BEARER_TOKEN is required for XOfficialSource")
        return tweepy.Client(
            bearer_token=self._cfg.bearer_token,
            wait_on_rate_limit=True,
        )

    @retry(
        wait=wait_exponential(multiplier=1, min=1, max=10), stop=stop_after_attempt(3)
    )
    def _get_user(self, username: str) -> Optional[tweepy.User]:
        if username in self._user_cache:
            return self._user_cache[username]

        resp = self._client.get_user(
            username=username,
            user_fields=[
                "id",
                "name",
                "username",
                "profile_image_url",
                "public_metrics",
            ],
        )
        if not resp or not resp.data:
            return None
        self._user_cache[username] = resp.data
        return resp.data

    @retry(
        wait=wait_exponential(multiplier=1, min=1, max=10), stop=stop_after_attempt(3)
    )
    def _get_user_tweets(self, user_id: str, max_results: int):
        tweet_fields = [
            "id",
            "text",
            "created_at",
            "public_metrics",
            "lang",
            "conversation_id",
            "referenced_tweets",
            "entities",
            "author_id",
        ]

        return self._client.get_users_tweets(
            id=user_id,
            max_results=max(5, min(max_results, 100)),
            tweet_fields=tweet_fields,
            exclude=None,  # we handle filtering ourselves for transparency
        )

    def fetch(self) -> FetchResult:
        users = [u.strip().lstrip("@") for u in (self._cfg.users or []) if u.strip()]
        max_per_user = int(self._cfg.max_tweets_per_user)
        include_replies = bool(self._cfg.include_replies)
        include_retweets = bool(self._cfg.include_retweets)

        keywords = [
            k.lower().strip()
            for k in getattr(self.settings.x_unofficial, "filter_keywords", [])
            if k.strip()
        ]

        result = FetchResult(source=self.source_type, items=[], errors=[])

        if not users:
            result.errors.append("X_USERS is empty")
            return result

        for username in users:
            try:
                user = self._get_user(username)
                if not user:
                    msg = f"user not found: @{username}"
                    self.logger.warning(msg)
                    result.errors.append(msg)
                    continue

                timeline = self._get_user_tweets(str(user.id), max_results=max_per_user)
                tweets = timeline.data or []

                for t in tweets:
                    if not include_replies and self._is_reply(t):
                        continue
                    if not include_retweets and self._is_retweet(t):
                        continue

                    text = self._normalize_text(t.text)
                    if not text:
                        continue

                    if keywords and not self._contains_keywords(text, keywords):
                        continue

                    item = self._to_item(user=user, tweet=t, text=text)
                    if item:
                        result.items.append(item)

            except Exception as e:
                err = f"fetch failed for @{username}: {e}"
                self.logger.exception(err)
                result.errors.append(err)

        result.items.sort(key=lambda x: (x.score, x.created_at), reverse=True)
        return result

    def _to_item(self, user: tweepy.User, tweet, text: str) -> Optional[ContentItem]:
        metrics_raw = getattr(tweet, "public_metrics", {}) or {}

        likes = int(metrics_raw.get("like_count", 0))
        reposts = int(metrics_raw.get("retweet_count", 0))
        comments = int(metrics_raw.get("reply_count", 0))
        quotes = int(metrics_raw.get("quote_count", 0))
        views = metrics_raw.get("impression_count", None)

        created_at = getattr(tweet, "created_at", None) or datetime.now(timezone.utc)
        if created_at.tzinfo is None:
            created_at = created_at.replace(tzinfo=timezone.utc)

        username = getattr(user, "username", "") or "unknown"
        name = getattr(user, "name", None)
        avatar = getattr(user, "profile_image_url", None)

        title = self._build_title(text)
        summary = text
        url = f"https://x.com/{username}/status/{tweet.id}"

        score = self._score(
            likes=likes,
            reposts=reposts,
            comments=comments,
            quotes=quotes,
            created_at=created_at,
        )

        return ContentItem(
            id=f"x:{tweet.id}",
            source=SourceType.X_OFFICIAL,
            title=title,
            summary=summary,
            url=url,
            author=Author(
                username=f"@{username}",
                display_name=name,
                profile_url=f"https://x.com/{username}",
                avatar_url=avatar,
            ),
            metrics=Metrics(
                likes=likes,
                reposts=reposts,
                comments=comments,
                bookmarks=0,
                views=views,
            ),
            created_at=created_at,
            language=getattr(tweet, "lang", None),
            tags=self._extract_tags(tweet),
            raw={
                "tweet_id": str(tweet.id),
                "conversation_id": str(getattr(tweet, "conversation_id", "")),
                "public_metrics": metrics_raw,
            },
            score=score,
        )

    @staticmethod
    def _normalize_text(text: str) -> str:
        if not text:
            return ""
        return " ".join(text.replace("\n", " ").strip().split())

    @staticmethod
    def _build_title(text: str, max_len: int = 80) -> str:
        if len(text) <= max_len:
            return text
        return text[: max_len - 1].rstrip() + "…"

    @staticmethod
    def _contains_keywords(text: str, keywords: List[str]) -> bool:
        lowered = text.lower()
        return any(k in lowered for k in keywords)

    @staticmethod
    def _is_reply(tweet) -> bool:
        refs = getattr(tweet, "referenced_tweets", None) or []
        return any(getattr(ref, "type", "") == "replied_to" for ref in refs)

    @staticmethod
    def _is_retweet(tweet) -> bool:
        refs = getattr(tweet, "referenced_tweets", None) or []
        return any(getattr(ref, "type", "") == "retweeted" for ref in refs)

    @staticmethod
    def _extract_tags(tweet) -> List[str]:
        tags: List[str] = []
        entities = getattr(tweet, "entities", None) or {}

        hashtags = entities.get("hashtags", []) if isinstance(entities, dict) else []
        for h in hashtags:
            tag = (h.get("tag") or "").strip().lower()
            if tag and tag not in tags:
                tags.append(tag)
        return tags

    @staticmethod
    def _score(
        likes: int,
        reposts: int,
        comments: int,
        quotes: int,
        created_at: datetime,
    ) -> float:
        """
        Simple ranking score with light recency boost.
        """
        base = likes * 1.0 + reposts * 1.8 + comments * 1.4 + quotes * 1.2
        age_hours = max(
            (datetime.now(timezone.utc) - created_at).total_seconds() / 3600.0, 1.0
        )
        recency_boost = 24.0 / age_hours
        return round(base + recency_boost, 4)
