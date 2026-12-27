"""44. Правила и макросы: «когда X — сделай Y», планировщик, cron/systemd и автозапуск.

Правила, макросы и история запусков хранятся локально в
~/.config/voice-assistant/extra.json (права 600; путь меняется переменной
VOICE_ASSISTANT_EXTRA). Фоновый поток-планировщик запускается при старте
приложения (backend.py) или при добавлении правила; его можно отключить
переменной VOICE_ASSISTANT_AUTOMATION_SCHEDULER=0.

Триггеры правил:
* cron — «минута час день месяц день_недели»;
* interval — каждые N секунд/минут/часов;
* daily — ежедневно (или по дням недели) в HH:MM;
* once — один раз в указанную дату-время;
* event — по событию (action=emit_event);
* file — изменение/появление/исчезновение файла;
* manual — только вручную.

Действия: command (команда оболочки), tool (вызов любого инструмента
ассистента), notify (уведомление/озвучка), speak (озвучить), http (HTTP-запрос),
macro (запустить макрос), backup (запустить задание бэкапа).
"""
from __future__ import annotations

import copy
import datetime as _dt
import json
import os
import re
import shlex
import subprocess
import sys
import threading
import time
import uuid

from ._common import (
    ExtraToolError, _CONFIG_LOCK, clean_list, clean_text, config_path,
    load_config, redact_all, save_config, valid_name,
)
from system_tools import _as_float, _as_int, _resolve_path, _run, _trim, _truthy, _which, _workspace_dir

PROJECT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_MAX_ACTIONS = 40
_MAX_DEPTH = 5
_HISTORY_LIMIT = 60

_SCHED_LOCK = threading.RLock()
_SCHEDULER: dict = {"thread": None, "stop": None, "started_at": None, "last_tick": None, "last_error": ""}
_RUNNING_RULES: set[str] = set()
_RUNNING_MACROS: set[str] = set()
_NOTIFY_CB = None
_TLS = threading.local()


# ------------------------------------------------------------------ конфиг
def _auto_cfg(cfg: dict) -> dict:
    v = cfg.get("automation")
    if not isinstance(v, dict):
        v = {}
    if not isinstance(v.get("rules"), dict):
        v["rules"] = {}
    if not isinstance(v.get("macros"), dict):
        v["macros"] = {}
    if not isinstance(v.get("history"), list):
        v["history"] = []
    cfg["automation"] = v
    return v


def _save_auto(cfg: dict) -> None:
    save_config(cfg)


def _load_auto() -> tuple[dict, dict]:
    cfg = load_config()
    return cfg, _auto_cfg(cfg)


def _public_action(act: dict) -> dict:
    out = copy.deepcopy(act)
    # Маскируем секретные параметры в описании действия.
    def walk(x):
        if isinstance(x, dict):
            for k, v in list(x.items()):
                lk = str(k).lower()
                if any(s in lk for s in ("password", "token", "secret", "api_key", "apikey")):
                    if isinstance(v, str) and v:
                        x[k] = "***"
                else:
                    walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)
    walk(out)
    return out


def _public_trigger(t: dict) -> dict:
    return copy.deepcopy(t)


def _public_rule(r: dict) -> dict:
    out = {
        "id": r.get("id"),
        "name": r.get("name"),
        "enabled": bool(r.get("enabled", True)),
        "trigger": _public_trigger(r.get("trigger") or {"type": "manual"}),
        "actions": [_public_action(a) for a in (r.get("actions") or [])],
        "created_at": r.get("created_at"),
        "updated_at": r.get("updated_at"),
        "last_run": r.get("last_run"),
        "last_ok": r.get("last_ok"),
        "last_error": redact_all(r.get("last_error") or ""),
        "run_count": r.get("run_count", 0),
        "next_run": r.get("next_run") or "",
        "systemd_timer": r.get("systemd_timer") or None,
        "cron_installed": bool(r.get("cron_installed")),
        "autostart": bool(r.get("autostart")),
    }
    return out


def _public_macro(m: dict) -> dict:
    return {
        "name": m.get("name"),
        "description": m.get("description") or "",
        "actions": [_public_action(a) for a in (m.get("actions") or [])],
        "created_at": m.get("created_at"),
        "updated_at": m.get("updated_at"),
        "run_count": m.get("run_count", 0),
        "last_run": m.get("last_run"),
        "last_ok": m.get("last_ok"),
    }


# ------------------------------------------------------------------ cron / время
_CRON_MONTHS = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}
_CRON_DOWS = {
    "sun": 0, "mon": 1, "tue": 2, "wed": 3, "thu": 4, "fri": 5, "sat": 6,
}
_CRON_RANGES = ((0, 59), (0, 23), (1, 31), (1, 12), (0, 7))


def _parse_cron_field(field: str, lo: int, hi: int, names: dict | None = None,
                      allow_sunday7: bool = False) -> set[int]:
    out: set[int] = set()
    field = str(field or "").strip().lower()
    if not field:
        raise ExtraToolError("пустое поле cron-выражения")
    for part in field.split(","):
        part = part.strip()
        if not part:
            raise ExtraToolError(f"некорректное cron-выражение: {field!r}")
        step = 1
        if "/" in part:
            base, step_s = part.split("/", 1)
            try:
                step = int(step_s)
            except Exception:
                raise ExtraToolError(f"некорректный шаг cron: {part!r}")
            if step <= 0 or step > 10000:
                raise ExtraToolError(f"некорректный шаг cron: {part!r}")
        else:
            base = part
        if base == "*":
            start, end = lo, hi
        elif "-" in base:
            a_s, b_s = base.split("-", 1)
            a = _cron_atom(a_s, names)
            b = _cron_atom(b_s, names)
            if a is None or b is None or a > b:
                raise ExtraToolError(f"некорректный диапазон cron: {part!r}")
            start, end = a, b
        else:
            val = _cron_atom(base, names)
            if val is None:
                raise ExtraToolError(f"некорректное значение cron: {part!r}")
            if "/" in part:
                start, end = val, hi
            else:
                start = end = val
        if start < lo or end > hi:
            raise ExtraToolError(f"значение вне диапазона {lo}..{hi} в cron: {part!r}")
        for v in range(start, end + 1, step):
            out.add(v)
    if allow_sunday7 and 7 in out:
        out.discard(7)
        out.add(0)
    return out


def _cron_atom(s: str, names: dict | None) -> int | None:
    s = s.strip().lower()
    if names and s in names:
        return names[s]
    if re.fullmatch(r"\d+", s):
        return int(s)
    return None


def parse_cron(expr: str) -> dict:
    s = clean_text(expr, 200)
    if not s:
        raise ExtraToolError("укажите cron-выражение (5 полей: минута час день месяц день_недели)")
    if s.startswith("cron "):
        s = s[5:].strip()
    parts = s.split()
    if len(parts) != 5:
        raise ExtraToolError(
            f"cron-выражение должно содержать 5 полей (сейчас {len(parts)}): {s!r}"
        )
    minute = _parse_cron_field(parts[0], 0, 59)
    hour = _parse_cron_field(parts[1], 0, 23)
    dom = _parse_cron_field(parts[2], 1, 31)
    month = _parse_cron_field(parts[3], 1, 12, _CRON_MONTHS)
    dow = _parse_cron_field(parts[4], 0, 7, _CRON_DOWS, allow_sunday7=True)
    return {
        "expr": " ".join(parts), "minute": sorted(minute), "hour": sorted(hour),
        "dom": sorted(dom), "month": sorted(month), "dow": sorted(dow),
        "dom_star": parts[2].strip() == "*", "dow_star": parts[4].strip() == "*",
    }


def _cron_match(parsed: dict, dt: _dt.datetime) -> bool:
    if dt.minute not in parsed["minute"] or dt.hour not in parsed["hour"]:
        return False
    if dt.month not in parsed["month"]:
        return False
    dom_ok = dt.day in parsed["dom"]
    # Python: понедельник=0; cron: воскресенье=0.
    cron_dow = (dt.weekday() + 1) % 7
    dow_ok = cron_dow in parsed["dow"]
    if parsed["dom_star"] and parsed["dow_star"]:
        return True
    if parsed["dom_star"]:
        return dow_ok
    if parsed["dow_star"]:
        return dom_ok
    return dom_ok or dow_ok


def _local_now(now: _dt.datetime | None = None) -> _dt.datetime:
    if now is None:
        return _dt.datetime.now().astimezone().replace(microsecond=0)
    if now.tzinfo is None:
        return now.replace(tzinfo=_dt.datetime.now().astimezone().tzinfo, microsecond=0)
    return now.astimezone().replace(microsecond=0)


def cron_next(expr_or_parsed, after: _dt.datetime | None = None) -> _dt.datetime | None:
    parsed = parse_cron(expr_or_parsed) if isinstance(expr_or_parsed, str) else expr_or_parsed
    cur = _local_now(after)
    cur = cur.replace(second=0, microsecond=0) + _dt.timedelta(minutes=1)
    limit = cur + _dt.timedelta(days=366 * 5)
    # Быстрый перебор по дням и часам, чтобы не крутить минуты впустую.
    while cur <= limit:
        if cur.month not in parsed["month"]:
            # перейти к началу следующего месяца
            if cur.month == 12:
                cur = cur.replace(year=cur.year + 1, month=1, day=1, hour=0, minute=0)
            else:
                cur = cur.replace(month=cur.month + 1, day=1, hour=0, minute=0)
            continue
        dom_ok = cur.day in parsed["dom"]
        cron_dow = (cur.weekday() + 1) % 7
        dow_ok = cron_dow in parsed["dow"]
        if parsed["dom_star"] and parsed["dow_star"]:
            day_ok = True
        elif parsed["dom_star"]:
            day_ok = dow_ok
        elif parsed["dow_star"]:
            day_ok = dom_ok
        else:
            day_ok = dom_ok or dow_ok
        if not day_ok:
            cur = (cur + _dt.timedelta(days=1)).replace(hour=0, minute=0)
            continue
        if cur.hour not in parsed["hour"]:
            nxt_h = None
            for h in parsed["hour"]:
                if h > cur.hour:
                    nxt_h = h
                    break
            if nxt_h is None:
                cur = (cur + _dt.timedelta(days=1)).replace(hour=0, minute=0)
            else:
                cur = cur.replace(hour=nxt_h, minute=0)
            continue
        if cur.minute not in parsed["minute"]:
            nxt_m = None
            for m in parsed["minute"]:
                if m > cur.minute:
                    nxt_m = m
                    break
            if nxt_m is None:
                cur = (cur + _dt.timedelta(hours=1)).replace(minute=0)
            else:
                cur = cur.replace(minute=nxt_m)
            continue
        return cur
    return None


def _fmt_dt(dt: _dt.datetime | None) -> str:
    if dt is None:
        return ""
    return dt.isoformat(timespec="seconds")


def _parse_dt(raw) -> _dt.datetime:
    s = clean_text(raw, 80)
    if not s:
        raise ExtraToolError("укажите дату и время")
    try:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
            dt = _dt.datetime.strptime(s, "%Y-%m-%d").replace(hour=9, minute=0)
        elif re.fullmatch(r"\d{1,2}:\d{2}", s):
            dt = _dt.datetime.strptime(s, "%H:%M").replace(year=1970, month=1, day=1)
        else:
            dt = _dt.datetime.fromisoformat(s.replace("Z", "+00:00").replace(" ", "T"))
    except Exception:
        raise ExtraToolError(f"не удалось разобрать дату-время: {s!r} (нужен ISO, например 2026-01-31 09:00)")
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=_dt.datetime.now().astimezone().tzinfo)
    return dt


def _parse_duration_seconds(raw) -> int:
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        return int(raw)
    s = clean_text(raw, 80).lower().replace(",", ".")
    if not s:
        raise ExtraToolError("укажите интервал")
    m = re.match(r"^(\d+(?:\.\d+)?)\s*([a-zа-яё]*)$", s)
    if not m:
        raise ExtraToolError(f"не удалось разобрать интервал: {raw!r} (примеры: 30s, 5m, 2h, 1d)")
    val = float(m.group(1))
    unit = m.group(2)
    mult = 1
    if unit.startswith(("s", "с", "sec")):
        mult = 1
    elif unit.startswith(("m", "м", "min")):
        mult = 60
    elif unit.startswith(("h", "ч", "hour")):
        mult = 3600
    elif unit.startswith(("d", "д", "day")):
        mult = 86400
    elif unit == "":
        mult = 1
    else:
        raise ExtraToolError(f"неизвестная единица интервала: {unit!r}")
    return max(1, int(round(val * mult)))


_WEEKDAY_ALIASES = {
    "пн": 0, "понедельник": 0, "mon": 0, "monday": 0, "0": 0, "1": 0,
    "вт": 1, "вторник": 1, "tue": 1, "tuesday": 1, "2": 1,
    "ср": 2, "среда": 2, "wed": 2, "wednesday": 2, "3": 2,
    "чт": 3, "четверг": 3, "thu": 3, "thursday": 3, "4": 3,
    "пт": 4, "пятница": 4, "fri": 4, "friday": 4, "5": 4,
    "сб": 5, "суббота": 5, "sat": 5, "saturday": 5, "6": 5,
    "вс": 6, "воскресенье": 6, "sun": 6, "sunday": 6, "7": 6,
}


def _parse_weekdays(raw) -> list[int]:
    if raw in (None, "", "*"):
        return []
    items = raw if isinstance(raw, (list, tuple)) else re.split(r"[,;\s]+", str(raw))
    out: list[int] = []
    for it in items:
        s = str(it).strip().lower()
        if not s:
            continue
        if s in _WEEKDAY_ALIASES:
            d = _WEEKDAY_ALIASES[s]
            if d not in out:
                out.append(d)
            continue
        # диапазон пн-пт / 1-5
        if "-" in s:
            a, b = s.split("-", 1)
            if a in _WEEKDAY_ALIASES and b in _WEEKDAY_ALIASES:
                lo, hi = _WEEKDAY_ALIASES[a], _WEEKDAY_ALIASES[b]
                for d in range(lo, hi + 1):
                    if d not in out:
                        out.append(d)
                continue
        raise ExtraToolError(f"некорректный день недели: {it!r} (пн..вс или 0..6, 0=пн)")
    return sorted(out)


def _parse_hhmm(raw) -> tuple[int, int]:
    s = clean_text(raw, 20)
    m = re.fullmatch(r"(\d{1,2})[:.\-](\d{2})", s)
    if not m:
        raise ExtraToolError(f"укажите время в формате ЧЧ:ММ, получено: {raw!r}")
    h, mi = int(m.group(1)), int(m.group(2))
    if not (0 <= h <= 23 and 0 <= mi <= 59):
        raise ExtraToolError(f"некорректное время: {raw!r}")
    return h, mi


def normalize_trigger(raw, args: dict | None = None) -> dict:
    args = args if isinstance(args, dict) else {}
    if raw is None:
        raw = args.get("trigger")
    if raw is None:
        raw = args.get("when")
    if raw is None:
        if args.get("cron") or args.get("schedule"):
            raw = {"type": "cron", "cron": args.get("cron") or args.get("schedule")}
        elif args.get("every") is not None or args.get("interval") is not None:
            raw = {"type": "interval", "every": args.get("every") if args.get("every") is not None else args.get("interval")}
        elif args.get("time") and (args.get("days") is not None or args.get("weekdays") is not None):
            raw = {"type": "daily", "time": args.get("time"), "days": args.get("days") or args.get("weekdays")}
        elif args.get("time"):
            raw = {"type": "daily", "time": args.get("time")}
        elif args.get("at"):
            raw = {"type": "once", "at": args.get("at")}
        elif args.get("event"):
            raw = {"type": "event", "event": args.get("event")}
        else:
            raw = {"type": "manual"}
    if isinstance(raw, str):
        s = raw.strip()
        low = s.lower()
        if low.startswith(("cron ", "cron:")):
            return normalize_trigger({"type": "cron", "cron": s.split(":", 1)[1] if ":" in s else s[5:]})
        parts = s.split()
        if len(parts) == 5 and all(re.fullmatch(r"[0-9*/,\-a-zA-Z]+", p) for p in parts):
            return normalize_trigger({"type": "cron", "cron": s})
        if low.startswith(("every ", "каждые ", "каждую ")):
            return normalize_trigger({"type": "interval", "every": s.split(None, 1)[1]})
        if low.startswith(("every", "interval:")):
            return normalize_trigger({"type": "interval", "every": s.split(":", 1)[-1].strip()})
        if low.startswith(("event:", "событие:")):
            return normalize_trigger({"type": "event", "event": s.split(":", 1)[1].strip()})
        if low.startswith(("at:", "once:")):
            return normalize_trigger({"type": "once", "at": s.split(":", 1)[1].strip()})
        if low.startswith("file:"):
            return normalize_trigger({"type": "file", "path": s.split(":", 1)[1].strip()})
        if low in ("manual", "вручную", "none", "нет"):
            return {"type": "manual"}
        # "daily 09:00" / "ежедневно 09:00"
        m = re.match(r"^(daily|ежедневно|каждый\s+день|weekly|еженедельно)\s+(.+)$", low)
        if m:
            return normalize_trigger({"type": "daily", "time": m.group(2).strip()})
        # просто "09:00"
        if re.fullmatch(r"\d{1,2}[:.]\d{2}", low):
            return normalize_trigger({"type": "daily", "time": low})
        # просто интервал "5m"
        if re.fullmatch(r"\d+(?:\.\d+)?\s*[a-zа-яё]+", low):
            return normalize_trigger({"type": "interval", "every": low})
        raise ExtraToolError(
            "не удалось разобрать триггер when; примеры: '*/5 * * * *', 'daily 09:00', "
            "'every 10m', 'event:backup_done', 'file:/path/watch.txt', 'manual'"
        )
    if not isinstance(raw, dict):
        raise ExtraToolError("trigger/when должен быть объектом или строкой")
    t = str(raw.get("type") or raw.get("kind") or "").strip().lower()
    if not t:
        if raw.get("cron") or raw.get("schedule"):
            t = "cron"
        elif raw.get("every") is not None or raw.get("interval") is not None:
            t = "interval"
        elif raw.get("event"):
            t = "event"
        elif raw.get("path") or raw.get("file"):
            t = "file"
        elif raw.get("time"):
            t = "daily"
        elif raw.get("at"):
            t = "once"
        else:
            t = "manual"
    aliases = {
        "schedule": "cron", "расписание": "cron",
        "every": "interval", "интервал": "interval",
        "time": "daily", "ежедневно": "daily", "weekly": "daily",
        "at": "once", "date": "once", "однажды": "once",
        "событие": "event", "watch": "file", "file_change": "file", "файл": "file",
        "вручную": "manual", "none": "manual",
    }
    t = aliases.get(t, t)
    now = _local_now()
    if t == "cron":
        expr = raw.get("cron") or raw.get("schedule") or raw.get("expr") or raw.get("expression")
        parsed = parse_cron(expr)
        return {"type": "cron", "cron": parsed["expr"], "timezone": "local"}
    if t == "interval":
        val = raw.get("seconds")
        if val is None:
            val = raw.get("every")
        if val is None:
            val = raw.get("interval")
        if val is None:
            val = raw.get("minutes")
            if val is not None:
                val = f"{val}m"
        seconds = _parse_duration_seconds(val)
        if seconds < 1 or seconds > 366 * 86400:
            raise ExtraToolError("интервал должен быть от 1 секунды до 366 дней")
        return {"type": "interval", "seconds": seconds}
    if t == "daily":
        time_s = raw.get("time") or raw.get("at") or raw.get("when")
        h, mi = _parse_hhmm(time_s)
        days = raw.get("weekdays")
        if days is None:
            days = raw.get("days")
        return {
            "type": "daily", "time": f"{h:02d}:{mi:02d}",
            "weekdays": _parse_weekdays(days),
        }
    if t == "once":
        raw_at = raw.get("at") or raw.get("datetime") or raw.get("date") or raw.get("when")
        dt = _parse_dt(raw_at)
        return {"type": "once", "at": _fmt_dt(dt)}
    if t == "event":
        ev = clean_text(raw.get("event") or raw.get("name"), 120)
        if not ev:
            raise ExtraToolError("укажите имя события (event)")
        if any(c.isspace() for c in ev):
            raise ExtraToolError("имя события не должно содержать пробелов")
        return {"type": "event", "event": ev}
    if t == "file":
        raw_path = raw.get("path") or raw.get("file")
        if raw_path in (None, ""):
            raise ExtraToolError("укажите путь к файлу/папке для наблюдения (path)")
        path = _resolve_path(str(raw_path), default_dir=_workspace_dir())
        mode = str(raw.get("watch") or raw.get("mode") or "change").strip().lower()
        aliases_w = {
            "изменение": "change", "change": "change", "changed": "change", "modify": "change",
            "появился": "exists", "exists": "exists", "appear": "exists", "create": "exists",
            "исчез": "missing", "missing": "missing", "disappear": "missing", "delete": "missing",
        }
        mode = aliases_w.get(mode, mode)
        if mode not in ("change", "exists", "missing"):
            raise ExtraToolError("watch должен быть change, exists или missing")
        return {"type": "file", "path": path, "watch": mode}
    if t in ("manual", "none"):
        return {"type": "manual"}
    raise ExtraToolError(
        f"неизвестный тип триггера: {t} (cron, interval, daily, once, event, file, manual)"
    )


def compute_next(trigger: dict, after: _dt.datetime | None = None, *,
                 last_fired_key: str = "") -> str:
    now = _local_now(after)
    t = trigger.get("type")
    if t == "cron":
        dt = cron_next(trigger["cron"], now)
        return _fmt_dt(dt)
    if t == "interval":
        return _fmt_dt(now + _dt.timedelta(seconds=int(trigger.get("seconds") or 60)))
    if t == "daily":
        h, mi = _parse_hhmm(trigger["time"])
        days = trigger.get("weekdays") or []
        for add in range(0, 9):
            day = (now + _dt.timedelta(days=add)).date()
            if days and day.weekday() not in days:
                continue
            cand = _dt.datetime.combine(day, _dt.time(h, mi), tzinfo=now.tzinfo)
            if cand > now:
                return _fmt_dt(cand)
        return ""
    if t == "once":
        try:
            at = _parse_dt(trigger["at"])
        except ExtraToolError:
            return ""
        if at.tzinfo is None:
            at = at.replace(tzinfo=now.tzinfo)
        if at > now:
            return _fmt_dt(at)
        return ""
    return ""


def _initial_watch_state(trigger: dict) -> dict:
    path = trigger.get("path") or ""
    if not path:
        return {}
    try:
        st = os.stat(path)
        return {"exists": True, "mtime": st.st_mtime_ns, "size": st.st_size}
    except Exception:
        return {"exists": False, "mtime": 0, "size": 0}


def _check_file_trigger(trigger: dict, state: dict) -> tuple[bool, dict]:
    path = trigger.get("path") or ""
    state = state if isinstance(state, dict) else {}
    try:
        st = os.stat(path)
        exists, mtime, size = True, st.st_mtime_ns, st.st_size
    except Exception:
        exists, mtime, size = False, 0, 0
    was = bool(state.get("exists", False))
    mode = trigger.get("watch") or "change"
    fire = False
    if mode == "change":
        if exists and was and (mtime != state.get("mtime") or size != state.get("size")):
            fire = True
        elif exists and not was and not state:
            # первичное состояние не считается изменением
            fire = False
        elif exists and not was and state:
            fire = True
    elif mode == "exists":
        fire = exists and not was
    elif mode == "missing":
        fire = (not exists) and was
    return fire, {"exists": exists, "mtime": mtime, "size": size}


# ------------------------------------------------------------------ действия
def _norm_action(raw) -> dict:
    if isinstance(raw, str):
        s = raw.strip()
        if not s:
            raise ExtraToolError("пустое действие")
        low = s.lower()
        if low.startswith("notify:"):
            return {"type": "notify", "title": "Орнит", "text": s.split(":", 1)[1].strip()}
        if low.startswith("speak:"):
            return {"type": "speak", "text": s.split(":", 1)[1].strip()}
        if low.startswith("tool:"):
            rest = s.split(":", 1)[1].strip()
            parts = rest.split(None, 1)
            name = parts[0]
            args_raw = parts[1] if len(parts) > 1 else "{}"
            try:
                a = json.loads(args_raw)
            except Exception:
                raise ExtraToolError("действие tool: укажите JSON аргументов после имени инструмента")
            return {"type": "tool", "name": name, "args": a if isinstance(a, dict) else {}}
        if low.startswith(("cmd:", "command:", "shell:")):
            return {"type": "command", "command": s.split(":", 1)[1].strip()}
        return {"type": "command", "command": s}
    if not isinstance(raw, dict):
        raise ExtraToolError("действие должно быть строкой или объектом")
    a = copy.deepcopy(raw)
    t = str(a.get("type") or a.get("kind") or a.get("do") or "").strip().lower()
    aliases = {
        "cmd": "command", "shell": "command", "run": "command", "команда": "command",
        "exec": "command", "bash": "command",
        "tool": "tool", "инструмент": "tool", "call": "tool",
        "notify": "notify", "notification": "notify", "уведомление": "notify",
        "speak": "speak", "say": "speak", "voice": "speak", "озвучить": "speak",
        "http": "http", "request": "http", "webhook": "http", "api": "http",
        "macro": "macro", "макрос": "macro",
        "backup": "backup", "бэкап": "backup",
        "rule": "rule", "run_rule": "rule",
        "sleep": "sleep", "пауза": "sleep",
    }
    if not t:
        if "command" in a or "cmd" in a or "shell" in a:
            t = "command"
        elif "tool" in a or "name" in a and "args" in a:
            t = "tool"
        elif "url" in a:
            t = "http"
        elif "text" in a or "message" in a:
            t = "speak"
        else:
            raise ExtraToolError("в действии не указан тип (type): command, tool, notify, speak, http, macro, backup")
    t = aliases.get(t, t)
    if t == "command":
        cmd = a.get("command") or a.get("cmd") or a.get("shell") or a.get("run")
        cmd = str(cmd or "").strip()
        if not cmd:
            raise ExtraToolError("действие command: укажите command")
        out = {"type": "command", "command": cmd}
        if a.get("cwd"):
            out["cwd"] = str(a["cwd"])
        if a.get("timeout") is not None:
            out["timeout"] = _as_int(a.get("timeout"), 60, 1, 1800)
        return out
    if t == "tool":
        name = clean_text(a.get("name") or a.get("tool"), 80)
        if not name:
            raise ExtraToolError("действие tool: укажите имя инструмента (name)")
        ta = a.get("args")
        if ta is None:
            ta = a.get("arguments")
        if ta is None:
            ta = a.get("params") or {}
        if isinstance(ta, str):
            try:
                ta = json.loads(ta)
            except Exception:
                raise ExtraToolError("действие tool: args должен быть объектом JSON")
        if not isinstance(ta, dict):
            raise ExtraToolError("действие tool: args должен быть объектом")
        return {"type": "tool", "name": name, "args": ta}
    if t == "notify":
        title = clean_text(a.get("title") or "Орнит", 200) or "Орнит"
        text = str(a.get("text") or a.get("message") or a.get("body") or "").strip()
        if not text:
            text = title
        out = {
            "type": "notify", "title": title, "text": text,
            "speak": str(a.get("speak") or "").strip(),
            "sound": _truthy(a.get("sound"), True),
            "voice": _truthy(a.get("voice"), True),
            "kind": clean_text(a.get("kind") or "notification", 40) or "notification",
            "sound_kind": clean_text(a.get("sound_kind") or "chime", 40) or "chime",
        }
        return out
    if t == "speak":
        text = str(a.get("text") or a.get("message") or "").strip()
        if not text:
            raise ExtraToolError("действие speak: укажите текст (text)")
        return {"type": "speak", "text": text, "play": _truthy(a.get("play"), True)}
    if t == "http":
        inner = {k: v for k, v in a.items() if k not in ("type", "kind", "do")}
        if not inner.get("url"):
            raise ExtraToolError("действие http: укажите url")
        if not inner.get("action"):
            inner["action"] = "webhook" if a.get("webhook") else "request"
        return {"type": "http", "args": inner}
    if t == "macro":
        name = clean_text(a.get("name") or a.get("macro"), 120)
        if not name:
            raise ExtraToolError("действие macro: укажите имя макроса (name)")
        params = a.get("params") or a.get("args") or {}
        if not isinstance(params, dict):
            raise ExtraToolError("действие macro: params должен быть объектом")
        return {"type": "macro", "name": name, "params": params}
    if t == "backup":
        inner = {k: v for k, v in a.items() if k not in ("type", "kind", "do")}
        inner.setdefault("action", "run")
        name = inner.get("name") or inner.get("job")
        if name:
            inner["name"] = name
            inner["job"] = name
        return {"type": "backup", "args": inner}
    if t == "rule":
        rid = clean_text(a.get("id") or a.get("rule") or a.get("name"), 120)
        if not rid:
            raise ExtraToolError("действие rule: укажите id правила")
        return {"type": "rule", "id": rid}
    if t == "sleep":
        secs = _as_float(a.get("seconds") or a.get("minutes") and _as_float(a.get("minutes"), 1) * 60, 1, 0, 60)
        return {"type": "sleep", "seconds": secs}
    raise ExtraToolError(f"неизвестный тип действия: {t}")


def normalize_actions(raw) -> list[dict]:
    if raw is None:
        raise ExtraToolError("укажите действие(я): actions или do")
    if isinstance(raw, str):
        s = raw.strip()
        if not s:
            raise ExtraToolError("пустое действие")
        try:
            parsed = json.loads(s)
            if isinstance(parsed, list):
                raw = parsed
            elif isinstance(parsed, dict):
                raw = [parsed]
            else:
                raw = s
        except Exception:
            raw = s
    if isinstance(raw, dict):
        if "actions" in raw and isinstance(raw.get("actions"), list) and len(raw) == 1:
            raw = raw["actions"]
        else:
            raw = [raw]
    if not isinstance(raw, (list, tuple)):
        raw = [raw]
    out = [_norm_action(r) for r in raw if r is not None and str(r).strip() != ""]
    if not out:
        raise ExtraToolError("список действий пуст")
    if len(out) > _MAX_ACTIONS:
        raise ExtraToolError(f"слишком много действий (максимум {_MAX_ACTIONS})")
    return out


def _expand_params(value, params: dict):
    if isinstance(value, str):
        def repl(m):
            key = m.group(1).strip()
            if key in params:
                v = params[key]
                return v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)
            return m.group(0)
        return re.sub(r"\{\{\s*([^{}]+?)\s*\}\}", repl, value)
    if isinstance(value, list):
        return [_expand_params(v, params) for v in value]
    if isinstance(value, dict):
        return {k: _expand_params(v, params) for k, v in value.items()}
    return value


def _summarize_result(res: dict, limit: int = 500) -> dict:
    if not isinstance(res, dict):
        return {"ok": False, "error": "некорректный результат"}
    keys_keep = (
        "ok", "action", "status", "exit_code", "passed", "timed_out", "path",
        "saved_to", "output", "stdout", "stderr", "text", "message", "error",
        "notified", "played", "count", "url", "number", "elapsed_s",
    )
    out = {}
    for k in keys_keep:
        if k in res:
            v = res[k]
            if isinstance(v, str):
                v = redact_all(_trim(v, limit))
            out[k] = v
    if not out:
        return {"ok": bool(res.get("ok", True))}
    return out


def _run_notify(act: dict) -> dict:
    title = act.get("title") or "Орнит"
    text = act.get("text") or ""
    speak = act.get("speak") or ""
    cb = _NOTIFY_CB
    if cb is not None:
        try:
            cb(
                title=title, text=text, speak=speak, kind=act.get("kind") or "notification",
                sound=bool(act.get("sound", True)), voice=bool(act.get("voice", True)),
                sound_kind=act.get("sound_kind") or "chime",
            )
            return {
                "ok": True, "action": "notify", "notified": True, "method": "in_app",
                "title": title, "text": redact_all(text),
            }
        except Exception as e:
            err = redact_all(str(e))[:200]
        else:
            err = ""
    else:
        err = ""
    method = ""
    note = ""
    ns = _which("notify-send")
    if ns:
        try:
            r = _run([ns, "-a", "Орнит", str(title), str(text)], timeout=10)
            if r.returncode == 0:
                method = "notify-send"
            else:
                note = redact_all((r.stderr or r.stdout or "").strip())[:200]
        except Exception as e:
            note = redact_all(str(e))[:200]
    # Если приложение не запущено, при желании озвучим текст сами.
    if not method and act.get("voice") is True:
        try:
            from .voice_tool import speak_text
            sp = speak_text((speak or f"{title}. {text}").strip(), play=False)
            method = "tts_file"
            note = note or f"речь сохранена в {sp.get('path')}"
        except Exception as e:
            if not note:
                note = redact_all(str(e))[:200]
    return {
        "ok": bool(method), "action": "notify", "notified": bool(method), "method": method,
        "title": title, "text": redact_all(text),
        "error": "" if method else (redact_all(err or note) or "уведомление не доставлено"),
        "note": redact_all(note),
    }


def _run_action(action: dict, depth: int = 0) -> dict:
    t = action.get("type")
    if t == "command":
        cmd = str(action.get("command") or "")
        cwd_raw = action.get("cwd")
        cwd = _resolve_path(cwd_raw, default_dir=_workspace_dir()) if cwd_raw else _workspace_dir()
        if not os.path.isdir(cwd):
            cwd = _workspace_dir()
        timeout = _as_int(action.get("timeout") or 60, 60, 1, 1800)
        started = time.time()
        try:
            r = subprocess.run(
                ["bash", "-lc", cmd], cwd=cwd, stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                errors="replace", timeout=timeout,
            )
            out = redact_all(_trim(r.stdout or "", 4000))
            err = redact_all(_trim(r.stderr or "", 3000))
            return {
                "ok": True, "action": "command", "exit_code": r.returncode,
                "passed": r.returncode == 0, "stdout": out, "stderr": err,
                "elapsed_s": round(time.time() - started, 2),
            }
        except subprocess.TimeoutExpired:
            return {"ok": False, "action": "command", "error": f"команда не уложилась в {timeout} с"}
        except Exception as e:
            return {"ok": False, "action": "command", "error": redact_all(str(e))[:300]}
    if t == "tool":
        if depth >= _MAX_DEPTH:
            return {"ok": False, "action": "tool", "error": "слишком глубокая вложенность действий"}
        name = action.get("name") or ""
        args = action.get("args") if isinstance(action.get("args"), dict) else {}
        if name in ("automation", "vault"):
            return {"ok": False, "action": "tool", "name": name,
                    "error": "вызов automation/vault из правила запрещён"}
        try:
            import assistant_tools as at
            raw = at.execute(name, args, allowed_roots=("/",))
            try:
                res = json.loads(raw) if isinstance(raw, str) else raw
            except Exception:
                res = {"ok": True, "result": str(raw)}
            if isinstance(res, dict):
                res = dict(res)
                res.setdefault("action", "tool")
                res.setdefault("tool", name)
                res["ok"] = bool(res.get("ok", True))
                return res
            return {"ok": True, "action": "tool", "tool": name, "result": str(res)}
        except Exception as e:
            return {"ok": False, "action": "tool", "tool": name, "error": redact_all(str(e))[:400]}
    if t == "notify":
        return _run_notify(action)
    if t == "speak":
        text = str(action.get("text") or "").strip()
        if not text:
            return {"ok": False, "action": "speak", "error": "пустой текст"}
        try:
            from .voice_tool import speak_text
            res = speak_text(text, play=bool(action.get("play", True)))
            res["action"] = "speak"
            return res
        except Exception as e:
            return {"ok": False, "action": "speak", "error": redact_all(str(e))[:300]}
    if t == "http":
        try:
            from .http_tool import tool_http
            res = tool_http(action.get("args") or {})
            res = dict(res)
            res.setdefault("action", "http")
            return res
        except Exception as e:
            return {"ok": False, "action": "http", "error": redact_all(str(e))[:300]}
    if t == "macro":
        if depth >= _MAX_DEPTH:
            return {"ok": False, "action": "macro", "error": "слишком глубокая вложенность макросов"}
        return run_macro(action.get("name") or "", action.get("params") or {}, depth=depth + 1,
                         manual=False, triggered_by="rule")
    if t == "backup":
        try:
            from .backup_tool import tool_backup
            res = tool_backup(action.get("args") or {})
            res = dict(res)
            res.setdefault("action", "backup")
            return res
        except Exception as e:
            return {"ok": False, "action": "backup", "error": redact_all(str(e))[:300]}
    if t == "rule":
        if depth >= _MAX_DEPTH:
            return {"ok": False, "action": "rule", "error": "слишком глубокая вложенность правил"}
        rid = action.get("id") or ""
        try:
            res = run_rule_by_id(rid, trigger="rule", depth=depth + 1)
            return {"ok": bool(res.get("ok")), "action": "rule", "id": rid,
                    "last_ok": res.get("ok"), "error": res.get("error") or ""}
        except Exception as e:
            return {"ok": False, "action": "rule", "id": rid, "error": redact_all(str(e))[:300]}
    if t == "sleep":
        secs = max(0.0, min(60.0, float(action.get("seconds") or 0)))
        if secs:
            time.sleep(secs)
        return {"ok": True, "action": "sleep", "seconds": secs}
    return {"ok": False, "action": str(t or "?"), "error": f"неизвестный тип действия: {t}"}


def _execute_actions(actions: list[dict], depth: int = 0) -> dict:
    results = []
    ok_all = True
    first_error = ""
    started = time.time()
    for i, act in enumerate(actions):
        if not isinstance(act, dict):
            res = {"ok": False, "action": "?", "error": "некорректное действие"}
        else:
            try:
                res = _run_action(act, depth=depth)
            except Exception as e:
                res = {"ok": False, "action": act.get("type") or "?", "error": redact_all(str(e))[:400]}
        summary = _summarize_result(res)
        summary["index"] = i
        summary.setdefault("type", act.get("type") if isinstance(act, dict) else "?")
        results.append(summary)
        if not summary.get("ok", False):
            ok_all = False
            if not first_error:
                first_error = str(summary.get("error") or "действие завершилось с ошибкой")
    return {
        "ok": ok_all, "results": results, "error": first_error,
        "elapsed_s": round(time.time() - started, 2),
    }


def _append_history(cfg: dict, auto: dict, entry: dict) -> None:
    hist = auto.get("history")
    if not isinstance(hist, list):
        hist = []
    hist.append(entry)
    if len(hist) > _HISTORY_LIMIT:
        hist = hist[-_HISTORY_LIMIT:]
    auto["history"] = hist


# ------------------------------------------------------------------ выполнение правил/макросов
def _run_actions_with_progress(actions: list[dict], modes: dict) -> dict:
    """Выполнить действия по одному, добавляя в modes отметки о прогрессе."""
    results = []
    ok_all = True
    first_error = ""
    started = time.time()
    for i, act in enumerate(actions):
        if not isinstance(act, dict):
            res = {"ok": False, "action": "?", "error": "некорректное действие"}
        else:
            modes.setdefault("steps", []).append({"index": i, "started": time.time()})
            try:
                res = _run_action(act, depth=0)
            except Exception as e:
                res = {"ok": False, "action": act.get("type") or "?", "error": redact_all(str(e))[:400]}
        summary = _summarize_result(res)
        summary["index"] = i
        summary.setdefault("type", act.get("type") if isinstance(act, dict) else "?")
        results.append(summary)
        if not summary.get("ok", False):
            ok_all = False
            if not first_error:
                first_error = str(summary.get("error") or "действие завершилось с ошибкой")
        # Если приложение остановлено/правило отключили? Проверим флаг отмены, если передан.
        if modes.get("cancel_event") is not None and modes["cancel_event"].is_set():
            ok_all = False
            first_error = first_error or "выполнение отменено"
            break
    return {
        "ok": ok_all, "results": results, "error": first_error,
        "elapsed_s": round(time.time() - started, 2),
    }


def run_rule_by_id(rule_id: str, *, trigger: str = "manual", depth: int = 0,
                   params: dict | None = None, ignore_schedule: bool = True) -> dict:
    rid = str(rule_id or "").strip()
    if not rid:
        raise ExtraToolError("не указан id правила")
    with _CONFIG_LOCK:
        cfg = load_config()
        auto = _auto_cfg(cfg)
        rule = auto["rules"].get(rid)
        if rule is None:
            # поиск по имени (точное, затем префикс id)
            for k, v in auto["rules"].items():
                if isinstance(v, dict) and (str(v.get("name") or "") == rid or k.startswith(rid)):
                    rid, rule = k, v
                    break
        if not isinstance(rule, dict):
            raise ExtraToolError(f"правило не найдено: {rule_id}")
        if trigger in ("manual", "run", "api") or trigger == "schedule" or trigger == "event":
            # Флаг enabled проверяем только для плановых запусков, не для ручного run.
            if trigger != "manual" and not rule.get("enabled", True):
                return {"ok": False, "action": "run", "rule": rid, "error": "правило выключено"}
        with _SCHED_LOCK:
            if rid in _RUNNING_RULES:
                return {"ok": False, "action": "run", "rule": rid, "error": "правило уже выполняется"}
            _RUNNING_RULES.add(rid)
        rule_copy = copy.deepcopy(rule)
    started_wall = _dt.datetime.now().astimezone()
    try:
        actions = rule_copy.get("actions") or []
        if params:
            actions = _expand_params(actions, params)
        progress: dict = {}
        outcome = _run_actions_with_progress(actions, progress)
        finished = _dt.datetime.now().astimezone()
        entry = {
            "time": _fmt_dt(finished), "kind": "rule", "id": rid,
            "name": rule_copy.get("name") or rid, "trigger": trigger,
            "ok": bool(outcome.get("ok")), "elapsed_s": outcome.get("elapsed_s", 0),
            "error": redact_all(outcome.get("error") or ""),
            "results": outcome.get("results") or [],
        }
        with _CONFIG_LOCK:
            cfg2 = load_config()
            auto2 = _auto_cfg(cfg2)
            r2 = auto2["rules"].get(rid)
            if isinstance(r2, dict):
                r2["run_count"] = int(r2.get("run_count") or 0) + 1
                r2["last_run"] = entry["time"]
                r2["last_ok"] = entry["ok"]
                r2["last_error"] = entry["error"]
                r2["last_trigger"] = trigger
                r2["last_results"] = entry["results"]
                if (r2.get("trigger") or {}).get("type") == "once" and trigger != "manual":
                    r2["enabled"] = False
                    r2["next_run"] = ""
            _append_history(cfg2, auto2, entry)
            _save_auto(cfg2)
        return {
            "ok": entry["ok"], "action": "run", "rule": rid,
            "name": entry["name"], "trigger": trigger,
            "results": entry["results"], "error": entry["error"],
            "elapsed_s": entry["elapsed_s"],
        }
    finally:
        with _SCHED_LOCK:
            _RUNNING_RULES.discard(rid)


def run_macro(name: str, params: dict | None = None, *, depth: int = 0,
              manual: bool = True, triggered_by: str = "macro") -> dict:
    mname = clean_text(name, 120)
    if not mname:
        raise ExtraToolError("укажите имя макроса (name)")
    params = params if isinstance(params, dict) else {}
    with _CONFIG_LOCK:
        cfg = load_config()
        auto = _auto_cfg(cfg)
        macro = auto["macros"].get(mname)
        if not isinstance(macro, dict):
            low = mname.lower()
            for k, v in auto["macros"].items():
                if k.lower() == low:
                    mname, macro = k, v
                    break
        if not isinstance(macro, dict):
            raise ExtraToolError(f"макрос не найден: {name}")
        with _SCHED_LOCK:
            if not manual and depth == 0 and mname in _RUNNING_MACROS:
                return {"ok": False, "action": "run", "macro": mname, "error": "макрос уже выполняется"}
            if mname in _RUNNING_MACROS and depth == 0:
                return {"ok": False, "action": "run", "macro": mname, "error": "макрос уже выполняется"}
            _RUNNING_MACROS.add(mname)
        actions = _expand_params(copy.deepcopy(macro.get("actions") or []), params)
        mcopy = {"name": mname, "trigger": triggered_by}
    try:
        progress: dict = {}
        outcome = _run_actions_with_progress(actions, progress)
        finished = _dt.datetime.now().astimezone()
        entry = {
            "time": _fmt_dt(finished), "kind": "macro", "name": mname,
            "trigger": triggered_by, "ok": bool(outcome.get("ok")),
            "elapsed_s": outcome.get("elapsed_s", 0),
            "error": redact_all(outcome.get("error") or ""),
            "results": outcome.get("results") or [],
        }
        with _CONFIG_LOCK:
            cfg2 = load_config()
            auto2 = _auto_cfg(cfg2)
            m2 = auto2["macros"].get(mname)
            if isinstance(m2, dict):
                m2["run_count"] = int(m2.get("run_count") or 0) + 1
                m2["last_run"] = entry["time"]
                m2["last_ok"] = entry["ok"]
            _append_history(cfg2, auto2, entry)
            _save_auto(cfg2)
        return {
            "ok": entry["ok"], "action": "run_macro", "macro": mname,
            "results": entry["results"], "error": entry["error"],
            "elapsed_s": entry["elapsed_s"],
        }
    finally:
        with _SCHED_LOCK:
            _RUNNING_MACROS.discard(mname)


# ------------------------------------------------------------------ планировщик
def set_notify_callback(cb) -> None:
    """Задать функцию уведомлений приложения: cb(title=, text=, speak=, kind=, sound=, voice=, sound_kind=)."""
    global _NOTIFY_CB
    _NOTIFY_CB = cb if callable(cb) else None


def _scheduler_interval() -> float:
    try:
        v = float(os.environ.get("VOICE_ASSISTANT_AUTOMATION_TICK", "5"))
    except Exception:
        v = 5.0
    return max(1.0, min(v, 60.0))


def scheduler_disabled() -> bool:
    return str(os.environ.get("VOICE_ASSISTANT_AUTOMATION_SCHEDULER", "1")).strip().lower() in (
        "0", "false", "no", "off", "нет", "выкл"
    )


def tick(now: _dt.datetime | None = None, *, allow_run: bool = True) -> dict:
    """Один шаг планировщика: проверить созревшие правила и наблюдение за файлами."""
    now_dt = _local_now(now)
    due: list[tuple[str, str]] = []
    checked = 0
    with _CONFIG_LOCK:
        cfg = load_config()
        auto = _auto_cfg(cfg)
        changed = False
        for rid, rule in list(auto["rules"].items()):
            if not isinstance(rule, dict) or not rule.get("enabled", True):
                continue
            trig = rule.get("trigger") if isinstance(rule.get("trigger"), dict) else {"type": "manual"}
            ttype = trig.get("type")
            checked += 1
            if ttype in ("cron", "interval", "daily", "once"):
                next_s = rule.get("next_run") or ""
                if not next_s:
                    next_s = compute_next(trig, now_dt)
                    rule["next_run"] = next_s
                    changed = True
                try:
                    nxt = _parse_dt(next_s) if next_s else None
                except Exception:
                    nxt = None
                if nxt is not None and nxt <= now_dt:
                    # защита от повторного срабатывания в ту же минуту для cron/daily
                    key = now_dt.strftime("%Y%m%d%H%M")
                    last_key = str(rule.get("last_fired_key") or "")
                    if ttype in ("cron", "daily") and last_key == key:
                        rule["next_run"] = compute_next(trig, now_dt)
                        changed = True
                        continue
                    rule["last_fired_key"] = key
                    if ttype == "once":
                        rule["next_run"] = ""
                    else:
                        rule["next_run"] = compute_next(trig, now_dt)
                    changed = True
                    due.append((rid, "schedule"))
            elif ttype == "file":
                state = rule.get("watch_state") if isinstance(rule.get("watch_state"), dict) else {}
                try:
                    fire, new_state = _check_file_trigger(trig, state)
                except Exception:
                    fire, new_state = False, state
                if new_state != state:
                    rule["watch_state"] = new_state
                    changed = True
                if fire:
                    due.append((rid, "file"))
        if changed:
            _save_auto(cfg)
    triggered = []
    errors = []
    if allow_run:
        for rid, trig_reason in due:
            try:
                res = run_rule_by_id(rid, trigger=trig_reason)
                triggered.append({"id": rid, "ok": bool(res.get("ok")),
                                  "error": res.get("error") or ""})
            except Exception as e:
                msg = redact_all(str(e))[:300]
                errors.append({"id": rid, "error": msg})
    else:
        triggered = [{"id": rid, "trigger": r} for rid, r in due]
    with _SCHED_LOCK:
        _SCHEDULER["last_tick"] = _fmt_dt(now_dt)
        _SCHEDULER["last_error"] = "; ".join(e["error"] for e in errors)
    return {
        "ok": True, "action": "tick", "checked": checked, "due": len(due),
        "triggered": triggered, "errors": errors, "time": _fmt_dt(now_dt),
    }


def _scheduler_loop(stop_event: threading.Event) -> None:
    interval = _scheduler_interval()
    while not stop_event.is_set():
        if stop_event.wait(interval):
            break
        try:
            tick()
        except Exception as e:
            with _SCHED_LOCK:
                _SCHEDULER["last_error"] = redact_all(str(e))[:300]


def start_scheduler() -> dict:
    """Запустить фоновый планировщик правил (идемпотентно)."""
    if scheduler_disabled():
        return {"ok": True, "running": False, "disabled": True, "reason": "VOICE_ASSISTANT_AUTOMATION_SCHEDULER=0"}
    with _SCHED_LOCK:
        th = _SCHEDULER.get("thread")
        if th is not None and th.is_alive():
            return {"ok": True, "running": True, "started_at": _SCHEDULER.get("started_at"),
                    "last_tick": _SCHEDULER.get("last_tick"), "interval_s": _scheduler_interval()}
        stop_event = threading.Event()
        _SCHEDULER["stop"] = stop_event
        _SCHEDULER["started_at"] = _fmt_dt(_local_now())
        th = threading.Thread(target=_scheduler_loop, args=(stop_event,),
                              name="ornit-automation", daemon=True)
        _SCHEDULER["thread"] = th
        th.start()
    return {"ok": True, "running": True, "started_at": _SCHEDULER.get("started_at"),
            "interval_s": _scheduler_interval()}


def stop_scheduler() -> dict:
    with _SCHED_LOCK:
        stop_event = _SCHEDULER.get("stop")
        th = _SCHEDULER.get("thread")
        if stop_event is not None:
            stop_event.set()
        if th is not None and th.is_alive():
            th.join(timeout=2.0)
        _SCHEDULER["thread"] = None
        _SCHEDULER["stop"] = None
    return {"ok": True, "running": False}


def scheduler_status() -> dict:
    with _SCHED_LOCK:
        th = _SCHEDULER.get("thread")
        running = bool(th is not None and th.is_alive())
        return {
            "running": running,
            "disabled": scheduler_disabled(),
            "interval_s": _scheduler_interval(),
            "started_at": _SCHEDULER.get("started_at"),
            "last_tick": _SCHEDULER.get("last_tick"),
            "last_error": _SCHEDULER.get("last_error") or "",
            "notify_callback": _NOTIFY_CB is not None,
        }


# ------------------------------------------------------------------ systemd / cron / autostart
def _systemd_dir() -> str:
    raw = os.environ.get("VOICE_ASSISTANT_SYSTEMD_DIR")
    if raw:
        return os.path.realpath(os.path.abspath(os.path.expanduser(raw)))
    return os.path.join(os.path.expanduser("~"), ".config", "systemd", "user")


def _autostart_dir() -> str:
    raw = os.environ.get("VOICE_ASSISTANT_AUTOSTART_DIR")
    if raw:
        return os.path.realpath(os.path.abspath(os.path.expanduser(raw)))
    return os.path.join(os.path.expanduser("~"), ".config", "autostart")


def _systemctl_bin() -> str | None:
    env = os.environ.get("VOICE_ASSISTANT_SYSTEMCTL")
    if env:
        return env
    return _which("systemctl")


def _crontab_bin() -> str | None:
    env = os.environ.get("VOICE_ASSISTANT_CRONTAB")
    if env:
        return env
    return _which("crontab")


def _systemd_quote(s: str) -> str:
    return '"' + str(s).replace("\\", "\\\\").replace('"', '\\"') + '"'


def _cli_command(*extra: str) -> str:
    exe = sys.executable or "python3"
    parts = [exe, "-m", "extra_tools.automation_tool", *extra]
    return " ".join(shlex.quote(p) for p in parts)


def _oncalendar_candidates(trigger: dict, calendar: str = "") -> list[str]:
    if calendar:
        cal = clean_text(calendar, 300)
        if not cal or "\n" in cal:
            raise ExtraToolError("некорректный calendar для systemd")
        return [cal]
    t = trigger.get("type")
    if t == "daily":
        h, mi = _parse_hhmm(trigger["time"])
        days = trigger.get("weekdays") or []
        names = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
        hhmm = f"{h:02d}:{mi:02d}:00"
        if not days:
            return [f"*-*-* {hhmm}"]
        return [f"{names[d]} *-*-* {hhmm}" for d in days]
    if t == "once":
        dt = _parse_dt(trigger["at"])
        return [dt.strftime("%Y-%m-%d %H:%M:%S")]
    if t == "interval":
        sec = int(trigger.get("seconds") or 60)
        if sec % 60 == 0:
            return [f"*:*:00/{min(sec // 60, 59)}"]
        return [f"*:*:00/{max(1, sec)}"]
    if t == "cron":
        parsed = parse_cron(trigger["cron"])
        minutes = parsed["minute"]
        hours = parsed["hour"]
        doms = parsed["dom"]
        months = parsed["month"]
        dows = parsed["dow"]
        # Ограничиваем количество строк, чтобы не раздувать unit-файл.
        month_count = 1 if len(months) == 12 and months == list(range(1, 13)) else len(months)
        total = (
            (1 if parsed["dom_star"] else len(doms))
            * month_count * len(hours) * len(minutes)
            * (1 if parsed["dow_star"] else len(dows))
        )
        if total > 300:
            raise ExtraToolError(
                "cron-выражение слишком сложное для systemd OnCalendar; "
                "установите его через cron_install или укажите calendar явно"
            )
        lines: list[str] = []
        dow_names = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"]
        dow_opts = [None] if parsed["dow_star"] else [dow_names[d] for d in dows]
        dom_opts = ["*"] if parsed["dom_star"] else [f"{d:02d}" for d in doms]
        month_opts = ["*"] if len(months) == 12 and months == list(range(1, 13)) else [f"{m:02d}" for m in months]
        for dw in dow_opts:
            for mo in month_opts:
                for dm in dom_opts:
                    for h in hours:
                        for mi in minutes:
                            date = f"*-{mo}-{dm}"
                            if dw:
                                lines.append(f"{dw} {date} {h:02d}:{mi:02d}:00")
                            else:
                                lines.append(f"{date} {h:02d}:{mi:02d}:00")
        return lines or ["*-*-* 00:00:00"]
    raise ExtraToolError("для systemd-таймера нужен триггер cron, daily, once или interval")


def _run_systemctl(args: list[str], timeout: int = 20) -> tuple[bool, str]:
    sc = _systemctl_bin()
    if not sc:
        return False, "systemctl не найден"
    try:
        r = subprocess.run(
            [sc, "--user", *args], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True, errors="replace", timeout=timeout,
            env={**os.environ, "LC_ALL": "C", "LANG": "C"},
        )
    except Exception as e:
        return False, redact_all(str(e))[:300]
    if r.returncode != 0:
        return False, redact_all((r.stderr or r.stdout or "").strip())[:300] or f"код {r.returncode}"
    return True, redact_all((r.stdout or "").strip())[:300]


def _find_rule(auto: dict, ref: str) -> tuple[str, dict]:
    rid = clean_text(ref, 120)
    if not rid:
        raise ExtraToolError("укажите id правила (id)")
    if rid in auto["rules"] and isinstance(auto["rules"][rid], dict):
        return rid, auto["rules"][rid]
    for k, v in auto["rules"].items():
        if isinstance(v, dict) and (str(v.get("name") or "") == rid or k.startswith(rid)):
            return k, v
    raise ExtraToolError(f"правило не найдено: {ref}")


def _slug(s: str) -> str:
    s = re.sub(r"[^A-Za-z0-9_.-]+", "-", str(s or "").strip().lower()).strip("-.")
    return s[:40] or "rule"


def timer_install(args: dict) -> dict:
    ref = args.get("id") or args.get("rule") or args.get("name")
    if ref in (None, ""):
        raise ExtraToolError("укажите id правила (id) для systemd-таймера")
    calendar_arg = clean_text(args.get("calendar") or args.get("on_calendar"), 300)
    with _CONFIG_LOCK:
        cfg = load_config()
        auto = _auto_cfg(cfg)
        rid, rule = _find_rule(auto, str(ref))
        trig = rule.get("trigger") if isinstance(rule.get("trigger"), dict) else {}
        cals = _oncalendar_candidates(trig, calendar_arg)
        slug = _slug(rule.get("name") or rid)
        base = f"ornit-rule-{slug}-{_slug(rid)[-8:]}"
        unit_dir = _systemd_dir()
        os.makedirs(unit_dir, exist_ok=True)
        service = "\n".join([
            "[Unit]",
            f"Description=Ornit rule: {rule.get('name') or rid}",
            "",
            "[Service]",
            "Type=oneshot",
            f"WorkingDirectory={PROJECT_DIR}",
            f"Environment={_systemd_quote('PYTHONPATH=' + PROJECT_DIR)}",
            f"ExecStart={_systemd_quote(sys.executable or 'python3')} -m extra_tools.automation_tool --run-rule {shlex.quote(rid)}",
            "",
        ])
        timer_lines = [
            "[Unit]",
            f"Description=Timer for Ornit rule: {rule.get('name') or rid}",
            "",
            "[Timer]",
        ]
        timer_lines += [f"OnCalendar={c}" for c in cals]
        timer_lines += [
            "Persistent=true",
            f"Unit={base}.service",
            "",
            "[Install]",
            "WantedBy=timers.target",
            "",
        ]
        service_path = os.path.join(unit_dir, base + ".service")
        timer_path = os.path.join(unit_dir, base + ".timer")
        for p, text in ((service_path, service), (timer_path, "\n".join(timer_lines))):
            tmp = p + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                f.write(text)
            os.chmod(tmp, 0o644)
            os.replace(tmp, p)
        reload_ok, reload_msg = _run_systemctl(["daemon-reload"])
        enable_ok, enable_msg = _run_systemctl(["enable", "--now", base + ".timer"])
        rule["systemd_timer"] = {
            "base": base, "service_path": service_path, "timer_path": timer_path,
            "on_calendar": cals, "enabled": bool(enable_ok),
            "installed_at": _fmt_dt(_local_now()),
        }
        _save_auto(cfg)
        warnings = []
        if not reload_ok:
            warnings.append("daemon-reload: " + reload_msg)
        if not enable_ok:
            warnings.append("enable: " + enable_msg)
    return {
        "ok": True, "action": "timer_install", "rule": rid, "service": base + ".service",
        "timer": base + ".timer", "service_path": service_path, "timer_path": timer_path,
        "on_calendar": cals, "enabled": bool(enable_ok), "warnings": warnings,
    }


def timer_remove(args: dict) -> dict:
    ref = args.get("id") or args.get("rule") or args.get("name")
    unit = clean_text(args.get("timer") or args.get("unit"), 160)
    with _CONFIG_LOCK:
        cfg = load_config()
        auto = _auto_cfg(cfg)
        rid = ""
        rule = None
        base = ""
        if unit:
            base = unit[:-6] if unit.endswith(".timer") else unit
            base = os.path.basename(base)
            for k, v in auto["rules"].items():
                if isinstance(v, dict) and isinstance(v.get("systemd_timer"), dict):
                    if v["systemd_timer"].get("base") == base:
                        rid, rule = k, v
                        break
        else:
            if ref in (None, ""):
                raise ExtraToolError("укажите id правила или имя таймера (timer)")
            rid, rule = _find_rule(auto, str(ref))
            info = rule.get("systemd_timer") if isinstance(rule.get("systemd_timer"), dict) else {}
            base = info.get("base") or f"ornit-rule-{_slug(rule.get('name') or rid)}-{_slug(rid)[-8:]}"
        unit_dir = _systemd_dir()
        timer_path = os.path.join(unit_dir, base + ".timer")
        service_path = os.path.join(unit_dir, base + ".service")
        if not unit and rule and isinstance(rule.get("systemd_timer"), dict):
            timer_path = rule["systemd_timer"].get("timer_path") or timer_path
            service_path = rule["systemd_timer"].get("service_path") or service_path
        disabled_ok, disabled_msg = _run_systemctl(["disable", "--now", base + ".timer"])
        removed = []
        for p in (timer_path, service_path):
            try:
                if os.path.isfile(p):
                    os.unlink(p)
                    removed.append(p)
            except Exception:
                pass
        _run_systemctl(["daemon-reload"])
        if rule is not None:
            rule.pop("systemd_timer", None)
            _save_auto(cfg)
    return {
        "ok": True, "action": "timer_remove", "timer": base + ".timer",
        "removed": removed, "disabled": bool(disabled_ok or not removed),
        "warning": "" if disabled_ok else disabled_msg,
    }


def timer_status() -> dict:
    unit_dir = _systemd_dir()
    items = []
    if os.path.isdir(unit_dir):
        for name in sorted(os.listdir(unit_dir)):
            if name.startswith("ornit-rule-") and name.endswith(".timer"):
                p = os.path.join(unit_dir, name)
                try:
                    with open(p, encoding="utf-8", errors="replace") as f:
                        text = f.read()
                except Exception:
                    text = ""
                cals = re.findall(r"^OnCalendar=(.+)$", text, re.M)
                items.append({"timer": name, "path": p, "on_calendar": [c.strip() for c in cals]})
    sc = _systemctl_bin()
    return {
        "ok": True, "action": "timer_status", "dir": unit_dir, "systemctl": sc or "",
        "count": len(items), "timers": items,
    }


def _cron_command_for(rid: str) -> str:
    return f"cd {shlex.quote(PROJECT_DIR)} && PYTHONPATH={shlex.quote(PROJECT_DIR)} {_cli_command('--run-rule', rid)}"


def _read_crontab() -> tuple[bool, str, str]:
    ct = _crontab_bin()
    if not ct:
        return False, "", "crontab не найден"
    try:
        r = subprocess.run([ct, "-l"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE, text=True, errors="replace", timeout=15)
    except Exception as e:
        return False, "", redact_all(str(e))[:300]
    if r.returncode == 0:
        return True, r.stdout or "", ""
    err = (r.stderr or "").strip()
    if "no crontab" in err.lower() or r.returncode == 1 and not (r.stdout or "").strip():
        return True, "", ""
    return False, r.stdout or "", redact_all(err)[:300]


def _write_crontab(text: str) -> tuple[bool, str]:
    ct = _crontab_bin()
    if not ct:
        return False, "crontab не найден"
    try:
        r = subprocess.run([ct, "-"], input=text, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           text=True, errors="replace", timeout=15)
    except Exception as e:
        return False, redact_all(str(e))[:300]
    if r.returncode != 0:
        return False, redact_all((r.stderr or r.stdout or "").strip())[:300] or f"код {r.returncode}"
    return True, ""


def cron_install(args: dict) -> dict:
    ref = args.get("id") or args.get("rule") or args.get("name")
    with _CONFIG_LOCK:
        cfg = load_config()
        auto = _auto_cfg(cfg)
        rid, rule = _find_rule(auto, str(ref or ""))
        trig = rule.get("trigger") if isinstance(rule.get("trigger"), dict) else {}
        expr = clean_text(args.get("cron") or args.get("schedule"), 200)
        if expr:
            expr = parse_cron(expr)["expr"]
        elif trig.get("type") == "cron":
            expr = parse_cron(trig.get("cron"))["expr"]
        else:
            raise ExtraToolError("правило не имеет cron-триггера; передайте cron='*/5 * * * *' явно")
        marker = f"# ornit-rule:{rid}"
        line = f"{expr} {_cron_command_for(rid)} {marker}"
        ok, current, err = _read_crontab()
        if not ok:
            raise ExtraToolError(f"не удалось прочитать crontab: {err}")
        kept = [ln for ln in current.splitlines() if marker not in ln]
        kept.append(line)
        new_text = "\n".join(kept).rstrip("\n") + "\n"
        wok, werr = _write_crontab(new_text)
        if not wok:
            raise ExtraToolError(f"не удалось записать crontab: {werr}")
        rule["cron_installed"] = True
        rule["cron_expr"] = expr
        _save_auto(cfg)
    return {"ok": True, "action": "cron_install", "rule": rid, "cron": expr,
            "line": redact_all(line), "marker": marker}


def cron_remove(args: dict) -> dict:
    ref = args.get("id") or args.get("rule") or args.get("name")
    rid = ""
    with _CONFIG_LOCK:
        cfg = load_config()
        auto = _auto_cfg(cfg)
        if ref not in (None, ""):
            try:
                rid, rule = _find_rule(auto, str(ref))
                rule["cron_installed"] = False
            except ExtraToolError:
                rid = str(ref)
            _save_auto(cfg)
        ok, current, err = _read_crontab()
        if not ok:
            raise ExtraToolError(f"не удалось прочитать crontab: {err}")
        lines = current.splitlines()
        marker = f"# ornit-rule:{rid}" if rid else "# ornit-rule:"
        kept = [ln for ln in lines if marker not in ln]
        removed = len(lines) - len(kept)
        wok, werr = _write_crontab("\n".join(kept).rstrip("\n") + ("\n" if kept else ""))
        if not wok:
            raise ExtraToolError(f"не удалось записать crontab: {werr}")
    return {"ok": True, "action": "cron_remove", "rule": rid or "all", "removed": removed}


def cron_status() -> dict:
    ok, current, err = _read_crontab()
    if not ok:
        return {"ok": True, "action": "cron_status", "available": False,
                "crontab": _crontab_bin() or "", "error": err, "entries": []}
    entries = []
    for ln in current.splitlines():
        m = re.search(r"#\s*ornit-rule:(\S+)", ln)
        if m:
            entries.append({"rule": m.group(1), "line": redact_all(ln.strip())})
    return {"ok": True, "action": "cron_status", "available": True,
            "crontab": _crontab_bin() or "", "count": len(entries), "entries": entries}


def _desktop_escape(s: str) -> str:
    return str(s).replace("\\", "\\\\").replace("\n", " ").replace('"', '\\"')


def _autostart_name(raw: str) -> str:
    s = clean_text(raw, 120)
    if not s:
        raise ExtraToolError("укажите имя автозапуска (name)")
    if "/" in s or "\\" in s or s.startswith(".") or any(c in s for c in "\r\n\x00"):
        raise ExtraToolError(f"некорректное имя автозапуска: {raw!r}")
    if not re.match(r"^[A-Za-z0-9_.@+-]+$", s):
        raise ExtraToolError("имя автозапуска: латиница, цифры, точка, дефис, подчёркивание")
    return s[:-8] if s.endswith(".desktop") else s


def autostart_list() -> dict:
    d = _autostart_dir()
    items = []
    if os.path.isdir(d):
        for name in sorted(os.listdir(d)):
            if not name.endswith(".desktop"):
                continue
            p = os.path.join(d, name)
            try:
                with open(p, encoding="utf-8", errors="replace") as f:
                    text = f.read()
            except Exception:
                text = ""
            if "X-Ornit-Autostart=true" not in text and "Ornit" not in text and "ornit" not in name:
                continue
            nm = re.search(r"^Name=(.*)$", text, re.M)
            ex = re.search(r"^Exec=(.*)$", text, re.M)
            items.append({
                "name": name[:-8], "file": p,
                "title": (nm.group(1).strip() if nm else name[:-8]),
                "exec": redact_all((ex.group(1).strip() if ex else "")),
            })
    return {"ok": True, "action": "autostart_list", "dir": d, "count": len(items), "items": items}


def autostart_add(args: dict) -> dict:
    name = _autostart_name(args.get("name") or args.get("id") or "ornit-rule")
    cmd = clean_text(args.get("command") or args.get("exec"), 2000)
    rid = clean_text(args.get("rule") or args.get("rule_id") or args.get("id"), 120)
    macro = clean_text(args.get("macro"), 120)
    title = clean_text(args.get("title") or args.get("description"), 200) or f"Ornit: {name}"
    linked_rule = ""
    with _CONFIG_LOCK:
        cfg = load_config()
        auto = _auto_cfg(cfg)
        if not cmd:
            if args.get("rule") or args.get("rule_id") or args.get("id"):
                linked_rule, rule = _find_rule(auto, rid)
                cmd = _cli_command("--run-rule", linked_rule)
                title = clean_text(args.get("title"), 200) or f"Ornit: {rule.get('name') or linked_rule}"
            elif macro:
                if macro not in auto["macros"]:
                    raise ExtraToolError(f"макрос не найден: {macro}")
                cmd = _cli_command("--run-macro", macro)
                title = clean_text(args.get("title"), 200) or f"Ornit: макрос {macro}"
            else:
                raise ExtraToolError("укажите command, rule или macro для автозапуска")
        desktop = "\n".join([
            "[Desktop Entry]",
            "Type=Application",
            f"Name={_desktop_escape(title)}",
            f"Comment={_desktop_escape('Автозапуск Орнит')}",
            f"Exec=bash -lc {shlex.quote(cmd)}",
            "Terminal=false",
            "NoDisplay=false",
            "X-GNOME-Autostart-enabled=true",
            "X-Ornit-Autostart=true",
            "",
        ])
        d = _autostart_dir()
        os.makedirs(d, exist_ok=True)
        path = os.path.join(d, name + ".desktop")
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(desktop)
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
        if linked_rule and linked_rule in auto["rules"]:
            auto["rules"][linked_rule]["autostart"] = True
            _save_auto(cfg)
    return {"ok": True, "action": "autostart_add", "name": name, "file": path,
            "command": redact_all(cmd), "title": title}


def autostart_remove(args: dict) -> dict:
    name = _autostart_name(args.get("name") or args.get("id") or "")
    path = os.path.join(_autostart_dir(), name + ".desktop")
    existed = os.path.isfile(path)
    if existed:
        os.unlink(path)
    with _CONFIG_LOCK:
        cfg = load_config()
        auto = _auto_cfg(cfg)
        changed = False
        for r in auto["rules"].values():
            if isinstance(r, dict) and r.get("autostart"):
                if name in (str(r.get("id")), _slug(str(r.get("name") or ""))):
                    r["autostart"] = False
                    changed = True
        if changed:
            _save_auto(cfg)
    return {"ok": True, "action": "autostart_remove", "name": name, "removed": existed}


# ------------------------------------------------------------------ правила CRUD
def _add_or_update_rule(args: dict) -> dict:
    name = valid_name(args.get("name") or args.get("title"), "имя правила", 120)
    trigger = normalize_trigger(None, args)
    actions = normalize_actions(args.get("actions") if "actions" in args else (args.get("do") if "do" in args else args.get("action_list")))
    enabled = _truthy(args.get("enabled"), True)
    now = _local_now()
    rid = clean_text(args.get("id") or args.get("rule_id"), 80)
    with _CONFIG_LOCK:
        cfg = load_config()
        auto = _auto_cfg(cfg)
        existing = None
        if rid and rid in auto["rules"]:
            existing = auto["rules"][rid]
        elif rid:
            for k, v in auto["rules"].items():
                if isinstance(v, dict) and str(v.get("name") or "").lower() == name.lower():
                    rid, existing = k, v
                    break
        if existing is None and not rid:
            # если правило с тем же именем уже есть — обновим его
            for k, v in auto["rules"].items():
                if isinstance(v, dict) and str(v.get("name") or "").lower() == name.lower():
                    rid, existing = k, v
                    break
        if existing is None:
            rid = "r-" + uuid.uuid4().hex[:10]
            rule = {
                "id": rid, "name": name, "enabled": enabled, "trigger": trigger,
                "actions": actions, "created_at": _fmt_dt(now), "updated_at": _fmt_dt(now),
                "run_count": 0, "last_run": "", "last_ok": None, "last_error": "",
                "last_fired_key": "", "next_run": compute_next(trigger, now),
                "watch_state": _initial_watch_state(trigger) if trigger.get("type") == "file" else {},
            }
            auto["rules"][rid] = rule
            duplicate = False
        else:
            rule = existing
            rule["name"] = name
            rule["enabled"] = enabled
            rule["trigger"] = trigger
            rule["actions"] = actions
            rule["updated_at"] = _fmt_dt(now)
            rule["last_fired_key"] = ""
            rule["next_run"] = compute_next(trigger, now)
            rule["watch_state"] = _initial_watch_state(trigger) if trigger.get("type") == "file" else {}
            duplicate = True
        _save_auto(cfg)
    if enabled:
        try:
            start_scheduler()
        except Exception:
            pass
    return {
        "ok": True, "action": "update" if duplicate else "add", "rule": _public_rule(rule),
        "id": rid, "duplicate": duplicate, "path": config_path(),
        "message": "правило сохранено",
    }


def _get_rule_ref(args: dict) -> str:
    ref = args.get("id") or args.get("rule") or args.get("rule_id") or args.get("name")
    if ref in (None, ""):
        raise ExtraToolError("укажите id или имя правила")
    return str(ref)


def tool_automation(args: dict | None = None) -> dict:
    args = args if isinstance(args, dict) else {}
    action = str(args.get("action") or "status").strip().lower()

    if action in ("status", "info", "list", "rules"):
        cfg, auto = _load_auto()
        rules = [ _public_rule(r) for r in auto["rules"].values() if isinstance(r, dict)]
        rules.sort(key=lambda r: str(r.get("name") or ""))
        macros = [_public_macro(m) for m in auto["macros"].values() if isinstance(m, dict)]
        macros.sort(key=lambda m: str(m.get("name") or ""))
        if action == "status" or action == "info":
            return {
                "ok": True, "action": "status", "config_path": config_path(),
                "rules_count": len(rules), "macros_count": len(macros),
                "rules": rules, "macros": macros,
                "scheduler": scheduler_status(),
                "systemd": timer_status(),
                "cron": cron_status(),
                "autostart": autostart_list(),
            }
        if action == "rules":
            return {"ok": True, "action": "list", "count": len(rules), "rules": rules,
                    "path": config_path()}
        return {"ok": True, "action": "list", "rules_count": len(rules),
                "macros_count": len(macros), "rules": rules, "macros": macros,
                "path": config_path()}

    if action in ("add", "add_rule", "rule_add", "create", "save", "update", "set"):
        return _add_or_update_rule(args)
    if action in ("get", "show", "rule", "get_rule"):
        ref = _get_rule_ref(args)
        _, auto = _load_auto()
        return {"ok": True, "action": "get", "rule": _public_rule(_find_rule(auto, ref)[1])}
    if action in ("enable", "disable", "toggle"):
        ref = _get_rule_ref(args)
        with _CONFIG_LOCK:
            cfg = load_config()
            auto = _auto_cfg(cfg)
            rid, rule = _find_rule(auto, ref)
            if action == "toggle":
                rule["enabled"] = not bool(rule.get("enabled", True))
            else:
                rule["enabled"] = action == "enable"
            rule["updated_at"] = _fmt_dt(_local_now())
            if rule.get("enabled", True) and trigger_is_scheduled(rule):
                rule["next_run"] = compute_next(rule["trigger"], _local_now())
            _save_auto(cfg)
        if rule.get("enabled", True):
            try:
                start_scheduler()
            except Exception:
                pass
        return {"ok": True, "action": action, "id": rid, "rule": _public_rule(rule)}
    if action in ("delete", "remove", "del", "delete_rule"):
        ref = _get_rule_ref(args)
        with _CONFIG_LOCK:
            cfg = load_config()
            auto = _auto_cfg(cfg)
            rid, rule = _find_rule(auto, ref)
            info = rule.get("systemd_timer") if isinstance(rule.get("systemd_timer"), dict) else None
            auto["rules"].pop(rid, None)
            _save_auto(cfg)
        warn = []
        if info and isinstance(info, dict):
            try:
                base = info.get("base") or ""
                _run_systemctl(["disable", "--now", base + ".timer"])
                for p in (info.get("timer_path"), info.get("service_path")):
                    if p and os.path.isfile(p):
                        os.unlink(p)
                _run_systemctl(["daemon-reload"])
            except Exception as e:
                warn.append(redact_all(str(e))[:200])
        return {"ok": True, "action": "delete", "id": rid, "removed": True, "warnings": warn}
    if action in ("run", "run_rule", "trigger", "execute"):
        ref = _get_rule_ref(args)
        _, auto = _load_auto()
        rid, _rule = _find_rule(auto, ref)
        res = run_rule_by_id(rid, trigger="manual")
        res["action"] = "run"
        res["id"] = rid
        return res
    if action in ("emit_event", "event", "fire_event", "send_event"):
        ev = clean_text(args.get("event") or args.get("name"), 120)
        if not ev:
            raise ExtraToolError("укажите имя события (event)")
        payload = args.get("payload") if isinstance(args.get("payload"), dict) else {}
        _, auto = _load_auto()
        matched = []
        for rid, rule in auto["rules"].items():
            if not isinstance(rule, dict) or not rule.get("enabled", True):
                continue
            trig = rule.get("trigger") if isinstance(rule.get("trigger"), dict) else {}
            if trig.get("type") == "event" and str(trig.get("event") or "").lower() == ev.lower():
                matched.append(rid)
        results = []
        for rid in matched:
            try:
                results.append({"id": rid, **run_rule_by_id(rid, trigger="event", params=payload)})
            except Exception as e:
                results.append({"id": rid, "ok": False, "error": redact_all(str(e))[:300]})
        return {"ok": True, "action": "emit_event", "event": ev,
                "matched": len(matched), "triggered": len(results), "results": results}

    # ---- макросы
    if action in ("macro_add", "add_macro", "macro_save", "save_macro", "update_macro"):
        name = valid_name(args.get("name") or args.get("macro"), "имя макроса", 120)
        actions = normalize_actions(args.get("actions") if "actions" in args else (args.get("do") if "do" in args else args.get("steps")))
        desc = clean_text(args.get("description") or args.get("comment"), 500)
        now = _fmt_dt(_local_now())
        with _CONFIG_LOCK:
            cfg = load_config()
            auto = _auto_cfg(cfg)
            old = auto["macros"].get(name) if isinstance(auto["macros"].get(name), dict) else None
            macro = {
                "name": name, "description": desc, "actions": actions,
                "created_at": (old or {}).get("created_at") or now,
                "updated_at": now,
                "run_count": int((old or {}).get("run_count") or 0),
                "last_run": (old or {}).get("last_run") or "",
                "last_ok": (old or {}).get("last_ok"),
            }
            auto["macros"][name] = macro
            _save_auto(cfg)
        return {"ok": True, "action": "macro_add", "macro": _public_macro(macro),
                "duplicate": old is not None, "path": config_path()}
    if action in ("macros", "macro_list", "list_macros"):
        _, auto = _load_auto()
        macros = [_public_macro(m) for m in auto["macros"].values() if isinstance(m, dict)]
        macros.sort(key=lambda m: str(m.get("name") or ""))
        return {"ok": True, "action": "macro_list", "count": len(macros), "macros": macros}
    if action in ("macro_get", "get_macro", "macro"):
        name = clean_text(args.get("name") or args.get("macro"), 120)
        _, auto = _load_auto()
        m = auto["macros"].get(name)
        if not isinstance(m, dict):
            raise ExtraToolError(f"макрос не найден: {name}")
        return {"ok": True, "action": "macro_get", "macro": _public_macro(m)}
    if action in ("macro_delete", "delete_macro", "macro_remove", "remove_macro"):
        name = clean_text(args.get("name") or args.get("macro"), 120)
        with _CONFIG_LOCK:
            cfg = load_config()
            auto = _auto_cfg(cfg)
            existed = name in auto["macros"]
            if not existed:
                low = name.lower()
                for k in list(auto["macros"]):
                    if k.lower() == low:
                        name, existed = k, True
                        break
            if existed:
                auto["macros"].pop(name, None)
                _save_auto(cfg)
        return {"ok": True, "action": "macro_delete", "name": name, "removed": existed}
    if action in ("run_macro", "macro_run", "macro_exec"):
        name = clean_text(args.get("name") or args.get("macro"), 120)
        params = args.get("params") if isinstance(args.get("params"), dict) else {}
        return run_macro(name, params, depth=0, manual=True, triggered_by="manual")

    # ---- планировщик
    if action in ("start_scheduler", "scheduler_start", "start"):
        res = start_scheduler()
        res["action"] = action
        return res
    if action in ("stop_scheduler", "scheduler_stop", "stop"):
        res = stop_scheduler()
        res["action"] = action
        return res
    if action in ("scheduler", "scheduler_status"):
        return {"ok": True, "action": "scheduler_status", **scheduler_status(),
                "systemd": timer_status(), "cron": cron_status()}
    if action in ("tick", "check", "run_due"):
        res = tick(now=None, allow_run=_truthy(args.get("allow_run"), True))
        res["action"] = "tick"
        return res

    # ---- systemd timers, cron, autostart
    if action in ("timer_install", "systemd_install", "timer_add", "systemd_timer_install"):
        return timer_install(args)
    if action in ("timer_remove", "systemd_remove", "timer_delete"):
        return timer_remove(args)
    if action in ("timer_status", "timer_list", "systemd_status", "systemd_timers"):
        return timer_status()
    if action in ("cron_install", "cron_add", "crontab_install"):
        return cron_install(args)
    if action in ("cron_remove", "cron_delete", "crontab_remove"):
        return cron_remove(args)
    if action in ("cron_status", "cron_list", "crontab_status"):
        return cron_status()
    if action in ("autostart_add", "autostart_install", "autostart"):
        if action == "autostart" and str(args.get("op") or "").lower() in ("remove", "delete", "del"):
            return autostart_remove(args)
        if action == "autostart" and str(args.get("op") or "").lower() in ("list", "status"):
            return autostart_list()
        return autostart_add(args)
    if action in ("autostart_remove", "autostart_delete"):
        return autostart_remove(args)
    if action in ("autostart_list", "autostart_status"):
        return autostart_list()
    if action in ("history", "log", "runs"):
        _, auto = _load_auto()
        limit = _as_int(args.get("limit") or 20, 20, 1, 100)
        hist = list(auto.get("history") or [])[-limit:]
        return {"ok": True, "action": "history", "count": len(hist), "history": hist}
    raise ExtraToolError(
        f"неизвестное действие automation: {action} (status, rules, add, get, update, enable, "
        "disable, delete, run, emit_event, macro_add, macro_list, macro_get, macro_delete, "
        "run_macro, scheduler_status, start_scheduler, stop_scheduler, tick, timer_install, "
        "timer_remove, timer_status, cron_install, cron_remove, cron_status, autostart_add, "
        "autostart_remove, autostart_list, history)"
    )


def trigger_is_scheduled(rule: dict) -> bool:
    trig = rule.get("trigger") if isinstance(rule.get("trigger"), dict) else {}
    return trig.get("type") in ("cron", "interval", "daily", "once")


def _cli_main(argv: list[str]) -> int:
    def opt(name: str) -> str:
        if name in argv:
            i = argv.index(name)
            if i + 1 < len(argv):
                return argv[i + 1]
        return ""

    try:
        if "--run-rule" in argv:
            rid = opt("--run-rule")
            res = run_rule_by_id(rid, trigger="systemd")
            print(json.dumps({"ok": res.get("ok"), "rule": rid, "results": res.get("results"),
                              "error": res.get("error")}, ensure_ascii=False))
            return 0 if res.get("ok") else 1
        if "--run-macro" in argv:
            name = opt("--run-macro")
            res = run_macro(name, {}, manual=True, triggered_by="cli")
            print(json.dumps({"ok": res.get("ok"), "macro": name, "results": res.get("results"),
                              "error": res.get("error")}, ensure_ascii=False))
            return 0 if res.get("ok") else 1
        if "--tick" in argv:
            print(json.dumps(tick(), ensure_ascii=False))
            return 0
        print(json.dumps({"ok": False, "error": "использование: automation_tool.py --run-rule ID | --run-macro NAME | --tick"}, ensure_ascii=False))
        return 2
    except Exception as e:
        print(json.dumps({"ok": False, "error": redact_all(str(e))}, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    raise SystemExit(_cli_main(sys.argv[1:]))
