from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, Optional

import requests
from loguru import logger
from tenacity import (
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

from app.models import ArticleDraft, PublishResult


class WeChatPublisherError(RuntimeError):
    """Raised when WeChat publishing fails in a non-recoverable way."""


class WeChatPublisher:
    """
    WeChat Official Account publisher service.

    Capabilities:
    1) Acquire access token
    2) Upload cover image as thumb material
    3) Submit article draft to WeChat draft box
    """

    BASE_URL = "https://api.weixin.qq.com/cgi-bin"

    def __init__(self, app_id: str, app_secret: str, timeout_sec: int = 30) -> None:
        self.app_id = (app_id or "").strip()
        self.app_secret = (app_secret or "").strip()
        self.timeout_sec = timeout_sec
        self.session = requests.Session()

        if not self.app_id or not self.app_secret:
            raise ValueError("WECHAT_APP_ID and WECHAT_APP_SECRET are required")

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=1, max=8),
        retry=retry_if_exception_type(
            (requests.RequestException, WeChatPublisherError)
        ),
        reraise=True,
    )
    def get_access_token(self) -> str:
        """
        Fetch WeChat access token.

        Returns:
            str: access_token
        """
        url = f"{self.BASE_URL}/token"
        params = {
            "grant_type": "client_credential",
            "appid": self.app_id,
            "secret": self.app_secret,
        }

        resp = self.session.get(url, params=params, timeout=self.timeout_sec)
        resp.raise_for_status()
        data = resp.json()

        token = data.get("access_token")
        if token:
            return token

        err_msg = self._extract_errmsg(data) or f"token response invalid: {data}"
        raise WeChatPublisherError(f"failed to get access token: {err_msg}")

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=1, max=8),
        retry=retry_if_exception_type(
            (requests.RequestException, WeChatPublisherError)
        ),
        reraise=True,
    )
    def upload_thumb(
        self, image_path: str | Path, access_token: Optional[str] = None
    ) -> str:
        """
        Upload local image as WeChat thumb material.

        Args:
            image_path: local image path
            access_token: optional pre-fetched token

        Returns:
            str: thumb media_id
        """
        token = access_token or self.get_access_token()
        path = Path(image_path)

        if not path.exists() or not path.is_file():
            raise FileNotFoundError(f"cover image not found: {path}")

        url = f"{self.BASE_URL}/material/add_material"
        params = {"access_token": token, "type": "thumb"}

        with path.open("rb") as f:
            files = {"media": (path.name, f, "application/octet-stream")}
            resp = self.session.post(
                url, params=params, files=files, timeout=self.timeout_sec
            )
        resp.raise_for_status()

        data = resp.json()
        media_id = data.get("media_id")
        if media_id:
            logger.info("WeChat thumb upload success: media_id={}", media_id)
            return media_id

        err_msg = self._extract_errmsg(data) or f"thumb upload failed: {data}"
        raise WeChatPublisherError(err_msg)

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=1, max=8),
        retry=retry_if_exception_type(
            (requests.RequestException, WeChatPublisherError)
        ),
        reraise=True,
    )
    def publish_draft(
        self, draft: ArticleDraft, access_token: Optional[str] = None
    ) -> PublishResult:
        """
        Publish an article to WeChat draft box.

        Args:
            draft: normalized draft model
            access_token: optional pre-fetched token

        Returns:
            PublishResult
        """
        token = access_token or self.get_access_token()
        payload = {"articles": [self._build_article_payload(draft)]}
        url = f"{self.BASE_URL}/draft/add"
        params = {"access_token": token}

        resp = self.session.post(
            url, params=params, json=payload, timeout=self.timeout_sec
        )
        resp.raise_for_status()
        data = resp.json()

        media_id = data.get("media_id")
        if media_id:
            logger.info("WeChat draft publish success: media_id={}", media_id)
            return PublishResult(success=True, media_id=media_id)

        err_msg = self._extract_errmsg(data) or f"draft publish failed: {data}"
        logger.error("WeChat draft publish failed: {}", err_msg)
        return PublishResult(success=False, error_message=err_msg)

    def publish_draft_with_cover_fallback(
        self,
        draft: ArticleDraft,
        cover_path: str | Path | None = None,
    ) -> PublishResult:
        """
        Publish draft with optional cover upload fallback flow:

        1) get token
        2) if draft.thumb_media_id missing and cover_path exists -> upload thumb
        3) submit draft

        Returns:
            PublishResult
        """
        try:
            token = self.get_access_token()

            if not draft.thumb_media_id and cover_path:
                try:
                    draft.thumb_media_id = self.upload_thumb(
                        cover_path, access_token=token
                    )
                except Exception as e:
                    logger.warning("cover upload skipped due to error: {}", e)

            return self.publish_draft(draft=draft, access_token=token)

        except Exception as e:
            logger.exception("publish_draft_with_cover_fallback failed: {}", e)
            return PublishResult(success=False, error_message=str(e))

    @staticmethod
    def _build_article_payload(draft: ArticleDraft) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "title": draft.title,
            "author": draft.author,
            "digest": draft.digest,
            "content": draft.content_html,
            "need_open_comment": int(draft.need_open_comment),
        }
        if draft.thumb_media_id:
            payload["thumb_media_id"] = draft.thumb_media_id
        return payload

    @staticmethod
    def _extract_errmsg(data: Any) -> str:
        """
        Try to read WeChat-standard error fields.
        """
        if not isinstance(data, dict):
            try:
                return json.dumps(data, ensure_ascii=False)
            except Exception:
                return str(data)

        if "errmsg" in data:
            code = data.get("errcode")
            msg = data.get("errmsg")
            return f"errcode={code}, errmsg={msg}"
        return ""
