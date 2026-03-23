from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Dict, List, Optional, Tuple

from loguru import logger
from playwright.sync_api import BrowserContext, Page, sync_playwright

from app.models import Author, ContentItem, FetchResult, Metrics, SourceType


@dataclass
class CrawlStats:
    scanned_cards: int = 0
    accepted_cards: int = 0
    errors: int = 0


class XUnofficialCrawlerError(RuntimeError):
    """Raised for unrecoverable unofficial crawler errors."""


class XUnofficialImpl:
    """
    Unofficial X (Twitter) crawler based on Playwright + local Chrome profile session.

    Key points:
    - Reuses your existing logged-in Chrome session by connecting to the local profile.
    - Supports source modes:
        - following   -> your Following timeline
        - recommended -> your For You timeline
        - mixed       -> collect both and merge
    - Filters by keyword (optional) and basic dedup.
    - Normalizes results to ContentItem for the pipeline.
    """

    def __init__(self, settings, logger_=None) -> None:
        self.settings = settings
        self.log = logger_ or logger
        self.cfg = settings.x_unofficial
        self.runtime_cfg = settings.runtime

        self.max_posts = int(self.cfg.max_posts)
        self.timeout_ms = int(self.cfg.crawler_timeout_sec * 1000)
        self.headless = bool(self.cfg.crawler_headless)

        self.chrome_user_data_dir = (self.cfg.chrome_user_data_dir or "").strip()
        self.chrome_profile_dir = (self.cfg.chrome_profile_dir or "Default").strip()
        self.source_mode = (self.cfg.source_mode or "following").strip().lower()
        self.keywords = [
            k.strip().lower() for k in (self.cfg.filter_keywords or []) if k.strip()
        ]

        if not self.chrome_user_data_dir:
            raise ValueError("CHROME_USER_DATA_DIR is required for unofficial crawler.")

    # -----------------------------
    # Public API
    # -----------------------------
    def fetch(self) -> FetchResult:
        result = FetchResult(source=SourceType.X_UNOFFICIAL, items=[], errors=[])
        stats = CrawlStats()

        try:
            with sync_playwright() as p:
                context = self._launch_persistent_context(p)
                try:
                    if self.source_mode == "following":
                        items, st = self._crawl_timeline(
                            context, "following", self.max_posts
                        )
                        stats = self._merge_stats(stats, st)
                        result.items.extend(items)

                    elif self.source_mode == "recommended":
                        items, st = self._crawl_timeline(
                            context, "recommended", self.max_posts
                        )
                        stats = self._merge_stats(stats, st)
                        result.items.extend(items)

                    elif self.source_mode == "mixed":
                        half = max(1, self.max_posts // 2)
                        items_a, st_a = self._crawl_timeline(context, "following", half)
                        items_b, st_b = self._crawl_timeline(
                            context, "recommended", self.max_posts - half
                        )
                        stats = self._merge_stats(stats, st_a)
                        stats = self._merge_stats(stats, st_b)
                        result.items.extend(items_a)
                        result.items.extend(items_b)
                    else:
                        raise XUnofficialCrawlerError(
                            f"Unsupported source mode: {self.source_mode}"
                        )

                finally:
                    context.close()

            # Dedup + rank
            result.items = self._dedup_items(result.items)
            result.items.sort(key=lambda x: (x.score, x.created_at), reverse=True)

            self.log.info(
                "[XUnofficial] done | scanned={} accepted={} output={}",
                stats.scanned_cards,
                stats.accepted_cards,
                len(result.items),
            )
            return result

        except Exception as e:
            msg = f"[XUnofficial] fetch failed: {e}"
            self.log.exception(msg)
            result.errors.append(msg)
            return result

    # -----------------------------
    # Playwright bootstrapping
    # -----------------------------
    def _launch_persistent_context(self, playwright) -> BrowserContext:
        """
        Launch Chromium with a persistent context that reuses local Chrome profile session.
        """
        args = [
            f"--profile-directory={self.chrome_profile_dir}",
            "--disable-blink-features=AutomationControlled",
            "--no-default-browser-check",
            "--disable-dev-shm-usage",
        ]

        self.log.info(
            "[XUnofficial] launch browser with profile={} user_data_dir={}",
            self.chrome_profile_dir,
            self.chrome_user_data_dir,
        )

        context = playwright.chromium.launch_persistent_context(
            user_data_dir=self.chrome_user_data_dir,
            headless=self.headless,
            args=args,
            viewport={"width": 1400, "height": 1000},
            locale="en-US",
            timezone_id=self.runtime_cfg.timezone or "Asia/Shanghai",
        )
        context.set_default_timeout(self.timeout_ms)
        return context

    # -----------------------------
    # Timeline crawling
    # -----------------------------
    def _crawl_timeline(
        self,
        context: BrowserContext,
        mode: str,
        max_posts: int,
    ) -> Tuple[List[ContentItem], CrawlStats]:
        stats = CrawlStats()
        page = context.new_page()

        try:
            if mode == "following":
                url = "https://x.com/home"
            elif mode == "recommended":
                url = "https://x.com/home"
            else:
                raise XUnofficialCrawlerError(f"Invalid timeline mode: {mode}")

            page.goto(url, wait_until="domcontentloaded")
            self._ensure_logged_in(page)

            # Switch tab if needed
            if mode == "following":
                self._switch_to_following(page)
            elif mode == "recommended":
                self._switch_to_for_you(page)

            # Let timeline settle
            page.wait_for_timeout(1500)

            raw_cards = self._collect_tweet_cards(page, max_scan=max_posts * 3)
            items: List[ContentItem] = []

            for card in raw_cards:
                stats.scanned_cards += 1
                try:
                    item = self._parse_card_to_item(card)
                    if not item:
                        continue
                    if self.keywords and not self._contains_keywords(
                        f"{item.title} {item.summary}", self.keywords
                    ):
                        continue
                    items.append(item)
                    stats.accepted_cards += 1
                    if len(items) >= max_posts:
                        break
                except Exception as e:
                    stats.errors += 1
                    self.log.debug("[XUnofficial] parse card failed: {}", e)

            return items, stats

        finally:
            page.close()

    def _ensure_logged_in(self, page: Page) -> None:
        """
        Verify we are logged in.
        If redirected to login flow, fail fast and ask for profile/session check.
        """
        current_url = page.url.lower()
        if "login" in current_url or "i/flow/login" in current_url:
            raise XUnofficialCrawlerError(
                "Detected login page. Please ensure your Chrome profile is already logged in to X."
            )

        # Secondary heuristic: timeline container visible
        # tolerate UI changes by trying multiple selectors
        candidates = [
            "main[role='main']",
            "article[data-testid='tweet']",
            "[data-testid='primaryColumn']",
        ]
        for sel in candidates:
            try:
                page.wait_for_selector(sel, timeout=6000)
                return
            except Exception:
                continue

        raise XUnofficialCrawlerError("Cannot confirm logged-in timeline view.")

    def _switch_to_following(self, page: Page) -> None:
        # X usually has tabs "For you" and "Following"
        candidates = [
            "a[role='tab']:has-text('Following')",
            "div[role='tab']:has-text('Following')",
            "span:has-text('Following')",
        ]
        for sel in candidates:
            try:
                node = page.locator(sel).first
                if node.is_visible():
                    node.click()
                    page.wait_for_timeout(1200)
                    return
            except Exception:
                continue
        self.log.warning(
            "[XUnofficial] Following tab not explicitly found; continue with current feed."
        )

    def _switch_to_for_you(self, page: Page) -> None:
        candidates = [
            "a[role='tab']:has-text('For you')",
            "div[role='tab']:has-text('For you')",
            "span:has-text('For you')",
        ]
        for sel in candidates:
            try:
                node = page.locator(sel).first
                if node.is_visible():
                    node.click()
                    page.wait_for_timeout(1200)
                    return
            except Exception:
                continue
        self.log.warning(
            "[XUnofficial] For you tab not explicitly found; continue with current feed."
        )

    def _collect_tweet_cards(self, page: Page, max_scan: int = 80) -> List[Dict]:
        """
        Collect tweet-like card snapshots via page JS extraction with incremental scroll.
        """
        seen_ids = set()
        cards: List[Dict] = []
        idle_rounds = 0
        last_count = 0

        while len(cards) < max_scan and idle_rounds < 6:
            batch = page.evaluate(
                """
                () => {
                  const articles = Array.from(document.querySelectorAll("article[data-testid='tweet']"));
                  const out = [];

                  for (const a of articles) {
                    try {
                      const link = a.querySelector("a[href*='/status/']");
                      const href = link ? link.getAttribute("href") : "";
                      const statusMatch = href ? href.match(/\\/status\\/(\\d+)/) : null;
                      const tweetId = statusMatch ? statusMatch[1] : "";

                      const authorLink = a.querySelector("a[href^='/'][role='link']");
                      const authorHref = authorLink ? authorLink.getAttribute("href") : "";
                      const authorMatch = authorHref ? authorHref.match(/^\\/([^\\/\\?]+)/) : null;
                      const username = authorMatch ? authorMatch[1] : "";

                      const textNode = a.querySelector("[data-testid='tweetText']");
                      const text = textNode ? textNode.innerText : "";

                      const timeNode = a.querySelector("time");
                      const datetime = timeNode ? timeNode.getAttribute("datetime") : "";

                      // metrics
                      const likeNode = a.querySelector("[data-testid='like'] span");
                      const replyNode = a.querySelector("[data-testid='reply'] span");
                      const repostNode = a.querySelector("[data-testid='retweet'] span, [data-testid='unretweet'] span");
                      const viewNode = a.querySelector("a[href*='/analytics'] span");

                      out.push({
                        tweet_id: tweetId || "",
                        username: username || "",
                        text: text || "",
                        datetime: datetime || "",
                        href: href || "",
                        likes_text: likeNode ? likeNode.innerText : "",
                        replies_text: replyNode ? replyNode.innerText : "",
                        reposts_text: repostNode ? repostNode.innerText : "",
                        views_text: viewNode ? viewNode.innerText : "",
                      });
                    } catch (_) {}
                  }
                  return out;
                }
                """
            )

            for c in batch or []:
                tid = str(c.get("tweet_id", "")).strip()
                if not tid or tid in seen_ids:
                    continue
                seen_ids.add(tid)
                cards.append(c)

            if len(cards) == last_count:
                idle_rounds += 1
            else:
                idle_rounds = 0
                last_count = len(cards)

            page.mouse.wheel(0, 2200)
            page.wait_for_timeout(900)

        return cards[:max_scan]

    # -----------------------------
    # Normalization
    # -----------------------------
    def _parse_card_to_item(self, card: Dict) -> Optional[ContentItem]:
        tweet_id = str(card.get("tweet_id", "")).strip()
        username = str(card.get("username", "")).strip().lstrip("@")
        text = self._normalize_text(card.get("text", ""))

        if not tweet_id or not username or not text:
            return None

        dt = self._parse_datetime(card.get("datetime", ""))
        url = f"https://x.com/{username}/status/{tweet_id}"

        likes = self._parse_metric_num(card.get("likes_text", ""))
        replies = self._parse_metric_num(card.get("replies_text", ""))
        reposts = self._parse_metric_num(card.get("reposts_text", ""))
        views = self._parse_metric_num(card.get("views_text", ""), allow_none=True)

        title = text if len(text) <= 90 else text[:89].rstrip() + "…"
        score = self._score(
            likes=likes, reposts=reposts, replies=replies, created_at=dt
        )

        return ContentItem(
            id=f"xu:{tweet_id}",
            source=SourceType.X_UNOFFICIAL,
            title=title,
            summary=text,
            url=url,
            author=Author(
                username=f"@{username}",
                display_name=None,
                profile_url=f"https://x.com/{username}",
                avatar_url=None,
            ),
            metrics=Metrics(
                likes=likes,
                comments=replies,
                reposts=reposts,
                bookmarks=0,
                views=views,
            ),
            created_at=dt,
            language=None,
            tags=self._extract_tags(text),
            raw={
                "tweet_id": tweet_id,
                "username": username,
                "href": card.get("href"),
                "datetime": card.get("datetime"),
                "likes_text": card.get("likes_text"),
                "replies_text": card.get("replies_text"),
                "reposts_text": card.get("reposts_text"),
                "views_text": card.get("views_text"),
            },
            score=score,
        )

    def _dedup_items(self, items: List[ContentItem]) -> List[ContentItem]:
        seen = set()
        out = []
        for it in items:
            if it.id in seen:
                continue
            seen.add(it.id)
            out.append(it)
        return out

    # -----------------------------
    # Helpers
    # -----------------------------
    @staticmethod
    def _normalize_text(text: str) -> str:
        if not text:
            return ""
        return " ".join(str(text).replace("\n", " ").split()).strip()

    @staticmethod
    def _parse_datetime(value: str) -> datetime:
        if not value:
            return datetime.now(timezone.utc)
        try:
            # ISO from <time datetime="">
            dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt
        except Exception:
            return datetime.now(timezone.utc)

    @staticmethod
    def _parse_metric_num(text: str, allow_none: bool = False) -> Optional[int]:
        if text is None:
            return None if allow_none else 0
        s = str(text).strip().lower().replace(",", "")
        if not s:
            return None if allow_none else 0

        # handle 1.2k / 3m
        m = re.match(r"^(\d+(?:\.\d+)?)([km])?$", s)
        if m:
            val = float(m.group(1))
            unit = m.group(2)
            if unit == "k":
                val *= 1000
            elif unit == "m":
                val *= 1_000_000
            return int(val)

        # fallback: extract digits
        ds = re.sub(r"[^\d]", "", s)
        if ds:
            return int(ds)
        return None if allow_none else 0

    @staticmethod
    def _extract_tags(text: str) -> List[str]:
        tags = []
        for m in re.findall(r"#([a-zA-Z0-9_]+)", text or ""):
            t = m.lower().strip()
            if t and t not in tags:
                tags.append(t)
        return tags

    @staticmethod
    def _contains_keywords(text: str, keywords: List[str]) -> bool:
        lowered = (text or "").lower()
        return any(k in lowered for k in keywords)

    @staticmethod
    def _score(likes: int, reposts: int, replies: int, created_at: datetime) -> float:
        base = likes * 1.0 + reposts * 1.8 + replies * 1.3
        age_hours = max(
            (datetime.now(timezone.utc) - created_at).total_seconds() / 3600.0, 1.0
        )
        recency = 24.0 / age_hours
        return round(base + recency, 4)

    @staticmethod
    def _merge_stats(a: CrawlStats, b: CrawlStats) -> CrawlStats:
        return CrawlStats(
            scanned_cards=a.scanned_cards + b.scanned_cards,
            accepted_cards=a.accepted_cards + b.accepted_cards,
            errors=a.errors + b.errors,
        )
