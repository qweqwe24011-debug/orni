#!/usr/bin/env python3
"""Инструменты расписания: будильники, таймеры, Помодоро, секундомер, напоминания."""
from __future__ import annotations

import datetime as _dt

from .util import (
    WEEKDAY_SHORT_RU, advance_repeat, bool_arg, format_date, format_duration,
    format_time, format_ts, format_weekday, local_dt, local_tz, new_id, now_dt,
    now_ts, parse_date, parse_datetime, parse_duration, parse_repeat, parse_time_hhmm,
    parse_weekdays, repeat_label, parse_int,
)


def _fmt_stopwatch(seconds: float) -> str:
    s = max(0, int(seconds))
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{sec:02d}"


class ScheduleMixin:
    # ============================================================ БУДИЛЬНИКИ
    def _alarm_next_at(self, time_str: str, repeat_days, date_str, now: float) -> float:
        base = local_dt(now)
        if date_str:
            d = parse_date(date_str, now)
            h, m = parse_time_hhmm(time_str)
            return _dt.datetime(d.year, d.month, d.day, h, m, tzinfo=local_tz()).timestamp()
        h, m = parse_time_hhmm(time_str)
        if repeat_days:
            days = set(int(x) for x in repeat_days)
            for offset in range(0, 8):
                d = base.date() + _dt.timedelta(days=offset)
                if d.weekday() in days:
                    ts = _dt.datetime(d.year, d.month, d.day, h, m, tzinfo=local_tz()).timestamp()
                    if ts > now + 0.5:
                        return ts
        today = _dt.datetime(base.year, base.month, base.day, h, m, tzinfo=local_tz()).timestamp()
        return today if today > now + 0.5 else today + 86400

    def _alarm_view(self, a: dict) -> dict:
        out = {
            "id": a.get("id"),
            "time": a.get("time"),
            "label": a.get("label") or "Будильник",
            "repeat_days": list(a.get("repeat_days") or []),
            "date": a.get("date"),
            "enabled": bool(a.get("enabled", True)),
            "sound": bool(a.get("sound", True)),
            "voice": bool(a.get("voice", True)),
        }
        if a.get("enabled") and a.get("next_at"):
            out["next_at"] = a["next_at"]
            out["next"] = format_ts(a["next_at"])
            out["next_in"] = format_duration(max(0, a["next_at"] - now_ts()))
        out["repeat"] = repeat_label("none", a.get("repeat_days"))
        return out

    def _alarm_desc(self, a: dict) -> str:
        rep = a.get("repeat_days") or []
        when = a.get("time") or "?"
        if a.get("date") and not rep:
            when = f"{format_date(parse_datetime(a['date']))} {when}"
        elif rep:
            if sorted(rep) == [0, 1, 2, 3, 4, 5, 6]:
                when += " ежедневно"
            elif sorted(rep) == [0, 1, 2, 3, 4]:
                when += " по будням"
            elif sorted(rep) == [5, 6]:
                when += " по выходным"
            else:
                when += " по дням: " + ", ".join(WEEKDAY_SHORT_RU[int(x)] for x in sorted(rep))
        label = str(a.get("label") or "").strip()
        if label and label.lower() not in ("будильник", "будильник сработал"):
            when += f" — {label}"
        if not a.get("enabled", True):
            when += " (выключен)"
        return when

    def tool_alarm(self, args: dict) -> dict:
        args = args if isinstance(args, dict) else {}
        action = str(args.get("action") or "list").strip().lower()
        with self.lock:
            alarms: list[dict] = self.data.setdefault("alarms", [])
            now = self._now()
            if action in ("list", "show", "status"):
                items = [self._alarm_view(a) for a in alarms]
                active = [self._alarm_desc(a) for a in alarms if a.get("enabled", True)]
                if not items:
                    msg = "Будильники не установлены."
                else:
                    msg = "Будильники: " + "; ".join(active) if active else "Все будильники выключены."
                return self._ok(items=items, message=msg)
            if action in ("create", "add", "set", "new"):
                raw_time = args.get("time", args.get("at", args.get("alarm_time")))
                if raw_time in (None, ""):
                    return self._err("укажите время будильника, например 07:30")
                date_str = args.get("date")
                time_str = str(raw_time).strip()
                # если передана полная дата-время
                if any(ch in time_str for ch in ("-", ".")) and ":" in time_str:
                    ts = parse_datetime(time_str, now=now)
                    dt = local_dt(ts)
                    time_str = dt.strftime("%H:%M")
                    date_str = dt.strftime("%Y-%m-%d")
                else:
                    hh, mm = parse_time_hhmm(raw_time)
                    time_str = f"{hh:02d}:{mm:02d}"
                repeat_days = parse_weekdays(args.get("repeat_days", args.get("days") or args.get("weekdays")))
                rep = str(args.get("repeat") or "").strip().lower()
                if not repeat_days:
                    if rep in ("daily", "ежедневно", "каждый день"):
                        repeat_days = [0, 1, 2, 3, 4, 5, 6]
                    elif rep in ("weekdays", "будни", "по будням"):
                        repeat_days = [0, 1, 2, 3, 4]
                    elif rep in ("weekends", "выходные", "по выходным"):
                        repeat_days = [5, 6]
                    elif rep == "weekly":
                        repeat_days = [local_dt(now).weekday()]
                next_at = self._alarm_next_at(time_str, repeat_days, date_str, now)
                if date_str and next_at <= now and not repeat_days:
                    return self._err("указанное время уже прошло — выберите будущее время")
                label = str(args.get("label") or args.get("name") or args.get("text") or "Будильник").strip() or "Будильник"
                item = {
                    "id": new_id("al"),
                    "time": time_str,
                    "label": label,
                    "repeat_days": repeat_days,
                    "date": str(date_str) if date_str else None,
                    "enabled": True,
                    "next_at": next_at,
                    "snoozed": False,
                    "sound": bool_arg(args.get("sound"), True),
                    "voice": bool_arg(args.get("voice"), True),
                    "created_at": now,
                    "last_fired_at": None,
                }
                alarms.append(item)
                self._save_locked()
                msg = f"Будильник на {self._alarm_desc(item)} установлен (сработает {format_ts(next_at)})."
                return self._ok(id=item["id"], alarm=self._alarm_view(item), message=msg)
            if action in ("update", "edit", "change"):
                item = self._find(alarms, args.get("id") or args.get("alarm_id"))
                if item is None:
                    return self._err("будильник не найден")
                if args.get("time") not in (None, ""):
                    hh, mm = parse_time_hhmm(args.get("time"))
                    item["time"] = f"{hh:02d}:{mm:02d}"
                if args.get("label") is not None:
                    item["label"] = str(args.get("label") or "Будильник").strip() or "Будильник"
                if args.get("date") is not None:
                    item["date"] = str(args.get("date")) if args.get("date") else None
                if any(k in args for k in ("repeat_days", "days", "weekdays", "repeat")):
                    rd = parse_weekdays(args.get("repeat_days", args.get("days") or args.get("weekdays")))
                    rep = str(args.get("repeat") or "").strip().lower()
                    if not rd:
                        if rep in ("daily", "ежедневно"):
                            rd = [0, 1, 2, 3, 4, 5, 6]
                        elif rep in ("weekdays", "будни"):
                            rd = [0, 1, 2, 3, 4]
                        elif rep in ("weekends", "выходные"):
                            rd = [5, 6]
                        elif rep in ("none", "нет", "once", "разовый"):
                            rd = []
                    item["repeat_days"] = rd
                if "sound" in args:
                    item["sound"] = bool_arg(args.get("sound"), True)
                if "voice" in args:
                    item["voice"] = bool_arg(args.get("voice"), True)
                if "enabled" in args:
                    item["enabled"] = bool_arg(args.get("enabled"), True)
                item["snoozed"] = False
                if item.get("enabled", True):
                    item["next_at"] = self._alarm_next_at(item["time"], item.get("repeat_days"), item.get("date"), now)
                self._save_locked()
                return self._ok(id=item["id"], alarm=self._alarm_view(item),
                                message=f"Будильник изменён: {self._alarm_desc(item)}.")
            if action in ("snooze", "snooze_alarm"):
                item = self._find(alarms, args.get("id") or args.get("alarm_id"))
                if item is None:
                    return self._err("будильник не найден")
                minutes = parse_int(args.get("minutes", args.get("snooze_minutes", 9)), 9, 1, 1440)
                item["next_at"] = now + minutes * 60
                item["enabled"] = True
                item["snoozed"] = True
                self._save_locked()
                return self._ok(id=item["id"], message=f"Будильник отложен на {minutes} мин (до {format_time(item['next_at'])}).")
            if action in ("dismiss", "stop"):
                item = self._find(alarms, args.get("id") or args.get("alarm_id"))
                if item is None:
                    return self._err("будильник не найден")
                item["snoozed"] = False
                if item.get("repeat_days"):
                    item["enabled"] = True
                    item["next_at"] = self._alarm_next_at(item["time"], item["repeat_days"], item.get("date"), now)
                else:
                    item["enabled"] = False
                    item["next_at"] = None
                self._save_locked()
                return self._ok(id=item["id"], message="Будильник остановлен.")
            if action in ("toggle", "enable", "disable"):
                item = self._find(alarms, args.get("id") or args.get("alarm_id"))
                if item is None:
                    return self._err("будильник не найден")
                if action == "enable":
                    item["enabled"] = True
                elif action == "disable":
                    item["enabled"] = False
                else:
                    item["enabled"] = not item.get("enabled", True)
                if item["enabled"]:
                    item["next_at"] = self._alarm_next_at(item["time"], item.get("repeat_days"), item.get("date"), now)
                self._save_locked()
                return self._ok(id=item["id"], alarm=self._alarm_view(item),
                                message=("Будильник включён: " if item["enabled"] else "Будильник выключен: ") + self._alarm_desc(item))
            if action in ("delete", "remove", "del"):
                item = self._remove_id(alarms, args.get("id") or args.get("alarm_id"))
                if item is None:
                    return self._err("будильник не найден")
                self._save_locked()
                return self._ok(id=item["id"], message=f"Будильник на {item.get('time')} удалён.")
            if action in ("clear", "delete_all"):
                count = len(alarms)
                alarms.clear()
                self._save_locked()
                return self._ok(message=f"Удалено будильников: {count}.")
            return self._err(f"неизвестное действие alarm: {action}")

    def _tick_alarms_locked(self, now: float, out: list[dict]) -> bool:
        changed = False
        for a in self.data.get("alarms") or []:
            if not a.get("enabled", True):
                continue
            nxt = a.get("next_at")
            if not nxt or float(nxt) > now + 0.2:
                continue
            label = str(a.get("label") or "Будильник").strip()
            when = str(a.get("time") or format_time(now))
            text = f"Будильник на {when}"
            if label and label.lower() != "будильник":
                text += f": {label}"
            else:
                text += " сработал"
            speak = f"Будильник. {label}" if label and label.lower() != "будильник" else "Будильник сработал"
            self._push_notification(
                out, kind="alarm", title="Будильник", text=text, speak=speak,
                voice=bool(a.get("voice", True)), sound=bool(a.get("sound", True)),
                sound_kind="alarm", ref_id=a.get("id"),
            )
            a["last_fired_at"] = now
            snoozed = bool(a.get("snoozed"))
            a["snoozed"] = False
            if a.get("repeat_days"):
                a["enabled"] = True
                a["next_at"] = self._alarm_next_at(a.get("time") or when, a.get("repeat_days"), None, now + 1)
            else:
                a["enabled"] = False
                a["next_at"] = None
            changed = True
        return changed

    # ================================================================ ТАЙМЕРЫ
    def _timer_view(self, t: dict, now: float) -> dict:
        item = {
            "id": t.get("id"),
            "kind": t.get("kind", "timer"),
            "label": t.get("label") or ("Помодоро" if t.get("kind") == "pomodoro" else "Таймер"),
            "running": bool(t.get("running", True)),
            "sound": bool(t.get("sound", True)),
            "voice": bool(t.get("voice", True)),
        }
        if t.get("kind") == "pomodoro":
            item["state"] = t.get("state", "work")
            item["work_minutes"] = t.get("work_min", 25)
            item["break_minutes"] = t.get("break_min", 5)
            item["long_break_minutes"] = t.get("long_break_min", 15)
            item["rounds"] = t.get("rounds", 4)
            item["completed"] = t.get("completed", 0)
        if t.get("running"):
            rem = max(0.0, float(t.get("ends_at") or now) - now)
        else:
            rem = max(0.0, float(t.get("remaining_s") or 0))
        item["remaining_s"] = int(round(rem))
        item["remaining"] = format_duration(rem)
        if t.get("running") and t.get("ends_at"):
            item["ends_at"] = t["ends_at"]
            item["ends_at_text"] = format_time(t["ends_at"])
        return item

    def _timer_state_label(self, t: dict) -> str:
        if t.get("kind") != "pomodoro":
            return ""
        state = t.get("state", "work")
        names = {"work": "работа", "break": "перерыв", "long_break": "длинный перерыв"}
        return names.get(state, state)

    def tool_timer(self, args: dict) -> dict:
        args = args if isinstance(args, dict) else {}
        action = str(args.get("action") or "list").strip().lower()
        with self.lock:
            timers: list[dict] = self.data.setdefault("timers", [])
            now = self._now()
            if action in ("list", "status", "show"):
                items = [self._timer_view(t, now) for t in timers]
                if not items:
                    msg = "Активных таймеров нет."
                else:
                    parts = []
                    for it in items:
                        label = it["label"]
                        if it.get("kind") == "pomodoro":
                            state = {"work": "работа", "break": "перерыв", "long_break": "длинный перерыв"}.get(it.get("state"), it.get("state"))
                            parts.append(f"Помодоро ({state}): осталось {it['remaining']}" + ("" if it["running"] else " (на паузе)"))
                        else:
                            parts.append(f"{label}: осталось {it['remaining']}" + ("" if it["running"] else " (на паузе)"))
                    msg = "Таймеры: " + "; ".join(parts) + "."
                return self._ok(items=items, message=msg)
            if action in ("start", "create", "new", "set"):
                kind = str(args.get("kind") or args.get("mode") or "timer").strip().lower()
                is_pomo = kind in ("pomodoro", "помодоро", "pomo")
                if is_pomo:
                    for old in timers:
                        if old.get("kind") == "pomodoro":
                            return self._err(
                                f"Помодоро уже запущен (id {old.get('id')}). Отмените его или продолжите.",
                                id=old.get("id"),
                            )
                    work_min = parse_int(
                        args.get("work_minutes", args.get("work_min", args.get("minutes", 25))),
                        25, 1, 240,
                    )
                    break_min = parse_int(args.get("break_minutes", args.get("break_min", 5)), 5, 1, 120)
                    long_min = parse_int(args.get("long_break_minutes", args.get("long_break_min", 15)), 15, 1, 240)
                    rounds = parse_int(args.get("rounds", 4), 4, 1, 20)
                    item = {
                        "id": new_id("tm"),
                        "kind": "pomodoro",
                        "label": str(args.get("label") or "Помодоро").strip() or "Помодоро",
                        "state": "work",
                        "work_min": work_min,
                        "break_min": break_min,
                        "long_break_min": long_min,
                        "rounds": rounds,
                        "completed": 0,
                        "running": True,
                        "ends_at": now + work_min * 60,
                        "remaining_s": work_min * 60,
                        "duration_s": work_min * 60,
                        "sound": bool_arg(args.get("sound"), True),
                        "voice": bool_arg(args.get("voice"), True),
                        "created_at": now,
                    }
                    timers.append(item)
                    self._save_locked()
                    return self._ok(
                        id=item["id"], timer=self._timer_view(item, now),
                        message=f"Помодоро запущен: {work_min} мин работы, перерыв {break_min} мин (до {format_time(item['ends_at'])}).",
                    )
                seconds = None
                if args.get("minutes") not in (None, ""):
                    seconds = int(round(float(str(args.get("minutes")).replace(",", ".")) * 60))
                elif args.get("seconds") not in (None, ""):
                    seconds = parse_int(args.get("seconds"), 0, 0, 7 * 86400)
                elif args.get("duration_seconds") not in (None, ""):
                    seconds = parse_int(args.get("duration_seconds"), 0, 0, 7 * 86400)
                elif args.get("duration") not in (None, ""):
                    raw_d = args.get("duration")
                    if isinstance(raw_d, (int, float)) and not isinstance(raw_d, bool):
                        seconds = int(round(float(raw_d)))
                    else:
                        seconds = parse_duration(raw_d)
                if not seconds or seconds <= 0:
                    return self._err("укажите длительность таймера: minutes (минуты) или duration ('5m', '1ч 30м')")
                if seconds > 7 * 86400:
                    return self._err("слишком большой таймер (максимум 7 дней)")
                label = str(args.get("label") or args.get("name") or args.get("text") or "Таймер").strip() or "Таймер"
                item = {
                    "id": new_id("tm"),
                    "kind": "timer",
                    "label": label,
                    "running": True,
                    "ends_at": now + seconds,
                    "remaining_s": seconds,
                    "duration_s": seconds,
                    "sound": bool_arg(args.get("sound"), True),
                    "voice": bool_arg(args.get("voice"), True),
                    "created_at": now,
                }
                timers.append(item)
                self._save_locked()
                return self._ok(
                    id=item["id"], timer=self._timer_view(item, now),
                    message=f"Таймер «{label}» на {format_duration(seconds)} запущен (до {format_time(item['ends_at'])}).",
                )
            if action in ("cancel", "delete", "remove", "stop"):
                tid = args.get("id") or args.get("timer_id")
                if tid not in (None, ""):
                    item = self._remove_id(timers, tid)
                    if item is None:
                        return self._err("таймер не найден")
                    self._save_locked()
                    return self._ok(id=item["id"], message="Таймер отменён.")
                count = len(timers)
                timers.clear()
                self._save_locked()
                return self._ok(message=f"Отменено таймеров: {count}.")
            if action in ("pause", "resume", "add"):
                tid = args.get("id") or args.get("timer_id")
                item = self._find(timers, tid) if tid not in (None, "") else (timers[0] if len(timers) == 1 else None)
                if item is None:
                    return self._err("укажите id таймера" if not timers else "таймер не найден или неоднозначен")
                if action == "pause":
                    if item.get("running"):
                        item["remaining_s"] = max(0.0, float(item.get("ends_at") or now) - now)
                        item["running"] = False
                    self._save_locked()
                    return self._ok(id=item["id"], timer=self._timer_view(item, now), message="Таймер поставлен на паузу.")
                if action == "resume":
                    if not item.get("running"):
                        rem = max(1.0, float(item.get("remaining_s") or 0) or item.get("duration_s") or 60)
                        item["ends_at"] = now + rem
                        item["running"] = True
                    self._save_locked()
                    return self._ok(id=item["id"], timer=self._timer_view(item, now),
                                    message=f"Таймер продолжен, осталось {format_duration(item['ends_at'] - now)}.")
                # add времени
                if args.get("minutes") not in (None, ""):
                    extra = int(round(float(str(args.get("minutes")).replace(",", ".")) * 60))
                elif args.get("seconds") not in (None, ""):
                    extra = parse_int(args.get("seconds"), 0, 0, 86400)
                else:
                    extra = parse_duration(args.get("duration") or args.get("add") or args.get("amount") or "1m")
                if extra <= 0:
                    return self._err("укажите, сколько добавить (minutes или duration)")
                if item.get("running"):
                    item["ends_at"] = float(item.get("ends_at") or now) + extra
                else:
                    item["remaining_s"] = float(item.get("remaining_s") or 0) + extra
                self._save_locked()
                return self._ok(id=item["id"], timer=self._timer_view(item, now),
                                message=f"Добавлено {format_duration(extra)}. Осталось {self._timer_view(item, now)['remaining']}.")
            return self._err(f"неизвестное действие timer: {action}")

    def _tick_timers_locked(self, now: float, out: list[dict]) -> bool:
        changed = False
        timers: list[dict] = self.data.get("timers") or []
        i = 0
        while i < len(timers):
            t = timers[i]
            if not t.get("running") or not t.get("ends_at") or float(t["ends_at"]) > now + 0.2:
                i += 1
                continue
            label = str(t.get("label") or ("Помодоро" if t.get("kind") == "pomodoro" else "Таймер")).strip()
            if t.get("kind") == "pomodoro":
                state = t.get("state", "work")
                work_min = int(t.get("work_min", 25))
                break_min = int(t.get("break_min", 5))
                long_min = int(t.get("long_break_min", 15))
                rounds = max(1, int(t.get("rounds", 4)))
                completed = int(t.get("completed", 0))
                if state == "work":
                    completed += 1
                    if completed >= rounds:
                        t["state"] = "long_break"
                        next_min = long_min
                        text = f"Помодоро-цикл завершён: сделайте длинный перерыв {long_min} мин."
                        speak = f"Помодоро завершён. Сделайте длинный перерыв, {long_min} минут."
                        t["completed"] = rounds
                    else:
                        t["state"] = "break"
                        next_min = break_min
                        text = f"Помодоро завершён: короткий перерыв {break_min} мин."
                        speak = f"Помодоро завершён. Сделайте короткий перерыв, {break_min} минут."
                        t["completed"] = completed
                else:
                    if state == "long_break":
                        t["completed"] = 0
                    t["state"] = "work"
                    next_min = work_min
                    text = f"Перерыв окончен: начинаем следующий помодоро на {work_min} мин."
                    speak = f"Перерыв окончен. Начинаем следующий помодоро, {work_min} минут."
                t["running"] = True
                t["ends_at"] = now + next_min * 60
                t["remaining_s"] = next_min * 60
                self._push_notification(
                    out, kind="pomodoro", title="Помодоро", text=text, speak=speak,
                    voice=bool(t.get("voice", True)), sound=bool(t.get("sound", True)),
                    sound_kind="alarm", ref_id=t.get("id"),
                )
                i += 1
            else:
                text = f"Таймер «{label}» завершён." if label and label != "Таймер" else "Время вышло."
                speak = f"Таймер завершён. {label}" if label and label != "Таймер" else "Таймер. Время вышло."
                self._push_notification(
                    out, kind="timer", title="Таймер", text=text, speak=speak,
                    voice=bool(t.get("voice", True)), sound=bool(t.get("sound", True)),
                    sound_kind="alarm", ref_id=t.get("id"),
                )
                timers.pop(i)
            changed = True
        return changed

    # ============================================================ СЕКУНДОМЕР
    def _sw_view(self, s: dict, now: float) -> dict:
        elapsed = float(s.get("accumulated_s") or 0)
        if s.get("running") and s.get("started_at"):
            elapsed += max(0.0, now - float(s["started_at"]))
        return {
            "id": s.get("id"),
            "label": s.get("label") or "Секундомер",
            "running": bool(s.get("running")),
            "elapsed_s": round(elapsed, 2),
            "elapsed": _fmt_stopwatch(elapsed),
            "laps": list(s.get("laps") or []),
        }

    def tool_stopwatch(self, args: dict) -> dict:
        args = args if isinstance(args, dict) else {}
        action = str(args.get("action") or "status").strip().lower()
        with self.lock:
            sws: list[dict] = self.data.setdefault("stopwatches", [])
            now = self._now()
            if action in ("list", "status", "show"):
                items = [self._sw_view(s, now) for s in sws]
                if not items:
                    return self._ok(items=[], message="Секундомер не запущен.")
                msg = "Секундомер: " + "; ".join(
                    f"{it['label']} — {it['elapsed']}" + ("" if it["running"] else " (пауза)")
                    for it in items
                ) + "."
                return self._ok(items=items, message=msg)
            if action in ("start", "new", "reset_start"):
                for s in sws:
                    if s.get("running"):
                        s["accumulated_s"] = float(s.get("accumulated_s") or 0) + max(0.0, now - float(s.get("started_at") or now))
                        s["running"] = False
                # если есть один и он не running, перезапускаем его
                if len(sws) == 1 and not sws[0].get("running"):
                    item = sws[0]
                    item.update({"running": True, "started_at": now, "accumulated_s": 0.0, "laps": []})
                else:
                    item = {
                        "id": new_id("sw"),
                        "label": str(args.get("label") or args.get("name") or "Секундомер").strip() or "Секундомер",
                        "running": True,
                        "started_at": now,
                        "accumulated_s": 0.0,
                        "laps": [],
                        "created_at": now,
                    }
                    sws.append(item)
                self._save_locked()
                return self._ok(id=item["id"], stopwatch=self._sw_view(item, now), message="Секундомер запущен.")
            if action in ("stop", "pause"):
                sid = args.get("id") or args.get("stopwatch_id")
                item = self._find(sws, sid) if sid not in (None, "") else (sws[-1] if sws else None)
                if item is None:
                    return self._err("секундомер не запущен")
                if item.get("running"):
                    item["accumulated_s"] = float(item.get("accumulated_s") or 0) + max(0.0, now - float(item.get("started_at") or now))
                    item["running"] = False
                    item["started_at"] = None
                self._save_locked()
                view = self._sw_view(item, now)
                return self._ok(id=item["id"], stopwatch=view, message=f"Секундомер остановлен: {view['elapsed']}.")
            if action == "resume":
                sid = args.get("id") or args.get("stopwatch_id")
                item = self._find(sws, sid) if sid not in (None, "") else (sws[-1] if sws else None)
                if item is None:
                    return self._err("секундомер не найден")
                if not item.get("running"):
                    item["running"] = True
                    item["started_at"] = now
                self._save_locked()
                return self._ok(id=item["id"], stopwatch=self._sw_view(item, now), message="Секундомер продолжен.")
            if action == "lap":
                sid = args.get("id") or args.get("stopwatch_id")
                item = self._find(sws, sid) if sid not in (None, "") else (sws[-1] if sws else None)
                if item is None:
                    return self._err("секундомер не найден")
                view = self._sw_view(item, now)
                laps = item.setdefault("laps", [])
                prev = float(laps[-1]["total_s"]) if laps else 0.0
                lap = {
                    "n": len(laps) + 1,
                    "total_s": view["elapsed_s"],
                    "total": view["elapsed"],
                    "split_s": round(view["elapsed_s"] - prev, 2),
                    "split": _fmt_stopwatch(view["elapsed_s"] - prev),
                }
                laps.append(lap)
                self._save_locked()
                return self._ok(id=item["id"], lap=lap, laps=laps,
                                message=f"Круг {lap['n']}: {lap['total']} (отрезок {lap['split']}).")
            if action == "reset":
                sid = args.get("id") or args.get("stopwatch_id")
                item = self._find(sws, sid) if sid not in (None, "") else (sws[-1] if sws else None)
                if item is None:
                    return self._err("секундомер не найден")
                item["accumulated_s"] = 0.0
                item["started_at"] = now if item.get("running") else None
                item["laps"] = []
                self._save_locked()
                return self._ok(id=item["id"], stopwatch=self._sw_view(item, now), message="Секундомер сброшен.")
            if action in ("delete", "remove"):
                sid = args.get("id") or args.get("stopwatch_id")
                item = self._find(sws, sid) if sid not in (None, "") else (sws[-1] if sws else None)
                if item is None:
                    return self._err("секундомер не найден")
                sws.remove(item)
                self._save_locked()
                return self._ok(id=item["id"], message="Секундомер удалён.")
            return self._err(f"неизвестное действие stopwatch: {action}")

    # ============================================================= НАПОМИНАНИЯ
    def _next_reminder_due(self, due: float, repeat: str, interval_seconds: float, weekdays, until, now: float) -> float | None:
        r = (repeat or "none").lower()
        if r == "none":
            return None
        if weekdays and r not in ("daily",):
            r = "days"
        dt = local_dt(due)
        for _ in range(5000):
            dt = advance_repeat(dt, r, interval_seconds, weekdays=weekdays)
            ts = dt.timestamp()
            if until is not None and ts > until:
                return None
            if ts > now + 0.2:
                return ts
        return None

    def _reminder_view(self, r: dict, now: float) -> dict:
        out = {
            "id": r.get("id"),
            "text": r.get("text"),
            "due_at": r.get("due_at"),
            "due": format_ts(r["due_at"]) if r.get("due_at") else "",
            "repeat": r.get("repeat") or "none",
            "interval_seconds": r.get("interval_seconds") or 0,
            "weekdays": list(r.get("weekdays") or []),
            "enabled": bool(r.get("enabled", True)),
            "sound": bool(r.get("sound", True)),
            "voice": bool(r.get("voice", True)),
        }
        if r.get("due_at"):
            out["in"] = format_duration(max(0, float(r["due_at"]) - now))
            out["repeat_label"] = repeat_label(r.get("repeat") or "none", r.get("weekdays"), r.get("interval_seconds"))
        if r.get("repeat_until"):
            out["repeat_until"] = r["repeat_until"]
        return out

    def _apply_reminder_repeat(self, item: dict, args: dict):
        repeat_raw = args.get("repeat")
        interval_min = args.get("interval_minutes")
        if args.get("interval_seconds") not in (None, ""):
            interval_min = float(args.get("interval_seconds")) / 60.0
        repeat, interval_s = parse_repeat(repeat_raw, interval_min)
        weekdays = parse_weekdays(args.get("weekdays") or args.get("days"))
        if weekdays and repeat == "none":
            repeat = "days"
        if str((repeat_raw or "")).strip().lower() in ("weekdays", "будни", "по будням"):
            repeat = "weekdays"
        item["repeat"] = repeat
        item["interval_seconds"] = interval_s
        item["weekdays"] = weekdays
        until_raw = args.get("repeat_until", args.get("until"))
        if until_raw not in (None, ""):
            ts = parse_datetime(until_raw)
            if ts is not None and ts < (item.get("due_at") or 0):
                ts = None
            item["repeat_until"] = ts
        elif "repeat_until" in args or "until" in args:
            item["repeat_until"] = None

    def _reminder_due_from_args(self, args: dict, now: float) -> float:
        if args.get("in_minutes") not in (None, "") or args.get("after_minutes") not in (None, ""):
            minutes = parse_int(args.get("in_minutes", args.get("after_minutes")), 10, 1, 60 * 24 * 365)
            return now + minutes * 60
        if args.get("in_seconds") not in (None, ""):
            return now + parse_int(args.get("in_seconds"), 60, 1, 60 * 24 * 365)
        raw = None
        for key in ("at", "due", "datetime", "time", "when"):
            if args.get(key) not in (None, ""):
                raw = args.get(key)
                break
        if raw is None:
            raise ValueError("укажите время напоминания (at) или in_minutes")
        ts = parse_datetime(raw, now=now, future=True)
        if ts is None:
            raise ValueError("не удалось разобрать время напоминания")
        return ts

    def tool_reminder(self, args: dict) -> dict:
        args = args if isinstance(args, dict) else {}
        action = str(args.get("action") or "list").strip().lower()
        with self.lock:
            rems: list[dict] = self.data.setdefault("reminders", [])
            now = self._now()
            if action in ("list", "show", "status"):
                include_disabled = bool_arg(args.get("include_disabled", args.get("all")), False)
                items = [self._reminder_view(r, now) for r in rems if include_disabled or r.get("enabled", True)]
                items.sort(key=lambda x: x.get("due_at") or 0)
                if not items:
                    msg = "Активных напоминаний нет."
                else:
                    msg = "Напоминания: " + "; ".join(f"{it['due']} — {it['text']}" for it in items) + "."
                return self._ok(items=items, message=msg)
            if action in ("create", "add", "set", "new"):
                text = str(args.get("text") or args.get("message") or args.get("title") or "").strip()
                if not text:
                    return self._err("укажите текст напоминания")
                try:
                    due = self._reminder_due_from_args(args, now)
                except ValueError as e:
                    return self._err(str(e))
                item = {
                    "id": new_id("rm"),
                    "text": text,
                    "due_at": due,
                    "repeat": "none",
                    "interval_seconds": 0,
                    "weekdays": [],
                    "repeat_until": None,
                    "enabled": True,
                    "snoozed": False,
                    "sound": bool_arg(args.get("sound"), True),
                    "voice": bool_arg(args.get("voice"), True),
                    "created_at": now,
                    "last_fired_at": None,
                }
                self._apply_reminder_repeat(item, args)
                rems.append(item)
                self._save_locked()
                view = self._reminder_view(item, now)
                msg = f"Напоминание на {view['due']} ({view['in']}): {text}."
                if view["repeat_label"] != "один раз":
                    msg += f" Повтор: {view['repeat_label']}."
                return self._ok(id=item["id"], reminder=view, message=msg)
            if action in ("update", "edit", "change"):
                item = self._find(rems, args.get("id") or args.get("reminder_id"))
                if item is None:
                    return self._err("напоминание не найдено")
                if args.get("text") not in (None, ""):
                    item["text"] = str(args.get("text")).strip()
                if any(args.get(k) not in (None, "") for k in ("at", "due", "datetime", "time", "when", "in_minutes", "after_minutes", "in_seconds")):
                    try:
                        item["due_at"] = self._reminder_due_from_args(args, now)
                    except ValueError as e:
                        return self._err(str(e))
                if any(k in args for k in ("repeat", "interval_minutes", "interval_seconds", "weekdays", "days", "repeat_until", "until")):
                    self._apply_reminder_repeat(item, args)
                if "enabled" in args:
                    item["enabled"] = bool_arg(args.get("enabled"), True)
                if "sound" in args:
                    item["sound"] = bool_arg(args.get("sound"), True)
                if "voice" in args:
                    item["voice"] = bool_arg(args.get("voice"), True)
                item["snoozed"] = False
                self._save_locked()
                view = self._reminder_view(item, now)
                return self._ok(id=item["id"], reminder=view, message=f"Напоминание изменено: {view['due']} — {view['text']}.")
            if action in ("snooze", "postpone"):
                item = self._find(rems, args.get("id") or args.get("reminder_id"))
                if item is None:
                    return self._err("напоминание не найдено")
                minutes = parse_int(args.get("minutes", args.get("snooze_minutes", 10)), 10, 1, 1440)
                item["due_at"] = now + minutes * 60
                item["enabled"] = True
                item["snoozed"] = True
                self._save_locked()
                return self._ok(id=item["id"], message=f"Напоминание отложено на {minutes} мин (до {format_time(item['due_at'])}).")
            if action in ("dismiss", "done", "stop"):
                item = self._find(rems, args.get("id") or args.get("reminder_id"))
                if item is None:
                    return self._err("напоминание не найдено")
                item["snoozed"] = False
                if item.get("repeat") not in (None, "", "none"):
                    nxt = self._next_reminder_due(
                        max(now, float(item.get("due_at") or now)), item.get("repeat"),
                        float(item.get("interval_seconds") or 0), item.get("weekdays"),
                        item.get("repeat_until"), now,
                    )
                    if nxt is not None:
                        item["due_at"] = nxt
                        item["enabled"] = True
                    else:
                        item["enabled"] = False
                else:
                    item["enabled"] = False
                self._save_locked()
                return self._ok(id=item["id"], message="Напоминание выполнено.")
            if action in ("delete", "remove", "del"):
                item = self._remove_id(rems, args.get("id") or args.get("reminder_id"))
                if item is None:
                    return self._err("напоминание не найдено")
                self._save_locked()
                return self._ok(id=item["id"], message="Напоминание удалено.")
            if action in ("clear", "delete_all"):
                count = len(rems)
                rems.clear()
                self._save_locked()
                return self._ok(message=f"Удалено напоминаний: {count}.")
            return self._err(f"неизвестное действие reminder: {action}")

    def _tick_reminders_locked(self, now: float, out: list[dict]) -> bool:
        changed = False
        for r in self.data.get("reminders") or []:
            if not r.get("enabled", True):
                continue
            due = r.get("due_at")
            if not due or float(due) > now + 0.2:
                continue
            text = str(r.get("text") or "Напоминание")
            repeat_l = repeat_label(r.get("repeat") or "none", r.get("weekdays"), r.get("interval_seconds"))
            disp = f"Напоминание: {text}"
            if repeat_l != "один раз":
                disp += f" ({repeat_l})"
            self._push_notification(
                out, kind="reminder", title="Напоминание", text=disp,
                speak=f"Напоминание. {text}",
                voice=bool(r.get("voice", True)), sound=bool(r.get("sound", True)),
                sound_kind="chime", ref_id=r.get("id"),
            )
            r["last_fired_at"] = now
            repeat = r.get("repeat") or "none"
            if repeat == "none":
                if r.get("snoozed"):
                    r["enabled"] = False
                    r["snoozed"] = False
                else:
                    r["enabled"] = False
            else:
                r["snoozed"] = False
                nxt = self._next_reminder_due(
                    float(due), repeat, float(r.get("interval_seconds") or 0),
                    r.get("weekdays"), r.get("repeat_until"), now,
                )
                if nxt is not None:
                    r["due_at"] = nxt
                else:
                    r["enabled"] = False
            changed = True
        return changed
