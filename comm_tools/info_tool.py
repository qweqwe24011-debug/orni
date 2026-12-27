"""36. Погода, новости/RSS, курсы валют, транспорт и пробки."""
from __future__ import annotations

import datetime as _dt
import math
import os
import re
import time
import urllib.parse
import xml.etree.ElementTree as ET
from html import unescape as _html_unescape

from ._common import (
    CommToolError, clean_text, config_path, find_secret_values, http_json, http_request,
    load_config, redact, save_config, strip_html, valid_url, _CONFIG_LOCK,
)
from system_tools import _as_float, _as_int, _trim, _truthy

_UA_HEADERS = {
    "User-Agent": "OrnitAssistant/1.0 (local voice assistant; contact: local)",
    "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.8",
}

_DEFAULT_FEEDS = [
    {"name": "Lenta.ru", "url": "https://lenta.ru/rss/news"},
    {"name": "ТАСС", "url": "https://tass.ru/rss/v2.xml"},
    {"name": "РБК", "url": "https://rssexport.rbc.ru/rbcnews/news/30/full.rss"},
    {"name": "Хабр", "url": "https://habr.com/ru/rss/all/all/?fl=ru"},
]

_WMO = {
    0: "ясно", 1: "почти ясно", 2: "переменная облачность", 3: "пасмурно",
    45: "туман", 48: "изморозь",
    51: "слабая морось", 53: "морось", 55: "сильная морось", 56: "замерзающая морось", 57: "сильная замерзающая морось",
    61: "небольшой дождь", 63: "дождь", 65: "сильный дождь", 66: "замерзающий дождь", 67: "сильный замерзающий дождь",
    71: "небольшой снег", 73: "снег", 75: "сильный снег", 77: "снежные зёрна",
    80: "небольшие ливни", 81: "ливни", 82: "сильные ливни", 85: "снежные ливни", 86: "сильные снежные ливни",
    95: "гроза", 96: "гроза с градом", 99: "сильная гроза с градом",
}


def _info_cfg(cfg: dict) -> dict:
    v = cfg.get("info")
    return v if isinstance(v, dict) else {}


def _public_info(cfg: dict) -> dict:
    info = _info_cfg(cfg)
    feeds = info.get("feeds") if isinstance(info.get("feeds"), list) else _DEFAULT_FEEDS
    return {
        "default_city": info.get("default_city"),
        "feeds": feeds,
        "custom_feeds": bool(info.get("feeds")),
        "has_tomtom_key": bool(info.get("tomtom_key")),
        "has_yandex_key": bool(info.get("yandex_key")),
    }


def _save_info(cfg: dict, args: dict) -> dict:
    info = dict(_info_cfg(cfg))
    if "default_city" in args or "city" in args:
        city = clean_text(args.get("default_city") if "default_city" in args else args.get("city"), 120)
        if city:
            info["default_city"] = city
        else:
            info.pop("default_city", None)
    feeds_raw = args.get("feeds")
    if feeds_raw is not None:
        items = []
        if isinstance(feeds_raw, str):
            feeds_raw = [x.strip() for x in re.split(r"[\n,]+", feeds_raw) if x.strip()]
        if isinstance(feeds_raw, (list, tuple)):
            for it in feeds_raw:
                if isinstance(it, dict):
                    url = valid_url(it.get("url"), "https")
                    nm = clean_text(it.get("name"), 80) or (urllib.parse.urlparse(url).hostname or urllib.parse.urlparse(url).netloc)
                    items.append({"name": nm, "url": url})
                elif isinstance(it, str) and it.strip():
                    url = valid_url(it.strip(), "https")
                    items.append({"name": urllib.parse.urlparse(url).hostname or urllib.parse.urlparse(url).netloc, "url": url})
        if items:
            info["feeds"] = items[:50]
        else:
            info.pop("feeds", None)
    for key, arg_names in (("tomtom_key", ("tomtom_key", "traffic_key")), ("yandex_key", ("yandex_key",))):
        for an in arg_names:
            if an in args:
                val = clean_text(args.get(an), 200)
                if val and (any(c.isspace() for c in val) or any(ord(c) < 32 for c in val)):
                    raise CommToolError(f"некорректный {an}")
                if val:
                    info[key] = val
                else:
                    info.pop(key, None)
                break
    cfg["info"] = info
    return {"ok": True, "action": "save", "info": _public_info(cfg), "path": config_path(),
            "message": "настройки информации сохранены (ключи не выводятся)"}


def _remove_info(cfg: dict, args: dict) -> dict:
    info = _info_cfg(cfg)
    what = str(args.get("what") or args.get("key") or "").strip().lower()
    if what in ("feeds", "rss"):
        info.pop("feeds", None)
    elif what in ("tomtom_key", "traffic_key"):
        info.pop("tomtom_key", None)
    elif what in ("yandex_key",):
        info.pop("yandex_key", None)
    elif what in ("city", "default_city"):
        info.pop("default_city", None)
    else:
        cfg.pop("info", None)
        return {"ok": True, "action": "remove", "message": "настройки информации удалены"}
    if info:
        cfg["info"] = info
    else:
        cfg.pop("info", None)
    return {"ok": True, "action": "remove", "what": what or "all", "info": _public_info(cfg),
            "message": "настройки удалены"}


# ------------------------------------------------------------------ геокодирование
def _geocode(name: str, timeout: float = 12) -> dict:
    q = clean_text(name, 200)
    if not q:
        raise CommToolError("укажите город/место")
    # Open-Meteo geocoding
    try:
        data, _ = http_json(
            "https://geocoding-api.open-meteo.com/v1/search",
            params={"name": q, "count": 1, "language": "ru", "format": "json"},
            headers=_UA_HEADERS, timeout=timeout, secrets=[],
        )
        if isinstance(data, dict) and data.get("results"):
            r = data["results"][0]
            return {
                "name": clean_text(r.get("name"), 120),
                "country": r.get("country"),
                "admin1": r.get("admin1"),
                "latitude": float(r["latitude"]),
                "longitude": float(r["longitude"]),
                "timezone": r.get("timezone"),
                "source": "open-meteo",
            }
    except Exception:
        pass
    # Nominatim
    try:
        data, _ = http_json(
            "https://nominatim.openstreetmap.org/search",
            params={"q": q, "format": "json", "limit": 1, "accept-language": "ru"},
            headers=_UA_HEADERS, timeout=timeout, secrets=[],
        )
        if isinstance(data, list) and data:
            r = data[0]
            return {
                "name": clean_text(str(r.get("display_name") or q).split(",")[0], 120),
                "display_name": r.get("display_name"),
                "latitude": float(r["lat"]),
                "longitude": float(r["lon"]),
                "source": "nominatim",
            }
    except Exception:
        pass
    raise CommToolError(f"не удалось найти место: {q}")


# ------------------------------------------------------------------ погода
def _weather_action(cfg: dict, args: dict) -> dict:
    lat = args.get("lat") if args.get("lat") is not None else args.get("latitude")
    lon = args.get("lon") if args.get("lon") is not None else args.get("longitude")
    loc = None
    if lat is not None and lon is not None:
        try:
            lat_f, lon_f = float(lat), float(lon)
        except Exception:
            raise CommToolError("некорректные координаты lat/lon")
        if not (-90 <= lat_f <= 90 and -180 <= lon_f <= 180):
            raise CommToolError("координаты вне допустимого диапазона")
        loc = {"name": clean_text(args.get("city") or args.get("place") or "", 120) or f"{lat_f:.3f},{lon_f:.3f}",
               "latitude": lat_f, "longitude": lon_f, "source": "coordinates"}
    else:
        city = clean_text(args.get("city") or args.get("place") or args.get("location"), 120)
        if not city:
            city = clean_text(_info_cfg(cfg).get("default_city"), 120)
        if not city:
            raise CommToolError("укажите город (city) или сохраните город по умолчанию: info action=save default_city=...")
        loc = _geocode(city, timeout=12)
    days = _as_int(args.get("days") or 3, 3, 1, 7)
    timeout = _as_int(args.get("timeout") or 15, 15, 5, 60)
    params = {
        "latitude": f"{loc['latitude']:.4f}", "longitude": f"{loc['longitude']:.4f}",
        "current": "temperature_2m,apparent_temperature,relative_humidity_2m,precipitation,weather_code,wind_speed_10m,cloud_cover",
        "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max,wind_speed_10m_max,sunrise,sunset",
        "timezone": "auto", "forecast_days": days, "wind_speed_unit": "ms",
    }
    try:
        data, _ = http_json("https://api.open-meteo.com/v1/forecast", params=params,
                            headers=_UA_HEADERS, timeout=timeout, secrets=[])
    except CommToolError as e:
        # fallback wttr.in
        try:
            w = http_request("https://wttr.in/" + urllib.parse.quote(loc["name"], safe="") + "?format=j1&lang=ru",
                             headers=_UA_HEADERS, timeout=timeout)
            if w["status"] >= 400:
                raise CommToolError(f"wttr.in HTTP {w['status']}")
            import json as _json
            wd = _json.loads(w["text"])
            cur = (wd.get("current_condition") or [{}])[0]
            return {
                "ok": True, "action": "weather", "source": "wttr.in",
                "location": {"name": loc["name"], "country": loc.get("country"), "latitude": loc["latitude"],
                             "longitude": loc["longitude"]},
                "current": {"temperature": _as_float(cur.get("temp_C"), 0.0), "feels_like": _as_float(cur.get("FeelsLikeC"), 0.0),
                            "humidity": _as_int(cur.get("humidity"), 0), "wind_speed": _as_float(cur.get("windspeedKmph"), 0.0) / 3.6,
                            "description": ((cur.get("lang_ru") or [{}])[0].get("value") or (cur.get("weatherDesc") or [{}])[0].get("value") or "")},
                "units": {"temperature": "°C", "wind_speed": "м/с"},
            }
        except Exception as e2:
            raise CommToolError(f"не удалось получить погоду: {e}; fallback: {e2}")
    cur = data.get("current") or {}
    daily = data.get("daily") or {}
    code = cur.get("weather_code")
    forecast = []
    dates = daily.get("time") or []
    for i, d in enumerate(dates):
        try:
            wc = int((daily.get("weather_code") or [])[i])
        except Exception:
            wc = None
        forecast.append({
            "date": d,
            "weekday": _weekday_ru(d),
            "description": _WMO.get(wc, f"код {wc}") if wc is not None else None,
            "t_min": _arr_get(daily, "temperature_2m_min", i),
            "t_max": _arr_get(daily, "temperature_2m_max", i),
            "precip_probability": _arr_get(daily, "precipitation_probability_max", i),
            "wind_max": _arr_get(daily, "wind_speed_10m_max", i),
            "sunrise": _arr_get(daily, "sunrise", i),
            "sunset": _arr_get(daily, "sunset", i),
        })
    out = {
        "ok": True, "action": "weather", "source": "open-meteo",
        "location": {"name": loc.get("name"), "country": loc.get("country"), "admin1": loc.get("admin1"),
                     "latitude": loc["latitude"], "longitude": loc["longitude"]},
        "current": {
            "temperature": cur.get("temperature_2m"),
            "feels_like": cur.get("apparent_temperature"),
            "humidity": cur.get("relative_humidity_2m"),
            "precipitation": cur.get("precipitation"),
            "wind_speed": cur.get("wind_speed_10m"),
            "cloud_cover": cur.get("cloud_cover"),
            "weather_code": code,
            "description": _WMO.get(int(code), f"код {code}") if code is not None else None,
            "time": cur.get("time"),
        },
        "forecast": forecast,
        "units": {"temperature": "°C", "wind_speed": "м/с", "precipitation": "мм"},
    }
    return out


def _arr_get(daily: dict, key: str, i: int):
    arr = daily.get(key)
    if isinstance(arr, list) and i < len(arr):
        return arr[i]
    return None


def _weekday_ru(date_s) -> str | None:
    try:
        d = _dt.date.fromisoformat(str(date_s)[:10])
        return ("понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье")[d.weekday()]
    except Exception:
        return None


# ------------------------------------------------------------------ RSS / новости
def _parse_feed(xml_text: str, source_name: str, limit: int, query: str = "") -> list[dict]:
    out: list[dict] = []
    try:
        root = ET.fromstring(xml_text.strip().encode("utf-8"))
    except Exception:
        # грязный XML: убираем ведущие пробелы/мусор и пробуем ещё раз
        try:
            m = re.search(r"<(rss|feed|rdf:RDF)\b", xml_text)
            if not m:
                return []
            root = ET.fromstring(xml_text[m.start():].encode("utf-8"))
        except Exception:
            return []
    def local(tag: str) -> str:
        return tag.rsplit("}", 1)[-1].lower()
    items = []
    if local(root.tag) == "rss":
        channel = None
        for c in root:
            if local(c.tag) == "channel":
                channel = c
                break
        if channel is None:
            channel = root
        for it in list(channel):
            if local(it.tag) != "item":
                continue
            fields = {}
            for ch in it:
                fields.setdefault(local(ch.tag), (ch.text or "").strip())
            items.append(fields)
    elif local(root.tag) == "feed":
        for it in list(root):
            if local(it.tag) != "entry":
                continue
            fields = {}
            for ch in it:
                tag = local(ch.tag)
                if tag == "link":
                    href = ch.get("href")
                    if href and not fields.get("link"):
                        fields["link"] = href
                    elif ch.text and not fields.get("link"):
                        fields["link"] = ch.text.strip()
                else:
                    fields.setdefault(tag, (ch.text or "").strip())
            items.append(fields)
    else:
        # RDF
        for it in root.iter():
            if local(it.tag) != "item":
                continue
            fields = {}
            for ch in it:
                fields.setdefault(local(ch.tag), (ch.text or "").strip())
            items.append(fields)
    ql = query.lower()
    seen = set()
    for f in items:
        title = " ".join(strip_html(f.get("title") or "").split())
        link = clean_text(f.get("link") or f.get("guid") or "", 1000)
        desc = " ".join(strip_html(f.get("description") or f.get("summary") or f.get("content") or "").split())
        date = clean_text(f.get("pubdate") or f.get("published") or f.get("updated") or f.get("date") or "", 80)
        if not title:
            continue
        if link and link in seen:
            continue
        if link:
            seen.add(link)
        if ql and ql not in (title + " " + desc).lower():
            continue
        out.append({"source": source_name, "title": title[:400], "link": link,
                    "date": date or None, "description": desc[:800]})
        if len(out) >= limit:
            break
    return out


def _feed_list(cfg: dict, args: dict) -> list[dict]:
    info = _info_cfg(cfg)
    raw = args.get("url") or args.get("feed")
    if raw not in (None, ""):
        if isinstance(raw, (list, tuple)):
            urls = raw
        else:
            urls = [x.strip() for x in re.split(r"[\s,]+", str(raw)) if x.strip()]
        return [{"name": clean_text(args.get("name"), 80) or urllib.parse.urlparse(valid_url(u)).netloc,
                 "url": valid_url(u)} for u in urls[:10]]
    feeds = info.get("feeds") if isinstance(info.get("feeds"), list) and info.get("feeds") else _DEFAULT_FEEDS
    out = []
    for f in feeds:
        if isinstance(f, str):
            try:
                out.append({"name": urllib.parse.urlparse(f).netloc, "url": valid_url(f)})
            except CommToolError:
                continue
        elif isinstance(f, dict) and f.get("url"):
            try:
                out.append({"name": clean_text(f.get("name"), 80) or urllib.parse.urlparse(str(f["url"])).netloc,
                            "url": valid_url(f["url"])})
            except CommToolError:
                continue
    return out


def _news_action(cfg: dict, args: dict, *, is_rss: bool = False) -> dict:
    feeds = _feed_list(cfg, args)
    if not feeds:
        raise CommToolError("не заданы RSS-ленты")
    limit = _as_int(args.get("limit") or 10, 10, 1, 50)
    per_feed = max(1, min(limit, _as_int(args.get("per_feed") or 5, 5, 1, 20)))
    query = clean_text(args.get("query") or args.get("q") or args.get("search"), 200)
    timeout = _as_int(args.get("timeout") or 15, 15, 3, 45)
    items: list[dict] = []
    errors = []
    for f in feeds:
        try:
            r = http_request(f["url"], headers=_UA_HEADERS, timeout=timeout, max_bytes=3 * 1024 * 1024)
            if r["status"] >= 400:
                errors.append(f"{f['name']}: HTTP {r['status']}")
                continue
            parsed = _parse_feed(r["text"], f["name"], per_feed, query)
            if not parsed and not query:
                errors.append(f"{f['name']}: не удалось разобрать ленту")
            items.extend(parsed)
        except CommToolError as e:
            errors.append(f"{f['name']}: {e}")
        except Exception as e:
            errors.append(f"{f['name']}: {e}")
        if len(items) >= limit * 2:
            break
    if not items and errors and not query:
        raise CommToolError("не удалось получить новости: " + "; ".join(errors[:4]))
    items = items[:limit]
    return {
        "ok": True, "action": "rss" if is_rss else "news",
        "query": query or None, "count": len(items), "items": items,
        "sources": [f["name"] for f in feeds],
        "errors": errors[:5] or None,
        "message": ("по запросу ничего не найдено" if query else "новостей нет") if not items else None,
    }


# ------------------------------------------------------------------ курсы валют
def _cbr_rates(date: str | None, timeout: float = 15) -> tuple[dict, str | None]:
    if date:
        s = clean_text(date, 10)
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
            raise CommToolError("дата должна быть в формате YYYY-MM-DD")
        try:
            d = _dt.date.fromisoformat(s)
        except Exception:
            raise CommToolError(f"некорректная дата: {date!r}")
        url = f"https://www.cbr-xml-daily.ru/archive/{d.year:04d}/{d.month:02d}/{d.day:02d}/daily_json.js"
    else:
        url = "https://www.cbr-xml-daily.ru/daily_json.js"
    data, _ = http_json(url, headers=_UA_HEADERS, timeout=timeout, secrets=[])
    if not isinstance(data, dict) or not isinstance(data.get("Valute"), dict):
        raise CommToolError("ЦБ РФ вернул неожиданный ответ")
    rates = {}
    for code, v in data["Valute"].items():
        if not isinstance(v, dict):
            continue
        try:
            nominal = float(v.get("Nominal") or 1)
            value = float(v.get("Value"))
            prev = float(v.get("Previous")) if v.get("Previous") is not None else None
        except Exception:
            continue
        per_unit = value / nominal if nominal else value
        rates[str(code).upper()] = {
            "rate": round(per_unit, 6),
            "nominal": nominal,
            "value": value,
            "previous": round(prev / nominal, 6) if prev is not None and nominal else prev,
            "change": round((per_unit - prev / nominal), 6) if prev is not None and nominal else None,
        }
    return rates, data.get("Date") or data.get("PreviousDate")


def _fiat_rates(base: str, timeout: float = 15) -> tuple[dict, str | None]:
    data, _ = http_json(f"https://open.er-api.com/v6/latest/{urllib.parse.quote(base)}",
                        headers=_UA_HEADERS, timeout=timeout, secrets=[])
    if not isinstance(data, dict) or not isinstance(data.get("rates"), dict):
        raise CommToolError("сервис курсов валют вернул неожиданный ответ")
    rates = {str(k).upper(): {"rate": float(v), "nominal": 1, "previous": None, "change": None}
             for k, v in data["rates"].items() if isinstance(v, (int, float))}
    return rates, data.get("time_last_update_utc")


def _currency_action(cfg: dict, args: dict) -> dict:
    base = clean_text(args.get("base") or args.get("from") or "RUB", 8).upper() or "RUB"
    targets_raw = args.get("currencies") or args.get("to") or args.get("symbols")
    if targets_raw in (None, ""):
        targets = ["USD", "EUR", "CNY", "GBP", "TRY", "KZT", "BYN"] if base == "RUB" else ["RUB", "USD", "EUR"]
    elif isinstance(targets_raw, (list, tuple)):
        targets = [clean_text(x, 8).upper() for x in targets_raw if clean_text(x, 8)]
    else:
        targets = [x.upper() for x in re.split(r"[\s,;]+", str(targets_raw)) if x.strip()]
    targets = [t for t in targets if re.fullmatch(r"[A-Z]{3,5}", t)]
    if not targets:
        raise CommToolError("некорректный список валют (например currencies=USD,EUR)")
    amount = _as_float(args.get("amount") or 1, 1.0, lo=0.0, hi=1e12)
    date = args.get("date")
    timeout = _as_int(args.get("timeout") or 15, 15, 3, 45)
    source = "cbr"
    cbr = None
    cbr_date = None
    cbr_err = None
    try:
        cbr, cbr_date = _cbr_rates(clean_text(date, 10) or None, timeout=timeout)
    except CommToolError as e:
        cbr_err = str(e)
    if cbr is not None and base == "RUB":
        rates_all = cbr
        source = "cbr"
    elif cbr is not None and (base in cbr or base == "RUB"):
        # пересчёт через рубль: 1 base = X RUB, 1 target = Y RUB => 1 base = X/Y target
        base_in_rub = 1.0 if base == "RUB" else (cbr[base]["rate"] if base in cbr else None)
        if base_in_rub is None:
            # база не в списке ЦБ — fallback на open.er-api
            rates_all, _ = _fiat_rates(base, timeout=timeout)
            source = "er-api"
        else:
            rates_all = {}
            for code, v in cbr.items():
                if v["rate"]:
                    rates_all[code] = {"rate": round(base_in_rub / v["rate"], 8), "nominal": 1,
                                       "previous": (round(base_in_rub / v["previous"], 8) if v.get("previous") else None),
                                       "change": None}
            rates_all["RUB"] = {"rate": round(base_in_rub, 8), "nominal": 1, "previous": None, "change": None}
            source = "cbr-cross"
    else:
        if date:
            raise CommToolError(f"не удалось получить курсы ЦБ на {date}: {cbr_err}")
        rates_all, fiat_date = _fiat_rates(base, timeout=timeout)
        source = "er-api"
        cbr_date = fiat_date
    sel = {}
    converted = {}
    missing = []
    for t in targets:
        if t in rates_all:
            v = rates_all[t]
            sel[t] = {"rate": v["rate"], "previous": v.get("previous"), "change": v.get("change")}
            converted[t] = round(amount * v["rate"], 4)
        elif t == base:
            sel[t] = {"rate": 1.0, "previous": None, "change": None}
            converted[t] = round(amount, 4)
        else:
            missing.append(t)
    return {
        "ok": True, "action": "currency", "base": base, "amount": amount,
        "date": cbr_date, "source": source,
        "rates": sel, "converted": converted,
        "missing": missing or None,
        "hint": "rates[код] = сколько единиц base даёт 1 единица валюты; converted = amount * rate",
        "message": ("нет данных по валютам: " + ", ".join(missing)) if missing and not sel else None,
    }


# ------------------------------------------------------------------ транспорт и пробки
def _haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(min(1.0, math.sqrt(a)))


def _resolve_point(raw, timeout: float = 12) -> dict:
    if isinstance(raw, dict) and raw.get("lat") is not None and raw.get("lon") is not None:
        lat, lon = float(raw["lat"]), float(raw["lon"])
        return {"name": clean_text(raw.get("name"), 120) or f"{lat:.4f},{lon:.4f}",
                "latitude": lat, "longitude": lon}
    s = clean_text(raw, 300)
    if not s:
        raise CommToolError("не указано место (origin/destination или location)")
    m = re.fullmatch(r"\s*(-?\d{1,2}(?:\.\d+)?)\s*[, ]\s*(-?\d{1,3}(?:\.\d+)?)\s*", s)
    if m:
        lat, lon = float(m.group(1)), float(m.group(2))
        if -90 <= lat <= 90 and -180 <= lon <= 180:
            return {"name": f"{lat:.4f},{lon:.4f}", "latitude": lat, "longitude": lon}
    g = _geocode(s, timeout=timeout)
    g["display_name"] = g.get("display_name") or ", ".join(x for x in (g.get("name"), g.get("admin1"), g.get("country")) if x)
    return g


def _route_action(cfg: dict, args: dict) -> dict:
    origin_raw = args.get("origin") or args.get("from") or args.get("start")
    dest_raw = args.get("destination") or args.get("to") or args.get("finish")
    if not origin_raw or not dest_raw:
        raise CommToolError("укажите origin и destination (адреса, города или координаты «lat,lon»)")
    mode_raw = str(args.get("mode") or args.get("profile") or "driving").strip().lower()
    mode_map = {
        "driving": ("driving", "car", "авто", "машина", "автомобиль"),
        "walking": ("walking", "foot", "пешком", "пеший"),
        "cycling": ("cycling", "bike", "bicycle", "велосипед"),
    }
    mode = None
    for k, names in mode_map.items():
        if mode_raw in names:
            mode = k
            break
    if mode is None:
        mode = "driving"
    timeout = _as_int(args.get("timeout") or 15, 15, 3, 60)
    o = _resolve_point(origin_raw, timeout=min(12, timeout))
    d = _resolve_point(dest_raw, timeout=min(12, timeout))
    if mode == "driving":
        base_url = "https://router.project-osrm.org/route/v1/driving/"
    elif mode == "walking":
        base_url = "https://routing.openstreetmap.de/routed-foot/route/v1/foot/"
    else:
        base_url = "https://routing.openstreetmap.de/routed-bike/route/v1/bike/"
    coords = f"{o['longitude']:.6f},{o['latitude']:.6f};{d['longitude']:.6f},{d['latitude']:.6f}"
    url = base_url + coords
    data, _ = http_json(url, params={"overview": "false", "steps": "true", "alternatives": "false"},
                        headers=_UA_HEADERS, timeout=timeout, secrets=[])
    if not isinstance(data, dict) or data.get("code") != "Ok" or not data.get("routes"):
        raise CommToolError("маршрут не найден: " + str((data or {}).get("message") or (data or {}).get("code") or "нет данных"))
    route = data["routes"][0]
    steps = []
    for leg in route.get("legs") or []:
        for st in leg.get("steps") or []:
            man = st.get("maneuver") or {}
            steps.append({
                "instruction": st.get("name") or man.get("type") or "",
                "type": man.get("type"),
                "modifier": man.get("modifier"),
                "distance_m": round(float(st.get("distance") or 0), 1),
                "duration_s": round(float(st.get("duration") or 0), 1),
            })
    return {
        "ok": True, "action": "route", "mode": mode,
        "origin": {"name": o.get("name"), "address": o.get("display_name"), "lat": o["latitude"], "lon": o["longitude"]},
        "destination": {"name": d.get("name"), "address": d.get("display_name"), "lat": d["latitude"], "lon": d["longitude"]},
        "distance_km": round(float(route.get("distance") or 0) / 1000.0, 2),
        "duration_min": round(float(route.get("duration") or 0) / 60.0, 1),
        "steps": steps[:40],
        "source": "OSRM",
        "note": "время в пути — оценка OSRM без учёта текущих пробок",
    }


def _traffic_action(cfg: dict, args: dict) -> dict:
    info = _info_cfg(cfg)
    key = str(info.get("tomtom_key") or "").strip()
    origin_raw = args.get("origin") or args.get("from") or args.get("start")
    dest_raw = args.get("destination") or args.get("to") or args.get("finish")
    city_raw = args.get("city") or args.get("location") or info.get("default_city")
    if key and origin_raw and dest_raw:
        o = _resolve_point(origin_raw, timeout=12)
        d = _resolve_point(dest_raw, timeout=12)
        url = (f"https://api.tomtom.com/routing/1/calculateRoute/{o['latitude']:.6f},{o['longitude']:.6f}:"
               f"{d['latitude']:.6f},{d['longitude']:.6f}/json")
        data, _ = http_json(url, params={"key": key, "traffic": "true", "travelMode": "car",
                                         "routeType": "fastest", "instructionsType": "text"},
                            headers=_UA_HEADERS, timeout=20, secrets=[key])
        routes = (data or {}).get("routes") if isinstance(data, dict) else None
        if routes:
            r = routes[0]
            summ = r.get("summary") or {}
            travel = float(summ.get("travelTimeInSeconds") or 0)
            delay = float(summ.get("trafficDelayInSeconds") or 0)
            return {
                "ok": True, "action": "traffic", "source": "tomtom", "live": True,
                "origin": {"name": o.get("name"), "lat": o["latitude"], "lon": o["longitude"]},
                "destination": {"name": d.get("name"), "lat": d["latitude"], "lon": d["longitude"]},
                "distance_km": round(float(summ.get("lengthInMeters") or 0) / 1000.0, 2),
                "duration_min": round(travel / 60.0, 1),
                "delay_min": round(delay / 60.0, 1),
                "congestion": (round(delay / travel, 2) if travel else None),
                "message": ("пробки: задержка около " + str(round(delay / 60.0, 1)) + " мин")
                if delay > 60 else "серьёзных пробок на маршруте нет",
            }
        raise CommToolError("TomTom не вернул маршрут")
    if key and city_raw:
        loc = _resolve_point(city_raw, timeout=12)
        delta = 0.15
        bbox = f"{loc['longitude'] - delta:.4f},{loc['latitude'] - delta:.4f},{loc['longitude'] + delta:.4f},{loc['latitude'] + delta:.4f}"
        url = "https://api.tomtom.com/traffic/services/5/incidentDetails"
        data, _ = http_json(url, params={"key": key, "bbox": bbox, "fields": "{incidents{type,geometry{type,coordinates},properties{iconCategory,magnitudeOfDelay,events{description,code,iconCategory},delay,length,roadNumbers,timeValidity}}}", "language": "ru-RU", "timeValidityFilter": "present"},
                            headers=_UA_HEADERS, timeout=20, secrets=[key])
        if not isinstance(data, dict) or "incidents" not in data:
            err = ""
            if isinstance(data, dict):
                err = redact(str(data.get("error") or data.get("message") or data), [key])[:300]
            raise CommToolError("TomTom не вернул данные о пробках" + (f": {err}" if err else ""))
        incidents = []
        for inc in (data.get("incidents") or [])[:30]:
            props = inc.get("properties") or {}
            events = props.get("events") or []
            desc = "; ".join(str(e.get("description") or "").strip() for e in events if isinstance(e, dict) and e.get("description"))
            incidents.append({"description": desc[:300] or None, "delay_min": round(float(props.get("delay") or 0) / 60.0, 1),
                              "length_km": round(float(props.get("length") or 0) / 1000.0, 1),
                              "magnitude": props.get("magnitudeOfDelay"), "roads": props.get("roadNumbers")})
        return {"ok": True, "action": "traffic", "source": "tomtom", "live": True,
                "location": {"name": loc.get("name"), "lat": loc["latitude"], "lon": loc["longitude"]},
                "count": len(incidents), "incidents": incidents,
                "message": "пробок/ДТП не найдено" if not incidents else None}
    # без ключа: оценка маршрута OSRM + честное предупреждение
    if origin_raw and dest_raw:
        route = _route_action(cfg, {**args, "mode": args.get("mode") or "driving"})
        route["action"] = "traffic"
        route["live"] = False
        route["message"] = ("живые данные о пробках недоступны (нужен ключ TomTom: info action=save tomtom_key=...); "
                            "показана оценка маршрута")
        route["live_note"] = "OSRM не учитывает текущие заторы"
        return route
    raise CommToolError(
        "живые пробки недоступны: сохраните ключ TomTom (info action=save tomtom_key=...) и укажите "
        "origin+destination или city; без ключа можно вызвать info action=route origin=... destination=..."
    )


def _stops_action(cfg: dict, args: dict) -> dict:
    info = _info_cfg(cfg)
    lat = args.get("lat") if args.get("lat") is not None else args.get("latitude")
    lon = args.get("lon") if args.get("lon") is not None else args.get("longitude")
    placement = None
    if lat is not None and lon is not None:
        try:
            lat_f, lon_f = float(lat), float(lon)
        except Exception:
            raise CommToolError("некорректные координаты lat/lon")
        placement = {"name": clean_text(args.get("city") or args.get("location") or "", 120) or f"{lat_f:.3f},{lon_f:.3f}",
                     "latitude": lat_f, "longitude": lon_f}
    else:
        raw = args.get("location") or args.get("city") or args.get("address") or info.get("default_city")
        if not raw:
            raise CommToolError("укажите location (адрес/город/координаты) или сохраните default_city")
        placement = _resolve_point(raw, timeout=12)
    radius = _as_int(args.get("radius") or 800, 800, 50, 5000)
    limit = _as_int(args.get("limit") or 15, 15, 1, 50)
    timeout = _as_int(args.get("timeout") or 25, 25, 5, 60)
    query = f"""
[out:json][timeout:{max(5, timeout - 5)}];
(
  node(around:{radius},{placement['latitude']:.6f},{placement['longitude']:.6f})["highway"="bus_stop"];
  node(around:{radius},{placement['latitude']:.6f},{placement['longitude']:.6f})["railway"="tram_stop"];
  node(around:{radius},{placement['latitude']:.6f},{placement['longitude']:.6f})["railway"="station"];
  node(around:{radius},{placement['latitude']:.6f},{placement['longitude']:.6f})["railway"="subway_entrance"];
  node(around:{radius},{placement['latitude']:.6f},{placement['longitude']:.6f})["public_transport"="platform"];
  node(around:{radius},{placement['latitude']:.6f},{placement['longitude']:.6f})["amenity"="bus_station"];
);
out body {min(limit * 3, 120)};
"""
    data, _ = http_json("https://overpass-api.de/api/interpreter", method="POST",
                        headers={**_UA_HEADERS, "Content-Type": "application/x-www-form-urlencoded"},
                        data=urllib.parse.urlencode({"data": query}).encode("utf-8"),
                        timeout=max(10, timeout), secrets=[])
    elements = (data or {}).get("elements") if isinstance(data, dict) else []
    stops = []
    for el in elements or []:
        if not isinstance(el, dict):
            continue
        tags = el.get("tags") or {}
        name = tags.get("name") or tags.get("ref") or None
        if not name:
            continue
        kind = "bus"
        if tags.get("railway") in ("tram_stop",):
            kind = "tram"
        elif tags.get("railway") == "subway_entrance" or tags.get("station") == "subway":
            kind = "metro"
        elif tags.get("railway") == "station" or tags.get("train") == "yes":
            kind = "train"
        elif tags.get("amenity") == "bus_station":
            kind = "bus_station"
        lat_e, lon_e = el.get("lat"), el.get("lon")
        if lat_e is None or lon_e is None:
            continue
        stops.append({
            "name": name, "type": kind, "lat": lat_e, "lon": lon_e,
            "distance_m": round(_haversine_km(placement["latitude"], placement["longitude"], float(lat_e), float(lon_e)) * 1000),
            "routes": tags.get("route_ref") or tags.get("line") or None,
        })
    stops.sort(key=lambda s: s["distance_m"])
    stops = stops[:limit]
    return {"ok": True, "action": "stops", "location": {"name": placement.get("name"), "lat": placement["latitude"], "lon": placement["longitude"]},
            "radius_m": radius, "count": len(stops), "stops": stops,
            "source": "OpenStreetMap Overpass",
            "message": "остановок рядом не найдено" if not stops else None}


# ------------------------------------------------------------------ диспетчер
def tool_info(args: dict) -> dict:
    raw_action = str(args.get("action") or "status").strip().lower()
    aliases = {
        "status": "status", "info": "status", "статус": "status",
        "save": "save", "configure": "save", "сохранить": "save",
        "remove": "remove", "delete": "remove", "удалить": "remove",
        "weather": "weather", "погода": "weather", "forecast": "weather",
        "news": "news", "новости": "news",
        "rss": "rss", "лента": "rss", "feed": "rss",
        "currency": "currency", "rates": "currency", "курсы": "currency",
        "валюты": "currency", "exchange": "currency",
        "route": "route", "маршрут": "route", "way": "route", "directions": "route",
        "traffic": "traffic", "пробки": "traffic", "jam": "traffic",
        "stops": "stops", "transport": "stops", "остановки": "stops", "транспорт": "stops",
    }
    action = aliases.get(raw_action, raw_action)
    with _CONFIG_LOCK:
        cfg = load_config()
    if action == "status":
        return {"ok": True, "action": "status", "settings": _public_info(cfg),
                "capabilities": {"weather": "Open-Meteo (без ключа)", "news": "RSS/Atom",
                                 "currency": "ЦБ РФ + open.er-api", "route": "OSRM + Nominatim",
                                 "traffic": "TomTom (нужен ключ) или оценка OSRM",
                                 "stops": "OpenStreetMap Overpass"}}
    if action == "save":
        with _CONFIG_LOCK:
            cfg = load_config()
            res = _save_info(cfg, args)
            save_config(cfg)
            return res
    if action == "remove":
        with _CONFIG_LOCK:
            cfg = load_config()
            res = _remove_info(cfg, args)
            save_config(cfg)
            return res
    if action == "weather":
        return _weather_action(cfg, args)
    if action in ("news", "rss"):
        return _news_action(cfg, args, is_rss=(action == "rss"))
    if action == "currency":
        return _currency_action(cfg, args)
    if action == "route":
        return _route_action(cfg, args)
    if action == "traffic":
        return _traffic_action(cfg, args)
    if action == "stops":
        return _stops_action(cfg, args)
    raise CommToolError(
        "неизвестное действие info: " + raw_action
        + " (status, save, remove, weather, news, rss, currency, route, traffic, stops)"
    )
