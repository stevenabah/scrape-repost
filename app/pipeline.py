from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterable, List, Optional

from app.models import (
    ArticleDraft,
    ContentItem,
    PipelineRunRecord,
    PublishResult,
    SourceType,
)
from app.services.state_store import StateStore


@dataclass
class PipelineContext:
    settings: object
    logger: object
    state_store: StateStore
    github_source: Optional[object] = None
    x_official_source: Optional[object] = None
    x_unofficial_source: Optional[object] = None
    wechat_publisher: Optional[object] = None
    git_service: Optional[object] = None


class ContentPipeline:
    """
    End-to-end content pipeline:
    1) Fetch content from configured sources
    2) Normalize/rank/dedup
    3) Render article HTML
    4) Publish to WeChat (optional)
    5) Persist state and run records
    6) Optional Git auto-commit
    """

    def __init__(self, ctx: PipelineContext) -> None:
        self.ctx = ctx
        self.settings = ctx.settings
        self.logger = ctx.logger
        self.state_store = ctx.state_store

    # -----------------------------
    # Public entrypoint
    # -----------------------------
    def run_once(self) -> PipelineRunRecord:
        run_id = self._new_run_id()
        started_at = datetime.now(timezone.utc)

        record = PipelineRunRecord(
            run_id=run_id,
            started_at=started_at,
            source_mode=self._source_type_from_config(),
            fetched_count=0,
            selected_count=0,
            published=False,
            publish_media_id=None,
            errors=[],
        )

        self.logger.info("🚀 pipeline run started | run_id={}", run_id)

        try:
            # 1) fetch
            fetched = self._fetch_by_mode()
            record.fetched_count = len(fetched)
            self.logger.info("📡 fetched {} items", len(fetched))

            if not fetched:
                self.logger.warning("No content fetched, stop this run.")
                return self._finalize_record(record)

            # 2) dedup and select
            selected = self._dedup_and_select(
                fetched, max_items=self.settings.runtime.max_items
            )
            record.selected_count = len(selected)
            self.logger.info("🧹 selected {} items after dedup/rank", len(selected))

            if not selected:
                self.logger.warning("No new items after dedup, stop this run.")
                return self._finalize_record(record)

            # 3) render
            draft = self._build_article_draft(selected)
            artifact_paths = self._save_local_artifacts(
                run_id=run_id, selected_items=selected, draft=draft
            )
            self.logger.info(
                "🗂️ artifacts saved | files={}",
                ", ".join(str(p) for p in artifact_paths),
            )

            # 4) publish (optional)
            publish_result = PublishResult(
                success=False, error_message="AUTO_PUBLISH=false"
            )
            if bool(self.settings.runtime.auto_publish):
                publish_result = self._publish(draft)
                record.published = bool(publish_result.success)
                record.publish_media_id = publish_result.media_id
                if not publish_result.success and publish_result.error_message:
                    record.errors.append(publish_result.error_message)
            else:
                self.logger.info("AUTO_PUBLISH=false, skip publishing.")

            # 5) update dedup state only when:
            #    - auto_publish disabled (local generate mode), OR
            #    - publish success
            if (not bool(self.settings.runtime.auto_publish)) or publish_result.success:
                self.state_store.add_posted_ids([i.id for i in selected])

            # 6) optional git automation
            self._maybe_git_commit()

            return self._finalize_record(record)

        except Exception as e:
            self.logger.exception("❌ pipeline run failed: {}", e)
            record.errors.append(str(e))
            return self._finalize_record(record)

    # -----------------------------
    # Fetching logic
    # -----------------------------
    def _fetch_by_mode(self) -> List[ContentItem]:
        mode = str(self.settings.runtime.content_source).strip().lower()
        items: List[ContentItem] = []

        if mode == "github":
            items.extend(self._fetch_from(self.ctx.github_source, "github"))
            return items

        if mode == "x_official":
            official = self._fetch_from(self.ctx.x_official_source, "x_official")
            if official:
                return official

            # fallback if enabled
            if bool(self.settings.x_unofficial.enabled_fallback):
                self.logger.warning(
                    "x_official empty/failed, using x_unofficial fallback."
                )
                items.extend(
                    self._fetch_from(self.ctx.x_unofficial_source, "x_unofficial")
                )
            return items

        if mode == "x_unofficial":
            items.extend(self._fetch_from(self.ctx.x_unofficial_source, "x_unofficial"))
            return items

        if mode == "mix":
            items.extend(self._fetch_from(self.ctx.github_source, "github"))
            official = self._fetch_from(self.ctx.x_official_source, "x_official")
            items.extend(official)

            # optional fallback only if no official tweets
            if not official and bool(self.settings.x_unofficial.enabled_fallback):
                items.extend(
                    self._fetch_from(self.ctx.x_unofficial_source, "x_unofficial")
                )
            return items

        raise ValueError(f"Unsupported CONTENT_SOURCE: {mode}")

    def _fetch_from(self, source: Optional[object], label: str) -> List[ContentItem]:
        if source is None:
            self.logger.warning("source {} not configured, skip", label)
            return []

        try:
            # compatible with two patterns:
            # 1) source.fetch() -> FetchResult
            # 2) source.fetch(max_items=...) -> FetchResult
            try:
                result = source.fetch(max_items=int(self.settings.runtime.max_items))
            except TypeError:
                result = source.fetch()

            items = getattr(result, "items", []) or []
            errors = getattr(result, "errors", []) or []
            for err in errors:
                self.logger.warning("[{}] {}", label, err)
            return items
        except Exception as e:
            self.logger.exception("source fetch failed [{}]: {}", label, e)
            return []

    # -----------------------------
    # Selection logic
    # -----------------------------
    def _dedup_and_select(
        self, items: Iterable[ContentItem], max_items: int
    ) -> List[ContentItem]:
        posted_ids = set(self.state_store.get_posted_ids())
        cleaned: List[ContentItem] = []
        seen = set()

        for it in items:
            if not getattr(it, "id", None):
                continue
            if it.id in seen:
                continue
            seen.add(it.id)
            if it.id in posted_ids:
                continue
            cleaned.append(it)

        cleaned.sort(
            key=lambda x: (float(getattr(x, "score", 0.0)), x.created_at), reverse=True
        )
        return cleaned[: max(1, int(max_items))]

    # -----------------------------
    # Rendering logic
    # -----------------------------
    def _build_article_draft(self, items: List[ContentItem]) -> ArticleDraft:
        title = self._build_title(items)
        digest = self._build_digest(items)
        content_html = self._render_html(items)

        thumb = (self.settings.wechat.default_thumb_media_id or "").strip() or None

        return ArticleDraft(
            title=title,
            author="自动化内容助手",
            digest=digest,
            content_html=content_html,
            thumb_media_id=thumb,
            need_open_comment=1,
        )

    def _build_title(self, items: List[ContentItem]) -> str:
        prefix = "今日技术情报"
        try:
            prefix = str(
                getattr(self.settings.ai, "article_title_prefix", "") or "今日技术情报"
            ).strip()
        except Exception:
            pass

        date_str = datetime.now().strftime("%Y-%m-%d")
        return f"{prefix} | {date_str} | 精选{len(items)}条"

    def _build_digest(self, items: List[ContentItem]) -> str:
        if not items:
            return "自动化内容摘要"
        top = items[0]
        return f"本期精选 {len(items)} 条内容，含 {top.author.username} 等高价值动态。"

    def _render_html(self, items: List[ContentItem]) -> str:
        blocks = [
            "<p>以下内容由自动化流程检索、筛选与整理，供你快速掌握今日技术动态。</p>",
            "<hr/>",
        ]

        for idx, it in enumerate(items, start=1):
            source_name = self._source_label(it.source)
            metric_text = self._metric_text(it)
            created = self._fmt_dt(it.created_at)
            summary = self._escape_html(it.summary)

            blocks.append(
                f"""
<h2 style="color:#222;font-size:20px;margin:20px 0 8px 0;">{idx}. {self._escape_html(it.title)}</h2>
<p style="font-size:14px;color:#666;line-height:1.8;">
来源：{source_name} ｜ 作者：{self._escape_html(it.author.username)} ｜ 时间：{created}
</p>
<p style="font-size:14px;color:#444;line-height:1.9;">{summary}</p>
<p style="font-size:14px;color:#888;">数据：{metric_text}</p>
<p style="font-size:14px;">🔗 <a href="{it.url}" target="_blank">{it.url}</a></p>
                """.strip()
            )

        blocks.append(
            """
<hr/>
<p style="font-size:13px;color:#999;line-height:1.8;">
说明：本文为自动化汇总内容，仅用于信息参考；原文版权归原作者及平台所有。
</p>
            """.strip()
        )

        return "\n".join(blocks)

    # -----------------------------
    # Publishing logic
    # -----------------------------
    def _publish(self, draft: ArticleDraft) -> PublishResult:
        publisher = self.ctx.wechat_publisher
        if publisher is None:
            return PublishResult(
                success=False, error_message="wechat_publisher not configured"
            )

        cover_path = getattr(self.settings.wechat, "default_cover_path", None)
        try:
            result = publisher.publish_draft_with_cover_fallback(
                draft=draft, cover_path=cover_path
            )
            if result.success:
                self.logger.info("📤 publish success | media_id={}", result.media_id)
            else:
                self.logger.error("📤 publish failed | err={}", result.error_message)
            return result
        except Exception as e:
            self.logger.exception("publish exception: {}", e)
            return PublishResult(success=False, error_message=str(e))

    # -----------------------------
    # Persistence / git
    # -----------------------------
    def _save_local_artifacts(
        self, run_id: str, selected_items: List[ContentItem], draft: ArticleDraft
    ) -> List[Path]:
        state_dir = Path(self.settings.state.state_dir)
        state_dir.mkdir(parents=True, exist_ok=True)

        published_dir = state_dir / "published"
        latest_dir = state_dir / "latest"
        published_dir.mkdir(parents=True, exist_ok=True)
        latest_dir.mkdir(parents=True, exist_ok=True)

        payload_items = [self._model_dump(i) for i in selected_items]
        draft_payload = self._model_dump(draft)

        # Run-scoped immutable artifacts (for git history tracking)
        items_file = published_dir / f"{run_id}_items.json"
        draft_file = published_dir / f"{run_id}_draft.json"
        html_file = published_dir / f"{run_id}_article.html"

        items_file.write_text(
            json.dumps(payload_items, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        draft_file.write_text(
            json.dumps(draft_payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        html_file.write_text(draft.content_html, encoding="utf-8")

        # Backward-compatible legacy files
        legacy_items_file = state_dir / f"selected_{run_id}.json"
        legacy_draft_file = state_dir / f"draft_{run_id}.json"
        legacy_items_file.write_text(
            json.dumps(payload_items, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        legacy_draft_file.write_text(
            json.dumps(draft_payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )

        # Rolling "latest" snapshot for quick preview and stable git diff
        latest_items_file = latest_dir / "items.json"
        latest_draft_file = latest_dir / "draft.json"
        latest_html_file = latest_dir / "article.html"
        latest_manifest_file = latest_dir / "manifest.json"

        latest_items_file.write_text(
            json.dumps(payload_items, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        latest_draft_file.write_text(
            json.dumps(draft_payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        latest_html_file.write_text(draft.content_html, encoding="utf-8")
        latest_manifest_file.write_text(
            json.dumps(
                {
                    "run_id": run_id,
                    "generated_at": datetime.now(timezone.utc).isoformat(),
                    "item_count": len(payload_items),
                    "paths": {
                        "items": str(items_file),
                        "draft": str(draft_file),
                        "html": str(html_file),
                    },
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )

        # update raw cache
        self.state_store.save_raw_cache(payload_items)

        return [
            items_file,
            draft_file,
            html_file,
            latest_items_file,
            latest_draft_file,
            latest_html_file,
            latest_manifest_file,
            legacy_items_file,
            legacy_draft_file,
        ]

    def _maybe_git_commit(self) -> None:
        if not getattr(self.settings.git, "enable_autocommit", False):
            return
        if self.ctx.git_service is None:
            self.logger.warning(
                "ENABLE_GIT_AUTOCOMMIT=true but git_service is not configured."
            )
            return

        res = self.ctx.git_service.run_automation(
            files=None,
            commit_message=getattr(self.settings.git, "commit_message", None),
            push=getattr(self.settings.git, "enable_push", False),
        )
        if res.success:
            self.logger.info("✅ git automation: {}", res.summary)
        else:
            self.logger.warning("⚠️ git automation failed: {}", res.summary)

    # -----------------------------
    # Run record helpers
    # -----------------------------
    def _finalize_record(self, record: PipelineRunRecord) -> PipelineRunRecord:
        record.finished_at = datetime.now(timezone.utc)
        self.state_store.append_run_record(record)
        self.logger.info(
            "🏁 run finished | run_id={} fetched={} selected={} published={} errors={}",
            record.run_id,
            record.fetched_count,
            record.selected_count,
            record.published,
            len(record.errors),
        )
        return record

    def _source_type_from_config(self) -> SourceType:
        mode = str(self.settings.runtime.content_source).strip().lower()
        if mode == "github":
            return SourceType.GITHUB
        if mode == "x_official":
            return SourceType.X_OFFICIAL
        if mode == "x_unofficial":
            return SourceType.X_UNOFFICIAL
        return SourceType.MIX

    # -----------------------------
    # Small utility helpers
    # -----------------------------
    @staticmethod
    def _new_run_id() -> str:
        return datetime.now().strftime("%Y%m%d%H%M%S") + "-" + uuid.uuid4().hex[:8]

    @staticmethod
    def _source_label(source: SourceType) -> str:
        mapping = {
            SourceType.GITHUB: "GitHub",
            SourceType.X_OFFICIAL: "X(官方API)",
            SourceType.X_UNOFFICIAL: "X(非官方抓取)",
            SourceType.MIX: "混合",
        }
        return mapping.get(source, str(source))

    @staticmethod
    def _metric_text(item: ContentItem) -> str:
        if item.source == SourceType.GITHUB:
            stars = item.metrics.stars or 0
            forks = item.metrics.forks or 0
            return f"⭐{stars} ｜ Forks {forks}"
        return (
            f"👍{item.metrics.likes} ｜ "
            f"💬{item.metrics.comments} ｜ "
            f"🔁{item.metrics.reposts}"
            + (f" ｜ 👀{item.metrics.views}" if item.metrics.views is not None else "")
        )

    @staticmethod
    def _fmt_dt(dt: datetime) -> str:
        try:
            return dt.astimezone().strftime("%Y-%m-%d %H:%M")
        except Exception:
            return str(dt)

    @staticmethod
    def _escape_html(text: str) -> str:
        if text is None:
            return ""
        return (
            str(text)
            .replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
            .replace('"', "&quot;")
            .replace("'", "&#39;")
        )

    @staticmethod
    def _model_dump(obj):
        if hasattr(obj, "model_dump"):  # pydantic v2
            return obj.model_dump(mode="json")
        if hasattr(obj, "dict"):  # fallback
            return obj.dict()
        if isinstance(obj, dict):
            return obj
        return obj.__dict__
