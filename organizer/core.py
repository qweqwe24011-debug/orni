#!/usr/bin/env python3
"""Ядро планировщика: JSON-хранилище, общий замок, фоновый поток и tick()."""
from __future__ import annotations

import copy
import json
import os
import threading
import time

from .tools_calendar import CalendarMixin
from .tools_personal import PersonalMixin
from .tools_schedule import ScheduleMixin
from .util import new_id, now_ts

DEFAULT_PATH = "~/.config/voice-assistant/organizer.json"


def organizer_path() -> str:
    raw = os.environ.get("VOICE_ASSISTANT_ORGANIZER") or DEFAULT_PATH
    return os.path.abspath(os.path.expanduser(raw))


def _default_data() -> dict:
    return {
        "version": 1,
        "alarms": [],
        "timers": [],
        "stopwatches": [],
        "reminders": [],
        "events": [],
        "calendar_sources": [],
        "calendar_cache": {},
        "event_reminders_fired": {},
        "todos": [],
        "notes": [],
        "shopping": [],
        "habits": [],
        "goals": [],
        "notifications": [],
    }


class Organizer(ScheduleMixin, CalendarMixin, PersonalMixin):
    """Локальное хранилище и планировщик. Потокобезопасен (RLock)."""

    def __init__(self, path: str | None = None, on_notify=None):
        self.path = os.path.abspath(os.path.expanduser(path)) if path else organizer_path()
        self.lock = threading.RLock()
        self._notify = on_notify
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.data = self._load()

    # ------------------------------------------------------------ хранилище
    def _load(self) -> dict:
        base = _default_data()
        try:
            with open(self.path, encoding="utf-8") as f:
                loaded = json.load(f)
            if isinstance(loaded, dict):
                for key, val in loaded.items():
                    if key in base and isinstance(val, type(base[key])):
                        base[key] = val
                # сохранить нестандартные ключи, если появятся
                for key, val in loaded.items():
                    if key not in base:
                        base[key] = val
        except Exception:
            pass
        return base

    def _save_locked(self):
        try:
            os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.data, f, ensure_ascii=False, indent=2)
            try:
                os.chmod(tmp, 0o600)
            except OSError:
                pass
            os.replace(tmp, self.path)
        except Exception:
            pass

    def reload(self):
        with self.lock:
            self.data = self._load()

    # -------------------------------------------------------------- утилиты
    def _now(self) -> float:
        return time.time()

    @staticmethod
    def _ok(**kwargs) -> dict:
        out = {"ok": True}
        out.update(kwargs)
        return out

    @staticmethod
    def _err(message: str, **kwargs) -> dict:
        out = {"ok": False, "error": str(message)}
        out.update(kwargs)
        return out

    @staticmethod
    def _find(items: list[dict], item_id) -> dict | None:
        if item_id is None:
            return None
        key = str(item_id).strip().lower()
        if not key:
            return None
        for it in items:
            if str(it.get("id") or "").lower() == key:
                return it
            if key.startswith("#") and str(it.get("id") or "").lower() == key[1:]:
                return it
        # префикс id
        matches = [it for it in items if str(it.get("id") or "").lower().startswith(key)]
        if len(matches) == 1:
            return matches[0]
        return None

    def _remove_id(self, items: list[dict], item_id) -> dict | None:
        it = self._find(items, item_id)
        if it is None:
            return None
        items.remove(it)
        return it

    def _push_notification(self, out: list[dict], **payload):
        ts = now_ts()
        item = {
            "id": new_id("n"),
            "kind": payload.get("kind") or "notification",
            "title": str(payload.get("title") or "Уведомление"),
            "text": str(payload.get("text") or ""),
            "speak": str(payload.get("speak") or ""),
            "voice": bool(payload.get("voice", True)),
            "sound": bool(payload.get("sound", True)),
            "sound_kind": payload.get("sound_kind") or "chime",
            "ref_id": payload.get("ref_id") or "",
            "created_at": ts,
        }
        out.append(item)
        return item

    # -------------------------------------------------------------- рассылка
    def set_notify(self, callback):
        self._notify = callback

    def start(self):
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="organizer", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        t = self._thread
        if t is not None and t.is_alive():
            t.join(timeout=1.5)
        self._thread = None

    def _loop(self):
        while not self._stop.is_set():
            try:
                self.tick()
            except Exception:
                pass
            self._stop.wait(0.3)

    # -------------------------------------------------------------- проверка
    def tick(self, now=None) -> list[dict]:
        """Проверить все сроки. Вернуть список сработавших уведомлений."""
        current = now_ts(now)
        with self.lock:
            out: list[dict] = []
            changed = False
            for hook_name in (
                "_tick_alarms_locked",
                "_tick_timers_locked",
                "_tick_reminders_locked",
                "_tick_calendar_locked",
                "_tick_personal_locked",
            ):
                hook = getattr(self, hook_name, None)
                if hook is None:
                    continue
                try:
                    if hook(current, out):
                        changed = True
                except Exception:
                    pass
            if out:
                hist = self.data.setdefault("notifications", [])
                for item in out:
                    hist.append(copy.deepcopy(item))
                if len(hist) > 200:
                    del hist[:-200]
                changed = True
            if changed:
                self._save_locked()
        notify = self._notify
        if notify is not None:
            for item in out:
                try:
                    notify(dict(item))
                except Exception:
                    pass
        return out

    # ----------------------------------------------------- состояние для API
    def snapshot(self, now=None) -> dict:
        current = now_ts(now)
        with self.lock:
            active_timers = []
            for t in self.data.get("timers") or []:
                item = copy.deepcopy(t)
                if item.get("running") and item.get("ends_at"):
                    item["remaining_s"] = max(0, int(round(item["ends_at"] - current)))
                else:
                    item["remaining_s"] = int(round(item.get("remaining_s") or 0))
                active_timers.append(item)
            reminders = [
                copy.deepcopy(r) for r in self.data.get("reminders") or []
                if r.get("enabled", True)
            ]
            alarms = [
                copy.deepcopy(a) for a in self.data.get("alarms") or []
                if a.get("enabled", True)
            ]
            todos = [
                copy.deepcopy(t) for t in self.data.get("todos") or []
                if not t.get("done")
            ]
            upcoming = self._all_events_locked(current, current + 7 * 86400, include_external=False)
            return {
                "ok": True,
                "alarms": alarms,
                "timers": active_timers,
                "reminders": reminders,
                "events": [self._event_view(e) for e in upcoming[:50]],
                "todos_open": len(todos),
                "todos": todos[:50],
                "notes": len(self.data.get("notes") or []),
                "shopping_open": sum(1 for s in self.data.get("shopping") or [] if not s.get("done")),
                "habits": copy.deepcopy(self.data.get("habits") or []),
                "goals": copy.deepcopy(self.data.get("goals") or []),
                "notifications": copy.deepcopy((self.data.get("notifications") or [])[-30:]),
            }

    def recent_notifications(self, limit: int = 50) -> list[dict]:
        with self.lock:
            items = copy.deepcopy(self.data.get("notifications") or [])
        return items[-max(1, int(limit)):]


_DEFAULT: Organizer | None = None
_DEFAULT_LOCK = threading.Lock()


def get_organizer(path: str | None = None, on_notify=None) -> Organizer:
    global _DEFAULT
    if path is not None:
        return Organizer(path=path, on_notify=on_notify)
    with _DEFAULT_LOCK:
        if _DEFAULT is None or _DEFAULT.path != organizer_path():
            _DEFAULT = Organizer(on_notify=on_notify)
        elif on_notify is not None:
            _DEFAULT.set_notify(on_notify)
        return _DEFAULT
