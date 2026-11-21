from copy import deepcopy
from datetime import datetime
import json
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from threading import RLock
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


def _clean_tags(tags: list[str]) -> list[str]:
    result = []
    seen = set()
    for tag in tags:
        value = tag.strip()
        if value and value.casefold() not in seen:
            result.append(value)
            seen.add(value.casefold())
    return result


class MemoryInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    summary: str = Field(min_length=1, max_length=500)
    content: str = Field(min_length=1, max_length=20000)
    tags: list[str] = Field(default_factory=list, max_length=50)
    source_text: str | None = Field(default=None, max_length=20000)

    @field_validator("summary", "content")
    @classmethod
    def require_nonblank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Memory summary and content must not be blank.")
        return value

    @field_validator("tags")
    @classmethod
    def normalize_tags(cls, value: list[str]) -> list[str]:
        return _clean_tags(value)

    @field_validator("source_text")
    @classmethod
    def normalize_source_text(cls, value: str | None) -> str | None:
        return value.strip() if value is not None else None


class MemoryUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    summary: str | None = Field(default=None, min_length=1, max_length=500)
    content: str | None = Field(default=None, min_length=1, max_length=20000)
    tags: list[str] | None = Field(default=None, max_length=50)

    @field_validator("summary", "content")
    @classmethod
    def require_nonblank(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        if not value:
            raise ValueError("Memory summary and content must not be blank.")
        return value

    @field_validator("tags")
    @classmethod
    def normalize_tags(cls, value: list[str] | None) -> list[str] | None:
        return _clean_tags(value) if value is not None else None

    @model_validator(mode="after")
    def require_change(self):
        if not any(getattr(self, field) is not None for field in self.model_fields_set):
            raise ValueError("Provide at least one memory field to update.")
        return self


class MemoryService:
    def __init__(self, data_dir: Path):
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.state_path = self.data_dir / "memory_mcp_state.json"
        self._lock = RLock()
        if self.state_path.exists():
            self._state = self._read(self.state_path)
        else:
            legacy = self._read(self.data_dir / "memories.json", {"items": []})
            self._state = {"items": legacy["items"]}
        self._validate_state(self._state)
        self._commit(deepcopy(self._state))

    @staticmethod
    def _read(path: Path, default=None) -> dict:
        try:
            with path.open(encoding="utf-8") as handle:
                data = json.load(handle)
        except FileNotFoundError:
            if default is not None:
                return deepcopy(default)
            raise
        if not isinstance(data, dict) or not isinstance(data.get("items"), list):
            raise ValueError(f"Invalid memory data in {path}: expected an items list.")
        return data

    @staticmethod
    def _validate_state(state: dict):
        if not isinstance(state, dict) or not isinstance(state.get("items"), list):
            raise ValueError("Invalid memory state: expected an items list.")
        seen_ids = set()
        for item in state["items"]:
            if not isinstance(item, dict):
                raise ValueError("Invalid memory state: every item must be an object.")
            memory_id = item.get("id")
            if not isinstance(memory_id, str) or not memory_id.strip():
                raise ValueError("Invalid memory state: every item must have an ID.")
            if memory_id in seen_ids:
                raise ValueError(f"Duplicate memory ID: {memory_id}")
            seen_ids.add(memory_id)
            if not isinstance(item.get("summary"), str) or not isinstance(item.get("content"), str):
                raise ValueError(f"Invalid memory fields for ID: {memory_id}")
            tags = item.get("tags", [])
            if not isinstance(tags, list) or any(not isinstance(tag, str) for tag in tags):
                raise ValueError(f"Invalid memory tags for ID: {memory_id}")

    def _commit(self, state: dict):
        self._validate_state(state)
        temporary_path = None
        try:
            with NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.data_dir, delete=False) as handle:
                temporary_path = Path(handle.name)
                json.dump(state, handle, ensure_ascii=False, indent=4)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary_path, self.state_path)
        finally:
            if temporary_path is not None:
                temporary_path.unlink(missing_ok=True)
        self._state = state

    @staticmethod
    def _now() -> str:
        return datetime.now().astimezone().isoformat(timespec="seconds")

    @staticmethod
    def _tokens(text: str) -> list[str]:
        lowered = text.casefold()
        tokens = re.findall(r"\w+", lowered, flags=re.UNICODE)
        segments = re.findall(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]+", lowered)
        for segment in segments:
            tokens.extend(segment[index:index + 2] for index in range(max(1, len(segment) - 1)))
            if len(segment) == 1:
                tokens.append(segment)
        return list(dict.fromkeys(token for token in tokens if token))

    @staticmethod
    def _search_text(item: dict) -> dict[str, str]:
        tags = " ".join(item.get("tags", []))
        return {
            "summary": str(item.get("summary", "")).casefold(),
            "content": str(item.get("content", "")).casefold(),
            "source_text": str(item.get("source_text", "")).casefold(),
            "tags": tags.casefold(),
        }

    def _rank(self, query: str, items: list[dict]) -> list[dict]:
        terms = self._tokens(query)
        if not terms:
            return []
        ranked = []
        for item in items:
            fields = self._search_text(item)
            all_text = " ".join(fields.values())
            score = sum(
                (2 if term in all_text else 0)
                + (5 if term in fields["summary"] else 0)
                + (4 if term in fields["tags"] else 0)
                + (2 if term in fields["content"] else 0)
                + (1 if term in fields["source_text"] else 0)
                for term in terms
            )
            if score:
                ranked.append((score, item.get("updated_at", ""), item))
        ranked.sort(key=lambda result: (result[0], result[1]), reverse=True)
        return [deepcopy(result[2]) for result in ranked]

    def save_memory(self, memory: MemoryInput) -> dict:
        now = self._now()
        item = {
            "id": str(uuid4()), "summary": memory.summary, "content": memory.content,
            "tags": memory.tags, "source_text": memory.source_text or memory.content,
            "created_at": now, "updated_at": now, "last_accessed_at": now,
        }
        with self._lock:
            state = deepcopy(self._state)
            state["items"].append(item)
            self._commit(state)
        return deepcopy(item)

    def search_memories(self, query: str, limit: int = 5) -> list[dict]:
        if not query.strip():
            raise ValueError("Search query must not be blank.")
        if not 1 <= limit <= 50:
            raise ValueError("limit must be between 1 and 50.")
        with self._lock:
            ranked = self._rank(query, self._state["items"])[:limit]
            if ranked:
                now = self._now()
                target_ids = {item["id"] for item in ranked}
                state = deepcopy(self._state)
                for item in state["items"]:
                    if item["id"] in target_ids:
                        item["last_accessed_at"] = now
                self._commit(state)
                for item in ranked:
                    item["last_accessed_at"] = now
            return ranked

    def list_memories(self, limit: int = 50, offset: int = 0) -> dict[str, Any]:
        if not 1 <= limit <= 200:
            raise ValueError("limit must be between 1 and 200.")
        if offset < 0:
            raise ValueError("offset must not be negative.")
        with self._lock:
            items = deepcopy(self._state["items"])
            items.sort(key=lambda item: (item.get("updated_at", ""), item["id"]), reverse=True)
            return {"items": items[offset:offset + limit], "total": len(items), "offset": offset, "limit": limit}

    def update_memory(self, memory_id: str, update: MemoryUpdate) -> dict:
        with self._lock:
            state = deepcopy(self._state)
            for item in state["items"]:
                if item["id"] == memory_id:
                    for field in update.model_fields_set:
                        value = getattr(update, field)
                        if value is not None:
                            item[field] = value
                    item["updated_at"] = self._now()
                    item["last_accessed_at"] = item["updated_at"]
                    self._commit(state)
                    return deepcopy(item)
        raise ValueError(f"Unknown memory ID: {memory_id}")

    def delete_memory(self, memory_id: str) -> dict:
        with self._lock:
            state = deepcopy(self._state)
            retained = [item for item in state["items"] if item["id"] != memory_id]
            if len(retained) == len(state["items"]):
                raise ValueError(f"Unknown memory ID: {memory_id}")
            state["items"] = retained
            self._commit(state)
        return {"deleted": memory_id}