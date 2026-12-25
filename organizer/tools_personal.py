#!/usr/bin/env python3
"""Личные инструменты: задачи (todo), заметки, список покупок, привычки и цели."""
from __future__ import annotations

import datetime as _dt

from .util import (
    WEEKDAY_SHORT_RU, advance_repeat, bool_arg, format_date, format_duration,
    format_time, format_ts, human_day, local_dt, local_tz, new_id, now_ts,
    parse_date, parse_datetime, parse_int, parse_repeat, parse_time_hhmm,
    parse_weekdays, repeat_label,
)

_PRIORITY_ALIASES = {
    "high": "high", "высокий": "high", "высокая": "high", "важно": "high", "важный": "high",
    "срочно": "high", "urgent": "high", "p1": "high", "1": "high",
    "medium": "medium", "средний": "medium", "средняя": "medium", "p2": "medium", "2": "medium",
    "normal": "normal", "обычный": "normal", "обычная": "normal", "p3": "normal", "3": "normal",
    "low": "low", "низкий": "low", "низкая": "low", "p4": "low", "4": "low",
}
_PRIORITY_RU = {"high": "высокий", "medium": "средний", "normal": "обычный", "low": "низкий"}
_PRIORITY_ORDER = {"high": 0, "medium": 1, "normal": 2, "low": 3}


def _norm_priority(value, default: str = "normal") -> str:
    if value is None or value == "":
        return default
    s = str(value).strip().lower()
    return _PRIORITY_ALIASES.get(s, default)


def _parse_tags(value) -> list[str]:
    if value is None or value == "":
        return []
    if isinstance(value, (list, tuple)):
        return [str(t).strip() for t in value if str(t).strip()]
    return [t.strip() for t in str(value).replace(";", ",").split(",") if t.strip()]


class PersonalMixin:
    # ================================================================ ЗАДАЧИ
    def _todo_view(self, t: dict, now: float) -> dict:
        out = {
            "id": t.get("id"),
            "title": t.get("title"),
            "notes": t.get("notes") or "",
            "priority": t.get("priority") or "normal",
            "priority_ru": _PRIORITY_RU.get(t.get("priority") or "normal", "обычный"),
            "project": t.get("project") or "",
            "done": bool(t.get("done")),
            "due_at": t.get("due_at"),
            "due": format_ts(t["due_at"]) if t.get("due_at") else "",
            "repeat": t.get("repeat") or "none",
            "repeat_label": repeat_label(t.get("repeat") or "none", t.get("weekdays"), t.get("interval_seconds")),
            "created_at": t.get("created_at"),
        }
        if t.get("completed_at"):
            out["completed_at"] = t["completed_at"]
        if t.get("due_at") and not t.get("done"):
            diff = float(t["due_at"]) - now
            out["due_in"] = format_duration(abs(diff))
            out["overdue"] = diff < 0
        return out

    def _todo_line(self, t: dict, now: float) -> str:
        prio = _PRIORITY_RU.get(t.get("priority") or "normal", "")
        line = ("✓ " if t.get("done") else "☐ ") + str(t.get("title") or "")
        bits = []
        if prio and t.get("priority") in ("high", "medium"):
            bits.append("приоритет: " + prio)
        if t.get("project"):
            bits.append("проект: " + str(t.get("project")))
        if t.get("due_at"):
            due_ts = float(t["due_at"])
            if t.get("done"):
                bits.append("срок " + format_ts(due_ts))
            else:
                overdue = due_ts < now
                bits.append(("просрочено: " if overdue else "срок ") + format_ts(due_ts))
        if t.get("repeat") and t.get("repeat") != "none":
            bits.append("повтор: " + repeat_label(t.get("repeat"), t.get("weekdays"), t.get("interval_seconds")))
        if bits:
            line += " (" + ", ".join(bits) + ")"
        line += f" [id {t.get('id')}]"
        return line

    def _parse_todo_due(self, args: dict, now: float):
        for key in ("due", "due_at", "deadline", "at", "when", "time"):
            if args.get(key) not in (None, ""):
                val = args.get(key)
                if key == "time" and args.get("date"):
                    val = f"{args.get('date')} {val}"
                return parse_datetime(val, now=now, future=False)
        if args.get("date") not in (None, ""):
            return parse_datetime(args.get("date"), now=now, future=False)
        if args.get("in_minutes") not in (None, ""):
            return now + parse_int(args.get("in_minutes"), 10, 1, 60 * 24 * 365) * 60
        return None

    def _apply_todo_repeat(self, item: dict, args: dict):
        repeat, interval_s = parse_repeat(args.get("repeat"), args.get("interval_minutes"))
        weekdays = parse_weekdays(args.get("weekdays") or args.get("days"))
        if weekdays and repeat == "none":
            repeat = "days"
        if str(args.get("repeat") or "").strip().lower() in ("weekdays", "будни", "по будням"):
            repeat = "weekdays"
        item["repeat"] = repeat
        item["interval_seconds"] = interval_s
        item["weekdays"] = weekdays

    def _next_todo_due(self, t: dict, now: float) -> float:
        base_ts = t.get("due_at") or now
        repeat = t.get("repeat") or "none"
        interval_s = float(t.get("interval_seconds") or 0)
        weekdays = t.get("weekdays") or []
        dt = local_dt(float(base_ts))
        for _ in range(2000):
            dt = advance_repeat(dt, repeat, interval_s, weekdays=weekdays)
            if dt.timestamp() > now + 0.2:
                return dt.timestamp()
        return now + 86400

    def tool_todo(self, args: dict) -> dict:
        args = args if isinstance(args, dict) else {}
        action = str(args.get("action") or "list").strip().lower()
        with self.lock:
            todos: list[dict] = self.data.setdefault("todos", [])
            now = self._now()
            if action in ("list", "show", "status"):
                project = str(args.get("project") or "").strip().lower()
                priority = _norm_priority(args.get("priority"), "") if args.get("priority") not in (None, "") else ""
                include_done = bool_arg(args.get("include_done", args.get("all")), False)
                period = str(args.get("period") or "").strip().lower()
                items = list(todos)
                if project:
                    items = [t for t in items if str(t.get("project") or "").lower() == project]
                if priority:
                    items = [t for t in items if t.get("priority") == priority]
                if not include_done:
                    items = [t for t in items if not t.get("done")]
                if period in ("today", "сегодня"):
                    t0 = _dt.datetime.combine(local_dt(now).date(), _dt.time.min, tzinfo=local_tz()).timestamp()
                    t1 = t0 + 86400
                    items = [t for t in items if t.get("due_at") and t0 <= float(t["due_at"]) < t1]
                elif period in ("week", "неделя", "7d"):
                    d = local_dt(now).date()
                    monday = d - _dt.timedelta(days=d.weekday())
                    t0 = _dt.datetime(monday.year, monday.month, monday.day, tzinfo=local_tz()).timestamp()
                    t1 = t0 + 7 * 86400
                    items = [t for t in items if t.get("due_at") and t0 <= float(t["due_at"]) < t1]
                elif period in ("overdue", "просрочено", "просроченные"):
                    items = [t for t in items if not t.get("done") and t.get("due_at") and float(t["due_at"]) < now]
                items.sort(key=lambda t: (
                    1 if t.get("done") else 0,
                    _PRIORITY_ORDER.get(t.get("priority") or "normal", 2),
                    float(t.get("due_at") or 1e18),
                    str(t.get("title") or "").lower(),
                ))
                views = [self._todo_view(t, now) for t in items]
                projects = sorted({str(t.get("project") or "").strip() for t in todos if str(t.get("project") or "").strip()})
                if not items:
                    msg = "Задач нет." if not todos else "Подходящих задач нет."
                else:
                    header = f"Задачи ({len(items)}):"
                    msg = header + "\n" + "\n".join(self._todo_line(t, now) for t in items[:60])
                    if len(items) > 60:
                        msg += f"\n…и ещё {len(items) - 60}."
                return self._ok(items=views, projects=projects, message=msg)
            if action in ("add", "create", "new", "set"):
                title = str(args.get("title") or args.get("text") or args.get("task") or "").strip()
                if not title:
                    return self._err("укажите название задачи (title)")
                try:
                    due = self._parse_todo_due(args, now)
                except ValueError as e:
                    return self._err(str(e))
                item = {
                    "id": new_id("td"),
                    "title": title,
                    "notes": str(args.get("notes") or args.get("description") or "").strip(),
                    "priority": _norm_priority(args.get("priority")),
                    "project": str(args.get("project") or "").strip(),
                    "due_at": due,
                    "done": False,
                    "completed_at": None,
                    "repeat": "none",
                    "interval_seconds": 0,
                    "weekdays": [],
                    "notified_due": False,
                    "created_at": now,
                    "updated_at": now,
                }
                self._apply_todo_repeat(item, args)
                todos.append(item)
                self._save_locked()
                view = self._todo_view(item, now)
                msg = f"Задача «{title}» добавлена"
                extras = []
                if view["priority"] != "normal":
                    extras.append("приоритет: " + view["priority_ru"])
                if view["due"]:
                    extras.append("срок: " + view["due"])
                if view["project"]:
                    extras.append("проект: " + view["project"])
                if view["repeat_label"] != "один раз":
                    extras.append("повтор: " + view["repeat_label"])
                if extras:
                    msg += " (" + ", ".join(extras) + ")"
                return self._ok(id=item["id"], task=view, message=msg + ".")
            if action in ("update", "edit", "change"):
                item = self._find(todos, args.get("id") or args.get("task_id"))
                if item is None:
                    return self._err("задача не найдена")
                if args.get("title") not in (None, ""):
                    item["title"] = str(args.get("title")).strip()
                if args.get("notes") is not None:
                    item["notes"] = str(args.get("notes") or "").strip()
                if any(k in args for k in ("priority",)):
                    item["priority"] = _norm_priority(args.get("priority"))
                if "project" in args:
                    item["project"] = str(args.get("project") or "").strip()
                if any(args.get(k) not in (None, "") for k in ("due", "due_at", "deadline", "at", "when", "time", "date", "in_minutes")):
                    try:
                        item["due_at"] = self._parse_todo_due(args, now)
                    except ValueError as e:
                        return self._err(str(e))
                    item["notified_due"] = False
                if any(k in args for k in ("repeat", "interval_minutes", "weekdays", "days")):
                    self._apply_todo_repeat(item, args)
                item["updated_at"] = now
                self._save_locked()
                view = self._todo_view(item, now)
                return self._ok(id=item["id"], task=view, message="Задача изменена: " + self._todo_line(item, now))
            if action in ("done", "complete", "check", "finish"):
                item = self._find(todos, args.get("id") or args.get("task_id"))
                if item is None:
                    return self._err("задача не найдена")
                item["done"] = True
                item["completed_at"] = now
                item["updated_at"] = now
                msg = f"Задача «{item['title']}» выполнена."
                next_view = None
                if item.get("repeat") and item.get("repeat") != "none":
                    nxt_due = self._next_todo_due(item, now)
                    nxt = {
                        "id": new_id("td"),
                        "title": item["title"],
                        "notes": item.get("notes") or "",
                        "priority": item.get("priority") or "normal",
                        "project": item.get("project") or "",
                        "due_at": nxt_due,
                        "done": False,
                        "completed_at": None,
                        "repeat": item.get("repeat"),
                        "interval_seconds": item.get("interval_seconds") or 0,
                        "weekdays": list(item.get("weekdays") or []),
                        "notified_due": False,
                        "created_at": now,
                        "updated_at": now,
                    }
                    todos.append(nxt)
                    next_view = self._todo_view(nxt, now)
                    msg += f" Следующий повтор: {next_view['due']} (id {nxt['id']})."
                self._save_locked()
                view = self._todo_view(item, now)
                return self._ok(id=item["id"], task=view, next_task=next_view, message=msg)
            if action in ("undone", "uncomplete", "reopen", "uncheck"):
                item = self._find(todos, args.get("id") or args.get("task_id"))
                if item is None:
                    return self._err("задача не найдена")
                item["done"] = False
                item["completed_at"] = None
                item["updated_at"] = now
                self._save_locked()
                return self._ok(id=item["id"], task=self._todo_view(item, now), message=f"Задача «{item['title']}» возвращена в работу.")
            if action in ("snooze", "postpone"):
                item = self._find(todos, args.get("id") or args.get("task_id"))
                if item is None:
                    return self._err("задача не найдена")
                minutes = parse_int(args.get("minutes", 60), 60, 1, 60 * 24 * 30)
                item["due_at"] = now + minutes * 60
                item["notified_due"] = False
                item["updated_at"] = now
                self._save_locked()
                view = self._todo_view(item, now)
                return self._ok(id=item["id"], task=view, message=f"Срок задачи перенесён на {view['due']}.")
            if action in ("delete", "remove", "del"):
                item = self._remove_id(todos, args.get("id") or args.get("task_id"))
                if item is None:
                    return self._err("задача не найдена")
                self._save_locked()
                return self._ok(id=item["id"], message=f"Задача «{item['title']}» удалена.")
            if action in ("clear_done", "clear_completed"):
                before = len(todos)
                todos[:] = [t for t in todos if not t.get("done")]
                self._save_locked()
                return self._ok(message=f"Удалено выполненных задач: {before - len(todos)}.")
            if action in ("clear", "delete_all"):
                count = len(todos)
                todos.clear()
                self._save_locked()
                return self._ok(message=f"Удалено задач: {count}.")
            return self._err(f"неизвестное действие todo: {action}")

    # ================================================================ ЗАМЕТКИ
    def _find_note(self, notes: list[dict], args: dict) -> dict | None:
        nid = args.get("id") or args.get("note_id")
        item = self._find(notes, nid)
        if item is not None:
            return item
        title = str(args.get("title") or "").strip().lower()
        if title:
            matches = [n for n in notes if str(n.get("title") or "").strip().lower() == title]
            if len(matches) == 1:
                return matches[0]
        return None

    def _note_preview(self, n: dict) -> str:
        text = " ".join(str(n.get("text") or "").split())
        return text[:120] + ("…" if len(text) > 120 else "")

    def tool_notes(self, args: dict) -> dict:
        args = args if isinstance(args, dict) else {}
        action = str(args.get("action") or "list").strip().lower()
        with self.lock:
            notes: list[dict] = self.data.setdefault("notes", [])
            now = self._now()
            if action in ("list", "show", "status", "search", "find"):
                query = str(args.get("query") or args.get("q") or args.get("search") or "").strip().lower()
                items = list(notes)
                if query:
                    items = [
                        n for n in items
                        if query in str(n.get("title") or "").lower()
                        or query in str(n.get("text") or "").lower()
                        or any(query in str(t).lower() for t in (n.get("tags") or []))
                    ]
                items.sort(key=lambda n: float(n.get("updated_at") or 0), reverse=True)
                views = [{
                    "id": n.get("id"), "title": n.get("title"), "preview": self._note_preview(n),
                    "tags": list(n.get("tags") or []), "updated_at": n.get("updated_at"),
                    "updated": format_ts(n["updated_at"]) if n.get("updated_at") else "",
                } for n in items]
                if not items:
                    msg = "Заметок нет." if not notes else f"По запросу «{query}» заметок не найдено."
                else:
                    msg = "Заметки:\n" + "\n".join(
                        f"- {v['title']} [id {v['id']}]" + (f" ({', '.join(v['tags'])})" if v["tags"] else "") + f" — {v['preview']}"
                        for v in views[:40]
                    )
                return self._ok(items=views, message=msg)
            if action in ("add", "create", "new", "set"):
                text = str(args.get("text") or args.get("content") or args.get("body") or "").strip()
                if not text:
                    return self._err("укажите текст заметки (text)")
                title = str(args.get("title") or args.get("name") or "").strip()
                if not title:
                    first = next((ln.strip() for ln in text.splitlines() if ln.strip()), "Заметка")
                    title = first[:60] + ("…" if len(first) > 60 else "")
                item = {
                    "id": new_id("nt"),
                    "title": title,
                    "text": text,
                    "tags": _parse_tags(args.get("tags")),
                    "created_at": now,
                    "updated_at": now,
                }
                # если заметка с таким же заголовком уже есть и передан replace — обновим
                if bool_arg(args.get("replace"), False):
                    existing = next((n for n in notes if str(n.get("title") or "").lower() == title.lower()), None)
                    if existing is not None:
                        existing["text"] = text
                        existing["updated_at"] = now
                        if "tags" in args:
                            existing["tags"] = _parse_tags(args.get("tags"))
                        self._save_locked()
                        return self._ok(id=existing["id"], note={"id": existing["id"], "title": existing["title"], "text": existing["text"]},
                                        message=f"Заметка «{existing['title']}» обновлена.")
                notes.append(item)
                self._save_locked()
                return self._ok(id=item["id"], note={"id": item["id"], "title": item["title"], "text": item["text"], "tags": item["tags"]},
                                message=f"Заметка «{title}» сохранена (id {item['id']}).")
            if action in ("get", "read", "open", "show_note"):
                item = self._find_note(notes, args)
                if item is None:
                    return self._err("заметка не найдена")
                return self._ok(
                    id=item["id"], note={
                        "id": item["id"], "title": item["title"], "text": item["text"],
                        "tags": list(item.get("tags") or []),
                        "updated": format_ts(item["updated_at"]) if item.get("updated_at") else "",
                    },
                    message=f"Заметка «{item['title']}»:\n{item['text']}",
                )
            if action in ("update", "edit", "change", "append"):
                item = self._find_note(notes, args)
                if item is None:
                    return self._err("заметка не найдена")
                if action == "append" or args.get("append") not in (None, ""):
                    add = args.get("append") if isinstance(args.get("append"), str) else (args.get("text") or args.get("content") or "")
                    add = str(add).strip()
                    if add:
                        item["text"] = (str(item.get("text") or "").rstrip() + "\n" + add).strip()
                elif args.get("text") is not None or args.get("content") is not None:
                    item["text"] = str(args.get("text") if args.get("text") is not None else args.get("content")).strip()
                if args.get("title") not in (None, ""):
                    item["title"] = str(args.get("title")).strip()
                if "tags" in args:
                    item["tags"] = _parse_tags(args.get("tags"))
                item["updated_at"] = now
                self._save_locked()
                return self._ok(id=item["id"], note={"id": item["id"], "title": item["title"], "text": item["text"]},
                                message=f"Заметка «{item['title']}» обновлена.")
            if action in ("delete", "remove", "del"):
                item = self._remove_id(notes, args.get("id") or args.get("note_id"))
                if item is None:
                    item = self._find_note(notes, args)
                    if item is not None:
                        notes.remove(item)
                if item is None:
                    return self._err("заметка не найдена")
                self._save_locked()
                return self._ok(id=item["id"], message=f"Заметка «{item.get('title')}» удалена.")
            if action in ("clear", "delete_all"):
                count = len(notes)
                notes.clear()
                self._save_locked()
                return self._ok(message=f"Удалено заметок: {count}.")
            return self._err(f"неизвестное действие notes: {action}")

    # ======================================================= СПИСОК ПОКУПОК
    def _shopping_find(self, items: list[dict], args: dict) -> dict | None:
        item = self._find(items, args.get("id") or args.get("item_id"))
        if item is not None:
            return item
        name = str(args.get("name") or args.get("item") or args.get("text") or "").strip().lower()
        if not name:
            return None
        exact = [it for it in items if str(it.get("name") or "").strip().lower() == name]
        if len(exact) == 1:
            return exact[0]
        part = [it for it in items if name in str(it.get("name") or "").lower()]
        if len(part) == 1:
            return part[0]
        return None

    def _shopping_entries(self, args: dict) -> list[dict]:
        entries: list[dict] = []
        raw_items = args.get("items")
        if isinstance(raw_items, (list, tuple)):
            for it in raw_items:
                if isinstance(it, dict):
                    name = str(it.get("name") or it.get("item") or it.get("title") or "").strip()
                    qty = str(it.get("qty") or it.get("quantity") or "").strip()
                    if name:
                        entries.append({"name": name, "qty": qty})
                else:
                    name = str(it).strip()
                    if name:
                        entries.append({"name": name, "qty": str(args.get("qty") or "").strip()})
        raw = args.get("name") or args.get("item") or args.get("text")
        if raw not in (None, ""):
            qty = str(args.get("qty") or args.get("quantity") or "").strip()
            s = str(raw).strip()
            for part in [p.strip() for p in s.replace("\n", ",").replace(";", ",").split(",") if p.strip()]:
                # "2 кг картошки" / "молоко 2 л" — оставляем как есть, qty отдельно
                entries.append({"name": part, "qty": qty})
        # убрать дубли в одном запросе
        seen: set[str] = set()
        out: list[dict] = []
        for e in entries:
            key = e["name"].lower()
            if key in seen:
                continue
            seen.add(key)
            out.append(e)
        return out

    def tool_shopping(self, args: dict) -> dict:
        args = args if isinstance(args, dict) else {}
        action = str(args.get("action") or "list").strip().lower()
        with self.lock:
            items: list[dict] = self.data.setdefault("shopping", [])
            now = self._now()
            if action in ("list", "show", "status"):
                only_open = bool_arg(args.get("only_open"), False)
                shown = [it for it in items if not only_open or not it.get("done")]
                views = [{
                    "id": it.get("id"), "name": it.get("name"), "qty": it.get("qty") or "",
                    "done": bool(it.get("done")),
                } for it in shown]
                open_items = [it for it in items if not it.get("done")]
                bought = [it for it in items if it.get("done")]

                def fmt(it: dict) -> str:
                    q = f" — {it.get('qty')}" if it.get("qty") else ""
                    return f"{it.get('name')}{q}"

                if not items:
                    msg = "Список покупок пуст."
                else:
                    parts = []
                    if open_items:
                        parts.append("купить: " + ", ".join(fmt(it) for it in open_items))
                    if bought and not only_open:
                        parts.append("куплено: " + ", ".join(fmt(it) for it in bought))
                    msg = "Список покупок: " + "; ".join(parts) + "."
                return self._ok(items=views, message=msg)
            if action in ("add", "create", "new", "put"):
                entries = self._shopping_entries(args)
                if not entries:
                    return self._err("укажите, что добавить в список покупок (name или items)")
                added: list[str] = []
                for e in entries:
                    existing = next((it for it in items if str(it.get("name") or "").lower() == e["name"].lower()), None)
                    if existing is not None:
                        if existing.get("done"):
                            existing["done"] = False
                            existing["done_at"] = None
                        if e["qty"]:
                            existing["qty"] = e["qty"]
                        existing["updated_at"] = now
                        added.append(existing["name"])
                    else:
                        it = {
                            "id": new_id("sh"), "name": e["name"], "qty": e["qty"],
                            "done": False, "created_at": now, "updated_at": now,
                        }
                        items.append(it)
                        added.append(it["name"])
                self._save_locked()
                return self._ok(added=added, message="Добавлено в список покупок: " + ", ".join(added) + ".")
            if action in ("remove", "delete", "del"):
                entry = self._shopping_find(items, args)
                if entry is None:
                    return self._err("позиция не найдена в списке покупок")
                items.remove(entry)
                self._save_locked()
                return self._ok(id=entry["id"], message=f"Убрано из списка покупок: {entry.get('name')}.")
            if action in ("done", "check", "bought", "complete"):
                entry = self._shopping_find(items, args)
                if entry is None:
                    return self._err("позиция не найдена в списке покупок")
                entry["done"] = True
                entry["done_at"] = now
                entry["updated_at"] = now
                self._save_locked()
                return self._ok(id=entry["id"], message=f"Отмечено купленным: {entry.get('name')}.")
            if action in ("undone", "uncheck", "reopen"):
                entry = self._shopping_find(items, args)
                if entry is None:
                    return self._err("позиция не найдена в списке покупок")
                entry["done"] = False
                entry["done_at"] = None
                entry["updated_at"] = now
                self._save_locked()
                return self._ok(id=entry["id"], message=f"Возвращено в список: {entry.get('name')}.")
            if action in ("update", "edit", "rename"):
                entry = self._shopping_find(items, args)
                if entry is None:
                    return self._err("позиция не найдена в списке покупок")
                if args.get("name") not in (None, ""):
                    entry["name"] = str(args.get("name")).strip()
                if "qty" in args or "quantity" in args:
                    entry["qty"] = str(args.get("qty") if "qty" in args else args.get("quantity") or "").strip()
                entry["updated_at"] = now
                self._save_locked()
                return self._ok(id=entry["id"], message=f"Позиция изменена: {entry.get('name')}.")
            if action in ("clear_bought", "clear_done", "clear_bought_only"):
                before = len(items)
                items[:] = [it for it in items if not it.get("done")]
                self._save_locked()
                return self._ok(message=f"Убрано купленного: {before - len(items)}.")
            if action in ("clear", "clear_all", "delete_all"):
                count = len(items)
                items.clear()
                self._save_locked()
                return self._ok(message=f"Список покупок очищен ({count}).")
            return self._err(f"неизвестное действие shopping: {action}")

    # ============================================================== ПРИВЫЧКИ
    def _habit_stats(self, h: dict, today: _dt.date, now: float) -> dict:
        hist = {str(k): int(v) for k, v in (h.get("history") or {}).items() if str(k)}
        dates = sorted(_dt.date.fromisoformat(k) for k in hist if hist[k] > 0) if hist else []
        # текущая серия (сегодня или вчера)
        streak = 0
        cur = today if hist.get(today.isoformat(), 0) > 0 else today - _dt.timedelta(days=1)
        while cur.isoformat() in hist and hist.get(cur.isoformat(), 0) > 0:
            streak += 1
            cur -= _dt.timedelta(days=1)
        # лучшая серия
        best = 0
        run = 0
        prev = None
        for d in dates:
            if prev is not None and (d - prev).days == 1:
                run += 1
            else:
                run = 1
            best = max(best, run)
            prev = d
        week_start = today - _dt.timedelta(days=today.weekday())
        week_count = sum(1 for d in dates if week_start <= d <= week_start + _dt.timedelta(days=6))
        done_today = hist.get(today.isoformat(), 0) > 0
        return {
            "done_today": done_today,
            "streak": streak,
            "best_streak": best,
            "week_count": week_count,
            "target_per_week": int(h.get("target_per_week") or 7),
            "total_done": len(dates),
            "history": hist,
        }

    def _habit_view(self, h: dict, today: _dt.date, now: float, days: int = 30) -> dict:
        st = self._habit_stats(h, today, now)
        hist = st.pop("history")
        if days > 0:
            threshold = today - _dt.timedelta(days=days - 1)
            hist = {k: v for k, v in hist.items() if k >= threshold.isoformat()}
        return {
            "id": h.get("id"), "name": h.get("name"), "unit": h.get("unit") or "",
            "notes": h.get("notes") or "", "remind_time": h.get("remind_time") or "",
            **st, "history": hist,
        }

    def tool_habits(self, args: dict) -> dict:
        args = args if isinstance(args, dict) else {}
        action = str(args.get("action") or "list").strip().lower()
        with self.lock:
            habits: list[dict] = self.data.setdefault("habits", [])
            now = self._now()
            today = local_dt(now).date()
            if action in ("list", "show", "status"):
                if not habits:
                    return self._ok(items=[], message="Привычки не добавлены.")
                views = [self._habit_view(h, today, now, parse_int(args.get("days", 30), 30, 0, 365)) for h in habits]
                names = {"пн": "пн", "вт": "вт", "ср": "ср", "чт": "чт", "пт": "пт", "сб": "сб", "вс": "вс"}
                lines = []
                for v in views:
                    mark = "✓" if v["done_today"] else "☐"
                    line = f"{mark} {v['name']} — сегодня {'выполнено' if v['done_today'] else 'не выполнено'}, серия {v['streak']} дн., за неделю {v['week_count']}/{v['target_per_week']}"
                    if v.get("remind_time"):
                        line += f", напоминание в {v['remind_time']}"
                    line += f" [id {v['id']}]"
                    lines.append(line)
                return self._ok(items=views, message="Привычки:\n" + "\n".join(lines))
            if action in ("add", "create", "new", "set"):
                name = str(args.get("name") or args.get("title") or args.get("text") or "").strip()
                if not name:
                    return self._err("укажите название привычки (name)")
                target = parse_int(args.get("target_per_week", args.get("target", args.get("times_per_week", 7))), 7, 1, 70)
                remind = ""
                if args.get("remind_time") not in (None, ""):
                    try:
                        hh, mm = parse_time_hhmm(args.get("remind_time"))
                        remind = f"{hh:02d}:{mm:02d}"
                    except ValueError as e:
                        return self._err(str(e))
                item = {
                    "id": new_id("hb"),
                    "name": name,
                    "unit": str(args.get("unit") or "").strip(),
                    "target_per_week": target,
                    "notes": str(args.get("notes") or "").strip(),
                    "remind_time": remind or None,
                    "history": {},
                    "last_reminded": None,
                    "created_at": now,
                    "updated_at": now,
                }
                habits.append(item)
                self._save_locked()
                msg = f"Привычка «{name}» добавлена (цель: {target} раз в неделю)."
                if remind:
                    msg += f" Напоминание в {remind}."
                return self._ok(id=item["id"], habit=self._habit_view(item, today, now), message=msg)
            if action in ("update", "edit", "change"):
                item = self._find(habits, args.get("id") or args.get("habit_id"))
                if item is None:
                    item = next((h for h in habits if str(h.get("name") or "").lower() == str(args.get("name") or "").strip().lower()), None)
                if item is None:
                    return self._err("привычка не найдена")
                if args.get("name") not in (None, ""):
                    item["name"] = str(args.get("name")).strip()
                if args.get("target_per_week") not in (None, "") or args.get("target") not in (None, ""):
                    item["target_per_week"] = parse_int(args.get("target_per_week", args.get("target")), 7, 1, 70)
                if args.get("unit") is not None:
                    item["unit"] = str(args.get("unit") or "").strip()
                if args.get("notes") is not None:
                    item["notes"] = str(args.get("notes") or "").strip()
                if "remind_time" in args:
                    if args.get("remind_time") in (None, ""):
                        item["remind_time"] = None
                    else:
                        try:
                            hh, mm = parse_time_hhmm(args.get("remind_time"))
                            item["remind_time"] = f"{hh:02d}:{mm:02d}"
                        except ValueError as e:
                            return self._err(str(e))
                item["updated_at"] = now
                self._save_locked()
                return self._ok(id=item["id"], habit=self._habit_view(item, today, now), message=f"Привычка «{item['name']}» изменена.")
            if action in ("check", "done", "mark", "complete"):
                item = self._find(habits, args.get("id") or args.get("habit_id"))
                if item is None:
                    item = next((h for h in habits if str(h.get("name") or "").lower() == str(args.get("name") or "").strip().lower()), None)
                if item is None:
                    return self._err("привычка не найдена")
                d = parse_date(args.get("date") or "сегодня", now)
                if d > today:
                    return self._err("нельзя отметить привычку на будущую дату")
                hist = item.setdefault("history", {})
                count = parse_int(args.get("count", 1), 1, 1, 1000)
                hist[d.isoformat()] = count
                item["updated_at"] = now
                self._save_locked()
                view = self._habit_view(item, today, now)
                return self._ok(
                    id=item["id"], habit=view,
                    message=f"Привычка «{item['name']}» отмечена на {d.strftime('%d.%m')}. Серия: {view['streak']} дн., за неделю {view['week_count']}/{view['target_per_week']}.",
                )
            if action in ("uncheck", "undo", "unmark", "remove_mark"):
                item = self._find(habits, args.get("id") or args.get("habit_id"))
                if item is None:
                    item = next((h for h in habits if str(h.get("name") or "").lower() == str(args.get("name") or "").strip().lower()), None)
                if item is None:
                    return self._err("привычка не найдена")
                d = parse_date(args.get("date") or "сегодня", now)
                hist = item.setdefault("history", {})
                if d.isoformat() in hist:
                    hist.pop(d.isoformat(), None)
                    item["updated_at"] = now
                    self._save_locked()
                    return self._ok(id=item["id"], habit=self._habit_view(item, today, now),
                                    message=f"Отметка за {d.strftime('%d.%m')} снята.")
                return self._ok(id=item["id"], habit=self._habit_view(item, today, now),
                                message=f"За {d.strftime('%d.%m')} отметки не было.")
            if action in ("history", "stats"):
                item = self._find(habits, args.get("id") or args.get("habit_id"))
                if item is None:
                    item = next((h for h in habits if str(h.get("name") or "").lower() == str(args.get("name") or "").strip().lower()), None)
                if item is None:
                    return self._err("привычка не найдена")
                days = parse_int(args.get("days", 30), 30, 1, 365)
                view = self._habit_view(item, today, now, days)
                done_days = sorted(view["history"].keys())
                tail = ", ".join(done_days[-14:]) if done_days else "нет отметок"
                msg = (
                    f"«{item['name']}»: серия {view['streak']} дн. (лучшая {view['best_streak']}), "
                    f"за неделю {view['week_count']}/{view['target_per_week']}, всего {view['total_done']}. "
                    f"Последние отметки: {tail}."
                )
                return self._ok(id=item["id"], habit=view, message=msg)
            if action in ("delete", "remove", "del"):
                item = self._remove_id(habits, args.get("id") or args.get("habit_id"))
                if item is None:
                    item = next((h for h in habits if str(h.get("name") or "").lower() == str(args.get("name") or "").strip().lower()), None)
                    if item is not None:
                        habits.remove(item)
                if item is None:
                    return self._err("привычка не найдена")
                self._save_locked()
                return self._ok(id=item["id"], message=f"Привычка «{item['name']}» удалена.")
            return self._err(f"неизвестное действие habits: {action}")

    # ================================================================= ЦЕЛИ
    def _goal_view(self, g: dict, now: float) -> dict:
        out = {
            "id": g.get("id"), "title": g.get("title"),
            "description": g.get("description") or "",
            "progress": float(g.get("progress") or 0),
            "done": bool(g.get("done")),
            "deadline_at": g.get("deadline_at"),
            "deadline": format_ts(g["deadline_at"]) if g.get("deadline_at") else "",
        }
        if g.get("target_value") is not None:
            out["target_value"] = g.get("target_value")
            out["current_value"] = float(g.get("current_value") or 0)
            out["unit"] = g.get("unit") or ""
        if g.get("deadline_at") and not g.get("done"):
            diff = float(g["deadline_at"]) - now
            out["days_left"] = int(diff // 86400)
            out["overdue"] = diff < 0
        return out

    def _goal_line(self, g: dict, now: float) -> str:
        v = self._goal_view(g, now)
        line = f"{v['title']} — {round(v['progress'])}%"
        if v.get("target_value") is not None:
            line += f" ({v['current_value']:g}/{v['target_value']:g} {v.get('unit') or ''})".rstrip()
        if v.get("deadline"):
            line += f", срок {v['deadline']}"
            if v.get("overdue"):
                line += " (просрочено)"
            elif v.get("days_left") is not None and not v.get("done"):
                line += f" (осталось {v['days_left']} дн.)"
        if v.get("done"):
            line += " ✓"
        line += f" [id {v['id']}]"
        return line

    def tool_goals(self, args: dict) -> dict:
        args = args if isinstance(args, dict) else {}
        action = str(args.get("action") or "list").strip().lower()
        with self.lock:
            goals: list[dict] = self.data.setdefault("goals", [])
            now = self._now()
            if action in ("list", "show", "status"):
                show_done = bool_arg(args.get("include_done", args.get("all")), True)
                items = [g for g in goals if show_done or not g.get("done")]
                views = [self._goal_view(g, now) for g in items]
                if not items:
                    msg = "Целей нет." if not goals else "Активных целей нет."
                else:
                    msg = "Цели:\n" + "\n".join(self._goal_line(g, now) for g in items)
                return self._ok(items=views, message=msg)
            if action in ("add", "create", "new", "set"):
                title = str(args.get("title") or args.get("name") or args.get("text") or "").strip()
                if not title:
                    return self._err("укажите название цели (title)")
                progress = float(args.get("progress") or 0)
                progress = max(0.0, min(100.0, progress))
                target_val = args.get("target_value", args.get("target"))
                current_val = args.get("current_value", args.get("current", 0))
                try:
                    target_num = float(target_val) if target_val not in (None, "") and str(target_val).replace(".", "").replace(",", "").replace("-", "").isdigit() else None
                except Exception:
                    target_num = None
                if target_num is not None:
                    try:
                        cur_num = float(str(current_val).replace(",", ".")) if current_val not in (None, "") else 0.0
                    except Exception:
                        cur_num = 0.0
                    if target_num > 0:
                        progress = max(0.0, min(100.0, cur_num / target_num * 100.0))
                deadline = None
                raw_deadline = args.get("deadline") or args.get("due") or args.get("until")
                if raw_deadline not in (None, ""):
                    try:
                        deadline = parse_datetime(raw_deadline, now=now, future=False)
                        if isinstance(raw_deadline, str) and ":" not in raw_deadline and not str(raw_deadline).strip().lower().startswith("через"):
                            # дедлайн на дату — до конца дня
                            d = local_dt(deadline).date()
                            deadline = _dt.datetime(d.year, d.month, d.day, 23, 59, tzinfo=local_tz()).timestamp()
                    except ValueError as e:
                        return self._err(str(e))
                item = {
                    "id": new_id("gl"),
                    "title": title,
                    "description": str(args.get("description") or args.get("notes") or "").strip(),
                    "progress": progress,
                    "done": progress >= 100.0,
                    "target_value": target_num,
                    "current_value": (float(str(current_val).replace(",", ".")) if target_num is not None and current_val not in (None, "") else (0.0 if target_num is not None else None)),
                    "unit": str(args.get("unit") or "").strip(),
                    "deadline_at": deadline,
                    "created_at": now,
                    "updated_at": now,
                }
                if item["done"]:
                    item["completed_at"] = now
                goals.append(item)
                self._save_locked()
                return self._ok(id=item["id"], goal=self._goal_view(item, now),
                                message="Цель добавлена: " + self._goal_line(item, now))
            if action in ("update", "edit", "change", "progress", "set_progress"):
                item = self._find(goals, args.get("id") or args.get("goal_id"))
                if item is None:
                    return self._err("цель не найдена")
                if args.get("title") not in (None, ""):
                    item["title"] = str(args.get("title")).strip()
                if args.get("description") is not None:
                    item["description"] = str(args.get("description") or "").strip()
                if args.get("target_value") not in (None, "") or args.get("target") not in (None, ""):
                    raw_t = args.get("target_value", args.get("target"))
                    try:
                        item["target_value"] = float(str(raw_t).replace(",", "."))
                    except Exception:
                        pass
                if args.get("current_value") not in (None, "") or args.get("current") not in (None, ""):
                    raw_c = args.get("current_value", args.get("current"))
                    try:
                        item["current_value"] = float(str(raw_c).replace(",", "."))
                    except Exception:
                        pass
                if args.get("progress") not in (None, ""):
                    item["progress"] = max(0.0, min(100.0, float(args.get("progress"))))
                elif item.get("target_value"):
                    item["progress"] = max(0.0, min(100.0, float(item.get("current_value") or 0) / float(item["target_value"]) * 100.0))
                if args.get("add_progress") not in (None, ""):
                    item["progress"] = max(0.0, min(100.0, float(item.get("progress") or 0) + float(args.get("add_progress"))))
                if item.get("target_value") and args.get("progress") not in (None, "") and args.get("current_value") in (None, "") and args.get("current") in (None, ""):
                    item["current_value"] = round(float(item["target_value"]) * float(item["progress"]) / 100.0, 3)
                if "deadline" in args or "due" in args or "until" in args:
                    raw_deadline = args.get("deadline") or args.get("due") or args.get("until")
                    if raw_deadline in (None, ""):
                        item["deadline_at"] = None
                    else:
                        try:
                            deadline = parse_datetime(raw_deadline, now=now, future=False)
                            d = local_dt(deadline).date()
                            item["deadline_at"] = _dt.datetime(d.year, d.month, d.day, 23, 59, tzinfo=local_tz()).timestamp()
                        except ValueError as e:
                            return self._err(str(e))
                if "unit" in args:
                    item["unit"] = str(args.get("unit") or "").strip()
                if item.get("progress", 0) >= 100:
                    item["done"] = True
                    item.setdefault("completed_at", now)
                elif "progress" in args or "current_value" in args or "current" in args:
                    item["done"] = False
                    item.pop("completed_at", None)
                item["updated_at"] = now
                self._save_locked()
                return self._ok(id=item["id"], goal=self._goal_view(item, now),
                                message="Цель обновлена: " + self._goal_line(item, now))
            if action in ("complete", "done", "finish"):
                item = self._find(goals, args.get("id") or args.get("goal_id"))
                if item is None:
                    return self._err("цель не найдена")
                item["progress"] = 100.0
                item["done"] = True
                item["completed_at"] = now
                item["updated_at"] = now
                if item.get("target_value") is not None:
                    item["current_value"] = item["target_value"]
                self._save_locked()
                return self._ok(id=item["id"], goal=self._goal_view(item, now), message=f"Цель «{item['title']}» достигнута!")
            if action in ("reopen", "undone"):
                item = self._find(goals, args.get("id") or args.get("goal_id"))
                if item is None:
                    return self._err("цель не найдена")
                item["done"] = False
                item["progress"] = min(float(item.get("progress") or 99), 99.0)
                item.pop("completed_at", None)
                item["updated_at"] = now
                self._save_locked()
                return self._ok(id=item["id"], goal=self._goal_view(item, now), message=f"Цель «{item['title']}» снова активна.")
            if action in ("delete", "remove", "del"):
                item = self._remove_id(goals, args.get("id") or args.get("goal_id"))
                if item is None:
                    return self._err("цель не найдена")
                self._save_locked()
                return self._ok(id=item["id"], message=f"Цель «{item['title']}» удалена.")
            return self._err(f"неизвестное действие goals: {action}")

    # ------------------------------------------ уведомления по задачам/привычкам
    def _tick_personal_locked(self, now: float, out: list[dict]) -> bool:
        changed = False
        for t in self.data.get("todos") or []:
            if t.get("done") or t.get("notified_due") or not t.get("due_at"):
                continue
            if float(t["due_at"]) > now + 0.2:
                continue
            title = str(t.get("title") or "Задача")
            self._push_notification(
                out, kind="todo", title="Задача", text=f"Срок задачи: {title}",
                speak=f"Напоминание о задаче. {title}.",
                voice=True, sound=True, sound_kind="chime", ref_id=t.get("id") or "",
            )
            t["notified_due"] = True
            changed = True
        today = local_dt(now).date().isoformat()
        cur_hm = local_dt(now).strftime("%H:%M")
        for h in self.data.get("habits") or []:
            remind = h.get("remind_time")
            if not remind:
                continue
            if str(remind) > cur_hm:
                continue
            if h.get("last_reminded") == today:
                continue
            h["last_reminded"] = today
            changed = True
            if (h.get("history") or {}).get(today):
                continue
            name = str(h.get("name") or "Привычка")
            self._push_notification(
                out, kind="habit", title="Привычка", text=f"Пора выполнить: {name}",
                speak=f"Напоминание о привычке. {name}.",
                voice=True, sound=True, sound_kind="chime", ref_id=h.get("id") or "",
            )
        return changed
