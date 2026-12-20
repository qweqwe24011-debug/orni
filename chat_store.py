#!/usr/bin/env python3
"""Хранилище истории чатов голосового ассистента (локальный JSON-файл)."""
from __future__ import annotations

import copy
import json
import os
import threading
import time
import uuid

DEFAULT_PATH = os.path.expanduser("~/.config/voice-assistant/chats.json")
MAX_CHATS = 200


def new_chat() -> dict:
    now = time.time()
    return {
        "id": uuid.uuid4().hex[:12],
        "title": "",
        "created_at": now,
        "updated_at": now,
        "messages": [],
        "context_used": 0,
    }


def _clean_chat(raw) -> dict | None:
    if not isinstance(raw, dict):
        return None
    cid = str(raw.get("id") or "").strip()
    if not cid:
        return None
    messages = []
    for m in raw.get("messages") or []:
        if not isinstance(m, dict):
            continue
        role = m.get("role")
        content = m.get("content")
        if role in ("user", "assistant") and isinstance(content, str) and content.strip():
            item = {"role": role, "content": content}
            if role == "assistant":
                srcs = []
                for src in m.get("sources") or []:
                    if not isinstance(src, dict):
                        continue
                    url = str(src.get("url") or "").strip()
                    if not url:
                        continue
                    srcs.append({
                        "title": str(src.get("title") or url).strip()[:200],
                        "url": url[:500],
                    })
                if srcs:
                    item["sources"] = srcs[:8]
            messages.append(item)
    try:
        created = float(raw.get("created_at") or time.time())
        updated = float(raw.get("updated_at") or created)
        ctx = int(raw.get("context_used") or 0)
    except (TypeError, ValueError):
        created = updated = time.time()
        ctx = 0
    return {
        "id": cid,
        "title": str(raw.get("title") or "").strip(),
        "created_at": created,
        "updated_at": updated,
        "messages": messages,
        "context_used": max(0, ctx),
    }


class ChatStore:
    """Список чатов, отсортированный по времени обновления (новые сверху)."""

    def __init__(self, path: str | None = None):
        self.path = path or os.environ.get("VOICE_ASSISTANT_CHATS", DEFAULT_PATH)
        self.lock = threading.RLock()
        self._chats: list[dict] = []
        self._load()

    # ------------------------------------------------------------- загрузка
    def _load(self):
        with self.lock:
            self._chats = []
            try:
                with open(self.path, encoding="utf-8") as f:
                    data = json.load(f)
            except Exception:
                return
            raw_list = data.get("chats") if isinstance(data, dict) else data
            if not isinstance(raw_list, list):
                return
            seen = set()
            for raw in raw_list:
                c = _clean_chat(raw)
                if c is None or c["id"] in seen or not c["messages"]:
                    continue
                seen.add(c["id"])
                self._chats.append(c)
            self._chats.sort(key=lambda c: c.get("updated_at") or 0, reverse=True)
            del self._chats[MAX_CHATS:]

    def _save_locked(self):
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"version": 1, "chats": self._chats}, f, ensure_ascii=False, indent=2)
            os.replace(tmp, self.path)
        except Exception:
            pass

    # -------------------------------------------------------------- запросы
    def summaries(self) -> list[dict]:
        with self.lock:
            return [
                {
                    "id": c["id"],
                    "title": c["title"] or self._auto_title(c),
                    "created_at": c["created_at"],
                    "updated_at": c["updated_at"],
                    "count": len(c["messages"]),
                }
                for c in self._chats
            ]

    @staticmethod
    def _auto_title(chat: dict) -> str:
        for m in chat.get("messages") or []:
            if m.get("role") == "user":
                t = " ".join((m.get("content") or "").split())
                if t:
                    return t[:44] + ("…" if len(t) > 44 else "")
        return "Диалог"

    def get(self, chat_id: str) -> dict | None:
        with self.lock:
            for c in self._chats:
                if c["id"] == chat_id:
                    return copy.deepcopy(c)
        return None

    def latest(self) -> dict | None:
        with self.lock:
            if not self._chats:
                return None
            return copy.deepcopy(self._chats[0])

    def upsert(self, chat: dict):
        chat = _clean_chat(chat)
        if chat is None or not chat["messages"]:
            return
        if not chat["title"]:
            chat["title"] = self._auto_title(chat)
        with self.lock:
            self._chats = [c for c in self._chats if c["id"] != chat["id"]]
            self._chats.append(chat)
            self._chats.sort(key=lambda c: c.get("updated_at") or 0, reverse=True)
            del self._chats[MAX_CHATS:]
            self._save_locked()

    def delete(self, chat_id: str) -> bool:
        with self.lock:
            before = len(self._chats)
            self._chats = [c for c in self._chats if c["id"] != chat_id]
            if len(self._chats) == before:
                return False
            self._save_locked()
            return True
