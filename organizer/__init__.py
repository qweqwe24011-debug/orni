#!/usr/bin/env python3
"""Планировщик голосового ассистента (будильники, таймеры, календарь, задачи и т.д.)."""
from __future__ import annotations

from .core import Organizer, get_organizer, organizer_path

TOOL_METHODS = {
    "alarm": "tool_alarm",
    "timer": "tool_timer",
    "stopwatch": "tool_stopwatch",
    "reminder": "tool_reminder",
    "calendar": "tool_calendar",
    "todo": "tool_todo",
    "notes": "tool_notes",
    "shopping": "tool_shopping",
    "habits": "tool_habits",
    "goals": "tool_goals",
}

ORGANIZER_TOOLS = tuple(TOOL_METHODS.keys())


def execute_tool(name: str, args: dict | None = None) -> dict:
    method = TOOL_METHODS.get(name)
    if method is None:
        return {"ok": False, "error": f"неизвестный инструмент планировщика: {name}"}
    try:
        org = get_organizer()
        fn = getattr(org, method)
        return fn(args if isinstance(args, dict) else {})
    except Exception as e:
        return {"ok": False, "error": f"ошибка инструмента {name}: {e}"}


__all__ = [
    "Organizer", "get_organizer", "organizer_path", "execute_tool",
    "ORGANIZER_TOOLS", "TOOL_METHODS",
]
