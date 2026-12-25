#!/usr/bin/env python3
"""Общие утилиты планировщика: время, длительности, повторения, форматирование."""
from __future__ import annotations

import calendar as _calendar
import datetime as _dt
import os
import re
import time
import uuid

WEEKDAY_NAMES_RU = (
    "понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье",
)
WEEKDAY_SHORT_RU = ("пн", "вт", "ср", "чт", "пт", "сб", "вс")
_WEEKDAY_ALIASES = {
    "0": 0, "пн": 0, "понедельник": 0, "monday": 0, "mon": 0, "mo": 0,
    "1": 1, "вт": 1, "вторник": 1, "tuesday": 1, "tue": 1, "tu": 1,
    "2": 2, "ср": 2, "среда": 2, "wednesday": 2, "wed": 2, "we": 2,
    "3": 3, "чт": 3, "четверг": 3, "thursday": 3, "thu": 3, "th": 3,
    "4": 4, "пт": 4, "пятница": 4, "friday": 4, "fri": 4, "fr": 4,
    "5": 5, "сб": 5, "суббота": 5, "saturday": 5, "sat": 5, "sa": 5,
    "6": 6, "вс": 6, "воскресенье": 6, "sunday": 6, "sun": 6, "su": 6,
}


def new_id(prefix: str = "") -> str:
    raw = uuid.uuid4().hex[:8]
    return f"{prefix}{raw}" if prefix else raw


def local_tz():
    return _dt.datetime.now().astimezone().tzinfo


def now_dt(now=None) -> _dt.datetime:
    if now is None:
        return _dt.datetime.now().astimezone()
    if isinstance(now, _dt.datetime):
        return now.astimezone() if now.tzinfo else now.replace(tzinfo=local_tz())
    return _dt.datetime.fromtimestamp(float(now), tz=local_tz())


def now_ts(now=None) -> float:
    if now is None:
        return time.time()
    if isinstance(now, _dt.datetime):
        return now.timestamp()
    return float(now)


def local_dt(ts: float) -> _dt.datetime:
    return _dt.datetime.fromtimestamp(float(ts), tz=local_tz())


def parse_duration(value, default: int | None = None) -> int:
    """Длительность в секундах: число, '5m', '1ч 30м', '00:05:00', '2 минуты'."""
    if value is None or value == "":
        if default is not None:
            return int(default)
        raise ValueError("не указана длительность")
    if isinstance(value, bool):
        raise ValueError("некорректная длительность")
    if isinstance(value, (int, float)):
        if value < 0:
            raise ValueError("длительность не может быть отрицательной")
        return int(round(value))
    s = str(value).strip().lower().replace(",", ".")
    if not s:
        raise ValueError("не указана длительность")
    if re.fullmatch(r"\d+(?:\.\d+)?", s):
        return int(round(float(s)))
    # таймкод HH:MM или HH:MM:SS
    m = re.fullmatch(r"(\d{1,3}):(\d{2})(?::(\d{2}))?", s)
    if m:
        a, b, c = int(m.group(1)), int(m.group(2)), int(m.group(3) or 0)
        if m.group(3) is not None:
            return a * 3600 + b * 60 + c
        return a * 60 + b
    if "полчас" in s or "пол час" in s or s == "полчаса":
        return 1800
    if s in ("час", "час.", "hour", "an hour", "1 hour") or s == "ч":
        return 3600
    total = 0.0
    found = False
    for num_s, unit in re.findall(r"(\d+(?:\.\d+)?)\s*([a-zа-яё]+)", s):
        num = float(num_s)
        unit = unit.lower()
        if unit.startswith(("ч", "h")):
            mult = 3600
        elif unit.startswith(("м", "m")) and not unit.startswith("ms"):
            mult = 60
        elif unit.startswith(("с", "s")):
            mult = 1
        elif unit.startswith(("д", "d")):
            mult = 86400
        elif unit.startswith(("н", "w")):
            mult = 604800
        else:
            continue
        total += num * mult
        found = True
    if found:
        return int(round(total))
    raise ValueError(f"не удалось разобрать длительность: {value!r}")


def parse_time_hhmm(value) -> tuple[int, int]:
    """Время суток '07:30' / '7.30' / '7 вечера' -> (час, минута)."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        num = float(value)
        if 0 <= num < 24:
            h = int(num)
            m = int(round((num - h) * 60))
            if m == 60:
                h, m = (h + 1) % 24, 0
            return h, m
    s = str(value or "").strip().lower()
    if not s:
        raise ValueError("не указано время")
    m = re.search(r"(\d{1,2})(?:[:.](\d{2}))?", s)
    if not m:
        raise ValueError(f"некорректное время: {value!r}")
    h = int(m.group(1))
    mi = int(m.group(2) or 0)
    if re.search(r"(вечера|pm|p\.m)", s) and h < 12:
        h += 12
    elif re.search(r"(дня|afternoon)", s) and h < 12:
        h += 12
    elif re.search(r"(ночи|am|a\.m)", s) and h == 12:
        h = 0
    if not (0 <= h <= 23 and 0 <= mi <= 59):
        raise ValueError(f"некорректное время: {value!r}")
    return h, mi


def parse_date(value, now=None) -> _dt.date:
    """Дата: '2026-12-27', '27.12.2026', '27.12', 'сегодня', 'завтра'."""
    base = now_dt(now)
    if isinstance(value, _dt.datetime):
        return value.date()
    if isinstance(value, _dt.date):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return local_dt(value).date()
    s = str(value or "").strip().lower()
    if not s or s in ("сегодня", "today", "сейчас"):
        return base.date()
    if s in ("завтра", "tomorrow"):
        return base.date() + _dt.timedelta(days=1)
    if s in ("послезавтра", "day after tomorrow"):
        return base.date() + _dt.timedelta(days=2)
    if s in ("вчера", "yesterday"):
        return base.date() - _dt.timedelta(days=1)
    m = re.search(r"(\d{4})-(\d{1,2})-(\d{1,2})", s)
    if m:
        return _dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    m = re.search(r"(\d{1,2})\.(\d{1,2})(?:\.(\d{2,4}))?", s)
    if m:
        d, mo = int(m.group(1)), int(m.group(2))
        y = m.group(3)
        if y:
            y = int(y)
            if y < 100:
                y += 2000
        else:
            y = base.year
        date = _dt.date(y, mo, d)
        if not m.group(3) and date < base.date() - _dt.timedelta(days=180):
            date = _dt.date(y + 1, mo, d)
        return date
    raise ValueError(f"не удалось разобрать дату: {value!r}")


def _looks_like_time_only(s: str) -> bool:
    return bool(re.fullmatch(r"\s*\d{1,2}(?:[:.]\d{2})?(?:\s*(?:утра|вечера|дня|ночи|am|pm))?\s*", s))


def parse_datetime(value, now=None, future: bool = False) -> float | None:
    """Строка/эпоха -> timestamp (секунды). Понимает ISO, русские даты и 'через N минут'."""
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise ValueError("некорректная дата/время")
    if isinstance(value, (int, float)):
        n = float(value)
        if n > 1e11:  # миллисекунды
            n /= 1000.0
        return n
    base = now_dt(now)
    base_ts = base.timestamp()
    s = str(value).strip().lower()
    if not s:
        return None
    # относительные выражения
    if s.startswith(("через ", "in ")):
        rest = s.split(" ", 1)[1]
        if re.search(r"полчас|пол час", rest):
            return base_ts + 1800
        return base_ts + parse_duration(rest)
    if s in ("сейчас", "now", "now()"):
        return base_ts
    # ISO 8601 (в т.ч. с Z и смещением)
    try:
        iso = s.replace("z", "+00:00")
        dtv = _dt.datetime.fromisoformat(iso)
        if dtv.tzinfo is None:
            dtv = dtv.replace(tzinfo=local_tz())
        return dtv.timestamp()
    except Exception:
        pass
    # слова сегодня/завтра + время
    day_shift = None
    if "послезавтра" in s:
        day_shift = 2
    elif "завтра" in s or "tomorrow" in s:
        day_shift = 1
    elif "сегодня" in s or "today" in s:
        day_shift = 0
    elif "вчера" in s or "yesterday" in s:
        day_shift = -1
    tmatch = re.search(r"(\d{1,2})[:.](\d{2})(?::(\d{2}))?", s)
    hh = mm = ss = None
    if tmatch:
        hh, mm = int(tmatch.group(1)), int(tmatch.group(2))
        ss = int(tmatch.group(3) or 0)
        if re.search(r"(вечера|pm|p\.m)", s) and hh < 12:
            hh += 12
        elif re.search(r"(дня|afternoon)", s) and hh < 12:
            hh += 12
        elif re.search(r"(ночи|am|a\.m)", s) and hh == 12:
            hh = 0
        if not (0 <= hh <= 23 and 0 <= mm <= 59 and 0 <= ss <= 59):
            raise ValueError(f"некорректное время: {value!r}")
    # дата
    date_val = None
    m_iso = re.search(r"(\d{4})-(\d{1,2})-(\d{1,2})", s)
    m_ru = re.search(r"(\d{1,2})\.(\d{1,2})(?:\.(\d{2,4}))?", s)
    if m_iso:
        date_val = _dt.date(int(m_iso.group(1)), int(m_iso.group(2)), int(m_iso.group(3)))
    elif m_ru:
        d, mo = int(m_ru.group(1)), int(m_ru.group(2))
        y = m_ru.group(3)
        if y:
            y = int(y)
            if y < 100:
                y += 2000
        else:
            y = base.year
        date_val = _dt.date(y, mo, d)
        if not m_ru.group(3) and date_val < base.date() - _dt.timedelta(days=180):
            date_val = _dt.date(y + 1, mo, d)
    elif day_shift is not None:
        date_val = base.date() + _dt.timedelta(days=day_shift)
    if date_val is not None:
        if hh is not None:
            dtv = _dt.datetime(date_val.year, date_val.month, date_val.day, hh, mm, ss, tzinfo=local_tz())
            ts = dtv.timestamp()
            if future and ts <= base_ts:
                ts += 86400
            return ts
        dtv = _dt.datetime(date_val.year, date_val.month, date_val.day, tzinfo=local_tz())
        return dtv.timestamp()
    if hh is not None:
        dtv = _dt.datetime(base.year, base.month, base.day, hh, mm, ss, tzinfo=local_tz())
        ts = dtv.timestamp()
        if future and ts <= base_ts:
            ts += 86400
        return ts
    # только время словами "в 7" / "9 вечера"
    m_h = re.search(r"(?:в|at)?\s*(\d{1,2})(?:\s*(утра|вечера|дня|ночи|am|pm))?", s)
    if m_h and _looks_like_time_only(s):
        h = int(m_h.group(1))
        word = m_h.group(2) or ""
        if word in ("вечера", "pm") and h < 12:
            h += 12
        elif word in ("дня",) and h < 12:
            h += 12
        elif word in ("ночи", "am") and h == 12:
            h = 0
        if 0 <= h <= 23:
            dtv = _dt.datetime(base.year, base.month, base.day, h, 0, 0, tzinfo=local_tz())
            ts = dtv.timestamp()
            if (future or True) and ts <= base_ts:
                ts += 86400
            return ts
    raise ValueError(f"не удалось разобрать дату/время: {value!r}")


def is_date_only(value) -> bool:
    if not isinstance(value, str):
        return False
    s = value.strip().lower()
    if not s:
        return False
    if re.search(r"\d{1,2}[:.]\d{2}", s):
        return False
    if re.search(r"\d{1,2}\s*(утра|вечера|дня|ночи|am|pm)", s):
        return False
    if s in ("сегодня", "завтра", "послезавтра", "today", "tomorrow"):
        return True
    return bool(re.fullmatch(r"\d{4}-\d{1,2}-\d{1,2}", s) or re.fullmatch(r"\d{1,2}\.\d{1,2}(?:\.\d{2,4})?", s))


def parse_weekdays(value, default=None) -> list[int]:
    """Дни недели 0=пн..6=вс. Понимает список, 'будни', 'выходные', 'ежедневно'."""
    if value is None or value == "":
        return list(default or [])
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        v = int(value)
        if v == 7:
            v = 6
        return [v] if 0 <= v <= 6 else []
    if isinstance(value, (list, tuple)):
        out: list[int] = []
        for x in value:
            for d in parse_weekdays(x):
                if d not in out:
                    out.append(d)
        return sorted(out)
    s = str(value).strip().lower()
    if not s:
        return []
    if s in ("будни", "по будням", "weekdays", "workdays", "рабочие"):
        return [0, 1, 2, 3, 4]
    if s in ("выходные", "по выходным", "weekends"):
        return [5, 6]
    if s in ("ежедневно", "каждый день", "daily", "everyday", "каждый"):
        return [0, 1, 2, 3, 4, 5, 6]
    out = []
    # числа 0-7 через запятую/пробел
    if re.fullmatch(r"[\d,\s]+", s):
        for tok in re.split(r"[\s,]+", s):
            if not tok:
                continue
            v = int(tok)
            if v == 7:
                v = 6
            if 0 <= v <= 6 and v not in out:
                out.append(v)
        return sorted(out)
    for tok in re.split(r"[\s,;/]+", s):
        tok = tok.strip(".()")
        if not tok:
            continue
        if tok in _WEEKDAY_ALIASES:
            d = _WEEKDAY_ALIASES[tok]
            if d not in out:
                out.append(d)
        elif len(tok) >= 2:
            for key, d in _WEEKDAY_ALIASES.items():
                if len(key) > 2 and tok.startswith(key[:3]) and d not in out:
                    out.append(d)
                    break
    return sorted(out)


def add_months(dt: _dt.datetime, months: int) -> _dt.datetime:
    month_idx = dt.month - 1 + months
    year = dt.year + month_idx // 12
    month = month_idx % 12 + 1
    day = min(dt.day, _calendar.monthrange(year, month)[1])
    return dt.replace(year=year, month=month, day=day)


def advance_repeat(dt: _dt.datetime, repeat: str, interval_seconds: float = 0, weekdays=None) -> _dt.datetime:
    """Следующий момент для повторения. repeat: daily/weekly/monthly/yearly/weekdays/interval."""
    r = (repeat or "none").strip().lower()
    if r in ("interval", "every", "repeat"):
        step = max(1.0, float(interval_seconds or 0))
        return dt + _dt.timedelta(seconds=step)
    if r in ("daily", "ежедневно", "каждый день"):
        return dt + _dt.timedelta(days=1)
    if r in ("weekly", "еженедельно"):
        return dt + _dt.timedelta(weeks=1)
    if r in ("monthly", "ежемесячно"):
        return add_months(dt, 1)
    if r in ("yearly", "ежегодно"):
        return add_months(dt, 12)
    if r in ("weekdays", "по будням", "будни"):
        nxt = dt + _dt.timedelta(days=1)
        while nxt.weekday() >= 5:
            nxt += _dt.timedelta(days=1)
        return nxt
    if r in ("weekday", "custom", "days") and weekdays:
        nxt = (dt + _dt.timedelta(days=1)).replace(hour=dt.hour, minute=dt.minute, second=0, microsecond=0)
        for _ in range(14):
            if nxt.weekday() in weekdays:
                return nxt
            nxt += _dt.timedelta(days=1)
    return dt


def parse_repeat(value, interval_minutes=None) -> tuple[str, float]:
    """Нормализовать повтор: (repeat, interval_seconds)."""
    if interval_minutes not in (None, "", 0, "0"):
        try:
            return "interval", float(interval_minutes) * 60.0
        except Exception:
            pass
    s = str(value or "none").strip().lower()
    if not s or s in ("none", "no", "нет", "once", "один раз", "разовый"):
        return "none", 0.0
    if s in ("daily", "ежедневно", "каждый день", "day"):
        return "daily", 0.0
    if s in ("weekly", "еженедельно", "week", "каждую неделю"):
        return "weekly", 0.0
    if s in ("monthly", "ежемесячно", "month"):
        return "monthly", 0.0
    if s in ("yearly", "ежегодно", "year", "annually"):
        return "yearly", 0.0
    if s in ("weekdays", "по будням", "будни", "workdays"):
        return "weekdays", 0.0
    m = re.match(r"^(?:every|каждые|каждую|через|interval)\s+(.+)$", s)
    if m:
        try:
            return "interval", float(parse_duration(m.group(1)))
        except Exception:
            pass
    try:
        secs = parse_duration(s)
        if secs > 0:
            return "interval", float(secs)
    except Exception:
        pass
    return "none", 0.0


def format_duration(seconds) -> str:
    try:
        s = int(round(float(seconds)))
    except Exception:
        return "—"
    if s < 0:
        s = 0
    days, s = divmod(s, 86400)
    hours, s = divmod(s, 3600)
    mins, secs = divmod(s, 60)
    parts: list[str] = []
    if days:
        parts.append(f"{days} д")
    if hours:
        parts.append(f"{hours} ч")
    if mins:
        parts.append(f"{mins} мин")
    if secs and not days and not hours:
        parts.append(f"{secs} с")
    if not parts:
        return "0 с"
    return " ".join(parts[:3])


def format_time(ts: float) -> str:
    return local_dt(ts).strftime("%H:%M")


def format_date(ts: float) -> str:
    return local_dt(ts).strftime("%d.%m.%Y")


def format_ts(ts: float, with_date: bool = True) -> str:
    dt = local_dt(ts)
    return dt.strftime("%d.%m %H:%M" if with_date else "%H:%M")


def format_weekday(ts: float) -> str:
    return WEEKDAY_SHORT_RU[local_dt(ts).weekday()]


def repeat_label(repeat: str, repeat_days=None, interval_seconds=None) -> str:
    r = (repeat or "none").lower()
    if repeat_days:
        return "по дням: " + ", ".join(WEEKDAY_SHORT_RU[int(d)] for d in repeat_days)
    if r == "daily":
        return "ежедневно"
    if r == "weekly":
        return "еженедельно"
    if r == "monthly":
        return "ежемесячно"
    if r == "yearly":
        return "ежегодно"
    if r == "weekdays":
        return "по будням"
    if r == "interval":
        return f"каждые {format_duration(interval_seconds or 0)}"
    return "один раз"


def parse_time_list(value) -> list[str]:
    if value is None or value == "":
        return []
    if isinstance(value, (int, float)):
        return [str(value)]
    if isinstance(value, (list, tuple)):
        return [str(v) for v in value if str(v).strip()]
    return [x.strip() for x in re.split(r"[,;]", str(value)) if x.strip()]


def parse_int(value, default=None, min_value=None, max_value=None) -> int:
    if value is None or value == "":
        if default is None:
            raise ValueError("не указано число")
        return int(default)
    try:
        n = int(round(float(str(value).replace(",", ".")))) if not isinstance(value, int) else value
    except Exception:
        raise ValueError(f"некорректное число: {value!r}") from None
    if min_value is not None and n < min_value:
        n = min_value
    if max_value is not None and n > max_value:
        n = max_value
    return int(n)


def bool_arg(value, default: bool = True) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    if isinstance(value, (int, float)):
        return bool(value)
    s = str(value).strip().lower()
    if s in ("1", "true", "yes", "on", "да", "истина"):
        return True
    if s in ("0", "false", "no", "off", "нет", "ложь", ""):
        return False
    return default


def human_day(ts: float, now=None) -> str:
    d = local_dt(ts).date()
    today = now_dt(now).date()
    if d == today:
        return "сегодня"
    if d == today + _dt.timedelta(days=1):
        return "завтра"
    if d == today - _dt.timedelta(days=1):
        return "вчера"
    return d.strftime("%d.%m.%Y") + f" ({WEEKDAY_SHORT_RU[d.weekday()]})"


def safe_path(path: str) -> str:
    return os.path.realpath(os.path.abspath(os.path.expanduser(str(path))))
