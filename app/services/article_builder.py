from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from html import escape
from typing import Iterable, List, Optional, Sequence

from app.models import ArticleDraft, ContentItem, SourceType


@dataclass
class ArticleBuildOptions:
    """
    Rendering options for WeChat article generation.
    """

    title_prefix: str = "今日技术情报"
    timezone: str = "Asia/Shanghai"
    max_items: int = 8
    author_name: str = "自动化内容助手"
    include_metrics: bool = True
    include_tags: bool = True
    include_source_badge: bool = True
    open_comment: int = 1


class ArticleBuilder:
    """
    Convert normalized content items into WeChat-compatible HTML and draft payload.
    """

    def __init__(self, options: Optional[ArticleBuildOptions] = None) -> None:
        self.options = options or ArticleBuildOptions()

    # ---------------------------
    # Public API
    # ---------------------------
    def build_draft(
        self,
        items: Sequence[ContentItem],
        title: Optional[str] = None,
        digest: Optional[str] = None,
        thumb_media_id: Optional[str] = None,
    ) -> ArticleDraft:
        """
        Build an `ArticleDraft` from normalized content items.

        Args:
            items: normalized items from sources.
            title: optional explicit title. If not provided, generated automatically.
            digest: optional explicit digest. If not provided, generated automatically.
            thumb_media_id: optional WeChat cover media id.

        Returns:
            ArticleDraft
        """
        selected = self._select_items(items)
        if not selected:
            raise ValueError("No items provided to build article draft.")

        article_title = title or self._build_title(selected)
        article_digest = digest or self._build_digest(selected)
        html = self.render_html(selected)

        return ArticleDraft(
            title=article_title,
            author=self.options.author_name,
            digest=article_digest,
            content_html=html,
            thumb_media_id=thumb_media_id,
            need_open_comment=int(self.options.open_comment),
        )

    def render_html(self, items: Sequence[ContentItem]) -> str:
        """
        Render complete WeChat HTML from content items.
        """
        selected = self._select_items(items)
        blocks: List[str] = []

        blocks.append(self._render_intro(selected))

        for i, item in enumerate(selected, start=1):
            blocks.append(self._render_item(item, index=i))

        blocks.append(self._render_footer(selected))

        return "\n".join(blocks)

    # ---------------------------
    # Rendering parts
    # ---------------------------
    def _render_intro(self, items: Sequence[ContentItem]) -> str:
        source_stats = self._source_distribution(items)
        source_line = "、".join(
            f"{self._source_label(src)} {count} 条" for src, count in source_stats
        )
        date_text = datetime.now().strftime("%Y-%m-%d")

        return (
            '<section style="font-family:-apple-system,BlinkMacSystemFont,Segoe UI,Roboto,Helvetica,Arial,sans-serif;">'
            f'<p style="font-size:16px;line-height:1.9;color:#333;">'
            f"大家好，今天是 <strong>{escape(date_text)}</strong>。"
            f"本期为你精选了 <strong>{len(items)}</strong> 条值得关注的技术动态。"
            f"</p>"
            f'<p style="font-size:14px;line-height:1.8;color:#666;">'
            f"来源分布：{escape(source_line)}。"
            f"</p>"
            f'<hr style="border:none;border-top:1px solid #eee;margin:18px 0 8px 0;" />'
            "</section>"
        )

    def _render_item(self, item: ContentItem, index: int) -> str:
        title = escape(item.title.strip() or "未命名内容")
        summary = escape((item.summary or "").strip())
        username = escape(item.author.username or "unknown")
        source_badge = (
            self._render_source_badge(item.source)
            if self.options.include_source_badge
            else ""
        )
        tags_html = self._render_tags(item.tags) if self.options.include_tags else ""
        metrics_html = (
            self._render_metrics(item) if self.options.include_metrics else ""
        )
        created_text = self._format_time(item.created_at)
        url = escape(str(item.url))

        return (
            f'<section style="margin:24px 0 22px 0;">'
            f'<h2 style="margin:0 0 10px 0;font-size:20px;line-height:1.45;color:#111;font-weight:700;">'
            f"{index}. {title} {source_badge}</h2>"
            f'<p style="margin:0 0 10px 0;font-size:13px;line-height:1.7;color:#888;">'
            f"作者：{username} | 时间：{escape(created_text)}</p>"
            f'<p style="margin:0 0 10px 0;font-size:15px;line-height:1.9;color:#444;white-space:pre-wrap;">'
            f"{summary or '（暂无摘要）'}</p>"
            f"{metrics_html}"
            f"{tags_html}"
            f'<p style="margin:10px 0 0 0;font-size:14px;line-height:1.8;">'
            f'🔗 原文链接：<a href="{url}" style="color:#1a73e8;text-decoration:none;">{url}</a></p>'
            "</section>"
        )

    def _render_footer(self, items: Sequence[ContentItem]) -> str:
        source_stats = self._source_distribution(items)
        src_summary = " | ".join(
            f"{self._source_label(src)}:{count}" for src, count in source_stats
        )

        return (
            '<section style="margin-top:28px;padding-top:16px;border-top:1px solid #eee;">'
            '<h3 style="font-size:18px;line-height:1.5;color:#222;margin:0 0 10px 0;">写在最后</h3>'
            '<p style="font-size:14px;line-height:1.9;color:#555;margin:0 0 8px 0;">'
            "以上内容由自动化流程定时检索、整理并生成草稿。发布前建议人工复核链接与观点，确保内容质量。"
            "</p>"
            f'<p style="font-size:13px;line-height:1.8;color:#888;margin:0;">'
            f"统计：共 {len(items)} 条 | {escape(src_summary)}</p>"
            "</section>"
        )

    # ---------------------------
    # Helper methods
    # ---------------------------
    def _select_items(self, items: Sequence[ContentItem]) -> List[ContentItem]:
        valid = [x for x in items if x and x.title and x.url]
        valid.sort(key=lambda x: (float(x.score or 0), x.created_at), reverse=True)
        return valid[: max(1, int(self.options.max_items))]

    def _build_title(self, items: Sequence[ContentItem]) -> str:
        date_text = datetime.now().strftime("%m月%d日")
        return f"{self.options.title_prefix} | {date_text} · {len(items)}条精选"

    def _build_digest(self, items: Sequence[ContentItem]) -> str:
        sources = [self._source_label(x.source) for x in items[:3]]
        src_text = " / ".join(sources)
        top_titles = "；".join(
            (x.title[:20] + "…") if len(x.title) > 20 else x.title for x in items[:2]
        )
        return f"本期精选 {len(items)} 条动态（{src_text}），重点包括：{top_titles}"

    def _render_metrics(self, item: ContentItem) -> str:
        if item.source == SourceType.GITHUB:
            stars = item.metrics.stars or 0
            forks = item.metrics.forks or 0
            return (
                '<p style="margin:0 0 8px 0;font-size:13px;color:#777;line-height:1.7;">'
                f"⭐ Stars: {stars} | 🍴 Forks: {forks}</p>"
            )

        likes = item.metrics.likes or 0
        reposts = item.metrics.reposts or 0
        comments = item.metrics.comments or 0
        views = item.metrics.views
        view_text = f" | 👀 {views}" if views is not None else ""
        return (
            '<p style="margin:0 0 8px 0;font-size:13px;color:#777;line-height:1.7;">'
            f"👍 {likes} | 🔁 {reposts} | 💬 {comments}{view_text}</p>"
        )

    def _render_tags(self, tags: Iterable[str]) -> str:
        uniq = []
        for t in tags or []:
            s = str(t).strip().lower()
            if s and s not in uniq:
                uniq.append(s)
        if not uniq:
            return ""
        spans = "".join(
            f'<span style="display:inline-block;margin:0 6px 6px 0;padding:2px 8px;font-size:12px;'
            f'line-height:1.6;color:#4a67d6;background:#f2f5ff;border-radius:999px;">#{escape(tag)}</span>'
            for tag in uniq[:8]
        )
        return f'<p style="margin:0 0 8px 0;">{spans}</p>'

    def _source_distribution(
        self, items: Sequence[ContentItem]
    ) -> List[tuple[SourceType, int]]:
        counter = {}
        for item in items:
            counter[item.source] = counter.get(item.source, 0) + 1
        return sorted(counter.items(), key=lambda x: x[1], reverse=True)

    @staticmethod
    def _source_label(source: SourceType) -> str:
        if source == SourceType.GITHUB:
            return "GitHub"
        if source == SourceType.X_OFFICIAL:
            return "X(官方API)"
        if source == SourceType.X_UNOFFICIAL:
            return "X(爬虫)"
        return "Mixed"

    @staticmethod
    def _render_source_badge(source: SourceType) -> str:
        label = ArticleBuilder._source_label(source)
        return (
            f'<span style="display:inline-block;vertical-align:middle;margin-left:8px;'
            f"padding:1px 8px;border-radius:999px;background:#eef3ff;color:#3656d4;"
            f'font-size:12px;font-weight:500;">{escape(label)}</span>'
        )

    @staticmethod
    def _format_time(dt: datetime) -> str:
        try:
            return dt.strftime("%Y-%m-%d %H:%M")
        except Exception:
            return str(dt)
