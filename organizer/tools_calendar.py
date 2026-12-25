#!/usr/bin/env python3
"""Инструмент календаря: локальные события, день/неделя, свободные слоты, ICS/CalDAV/Google."""
from __future__ import annotations

import copy
import datetime as _dt
import os
import re
import time

from . import ics
from .util import (
    WEEKDAY_SHORT_RU, bool_arg, format_date, format_time, format_ts, human_day,
    is_date_only, local_dt, local_tz, new_id, now_ts, parse_date, parse_datetime,
    parse_duration, parse_int, parse_time_hhmm, safe_path,
)


class CalendarMixin:
    # ------------------------------------------------------------- события
    def _event_view(self, e: dict) -> dict:
        start = float(e["start_at"])
        end = float(e["end_at"])
        out = {
            "id": e.get("id"),
            "title": e.get("title") or "Без названия",
            "start_at": start,
            "end_at": end,
            "start": format_ts(start),
            "end": format_time(end) if local_dt(start).date() == local_dt(end).date() else format_ts(end),
            "all_day": bool(e.get("all_day")),
            "location": e.get("location") or "",
            "description": e.get("description") or "",
            "reminder_minutes": list(e.get("reminder_minutes") or []),
            "calendar": e.get("source_id") and f"external:{e['source_id']}" or "local",
            "read_only": bool(e.get("read_only") or e.get("source_id")),
        }
        if e.get("occurrence_key"):
            out["occurrence_key"] = e["occurrence_key"]
        return out

    def _event_line(self, e: dict) -> str:
        start = float(e["start_at"])
        end = float(e["end_at"])
        d = local_dt(start)
        day = f"{d.strftime('%d.%m')} ({WEEKDAY_SHORT_RU[d.weekday()]})"
        if e.get("all_day"):
            when = "весь день"
        else:
            when = format_time(start)
            if local_dt(end).date() == d.date():
                when += "–" + format_time(end)
        line = f"{day} {when} — {e.get('title') or 'Без названия'}"
        if e.get("location"):
            line += f" ({e['location']})"
        eid = e.get("id") or ""
        if not e.get("read_only") and eid:
            line += f" [id {eid}]"
        return line

    def _parse_reminder_minutes(self, value, default=(10,)) -> list[int]:
        if value is None or value == "":
            return list(default)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            vals = [int(value)]
        elif isinstance(value, (list, tuple)):
            vals = []
            for x in value:
                try:
                    vals.append(int(round(float(x))))
                except Exception:
                    pass
        else:
            vals = []
            for tok in re.split(r"[,;\s]+", str(value).strip()):
                if not tok:
                    continue
                try:
                    if tok.lower().endswith(("m", "м", "мин")):
                        tok = re.sub(r"[^\d.\-]", "", tok) or "0"
                    vals.append(int(round(float(tok))))
                except Exception:
                    pass
        vals = sorted({max(0, min(10080, v)) for v in vals}, reverse=True)
        return vals or list(default)

    def _parse_event_start(self, args: dict, now: float) -> tuple[float, bool]:
        raw = None
        for key in ("start", "at", "datetime", "begin", "date"):
            if args.get(key) not in (None, ""):
                raw = args.get(key)
                if key == "date" and args.get("time") not in (None, ""):
                    raw = f"{raw} {args.get('time')}"
                break
        if raw is None and args.get("time") not in (None, ""):
            raw = args.get("time")
        if raw is None:
            raise ValueError("укажите дату/время начала события (start)")
        all_day = bool_arg(args.get("all_day"), False) or is_date_only(raw)
        if all_day and not is_date_only(raw):
            # на всякий случай: date + all_day
            all_day = True
        ts = parse_datetime(raw, now=now, future=True)
        if ts is None:
            raise ValueError("не удалось разобрать время начала")
        if all_day:
            d = local_dt(ts).date()
            ts = _dt.datetime(d.year, d.month, d.day, tzinfo=local_tz()).timestamp()
        return float(ts), all_day

    def _parse_event_end(self, args: dict, start: float, all_day: bool, now: float) -> float:
        raw = None
        for key in ("end", "until", "to", "end_time"):
            if args.get(key) not in (None, ""):
                raw = args.get(key)
                break
        if raw is None:
            dur_min = args.get("duration_minutes")
            if dur_min not in (None, ""):
                mins = parse_int(dur_min, 60, 1, 60 * 24 * 30)
                return start + mins * 60
            return start + (86400 if all_day else 3600)
        s = str(raw).strip()
        if re.fullmatch(r"\d{1,2}[:.]\d{2}(?::\d{2})?", s):
            h, m = parse_time_hhmm(s)
            base = local_dt(start)
            return _dt.datetime(base.year, base.month, base.day, h, m, tzinfo=local_tz()).timestamp()
        ts = parse_datetime(raw, now=now, future=True)
        if ts is None:
            raise ValueError("не удалось разобрать время окончания")
        if all_day:
            d = local_dt(ts).date()
            ts = _dt.datetime(d.year, d.month, d.day, tzinfo=local_tz()).timestamp()
        return float(ts)

    def _local_event_desc(self, e: dict) -> str:
        start = float(e["start_at"])
        end = float(e["end_at"])
        d = local_dt(start)
        when = f"{d.strftime('%d.%m.%Y')} ({WEEKDAY_SHORT_RU[d.weekday()]})"
        if e.get("all_day"):
            when += ", весь день"
        else:
            when += f" {format_time(start)}–{format_time(end)}" if local_dt(end).date() == d.date() else f" {format_ts(start)}–{format_ts(end)}"
        return f"«{e.get('title')}» {when}"

    # -------------------------------------------------------- календари-источники
    def _source_view(self, s: dict) -> dict:
        return {
            "id": s.get("id"),
            "name": s.get("name"),
            "kind": s.get("kind"),
            "url": s.get("url"),
            "username": s.get("username") or "",
            "password_set": bool(s.get("password")),
            "enabled": bool(s.get("enabled", True)),
            "read_only": True,
        }

    def _sync_source_locked(self, source: dict) -> dict:
        sid = source.get("id")
        cache = self.data.setdefault("calendar_cache", {})
        now = self._now()
        try:
            text = ics.fetch_ics(
                source.get("url") or "",
                username=source.get("username") or "",
                password=source.get("password") or "",
                kind=source.get("kind") or "ics",
                timeout=10.0,
            )
            events = ics.parse_ics_events(text, source_id=sid)
            for ev in events:
                ev["id"] = f"ext:{sid}:{ev.get('uid')}"
                ev["source_id"] = sid
                ev["read_only"] = True
                ev["calendar"] = source.get("name") or source.get("kind") or "ics"
            cache[sid] = {
                "fetched_at": now,
                "events": events,
                "error": "",
                "name": source.get("name") or "",
            }
            return {"ok": True, "source_id": sid, "name": source.get("name"), "events": len(events)}
        except Exception as e:
            prev = cache.get(sid) or {}
            prev["error"] = str(e)[:300]
            prev["name"] = source.get("name") or ""
            cache[sid] = prev
            return {"ok": False, "source_id": sid, "name": source.get("name"), "error": str(e)[:300]}

    def _sync_sources_locked(self, force: bool = False, ttl: float = 300.0) -> list[dict]:
        result: list[dict] = []
        cache = self.data.setdefault("calendar_cache", {})
        now = self._now()
        for s in self.data.get("calendar_sources") or []:
            if not s.get("enabled", True):
                continue
            sid = s.get("id")
            c = cache.get(sid) or {}
            age = now - float(c.get("fetched_at") or 0)
            if force or age > ttl or c.get("events") is None:
                res = self._sync_source_locked(s)
                result.append(res)
            else:
                result.append({
                    "ok": not c.get("error"), "source_id": sid,
                    "name": s.get("name") or c.get("name") or "",
                    "events": len(c.get("events") or []),
                    "error": c.get("error") or "",
                    "cached": True,
                })
        return result

    def _external_events_cached_locked(self) -> list[dict]:
        out: list[dict] = []
        cache = self.data.get("calendar_cache") or {}
        sources = {s.get("id"): s for s in (self.data.get("calendar_sources") or [])}
        for sid, c in cache.items():
            src = sources.get(sid) or {}
            if src and not src.get("enabled", True):
                continue
            name = src.get("name") or c.get("name") or "внешний календарь"
            for ev in c.get("events") or []:
                item = dict(ev)
                item["id"] = item.get("id") or f"ext:{sid}:{item.get('uid')}"
                item["source_id"] = sid
                item["read_only"] = True
                item["calendar"] = name
                out.append(item)
        return out

    def _all_events_locked(
        self, range_start: float, range_end: float,
        include_external: bool = True, auto_sync: bool = False,
    ) -> list[dict]:
        if include_external and auto_sync:
            try:
                self._sync_sources_locked(force=False)
            except Exception:
                pass
        out: list[dict] = []
        for e in self.data.get("events") or []:
            if float(e["end_at"]) > range_start and float(e["start_at"]) < range_end:
                item = dict(e)
                item["read_only"] = False
                item["calendar"] = "local"
                out.append(item)
        if include_external:
            ext = self._external_events_cached_locked()
            if ext:
                out.extend(ics.expand_events(ext, range_start, range_end))
        out.sort(key=lambda e: (float(e["start_at"]), float(e["end_at"])))
        return out

    # --------------------------------------------------------------- действия
    def tool_calendar(self, args: dict) -> dict:
        args = args if isinstance(args, dict) else {}
        action = str(args.get("action") or "list").strip().lower()
        with self.lock:
            now = self._now()
            events: list[dict] = self.data.setdefault("events", [])
            if action in ("list", "show", "upcoming"):
                raw_date = args.get("date") or args.get("from") or args.get("start")
                days = parse_int(args.get("days", args.get("days_count", 7)), 7, 1, 366)
                if raw_date not in (None, ""):
                    d = parse_date(raw_date, now)
                    range_start = _dt.datetime(d.year, d.month, d.day, tzinfo=local_tz()).timestamp()
                else:
                    range_start = _dt.datetime.combine(local_dt(now).date(), _dt.time.min, tzinfo=local_tz()).timestamp()
                range_end = range_start + days * 86400
                items = self._all_events_locked(range_start, range_end, include_external=True, auto_sync=True)
                views = [self._event_view(e) for e in items[:300]]
                if not items:
                    msg = f"Событий на {days} дн. нет."
                else:
                    lines = [self._event_line(e) for e in items[:30]]
                    msg = f"События ({len(items)}):\n" + "\n".join(lines)
                    if len(items) > 30:
                        msg += f"\n…и ещё {len(items) - 30}."
                return self._ok(items=views, message=msg, from_ts=range_start, to_ts=range_end)
            if action == "day":
                d = parse_date(args.get("date") or "сегодня", now)
                start = _dt.datetime(d.year, d.month, d.day, tzinfo=local_tz()).timestamp()
                end = start + 86400
                items = self._all_events_locked(start, end, include_external=True, auto_sync=True)
                views = [self._event_view(e) for e in items]
                if not items:
                    msg = f"На {human_day(start, now)} событий нет."
                else:
                    msg = f"События на {human_day(start, now)}:\n" + "\n".join(self._event_line(e) for e in items)
                return self._ok(items=views, message=msg, date=d.strftime("%Y-%m-%d"))
            if action == "week":
                d = parse_date(args.get("date") or "сегодня", now)
                monday = d - _dt.timedelta(days=d.weekday())
                start = _dt.datetime(monday.year, monday.month, monday.day, tzinfo=local_tz()).timestamp()
                end = start + 7 * 86400
                items = self._all_events_locked(start, end, include_external=True, auto_sync=True)
                views = [self._event_view(e) for e in items]
                if not items:
                    msg = f"На неделе {monday.strftime('%d.%m')}–{(monday + _dt.timedelta(days=6)).strftime('%d.%m')} событий нет."
                else:
                    msg = f"События на неделе {monday.strftime('%d.%m')}–{(monday + _dt.timedelta(days=6)).strftime('%d.%m')}:\n" + "\n".join(
                        self._event_line(e) for e in items[:60]
                    )
                return self._ok(items=views, message=msg, week_start=start)
            if action in ("create", "add", "new"):
                title = str(args.get("title") or args.get("name") or "").strip()
                if not title:
                    return self._err("укажите название события (title)")
                try:
                    start, all_day = self._parse_event_start(args, now)
                    end = self._parse_event_end(args, start, all_day, now)
                except ValueError as e:
                    return self._err(str(e))
                if end <= start:
                    return self._err("время окончания должно быть позже начала")
                reminders = self._parse_reminder_minutes(
                    args.get("reminder_minutes", args.get("reminders")),
                    default=(0,) if all_day else (10,),
                )
                item = {
                    "id": new_id("ev"),
                    "title": title,
                    "start_at": start,
                    "end_at": end,
                    "all_day": all_day,
                    "location": str(args.get("location") or args.get("place") or "").strip(),
                    "description": str(args.get("description") or args.get("notes") or "").strip(),
                    "reminder_minutes": reminders,
                    "created_at": now,
                    "updated_at": now,
                }
                events.append(item)
                self._save_locked()
                msg = f"Событие {self._local_event_desc(item)} создано."
                if reminders:
                    msg += " Напоминание: " + ", ".join(
                        ("в начале" if m == 0 else f"за {m} мин") for m in reminders
                    ) + "."
                return self._ok(id=item["id"], event=self._event_view(item), message=msg)
            if action in ("update", "edit", "change", "move", "reschedule"):
                eid = args.get("id") or args.get("event_id")
                item = self._find(events, eid)
                if item is None:
                    # внешнее событие?
                    cache = self._external_events_cached_locked()
                    ext = self._find(cache, eid)
                    if ext is not None:
                        return self._err("события внешнего календаря (CalDAV/Google/ICS) доступны только для чтения")
                    return self._err("событие не найдено")
                old_start = float(item["start_at"])
                old_end = float(item["end_at"])
                old_all_day = bool(item.get("all_day"))
                new_start = old_start
                new_all_day = old_all_day
                start_touched = False
                if any(args.get(k) not in (None, "") for k in ("start", "at", "datetime", "begin", "date")):
                    try:
                        new_start, new_all_day = self._parse_event_start(args, now)
                        start_touched = True
                    except ValueError as e:
                        return self._err(str(e))
                new_end = old_end
                end_touched = any(args.get(k) not in (None, "") for k in ("end", "until", "to", "end_time", "duration_minutes"))
                if end_touched:
                    try:
                        new_end = self._parse_event_end(args, new_start, new_all_day, now)
                    except ValueError as e:
                        return self._err(str(e))
                elif start_touched:
                    dur = max(60.0, old_end - old_start)
                    new_end = new_start + dur
                    if new_all_day and not old_all_day:
                        new_end = new_start + 86400
                if new_end <= new_start:
                    return self._err("время окончания должно быть позже начала")
                if args.get("title") not in (None, ""):
                    item["title"] = str(args.get("title")).strip()
                if args.get("location") is not None:
                    item["location"] = str(args.get("location") or "").strip()
                if args.get("description") is not None:
                    item["description"] = str(args.get("description") or "").strip()
                if any(k in args for k in ("reminder_minutes", "reminders")):
                    item["reminder_minutes"] = self._parse_reminder_minutes(args.get("reminder_minutes", args.get("reminders")))
                item["start_at"] = new_start
                item["end_at"] = new_end
                item["all_day"] = bool(new_all_day)
                item["updated_at"] = now
                if start_touched or new_all_day != old_all_day:
                    fired = self.data.get("event_reminders_fired") or {}
                    prefix = f"{item['id']}:"
                    for k in [k for k in fired if k.startswith(prefix)]:
                        fired.pop(k, None)
                self._save_locked()
                verb = "перенесено" if action in ("move", "reschedule") or start_touched else "изменено"
                return self._ok(id=item["id"], event=self._event_view(item),
                                message=f"Событие {self._local_event_desc(item)} {verb}.")
            if action in ("delete", "remove", "del"):
                eid = args.get("id") or args.get("event_id")
                item = self._remove_id(events, eid)
                if item is None:
                    ext = self._find(self._external_events_cached_locked(), eid)
                    if ext is not None:
                        return self._err("события внешнего календаря (CalDAV/Google/ICS) доступны только для чтения")
                    return self._err("событие не найдено")
                fired = self.data.get("event_reminders_fired") or {}
                prefix = f"{item['id']}:"
                for k in [k for k in fired if k.startswith(prefix)]:
                    fired.pop(k, None)
                self._save_locked()
                return self._ok(id=item["id"], message=f"Событие «{item.get('title')}» удалено.")
            if action in ("clear", "delete_all"):
                count = len(events)
                events.clear()
                self._save_locked()
                return self._ok(message=f"Удалено локальных событий: {count}.")
            if action in ("free_slots", "free", "find_slot", "find_slots"):
                d0 = parse_date(args.get("date") or "сегодня", now)
                days = parse_int(args.get("days", args.get("days_count", 1)), 1, 1, 30)
                dur = parse_int(args.get("duration_minutes", args.get("minutes", 60)), 60, 5, 24 * 60)
                try:
                    h1, m1 = parse_time_hhmm(args.get("work_start") or args.get("start_time") or "09:00")
                    h2, m2 = parse_time_hhmm(args.get("work_end") or args.get("end_time") or "18:00")
                except ValueError as e:
                    return self._err(str(e))
                skip_weekends = bool_arg(args.get("skip_weekends"), True)
                limit = parse_int(args.get("limit", 5), 5, 1, 50)
                range_start = _dt.datetime(d0.year, d0.month, d0.day, tzinfo=local_tz()).timestamp()
                range_end = range_start + days * 86400
                busy_events = self._all_events_locked(range_start, range_end + 86400, include_external=True, auto_sync=True)
                slots: list[dict] = []
                for offset in range(days):
                    d = d0 + _dt.timedelta(days=offset)
                    if skip_weekends and d.weekday() >= 5:
                        continue
                    day_start = _dt.datetime(d.year, d.month, d.day, h1, m1, tzinfo=local_tz()).timestamp()
                    day_end = _dt.datetime(d.year, d.month, d.day, h2, m2, tzinfo=local_tz()).timestamp()
                    if day_end <= day_start:
                        continue
                    busy: list[tuple[float, float]] = []
                    for e in busy_events:
                        es, ee = float(e["start_at"]), float(e["end_at"])
                        if ee <= day_start or es >= day_end:
                            continue
                        if e.get("all_day"):
                            busy.append((day_start, day_end))
                        else:
                            busy.append((max(day_start, es), min(day_end, ee)))
                    busy.sort()
                    merged: list[list[float]] = []
                    for s, e in busy:
                        if merged and s <= merged[-1][1]:
                            merged[-1][1] = max(merged[-1][1], e)
                        else:
                            merged.append([s, e])
                    cur = day_start
                    step = 15 * 60
                    for s, e in merged:
                        if s - cur >= dur * 60:
                            # выровнять начало по 15 минутам вверх
                            t = cur
                            rem = int(t) % step
                            if rem:
                                t += step - rem
                            while t + dur * 60 <= s and len(slots) < limit:
                                slots.append({"start_at": float(t), "end_at": float(t + dur * 60), "start": format_ts(t), "end": format_time(t + dur * 60)})
                                t += step
                        cur = max(cur, e)
                    if day_end - cur >= dur * 60:
                        t = cur
                        rem = int(t) % step
                        if rem:
                            t += step - rem
                        while t + dur * 60 <= day_end and len(slots) < limit:
                            slots.append({"start_at": float(t), "end_at": float(t + dur * 60), "start": format_ts(t), "end": format_time(t + dur * 60)})
                            t += step
                    if len(slots) >= limit:
                        break
                if not slots:
                    msg = f"Свободного окна на {dur} мин в ближайшие {days} дн. (с {h1:02d}:{m1:02d} до {h2:02d}:{m2:02d}) не найдено."
                else:
                    msg = f"Свободные окна на {dur} мин: " + "; ".join(
                        f"{s['start']}–{s['end']}" for s in slots
                    ) + "."
                return self._ok(slots=slots, message=msg)
            if action in ("calendars", "calendars_list", "list_calendars", "sources"):
                srcs = [self._source_view(s) for s in self.data.get("calendar_sources") or []]
                cache = self.data.get("calendar_cache") or {}
                for s in srcs:
                    c = cache.get(s["id"]) or {}
                    s["cached_events"] = len(c.get("events") or [])
                    s["last_sync"] = format_ts(c["fetched_at"]) if c.get("fetched_at") else ""
                    s["last_error"] = c.get("error") or ""
                if not srcs:
                    msg = "Подключён только локальный календарь."
                else:
                    msg = "Внешние календари: " + "; ".join(
                        f"{s['name']} ({s['kind']}, событий: {s['cached_events']})" for s in srcs
                    ) + "."
                return self._ok(calendars=srcs, message=msg)
            if action in ("calendars_add", "add_calendar", "add_source", "connect"):
                url = str(args.get("url") or args.get("ics_url") or "").strip()
                if not url:
                    return self._err("укажите ссылку на календарь (url): Google/ICS или CalDAV")
                name = str(args.get("name") or args.get("title") or "").strip()
                kind = str(args.get("kind") or args.get("type") or "").strip().lower()
                username = str(args.get("username") or args.get("login") or "").strip()
                password = str(args.get("password") or "").strip()
                if not kind:
                    if "google.com" in url.lower():
                        kind = "google"
                    elif username or password or "caldav" in url.lower():
                        kind = "caldav"
                    else:
                        kind = "ics"
                if kind in ("google_calendar", "gcal"):
                    kind = "google"
                if kind not in ("google", "caldav", "ics"):
                    kind = "ics"
                if not name:
                    name = {"google": "Google Calendar", "caldav": "CalDAV", "ics": "Календарь ICS"}.get(kind, "Календарь")
                sources: list[dict] = self.data.setdefault("calendar_sources", [])
                for s in sources:
                    if s.get("url") == url:
                        return self._err("этот календарь уже подключён", source=self._source_view(s))
                src = {
                    "id": new_id("cs"), "name": name, "kind": kind, "url": url,
                    "username": username, "password": password, "enabled": True,
                    "created_at": now,
                }
                sources.append(src)
                res = self._sync_source_locked(src)
                self._save_locked()
                if res.get("ok"):
                    msg = f"Календарь «{name}» подключён ({kind}), загружено событий: {res.get('events', 0)}."
                else:
                    msg = f"Календарь «{name}» добавлен, но первая синхронизация не удалась: {res.get('error')}."
                return self._ok(id=src["id"], source=self._source_view(src), sync=res, message=msg)
            if action in ("calendars_remove", "remove_calendar", "remove_source"):
                sid = args.get("id") or args.get("source_id") or args.get("calendar_id")
                sources = self.data.setdefault("calendar_sources", [])
                item = self._remove_id(sources, sid)
                if item is None:
                    return self._err("календарь-источник не найден")
                (self.data.get("calendar_cache") or {}).pop(item["id"], None)
                self._save_locked()
                return self._ok(id=item["id"], message=f"Календарь «{item.get('name')}» отключён.")
            if action in ("sync", "refresh", "sync_calendars"):
                res = self._sync_sources_locked(force=True)
                self._save_locked()
                if not res:
                    msg = "Внешние календари не подключены."
                else:
                    msg = "Синхронизация: " + "; ".join(
                        (f"{r.get('name') or r.get('source_id')}: {r.get('events', 0)} событий" if r.get("ok") else f"{r.get('name') or r.get('source_id')}: ошибка — {r.get('error')}")
                        for r in res
                    ) + "."
                return self._ok(results=res, message=msg)
            if action in ("import_ics", "import"):
                src = str(args.get("path") or args.get("url") or args.get("file") or "").strip()
                if not src:
                    return self._err("укажите path или url ICS-файла")
                try:
                    if re.match(r"^https?://|^webcal://", src, re.I):
                        text = ics.fetch_ics(src, kind="ics")
                    else:
                        with open(safe_path(src), encoding="utf-8", errors="replace") as f:
                            text = f.read()
                    parsed = ics.parse_ics_events(text, source_id="")
                except Exception as e:
                    return self._err(f"не удалось прочитать ICS: {e}")
                added = 0
                for ev in parsed:
                    item = {
                        "id": new_id("ev"),
                        "title": ev.get("title") or "Без названия",
                        "start_at": ev["start_at"],
                        "end_at": ev["end_at"],
                        "all_day": bool(ev.get("all_day")),
                        "location": ev.get("location") or "",
                        "description": ev.get("description") or "",
                        "reminder_minutes": self._parse_reminder_minutes(args.get("reminder_minutes"), default=(0,) if ev.get("all_day") else (10,)),
                        "ics_uid": ev.get("uid") or "",
                        "rrule": ev.get("rrule"),
                        "created_at": now,
                        "updated_at": now,
                    }
                    events.append(item)
                    added += 1
                self._save_locked()
                return self._ok(imported=added,
                                message=f"Импортировано событий: {added}." + (" (повторяющиеся RRULE сохранены как одно событие)" if any(ev.get("rrule") for ev in parsed) else ""))
            if action in ("export_ics", "export"):
                out_path = safe_path(args.get("path") or args.get("output_path") or "~/ornit-workspace/calendar.ics")
                try:
                    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
                    text = ics.events_to_ics(events)
                    with open(out_path, "w", encoding="utf-8") as f:
                        f.write(text)
                except Exception as e:
                    return self._err(f"не удалось сохранить ICS: {e}")
                return self._ok(path=out_path, count=len(events), message=f"Календарь сохранён в {out_path} ({len(events)} событий).")
            return self._err(f"неизвестное действие calendar: {action}")

    # ------------------------------------------------- уведомления о встречах
    def _tick_calendar_locked(self, now: float, out: list[dict]) -> bool:
        changed = False
        fired: dict = self.data.setdefault("event_reminders_fired", {})
        horizon = now + 2 * 86400
        events = self._all_events_locked(now - 60, horizon, include_external=True, auto_sync=False)
        for e in events:
            if e.get("all_day"):
                continue
            start = float(e.get("start_at") or 0)
            if start <= now:
                continue
            mins = e.get("reminder_minutes")
            if mins is None:
                mins = [10]
            for m in mins:
                try:
                    m = int(m)
                except Exception:
                    continue
                if m < 0:
                    continue
                trigger = start - m * 60
                if trigger > now + 0.2:
                    continue
                key = f"{e.get('id')}:{int(start)}:{m}"
                if key in fired:
                    continue
                title = e.get("title") or "Встреча"
                loc = str(e.get("location") or "").strip()
                when = format_time(start)
                when_full = format_ts(start)
                if m == 0:
                    text = f"Сейчас: «{title}» ({when_full})"
                else:
                    text = f"Через {m} мин: «{title}» в {when} ({when_full})"
                if loc:
                    text += f", место: {loc}"
                speak = f"Напоминание о встрече. {title}, в {when}."
                if loc:
                    speak += f" Место: {loc}."
                self._push_notification(
                    out, kind="meeting", title="Скоро встреча", text=text, speak=speak,
                    voice=bool(e.get("voice", True)), sound=bool(e.get("sound", True)),
                    sound_kind="chime", ref_id=e.get("id") or "",
                )
                fired[key] = now
                changed = True
        # чистка старых отметок
        if fired:
            stale = [k for k, v in fired.items() if isinstance(v, (int, float)) and now - float(v) > 7 * 86400]
            for k in stale:
                fired.pop(k, None)
                changed = True
        return changed
