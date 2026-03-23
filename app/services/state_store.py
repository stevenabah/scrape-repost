from __future__ import annotations

import json
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from app.models import PipelineRunRecord


class StateStore:
    """
    Persistent local state storage for:
    1) Deduplication IDs (already published items)
    2) Pipeline run history
    3) Raw cache snapshots (optional)

    Files are JSON-based and safe for single-process scheduled usage.
    """

    def __init__(
        self,
        posted_state_file: str | Path = "./data/posted_ids.json",
        run_history_file: str | Path = "./data/run_history.json",
        raw_cache_file: str | Path = "./data/raw_cache.json",
        max_posted_ids: int = 5000,
        max_run_records: int = 1000,
    ) -> None:
        self.posted_state_file = Path(posted_state_file)
        self.run_history_file = Path(run_history_file)
        self.raw_cache_file = Path(raw_cache_file)
        self.max_posted_ids = max(100, int(max_posted_ids))
        self.max_run_records = max(100, int(max_run_records))

        self._lock = threading.RLock()

        # Ensure parent dirs exist
        self.posted_state_file.parent.mkdir(parents=True, exist_ok=True)
        self.run_history_file.parent.mkdir(parents=True, exist_ok=True)
        self.raw_cache_file.parent.mkdir(parents=True, exist_ok=True)

        # Initialize files if absent
        self._init_file(
            self.posted_state_file, {"posted_ids": [], "updated_at": self._now_iso()}
        )
        self._init_file(
            self.run_history_file, {"runs": [], "updated_at": self._now_iso()}
        )
        self._init_file(
            self.raw_cache_file, {"items": [], "updated_at": self._now_iso()}
        )

    # -------------------------
    # Public API: Dedup IDs
    # -------------------------

    def get_posted_ids(self) -> List[str]:
        with self._lock:
            data = self._read_json(self.posted_state_file, default={"posted_ids": []})
            ids = data.get("posted_ids", [])
            if not isinstance(ids, list):
                return []
            # Keep insertion order and uniqueness
            seen = set()
            out: List[str] = []
            for item in ids:
                sid = str(item).strip()
                if sid and sid not in seen:
                    seen.add(sid)
                    out.append(sid)
            return out

    def is_posted(self, item_id: str) -> bool:
        if not item_id:
            return False
        return item_id in set(self.get_posted_ids())

    def add_posted_ids(self, item_ids: List[str]) -> int:
        """
        Add multiple IDs into dedup store.
        Returns count of newly inserted IDs.
        """
        cleaned = [str(i).strip() for i in (item_ids or []) if str(i).strip()]
        if not cleaned:
            return 0

        with self._lock:
            current = self.get_posted_ids()
            current_set = set(current)

            new_count = 0
            for iid in cleaned:
                if iid not in current_set:
                    current.append(iid)
                    current_set.add(iid)
                    new_count += 1

            # Keep only the newest max_posted_ids
            if len(current) > self.max_posted_ids:
                current = current[-self.max_posted_ids :]

            payload = {
                "posted_ids": current,
                "updated_at": self._now_iso(),
                "count": len(current),
            }
            self._write_json(self.posted_state_file, payload)
            return new_count

    def prune_posted_ids(self, keep_last: Optional[int] = None) -> int:
        """
        Prune posted IDs, return remaining count.
        """
        keep = int(keep_last or self.max_posted_ids)
        keep = max(1, keep)

        with self._lock:
            ids = self.get_posted_ids()
            if len(ids) > keep:
                ids = ids[-keep:]
            self._write_json(
                self.posted_state_file,
                {"posted_ids": ids, "updated_at": self._now_iso(), "count": len(ids)},
            )
            return len(ids)

    # -------------------------
    # Public API: Run history
    # -------------------------

    def append_run_record(self, record: PipelineRunRecord | Dict[str, Any]) -> None:
        """
        Append a pipeline run record to run_history.json
        """
        with self._lock:
            data = self._read_json(self.run_history_file, default={"runs": []})
            runs = data.get("runs", [])
            if not isinstance(runs, list):
                runs = []

            serialized = self._serialize_run_record(record)
            runs.append(serialized)

            if len(runs) > self.max_run_records:
                runs = runs[-self.max_run_records :]

            payload = {
                "runs": runs,
                "updated_at": self._now_iso(),
                "count": len(runs),
            }
            self._write_json(self.run_history_file, payload)

    def get_run_history(self, limit: int = 50) -> List[Dict[str, Any]]:
        with self._lock:
            data = self._read_json(self.run_history_file, default={"runs": []})
            runs = data.get("runs", [])
            if not isinstance(runs, list):
                return []
            limit = max(1, int(limit))
            return runs[-limit:]

    # -------------------------
    # Public API: Raw cache
    # -------------------------

    def save_raw_cache(self, items: List[Dict[str, Any]]) -> None:
        with self._lock:
            payload = {
                "items": items or [],
                "updated_at": self._now_iso(),
                "count": len(items or []),
            }
            self._write_json(self.raw_cache_file, payload)

    def get_raw_cache(self) -> List[Dict[str, Any]]:
        with self._lock:
            data = self._read_json(self.raw_cache_file, default={"items": []})
            items = data.get("items", [])
            if not isinstance(items, list):
                return []
            return items

    # -------------------------
    # Internals
    # -------------------------

    def _init_file(self, path: Path, default_payload: Dict[str, Any]) -> None:
        if not path.exists():
            self._write_json(path, default_payload)

    def _read_json(
        self, path: Path, default: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        if not path.exists():
            return default or {}
        try:
            with path.open("r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                return data
            return default or {}
        except Exception:
            return default or {}

    def _write_json(self, path: Path, payload: Dict[str, Any]) -> None:
        tmp = path.with_suffix(path.suffix + ".tmp")
        with tmp.open("w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        tmp.replace(path)

    def _serialize_run_record(
        self, record: PipelineRunRecord | Dict[str, Any]
    ) -> Dict[str, Any]:
        if isinstance(record, PipelineRunRecord):
            if hasattr(record, "model_dump"):
                # Pydantic v2
                data = record.model_dump()
            else:
                # Fallback compatibility
                data = record.dict()
        else:
            data = dict(record)

        # Normalize datetime fields to ISO-8601
        for key in ["started_at", "finished_at"]:
            if key in data and data[key] is not None:
                value = data[key]
                if isinstance(value, datetime):
                    data[key] = self._to_iso(value)
                else:
                    data[key] = str(value)

        data["recorded_at"] = self._now_iso()
        return data

    @staticmethod
    def _to_iso(dt: datetime) -> str:
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.isoformat()

    @staticmethod
    def _now_iso() -> str:
        return datetime.now(timezone.utc).isoformat()
