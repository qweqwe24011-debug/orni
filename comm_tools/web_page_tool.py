"""35. Веб-поиск, парсинг страниц, конспект YouTube-видео по субтитрам/транскрипту."""
from __future__ import annotations

import json
import os
import re
import urllib.parse
from collections import Counter

from ._common import (
    MAX_TEXT, CommToolError, clean_text, http_json, http_request, parse_html_page,
    redact, strip_html, valid_url,
)
from system_tools import _as_int, _resolve_path, _trim, _truthy, _which, _workspace_dir

_UA_HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
    "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.8",
}


# ------------------------------------------------------------------ поиск
def _decode_ddg_link(href: str) -> str:
    href = html_unescape(href)
    if href.startswith("//"):
        href = "https:" + href
    if "uddg=" in href:
        qs = urllib.parse.parse_qs(urllib.parse.urlparse(href).query)
        if qs.get("uddg"):
            return qs["uddg"][0]
    return href


def html_unescape(s: str) -> str:
    from html import unescape
    return unescape(str(s or ""))


def _parse_ddg_html(html: str, limit: int) -> list[dict]:
    results: list[dict] = []
    seen = set()
    # обычная и lite-версии DuckDuckGo
    for m in re.finditer(r'<a[^>]+class="[^"]*result__a[^"]*"[^>]*href="([^"]+)"[^>]*>(.*?)</a>', html, re.S | re.I):
        href = _decode_ddg_link(m.group(1))
        title = strip_html(m.group(2))
        if not href.startswith(("http://", "https://")) or href in seen:
            continue
        seen.add(href)
        tail = html[m.end():m.end() + 2500]
        sm = re.search(r'class="[^"]*result__snippet[^"]*"[^>]*>(.*?)</(?:a|div|td)>', tail, re.S | re.I)
        snippet = strip_html(sm.group(1)) if sm else ""
        results.append({"title": title[:300], "url": href[:800], "snippet": snippet[:1000]})
        if len(results) >= limit:
            break
    if not results:
        for m in re.finditer(r'<a[^>]+class="[^"]*result-link[^"]*"[^>]*href="([^"]+)"[^>]*>(.*?)</a>', html, re.S | re.I):
            href = _decode_ddg_link(m.group(1))
            title = strip_html(m.group(2))
            if not href.startswith(("http://", "https://")) or href in seen:
                continue
            seen.add(href)
            tail = html[m.end():m.end() + 2000]
            sm = re.search(r'class="[^"]*result-snippet[^"]*"[^>]*>(.*?)</td>', tail, re.S | re.I)
            snippet = strip_html(sm.group(1)) if sm else ""
            results.append({"title": title[:300], "url": href[:800], "snippet": snippet[:1000]})
            if len(results) >= limit:
                break
    return results


def _parse_bing_html(html: str, limit: int) -> list[dict]:
    results = []
    seen = set()
    for block in re.findall(r'<li[^>]+class="[^"]*b_algo[^"]*"[^>]*>(.*?)</li>', html, re.S | re.I):
        m = re.search(r'<h2[^>]*>\s*<a[^>]+href="([^"]+)"[^>]*>(.*?)</a>', block, re.S | re.I)
        if not m:
            continue
        href = html_unescape(m.group(1))
        if not href.startswith(("http://", "https://")) or href in seen:
            continue
        seen.add(href)
        title = strip_html(m.group(2))
        sm = re.search(r'<p[^>]*>(.*?)</p>', block, re.S | re.I)
        snippet = strip_html(sm.group(1)) if sm else ""
        results.append({"title": title[:300], "url": href[:800], "snippet": snippet[:1000]})
        if len(results) >= limit:
            break
    return results


def _web_search_http(query: str, limit: int, timeout: float = 15) -> list[dict]:
    errors = []
    encoded = urllib.parse.quote_plus(query)
    candidates = [
        ("duckduckgo_html", "https://html.duckduckgo.com/html/?q=" + encoded, _parse_ddg_html),
        ("bing", "https://www.bing.com/search?q=" + encoded + "&setlang=ru", _parse_bing_html),
        ("duckduckgo_lite", "https://lite.duckduckgo.com/lite/?q=" + encoded, _parse_ddg_html),
    ]
    for name, url, parser in candidates:
        try:
            r = http_request(url, headers=_UA_HEADERS, timeout=timeout)
            if r["status"] >= 400:
                errors.append(f"{name}: HTTP {r['status']}")
                continue
            res = parser(r["text"], limit)
            if res:
                return res
            errors.append(f"{name}: нет результатов")
        except CommToolError as e:
            errors.append(f"{name}: {e}")
    if errors:
        raise CommToolError("веб-поиск не дал результатов (" + "; ".join(errors[:3]) + ")")
    return []


def _search_action(args: dict) -> dict:
    query = clean_text(args.get("query") or args.get("q") or args.get("text") or args.get("запрос"), 500)
    if not query:
        raise CommToolError("укажите поисковый запрос (query)")
    limit = _as_int(args.get("limit") or args.get("count") or 5, 5, 1, 20)
    timeout = _as_int(args.get("timeout") or 20, 20, 1, 60)
    results = None
    provider = None
    err = None
    if not _truthy(args.get("no_mcp"), False):
        try:
            import web_tool as _mcp
            if _mcp.available():
                data = _mcp.search(query, limit, timeout, None)
                results = data.get("results") or []
                provider = data.get("provider") or "web-search-plus-mcp"
        except Exception as e:
            err = redact(str(e), [])
    if not results:
        try:
            results = _web_search_http(query, limit, timeout=min(20, timeout))
            provider = provider or "http"
        except CommToolError as e:
            if err:
                raise CommToolError(f"поиск не удался: {err}; {e}")
            raise
    out = []
    for r in list(results or [])[:limit]:
        if not isinstance(r, dict):
            continue
        out.append({
            "title": str(r.get("title") or r.get("name") or "")[:300],
            "url": str(r.get("url") or r.get("link") or "")[:1000],
            "snippet": str(r.get("snippet") or r.get("content") or r.get("description") or "")[:1200],
        })
    return {"ok": True, "action": "search", "query": query, "provider": provider,
            "count": len(out), "results": out,
            "message": "поиск не дал результатов" if not out else None}


# ------------------------------------------------------------------ страница
def _page_action(args: dict) -> dict:
    url = valid_url(args.get("url") or args.get("link") or args.get("page"))
    timeout = _as_int(args.get("timeout") or 20, 20, 1, 60)
    max_chars = _as_int(args.get("max_chars") or 6000, 6000, 100, 40000)
    use_mcp = _truthy(args.get("extract_mcp"), False)
    try:
        r = http_request(url, headers=_UA_HEADERS, timeout=timeout,
                         max_bytes=int(args.get("max_bytes") or 3 * 1024 * 1024))
    except CommToolError:
        if not use_mcp:
            raise
        r = None
    if r is not None:
        if int(r.get("status") or 0) >= 400:
            raise CommToolError(f"HTTP {r['status']} от {url}")
        ctype = r["headers"].get("content-type", "").lower()
        raw_text = r["text"]
        final_url = r.get("url") or url
        if "html" in ctype or "<html" in raw_text[:2000].lower() or "<body" in raw_text[:4000].lower():
            parsed = parse_html_page(raw_text, base_url=final_url)
            title = parsed["title"]
            description = parsed["description"]
            text = parsed["text"]
            links = parsed["links"]
            inputs = parsed["inputs"]
            meta = {k: v[:400] for k, v in list(parsed["meta"].items())[:20]}
        else:
            title = ""
            description = ""
            text = raw_text.strip()
            links = []
            inputs = []
            meta = {}
            if "json" in ctype or raw_text.lstrip().startswith(("{", "[")):
                try:
                    data = json.loads(raw_text)
                    text = json.dumps(data, ensure_ascii=False, indent=2)[:max_chars * 2]
                except Exception:
                    pass
        status = r["status"]
    else:
        import web_tool as _mcp
        pages = _mcp.extract([url], timeout=timeout, cancel_event=None)
        if not pages:
            raise CommToolError("не удалось прочитать страницу: " + url)
        p = pages[0]
        title = p.get("title") or ""
        description = ""
        text = p.get("content") or ""
        links = []
        inputs = []
        meta = {}
        status = 200
        final_url = p.get("url") or url

    q = clean_text(args.get("find") or args.get("query"), 200)
    matches = []
    if q:
        hay = text.lower()
        needle = q.lower()
        start = 0
        while len(matches) < 15:
            i = hay.find(needle, start)
            if i < 0:
                break
            matches.append({
                "index": i,
                "snippet": " ".join(text[max(0, i - 100):i + len(q) + 160].split()),
            })
            start = i + max(1, len(needle))
    out = {
        "ok": True, "action": "page", "url": final_url, "status": status,
        "title": title, "description": description,
        "text": _trim(text, max_chars), "total_chars": len(text),
        "truncated": len(text) > max_chars,
        "links": links if _truthy(args.get("links"), False) else links[:20],
        "inputs": inputs or None,
    }
    if q:
        out["find"] = q
        out["matches"] = matches
    save_to = args.get("save_to") or args.get("output")
    if save_to not in (None, ""):
        path = _resolve_path(str(save_to), default_dir=_workspace_dir())
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(f"# {title or final_url}\n\nИсточник: {final_url}\n\n{text}\n")
        out["saved_to"] = path
    return out


# ------------------------------------------------------------------ YouTube
def youtube_video_id(raw: str) -> str:
    s = clean_text(raw, 2000)
    if not s:
        raise CommToolError("укажите ссылку или ID YouTube-видео")
    if re.fullmatch(r"[A-Za-z0-9_-]{11}", s):
        return s
    if "://" not in s:
        s = "https://" + s
    u = urllib.parse.urlparse(s)
    host = u.netloc.lower()
    if "youtu.be" in host:
        vid = u.path.strip("/").split("/")[0]
    elif "youtube" in host:
        qs = urllib.parse.parse_qs(u.query)
        if qs.get("v"):
            vid = qs["v"][0]
        else:
            parts = [p for p in u.path.split("/") if p]
            vid = ""
            for key in ("shorts", "embed", "live", "v"):
                if key in parts:
                    idx = parts.index(key)
                    if idx + 1 < len(parts):
                        vid = parts[idx + 1]
                        break
            if not vid and parts:
                vid = parts[-1]
    else:
        raise CommToolError("не удалось распознать ссылку YouTube")
    vid = vid.split("&")[0].split("?")[0]
    if not re.fullmatch(r"[A-Za-z0-9_-]{11}", vid):
        raise CommToolError(f"некорректный ID YouTube-видео: {raw!r}")
    return vid


def _parse_timedtext_xml(xml_text: str) -> list[dict]:
    from html import unescape
    segs = []
    for m in re.finditer(r'<text[^>]*start="([^"]+)"[^>]*dur="([^"]+)"[^>]*>(.*?)</text>', xml_text, re.S):
        try:
            start = float(m.group(1))
            dur = float(m.group(2))
        except Exception:
            start, dur = 0.0, 0.0
        txt = " ".join(unescape(re.sub(r"<[^>]+>", " ", m.group(3))).split())
        if txt:
            segs.append({"start": start, "dur": dur, "text": txt})
    if not segs:
        # возможно формат с s= вместо start=
        for m in re.finditer(r'<text[^>]*>([^<]+)</text>', xml_text):
            txt = " ".join(unescape(m.group(1)).split())
            if txt:
                segs.append({"start": 0.0, "dur": 0.0, "text": txt})
    return segs


def _parse_json3(data: dict) -> list[dict]:
    segs = []
    for ev in data.get("events") or []:
        if not isinstance(ev, dict):
            continue
        start_ms = ev.get("tStartMs") or 0
        dur_ms = ev.get("dDurationMs") or 0
        parts = []
        for sg in ev.get("segs") or []:
            if isinstance(sg, dict) and sg.get("utf8"):
                parts.append(str(sg["utf8"]))
        txt = "".join(parts)
        # убираем служебные метки [Music] / пробелы
        txt = " ".join(txt.replace("\n", " ").split())
        if txt:
            segs.append({"start": round(float(start_ms) / 1000.0, 2),
                         "dur": round(float(dur_ms) / 1000.0, 2), "text": txt})
    return segs


def _yt_caption_tracks(html: str) -> list[dict]:
    tracks = []
    for pattern in (r'"captionTracks":(\[.*?\])(?=,")', r'"captionTracks":\s*(\[.*?\])'):
        m = re.search(pattern, html, re.S)
        if not m:
            continue
        raw = m.group(1)
        try:
            arr = json.loads(raw)
        except Exception:
            # иногда внутри есть экранирование — пробуем мягко
            try:
                arr = json.loads(raw.replace('\\u0026', '&'))
            except Exception:
                continue
        for tr in arr if isinstance(arr, list) else []:
            if isinstance(tr, dict) and tr.get("baseUrl"):
                tracks.append({
                    "base_url": str(tr["baseUrl"]),
                    "language_code": str(tr.get("languageCode") or ""),
                    "name": str((tr.get("name") or {}).get("simpleText") or (tr.get("name") or {}).get("runs", [{}])[0].get("text") or ""),
                    "kind": str(tr.get("kind") or ""),
                    "is_auto": tr.get("kind") == "asr",
                })
        if tracks:
            break
    return tracks


def _pick_track(tracks: list[dict], lang: str) -> dict | None:
    prefer = [lang] if lang else []
    for code in ("ru", "en"):
        if code not in prefer:
            prefer.append(code)
    for code in prefer:
        cl = code.lower()
        matches = [t for t in tracks if t["language_code"].lower() == cl or t["language_code"].lower().startswith(cl + "-")]
        for t in matches:
            if not t.get("is_auto"):
                return t
        if matches:
            return matches[0]
    for t in tracks:
        if not t.get("is_auto"):
            return t
    return tracks[0] if tracks else None


def _fetch_captions_from_track(track: dict, timeout: float = 20) -> list[dict]:
    base = track["base_url"]
    if base.startswith("//"):
        base = "https:" + base
    for suffix, mode in (("&fmt=json3", "json3"), ("", "xml"), ("&fmt=srv3", "xml")):
        url = base
        if "fmt=" not in url:
            url = base + suffix
        else:
            url = base
        try:
            r = http_request(url, headers=_UA_HEADERS, timeout=timeout)
            if r["status"] >= 400 or not r["text"].strip():
                continue
            if mode == "json3" or r["text"].lstrip().startswith("{"):
                try:
                    return _parse_json3(json.loads(r["text"]))
                except Exception:
                    continue
            return _parse_timedtext_xml(r["text"])
        except CommToolError:
            continue
    return []


def _yt_dlp_transcript(video_id: str, lang: str) -> tuple[list[dict], dict | None, str | None]:
    """Попробовать yt-dlp CLI (если установлен)."""
    exe = _which("yt-dlp")
    if not exe:
        return [], None, None
    import tempfile
    from system_tools import _run
    tmp = tempfile.mkdtemp(prefix="ornit-yt-")
    try:
        url = f"https://www.youtube.com/watch?v={video_id}"
        cmd = [exe, "--skip-download", "--write-subs", "--write-auto-subs",
               "--sub-langs", f"{lang or 'ru'}.*,ru.*,en.*", "--sub-format", "json3/vtt/best",
               "-o", os.path.join(tmp, "%(id)s.%(ext)s"), url]
        r = _run(cmd, timeout=45)
        files = [os.path.join(tmp, f) for f in os.listdir(tmp)]
        data_segs: list[dict] = []
        meta = {"title": None, "uploader": None}
        for f in files:
            if f.endswith(".json3"):
                try:
                    data = json.load(open(f, encoding="utf-8"))
                    segs = _parse_json3(data)
                    if segs:
                        data_segs = segs
                        break
                except Exception:
                    continue
        if not data_segs:
            for f in files:
                if f.endswith(".vtt"):
                    try:
                        segs = []
                        for line in open(f, encoding="utf-8", errors="replace"):
                            line = line.strip()
                            if not line or "-->" in line or line.startswith(("WEBVTT", "Kind:", "Language:")):
                                continue
                            if line.isdigit():
                                continue
                            segs.append({"start": 0.0, "dur": 0.0, "text": line})
                        if segs:
                            data_segs = segs
                            break
                    except Exception:
                        continue
        if data_segs:
            return data_segs, meta, None
        tail = _trim(((r.stderr or "") + " " + (r.stdout or "")).strip(), 500)
        return [], None, tail or None
    finally:
        try:
            import shutil
            shutil.rmtree(tmp, ignore_errors=True)
        except Exception:
            pass


def _yt_oembed(video_id: str, timeout: float = 10) -> dict:
    url = "https://www.youtube.com/oembed?url=" + urllib.parse.quote(
        f"https://www.youtube.com/watch?v={video_id}", safe="") + "&format=json"
    try:
        data, _ = http_json(url, headers=_UA_HEADERS, timeout=timeout, secrets=[])
        if isinstance(data, dict):
            return {"title": data.get("title"), "author": data.get("author_name"),
                    "thumbnail": data.get("thumbnail_url")}
    except Exception:
        pass
    return {}


def summarize_text(text: str, max_sentences: int = 7, max_chars: int = 1200) -> str:
    """Экстрактивный конспект: предложения с наибольшим весом ключевых слов."""
    clean = " ".join(str(text or "").split())
    if not clean:
        return ""
    if len(clean) <= max_chars:
        return clean
    # разбиваем на предложения (учитываем русскую и английскую пунктуацию)
    parts = re.split(r"(?<=[.!?…])\s+(?=[A-ZА-ЯЁ0-9«\"(])", clean)
    sents = [p.strip() for p in parts if len(p.strip()) >= 20]
    if len(sents) <= max_sentences:
        return clean[:max_chars]
    stop = set("""и в во не что он на я с со как а то все она так его но да ты к у же вы за бы по
только ее мне было вот от меня еще нет о из ему теперь когда даже ну вдруг ли если уже или ни
быть был него до вас нибудь опять уж вам ведь там потом себя ничего ей может они тут где есть
надо ней для мы тебя их чем была сам чтоб без будто чего раз тоже себе под будет ж тогда кто
этот того потому этого какой совсем ним здесь этом один почти мой тем чтобы нее сейчас были
куда зачем всех никогда можно при наконец два об другой хоть после над больше тот через эти
нас про всего них какая много разве три эту моя впрочем хорошо свою этой перед иногда лучше
чуть том нельзя такой им более всегда конечно всю между the a an and or but if then of to in
on at for with from by is are was were be been being this that these those it its as not
""".split())
    words = re.findall(r"[A-Za-zА-Яа-яЁё0-9-]{4,}", clean.lower())
    freq = Counter(w for w in words if w not in stop)
    if not freq:
        return " ".join(sents[:max_sentences])[:max_chars]
    max_f = max(freq.values())
    scored = []
    for idx, s in enumerate(sents):
        sw = re.findall(r"[A-Za-zА-Яа-яЁё0-9-]{4,}", s.lower())
        score = sum(freq.get(w, 0) / max_f for w in sw if w not in stop) / (len(sw) ** 0.5 + 1)
        scored.append((score, idx, s))
    top = sorted(scored, key=lambda x: x[0], reverse=True)[:max_sentences]
    chosen = [s for _, _, s in sorted(top, key=lambda x: x[1])]
    out = ""
    for s in chosen:
        if len(out) + len(s) + 1 > max_chars:
            break
        out += (" " if out else "") + s
    return out or clean[:max_chars]


def _youtube_action(args: dict) -> dict:
    raw = args.get("url") or args.get("video") or args.get("id") or args.get("link")
    vid = youtube_video_id(raw)
    lang = clean_text(args.get("lang") or args.get("language") or "ru", 16)
    timeout = _as_int(args.get("timeout") or 20, 20, 1, 60)
    max_chars = _as_int(args.get("max_chars") or 8000, 8000, 500, 40000)
    errors = []
    segs: list[dict] = []
    tracks: list[dict] = []
    chosen = None
    meta: dict = {}

    # 1) yt-dlp
    segs_try, meta_try, err = _yt_dlp_transcript(vid, lang)
    if segs_try:
        segs = segs_try
        meta = meta_try or {}
    elif err:
        errors.append("yt-dlp: " + err)

    # 2) страница YouTube -> captionTracks
    if not segs:
        try:
            page_url = f"https://www.youtube.com/watch?v={vid}&hl={lang}&persist_hl=1"
            r = http_request(page_url, headers={**_UA_HEADERS, "Cookie": "CONSENT=YES+cb; SOCS=CAI"},
                             timeout=timeout)
            html = r["text"]
            if "captionTracks" in html:
                tracks = _yt_caption_tracks(html)
                chosen = _pick_track(tracks, lang)
                if chosen:
                    segs = _fetch_captions_from_track(chosen, timeout=timeout)
            if not segs:
                # метаданные из HTML
                tm = re.search(r'"title":\s*"([^"]+)"', html)
                if tm:
                    try:
                        meta["title"] = json.loads('"' + tm.group(1) + '"')
                    except Exception:
                        meta["title"] = tm.group(1)
                if not tracks and "captionTracks" not in html:
                    errors.append("на странице YouTube не найдены субтитры")
        except CommToolError as e:
            errors.append(str(e))

    # 3) прямой timedtext fallback
    if not segs:
        for code in (lang, "ru", "en"):
            try:
                u = (f"https://www.youtube.com/api/timedtext?v={vid}&lang={urllib.parse.quote(code)}"
                     f"&fmt=json3")
                r = http_request(u, headers=_UA_HEADERS, timeout=min(12, timeout))
                if r["text"].strip():
                    try:
                        segs = _parse_json3(json.loads(r["text"]))
                    except Exception:
                        segs = _parse_timedtext_xml(r["text"])
                if segs:
                    break
            except Exception:
                continue

    if not meta.get("title"):
        meta.update({k: v for k, v in _yt_oembed(vid, timeout=min(8, timeout)).items() if v})

    if not segs:
        raise CommToolError(
            "не удалось получить субтитры YouTube для " + vid + ": "
            + ("; ".join(errors[:3]) if errors else "субтитры отсутствуют или YouTube недоступен")
            + ". Можно установить yt-dlp (pip install yt-dlp) или указать другой язык lang=en"
        )

    full_text = " ".join(s["text"] for s in segs)
    # склеиваем сегменты в абзацы по ~400 символов
    paragraphs = []
    cur = ""
    for s in segs:
        t = s["text"].strip()
        if not t:
            continue
        if len(cur) + len(t) > 400 and cur:
            paragraphs.append(cur)
            cur = t
        else:
            cur = (cur + " " + t).strip()
    if cur:
        paragraphs.append(cur)
    transcript = "\n".join(paragraphs)
    summary_chars = _as_int(args.get("summary_chars") or 1200, 1200, 200, 6000)
    summary_sents = _as_int(args.get("summary_sentences") or 7, 7, 1, 20)
    summary = summarize_text(full_text, summary_sents, summary_chars)
    out = {
        "ok": True, "action": "youtube", "video_id": vid,
        "url": f"https://www.youtube.com/watch?v={vid}",
        "title": meta.get("title"), "author": meta.get("author"),
        "language": (chosen or {}).get("language_code") or lang,
        "auto_generated": bool((chosen or {}).get("is_auto")) if chosen else None,
        "available_languages": sorted({t.get("language_code") for t in tracks if t.get("language_code")}) or None,
        "segments": len(segs),
        "summary": summary,
        "transcript": _trim(transcript, max_chars),
        "transcript_chars": len(transcript),
        "transcript_truncated": len(transcript) > max_chars,
    }
    save_to = args.get("save_to") or args.get("output")
    if save_to not in (None, ""):
        path = _resolve_path(str(save_to), default_dir=_workspace_dir())
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(f"# {meta.get('title') or vid}\n\n")
            f.write(f"Источник: https://www.youtube.com/watch?v={vid}\n\n")
            f.write("## Конспект\n\n" + summary + "\n\n## Транскрипт\n\n" + transcript + "\n")
        out["saved_to"] = path
    return out


# ------------------------------------------------------------------ диспетчер
def tool_web(args: dict) -> dict:
    raw_action = str(args.get("action") or "search").strip().lower()
    aliases = {
        "search": "search", "find": "search", "google": "search", "поиск": "search", "найти": "search",
        "page": "page", "fetch": "page", "open": "page", "read": "page", "parse": "page",
        "extract": "page", "get": "page", "url": "page", "страница": "page", "парсить": "page",
        "youtube": "youtube", "yt": "youtube", "transcript": "youtube", "subtitles": "youtube",
        "video": "youtube", "конспект": "youtube", "ютуб": "youtube", "субтитры": "youtube",
        "summarize": "summarize", "summary": "summarize", "конспектировать": "summarize",
    }
    action = aliases.get(raw_action, raw_action)
    if action == "search":
        return _search_action(args)
    if action == "page":
        return _page_action(args)
    if action == "youtube":
        return _youtube_action(args)
    if action == "summarize":
        text = str(args.get("text") or args.get("content") or "").strip()
        if not text:
            raise CommToolError("укажите текст для конспекта (text)")
        summary_chars = _as_int(args.get("max_chars") or 1200, 1200, 200, 6000)
        sents = _as_int(args.get("max_sentences") or 7, 7, 1, 20)
        return {"ok": True, "action": "summarize", "summary": summarize_text(text, sents, summary_chars),
                "chars": len(text)}
    raise CommToolError(
        "неизвестное действие web: " + raw_action
        + " (search, page, youtube, summarize)"
    )
