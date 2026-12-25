#!/usr/bin/env python3
"""Чтение iCalendar (ICS), повторяющиеся события и загрузка CalDAV / Google Calendar."""
from __future__ import annotations

import base64
import calendar as _calendar
import datetime as _dt
import re
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

from .util import add_months, local_dt, local_tz


def _unfold(text: str) -> list[str]:
    text = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    lines: list[str] = []
    for raw in text.split("\n"):
        if raw.startswith((" ", "\t")) and lines:
            lines[-1] += raw[1:]
        else:
            lines.append(raw)
    return lines


def _split_prop(line: str) -> tuple[str, dict[str, str], str]:
    if ":" not in line:
        return "", {}, ""
    head, value = line.split(":", 1)
    parts = head.split(";")
    name = parts[0].strip().upper()
    params: dict[str, str] = {}
    for p in parts[1:]:
        if "=" in p:
            k, v = p.split("=", 1)
            params[k.strip().upper()] = v.strip().strip('"')
    return name, params, value


def _unescape(value: str) -> str:
    return (
        str(value or "")
        .replace("\\n", "\n").replace("\\N", "\n")
        .replace("\\,", ",").replace("\\;", ";").replace("\\\\", "\\")
    )


def _parse_ics_dt(value: str, params: dict[str, str]) -> tuple[float, bool]:
    v = str(value or "").strip()
    if not v:
        raise ValueError("пустая дата ICS")
    val_type = params.get("VALUE", "").upper()
    if val_type == "DATE" or re.fullmatch(r"\d{8}", v):
        d = _dt.datetime.strptime(v[:8], "%Y%m%d")
        dt = d.replace(tzinfo=local_tz())
        return dt.timestamp(), True
    if v.endswith("Z"):
        d = _dt.datetime.strptime(v[:15], "%Y%m%dT%H%M%S") if len(v) >= 16 else _dt.datetime.strptime(v[:13], "%Y%m%dT%H%M")
        d = d.replace(tzinfo=_dt.timezone.utc)
        return d.timestamp(), False
    tz = local_tz()
    tzid = params.get("TZID")
    if tzid:
        try:
            from zoneinfo import ZoneInfo
            tz = ZoneInfo(tzid)
        except Exception:
            tz = local_tz()
    if "T" in v:
        vv = re.sub(r"[^0-9T]", "", v)
        if len(vv) >= 15:
            d = _dt.datetime.strptime(vv[:15], "%Y%m%dT%H%M%S")
        else:
            d = _dt.datetime.strptime(vv[:13], "%Y%m%dT%H%M")
    else:
        d = _dt.datetime.strptime(v[:8], "%Y%m%d")
    return d.replace(tzinfo=tz).timestamp(), False


def _parse_rrule(value: str) -> dict:
    out: dict = {}
    for part in str(value or "").split(";"):
        if "=" in part:
            k, v = part.split("=", 1)
            out[k.strip().upper()] = v.strip()
    return out


def parse_ics_events(text: str, source_id: str = "") -> list[dict]:
    """Разобрать ICS в список событий (RRULE сохраняется для раскрытия при просмотре)."""
    lines = _unfold(text)
    events: list[dict] = []
    in_event = False
    in_alarm = False
    props: dict[str, tuple[dict[str, str], str]] = {}
    for line in lines:
        up = line.strip().upper()
        if up == "BEGIN:VEVENT":
            in_event = True
            in_alarm = False
            props = {}
            continue
        if up == "END:VEVENT":
            if in_event:
                ev = _build_event(props, source_id)
                if ev is not None:
                    events.append(ev)
            in_event = False
            in_alarm = False
            props = {}
            continue
        if not in_event:
            continue
        if up.startswith("BEGIN:VALARM"):
            in_alarm = True
            continue
        if up.startswith("END:VALARM"):
            in_alarm = False
            continue
        if in_alarm:
            continue
        name, params, value = _split_prop(line)
        if name and name not in props:
            props[name] = (params, value)
    return events


def _build_event(props: dict[str, tuple[dict[str, str], str]], source_id: str) -> dict | None:
    if "DTSTART" not in props:
        return None
    try:
        start_params, start_value = props["DTSTART"]
        start_at, all_day = _parse_ics_dt(start_value, start_params)
        if "DTEND" in props:
            end_params, end_value = props["DTEND"]
            end_at, _ = _parse_ics_dt(end_value, end_params)
        elif "DURATION" in props:
            dur = str(props["DURATION"][1]).strip().upper()
            secs = _parse_ics_duration(dur)
            end_at = start_at + secs
        else:
            end_at = start_at + (86400 if all_day else 3600)
    except Exception:
        return None
    if end_at <= start_at:
        end_at = start_at + (86400 if all_day else 3600)
    title = _unescape(props.get("SUMMARY", ({}, ""))[1]).strip() or "Без названия"
    location = _unescape(props.get("LOCATION", ({}, ""))[1]).strip()
    description = _unescape(props.get("DESCRIPTION", ({}, ""))[1]).strip()
    uid = str(props.get("UID", ({}, ""))[1]).strip()
    rrule = None
    if "RRULE" in props:
        rr = _parse_rrule(props["RRULE"][1])
        if rr.get("FREQ"):
            rrule = rr
    return {
        "uid": uid or f"ics-{int(start_at)}-{abs(hash(title)) % 100000}",
        "title": title,
        "start_at": float(start_at),
        "end_at": float(end_at),
        "all_day": bool(all_day),
        "location": location,
        "description": description[:1000],
        "rrule": rrule,
        "source_id": source_id,
        "read_only": bool(source_id),
    }


def _parse_ics_duration(value: str) -> int:
    v = str(value or "").strip().upper()
    m = re.fullmatch(r"([+-])?P(?:(\d+)W)?(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?", v)
    if not m:
        return 3600
    sign = -1 if m.group(1) == "-" else 1
    weeks, days, hours, mins, secs = (int(x or 0) for x in m.groups()[1:])
    return sign * (weeks * 604800 + days * 86400 + hours * 3600 + mins * 60 + secs)


def _parse_until(value: str) -> float | None:
    if not value:
        return None
    try:
        ts, _ = _parse_ics_dt(value, {})
        return ts
    except Exception:
        return None


def _expand_rrule(ev: dict, range_start: float, range_end: float, max_occ: int = 200) -> list[tuple[float, float]]:
    rrule = ev.get("rrule") or {}
    freq = str(rrule.get("FREQ") or "").upper()
    if not freq:
        if ev["end_at"] > range_start and ev["start_at"] < range_end:
            return [(ev["start_at"], ev["end_at"])]
        return []
    interval = max(1, int(rrule.get("INTERVAL") or 1))
    count = int(rrule["COUNT"]) if str(rrule.get("COUNT") or "").isdigit() else None
    until = _parse_until(str(rrule.get("UNTIL") or ""))
    byday = [d.strip().upper() for d in str(rrule.get("BYDAY") or "").split(",") if d.strip()]
    day_map = {"MO": 0, "TU": 1, "WE": 2, "TH": 3, "FR": 4, "SA": 5, "SU": 6}
    byday_nums = sorted({day_map[d[-2:]] for d in byday if d[-2:] in day_map})
    start_dt = local_dt(ev["start_at"])
    duration = max(1.0, ev["end_at"] - ev["start_at"])
    range_start_dt = local_dt(range_start)
    range_end_dt = local_dt(range_end)
    out: list[tuple[float, float]] = []
    limit_counter = 0
    max_iter = 30000

    def add_occ(dtv: _dt.datetime) -> bool:
        nonlocal limit_counter
        ts = dtv.timestamp()
        if until is not None and ts > until:
            return False
        limit_counter += 1
        if count is not None and limit_counter > count:
            return False
        if ts + duration > range_start and ts < range_end:
            out.append((ts, ts + duration))
            if len(out) >= max_occ:
                return False
        return ts < range_end

    if freq == "DAILY":
        k = 0
        if count is None:
            k = max(0, (range_start_dt.date() - start_dt.date()).days // interval - 1)
        cur = start_dt + _dt.timedelta(days=k * interval)
        limit_counter = k
        for _ in range(max_iter):
            if cur.timestamp() > range_end or (until is not None and cur.timestamp() > until):
                break
            if not add_occ(cur):
                break
            cur += _dt.timedelta(days=interval)
            if len(out) >= max_occ:
                break
    elif freq == "WEEKLY":
        k = 0
        if count is None:
            weeks = max(0, (range_start_dt.date() - start_dt.date()).days // (7 * interval) - 1)
            k = weeks
        week_start = (start_dt - _dt.timedelta(days=start_dt.weekday())).date() + _dt.timedelta(weeks=k * interval)
        cur = _dt.datetime.combine(week_start, start_dt.timetz())
        limit_counter = k * max(1, len(byday_nums) or 1)
        days = range(7 * 4)  # не больше ~4 недель за проход, дальше добавляем
        week_round = 0
        while cur.date() <= range_end_dt.date() and len(out) < max_occ and week_round < max_iter:
            week_round += 1
            for i in range(7):
                day = cur.date() + _dt.timedelta(days=i)
                dtv = _dt.datetime.combine(day, start_dt.timetz())
                if byday_nums:
                    if dtv.weekday() not in byday_nums:
                        continue
                elif day != cur.date() + _dt.timedelta(days=start_dt.weekday()):
                    continue
                if count is None and dtv.timestamp() < start_dt.timestamp():
                    continue
                if dtv.timestamp() < start_dt.timestamp():
                    continue
                if not add_occ(dtv):
                    week_round = max_iter
                    break
            cur += _dt.timedelta(weeks=interval)
    elif freq == "MONTHLY":
        k = 0
        if count is None:
            months = (range_start_dt.year - start_dt.year) * 12 + (range_start_dt.month - start_dt.month)
            k = max(0, months // interval - 1)
        limit_counter = k
        for _ in range(max_iter):
            cur = add_months(start_dt, (k + _) * interval)
            if cur.timestamp() > range_end or (until is not None and cur.timestamp() > until):
                break
            if not add_occ(cur) or len(out) >= max_occ:
                break
    elif freq == "YEARLY":
        k = 0
        if count is None:
            years = range_start_dt.year - start_dt.year
            k = max(0, years // interval - 1)
        limit_counter = k
        for _ in range(max_iter):
            cur = add_months(start_dt, ((k + _) * interval) * 12)
            if cur.timestamp() > range_end or (until is not None and cur.timestamp() > until):
                break
            if not add_occ(cur) or len(out) >= max_occ:
                break
    else:
        if ev["end_at"] > range_start and ev["start_at"] < range_end:
            out.append((ev["start_at"], ev["end_at"]))
    return out


def expand_events(events: list[dict], range_start: float, range_end: float) -> list[dict]:
    """Раскрыть повторяющиеся события в диапазоне [range_start, range_end)."""
    result: list[dict] = []
    for ev in events:
        occs = _expand_rrule(ev, range_start, range_end)
        for start_at, end_at in occs:
            item = dict(ev)
            item["start_at"] = float(start_at)
            item["end_at"] = float(end_at)
            item["occurrence_key"] = f"{ev.get('id') or ev.get('uid')}:{int(start_at)}"
            result.append(item)
    result.sort(key=lambda e: (e["start_at"], e["end_at"]))
    return result


def _auth_request(url: str, username: str, password: str) -> tuple[str, dict[str, str]]:
    u = urllib.parse.urlsplit(url)
    if u.scheme == "webcal":
        u = u._replace(scheme="https")
        url = urllib.parse.urlunsplit(u)
    headers = {"User-Agent": "OrnithVoiceAssistant/1.0"}
    if u.username and not username:
        username = urllib.parse.unquote(u.username)
        if u.password and not password:
            password = urllib.parse.unquote(u.password)
        netloc = u.hostname or ""
        if u.port:
            netloc += f":{u.port}"
        url = urllib.parse.urlunsplit((u.scheme, netloc, u.path, u.query, u.fragment))
    if username:
        token = base64.b64encode(f"{username}:{password}".encode("utf-8")).decode("ascii")
        headers["Authorization"] = "Basic " + token
    return url, headers


def _iso_utc(ts: float) -> str:
    return _dt.datetime.fromtimestamp(ts, tz=_dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _caldav_report(url: str, headers: dict[str, str], range_start: float, range_end: float, timeout: float) -> str:
    body = (
        '<?xml version="1.0" encoding="utf-8" ?>'
        '<C:calendar-query xmlns:D="DAV:" xmlns:C="urn:ietf:params:xml:ns:caldav">'
        '<D:prop><D:getetag /><C:calendar-data /></D:prop>'
        '<C:filter><C:comp-filter name="VCALENDAR"><C:comp-filter name="VEVENT">'
        f'<C:time-range start="{_iso_utc(range_start)}" end="{_iso_utc(range_end)}" />'
        '</C:comp-filter></C:comp-filter></C:filter>'
        '</C:calendar-query>'
    ).encode("utf-8")
    hdrs = dict(headers)
    hdrs.update({"Depth": "1", "Content-Type": "application/xml; charset=utf-8"})
    req = urllib.request.Request(url, data=body, headers=hdrs, method="REPORT")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read(4 * 1024 * 1024)
    text = raw.decode("utf-8", "replace")
    try:
        root = ET.fromstring(text)
    except Exception:
        return ""
    chunks: list[str] = []
    for el in root.iter():
        tag = el.tag.rsplit("}", 1)[-1]
        if tag == "calendar-data" and el.text and "BEGIN:VCALENDAR" in el.text.upper():
            chunks.append(el.text)
    return "\n".join(chunks)


def fetch_ics(url: str, username: str = "", password: str = "", kind: str = "ics", timeout: float = 12.0) -> str:
    """Загрузить ICS: обычная ссылка (Google/ICS) или CalDAV REPORT с Basic-авторизацией."""
    if not url or not str(url).strip():
        raise ValueError("не указан URL календаря")
    url, headers = _auth_request(str(url).strip(), username or "", password or "")
    scheme = urllib.parse.urlsplit(url).scheme.lower()
    if scheme not in ("http", "https"):
        if scheme == "file":
            with open(urllib.parse.urlsplit(url).path, encoding="utf-8", errors="replace") as f:
                return f.read()
        # локальный путь
        path = url[len("file://"):] if url.startswith("file://") else str(url)
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read()
    if (kind or "").lower() == "caldav":
        import time as _time
        now = _time.time()
        try:
            data = _caldav_report(url, headers, now - 60 * 86400, now + 400 * 86400, timeout)
            if data.strip():
                return data
        except Exception:
            pass
        # fallback: возможно, это прямая ссылка на .ics
    req = urllib.request.Request(url, headers=headers, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read(8 * 1024 * 1024)
    return raw.decode("utf-8", "replace")


def events_to_ics(events: list[dict]) -> str:
    """Сформировать ICS для локальных событий."""
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//Ornith Voice Assistant//RU",
        "CALSCALE:GREGORIAN",
    ]
    for ev in events:
        def esc(s: str) -> str:
            return (
                str(s or "").replace("\\", "\\\\").replace("\n", "\\n")
                .replace(",", "\\,").replace(";", "\\;")
            )
        start = _dt.datetime.fromtimestamp(float(ev["start_at"]), tz=_dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        end = _dt.datetime.fromtimestamp(float(ev["end_at"]), tz=_dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        lines.extend([
            "BEGIN:VEVENT",
            f"UID:{ev.get('id') or ev.get('uid')}@ornit.local",
            f"DTSTAMP:{start}",
            f"DTSTART:{start}",
            f"DTEND:{end}",
            f"SUMMARY:{esc(ev.get('title') or 'Без названия')}",
        ])
        if ev.get("location"):
            lines.append(f"LOCATION:{esc(ev['location'])}")
        if ev.get("description"):
            lines.append(f"DESCRIPTION:{esc(ev['description'])}")
        lines.append("END:VEVENT")
    lines.append("END:VCALENDAR")
    return "\r\n".join(lines) + "\r\n"
