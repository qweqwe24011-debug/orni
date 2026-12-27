"""40. Перевод текста, документов и голоса (аудио → текст → перевод → озвучка).

Основной движок — локальная модель (Ollama или настроенный API) через
llm_generate; запасные — argos-translate (если установлен) и MyMemory для
коротких фраз. Документы читаются/создаются через инструмент document.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time

from ._common import (
    ExtraToolError, atomic_write, clean_text, http_json, llm_generate,
    redact_all, strip_html,
)
from system_tools import _as_int, _resolve_path, _trim, _truthy, _workspace_dir

_LANGS: dict[str, str] = {
    "ru": "русский", "en": "английский", "de": "немецкий", "fr": "французский",
    "es": "испанский", "it": "итальянский", "pt": "португальский",
    "pl": "польский", "uk": "украинский", "be": "белорусский",
    "tr": "турецкий", "zh": "китайский", "ja": "японский", "ko": "корейский",
    "ar": "арабский", "he": "иврит", "hi": "хинди", "nl": "нидерландский",
    "sv": "шведский", "cs": "чешский", "ro": "румынский", "hu": "венгерский",
    "fi": "финский", "bg": "болгарский", "sr": "сербский", "kk": "казахский",
    "uz": "узбекский", "ka": "грузинский", "hy": "армянский", "az": "азербайджанский",
    "el": "греческий", "vi": "вьетнамский", "th": "тайский", "id": "индонезийский",
}
_ALIASES: dict[str, str] = {
    "russian": "ru", "русский": "ru", "рус": "ru", "английский": "en", "english": "en",
    "англ": "en", "немецкий": "de", "german": "de", "французский": "fr",
    "french": "fr", "испанский": "es", "spanish": "es", "итальянский": "it",
    "italian": "it", "португальский": "pt", "portuguese": "pt", "польский": "pl",
    "polish": "pl", "украинский": "uk", "ukrainian": "uk", "турецкий": "tr",
    "turkish": "tr", "китайский": "zh", "chinese": "zh", "японский": "ja",
    "japanese": "ja", "корейский": "ko", "korean": "ko", "арабский": "ar",
    "arabic": "ar", "иврит": "he", "hebrew": "he", "нидерландский": "nl",
    "dutch": "nl", "чешский": "cs", "czech": "cs", "румынский": "ro",
    "romanian": "ro", "венгерский": "hu", "hungarian": "hu", "финский": "fi",
    "finnish": "fi", "болгарский": "bg", "bulgarian": "bg", "греческий": "el",
    "greek": "el", "вьетнамский": "vi", "vietnamese": "vi", "хинди": "hi",
    "hindi": "hi",
}
_DOC_CREATE_EXT = {"pdf", "docx", "odt", "rtf", "xlsx", "ods"}


def norm_lang(raw) -> str:
    s = clean_text(raw, 60).lower().strip()
    if not s:
        return ""
    s = s.split("-")[0].split("_")[0]
    if s in _LANGS:
        return s
    if s in _ALIASES:
        return _ALIASES[s]
    # поиск по русскому/английскому названию
    low = clean_text(raw, 60).lower()
    if low in _ALIASES:
        return _ALIASES[low]
    for code, name in _LANGS.items():
        if low in (name, name.lower()):
            return code
    raise ExtraToolError(
        "неизвестный язык: " + str(raw) + "; коды: " + ", ".join(sorted(_LANGS))
    )


def detect_language(text: str) -> tuple[str, float]:
    t = str(text or "")
    cyr = len(re.findall(r"[А-Яа-яЁё]", t))
    lat = len(re.findall(r"[A-Za-z]", t))
    cjk = len(re.findall(r"[\u4e00-\u9fff]", t))
    kana = len(re.findall(r"[\u3040-\u30ff]", t))
    hangul = len(re.findall(r"[\uac00-\ud7af]", t))
    arab = len(re.findall(r"[\u0600-\u06ff]", t))
    hebr = len(re.findall(r"[\u0590-\u05ff]", t))
    total = cyr + lat + cjk + kana + hangul + arab + hebr
    if total == 0:
        return "", 0.0
    if kana >= 2:
        return "ja", round((kana + cjk) / total, 2)
    if cjk > 0 and cjk >= lat:
        return "zh", round(cjk / total, 2)
    if hangul >= 2:
        return "ko", round(hangul / total, 2)
    if arab >= 2:
        return "ar", round(arab / total, 2)
    if hebr >= 2:
        return "he", round(hebr / total, 2)
    if cyr > 0 and cyr >= lat:
        # украинские/белорусские буквы — простая эвристика
        if "ї" in t.lower() or "є" in t.lower() or "ґ" in t.lower():
            return "uk", round(cyr / total, 2)
        if "ў" in t.lower() or "і" in t.lower() and "ы" not in t.lower():
            return "be", round(cyr / total, 2)
        return "ru", round(cyr / total, 2)
    return "en", round(lat / total, 2)


def _strip_fences(text: str) -> str:
    s = str(text or "").strip()
    m = re.match(r"^```[a-zA-Z0-9_-]*\s*\n(.*?)\n```\s*$", s, re.S)
    if m:
        return m.group(1).strip()
    return s.strip()


def _argos_bin() -> str | None:
    for name in ("argos-translate", "argos-translate-cli"):
        p = shutil.which(name)
        if p:
            return p
    return None


def _mymemory(text: str, to_code: str, from_code: str, timeout: float = 20) -> str:
    if len(text) > 450:
        raise ExtraToolError("MyMemory принимает только короткий текст (до 450 символов)")
    data, _ = http_json(
        "https://api.mymemory.translated.net/get",
        params={"q": text, "langpair": f"{from_code}|{to_code}"},
        timeout=timeout,
    )
    try:
        out = ((data or {}).get("responseData") or {}).get("translatedText")
    except Exception:
        out = None
    if not isinstance(out, str) or not out.strip():
        raise ExtraToolError("MyMemory вернул пустой перевод")
    return out.strip()


def _translate_chunk(text: str, to_code: str, from_code: str, engine: str) -> dict:
    text = str(text or "").strip()
    if not text:
        return {"text": "", "engine": engine, "model": ""}
    to_name = _LANGS.get(to_code, to_code)
    from_name = _LANGS.get(from_code, from_code) if from_code else "определи язык автоматически"
    errors: list[str] = []
    order = {
        "llm": ["llm"], "argos": ["argos"], "mymemory": ["mymemory"],
    }.get(engine, ["llm", "argos", "mymemory"])
    for eng in order:
        try:
            if eng == "llm":
                system = (
                    "Ты профессиональный переводчик. Переводи точно, естественно и без "
                    "пояснений. Сохраняй формат, абзацы, списки, markdown и имена собственные. "
                    "В ответе верни ТОЛЬКО перевод."
                )
                prompt = (
                    f"Переведи текст с языка: {from_name} на язык: {to_name} ({to_code}).\n"
                    f"Если исходный язык определён неверно — ориентируйся на смысл.\n\n"
                    f"Текст:\n{text}"
                )
                max_tok = max(300, min(4000, len(text) * 2 + 200))
                res = llm_generate(prompt, system=system, timeout=180, temperature=0.1,
                                   max_tokens=max_tok)
                out = _strip_fences(res.get("text"))
                if out:
                    return {"text": out, "engine": "llm", "model": res.get("model") or ""}
                errors.append("llm: пустой ответ")
            elif eng == "argos":
                ab = _argos_bin()
                if not ab:
                    errors.append("argos: не установлен")
                    continue
                args = [ab, "--from-lang", from_code or "auto", "--to-lang", to_code, text]
                try:
                    r = subprocess.run(
                        args, input=text if from_code and from_code != "auto" else None,
                        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                        text=True, errors="replace", timeout=120,
                    )
                except Exception as e:
                    r = None
                    errors.append(f"argos: {e}")
                if r is not None and r.returncode == 0 and (r.stdout or "").strip():
                    return {"text": r.stdout.strip(), "engine": "argos", "model": "argos-translate"}
                if r is not None:
                    errors.append("argos: " + redact_all((r.stderr or "").strip())[:160])
            elif eng == "mymemory":
                if not from_code:
                    from_code = detect_language(text)[0] or "en"
                if from_code == to_code:
                    return {"text": text, "engine": "none", "model": ""}
                out = _mymemory(text, to_code, from_code)
                return {"text": out, "engine": "mymemory", "model": "mymemory"}
        except Exception as e:
            errors.append(f"{eng}: {redact_all(str(e))[:200]}")
    raise ExtraToolError("не удалось перевести текст: " + "; ".join(errors[:4]))


def translate_text(text: str, to_code: str, from_code: str = "", engine: str = "auto") -> dict:
    text = str(text or "")
    if not text.strip():
        raise ExtraToolError("пустой текст для перевода")
    if len(text) > 30000:
        raise ExtraToolError("текст длиннее 30000 символов — разбейте на части или переведите файл")
    to_code = norm_lang(to_code)
    if not to_code:
        raise ExtraToolError("укажите язык перевода (to), например ru или en")
    src = norm_lang(from_code) if from_code else ""
    detected = ""
    if not src:
        detected, _conf = detect_language(text)
        src = detected or "en"
    if src == to_code:
        return {"text": text, "from": src, "to": to_code, "engine": "none",
                "model": "", "detected": False}
    if len(text) <= 6000:
        res = _translate_chunk(text, to_code, src, engine)
        res.update({"from": src, "to": to_code, "detected": not bool(from_code)})
        return res
    # длинный текст — по абзацам
    paras = re.split(r"(\n\s*\n)", text)
    chunks: list[str] = []
    cur = ""
    for p in paras:
        if len(cur) + len(p) > 6000 and cur:
            chunks.append(cur)
            cur = p
        else:
            cur += p
    if cur.strip():
        chunks.append(cur)
    if len(chunks) > 60:
        raise ExtraToolError("слишком большой текст для перевода (более 60 фрагментов)")
    translated = []
    engines = []
    model = ""
    for ch in chunks:
        if not ch.strip():
            translated.append(ch)
            continue
        r = _translate_chunk(ch, to_code, src, engine)
        translated.append(r["text"])
        engines.append(r["engine"])
        model = model or r.get("model") or ""
    return {
        "text": "".join(translated), "from": src, "to": to_code,
        "engine": engines[0] if engines else "none", "model": model,
        "detected": not bool(from_code), "chunks": len(engines),
    }


def _extract_document(real: str) -> str:
    ext = os.path.splitext(real)[1].lower()
    if ext in (".txt", ".md", ".markdown", ".rst", ".log", ".json", ".yaml", ".yml", ".ini", ".toml"):
        with open(real, encoding="utf-8", errors="replace") as f:
            return f.read()
    if ext in (".html", ".htm", ".xml"):
        with open(real, encoding="utf-8", errors="replace") as f:
            return strip_html(f.read())
    try:
        import assistant_tools as at  # ленивый импорт, чтобы избежать цикла
        res = at._doc_extract(real)
        text = res.get("text") if isinstance(res, dict) else ""
        if isinstance(text, str) and text.strip():
            return text
    except Exception:
        pass
    if ext in (".csv", ".tsv"):
        with open(real, encoding="utf-8", errors="replace") as f:
            return f.read()
    raise ExtraToolError(f"не удалось извлечь текст из файла {os.path.basename(real)} ({ext or 'без расширения'})")


def _write_translated_document(out_real: str, translated: str) -> None:
    ext = os.path.splitext(out_real)[1].lower().lstrip(".")
    parent = os.path.dirname(out_real) or "."
    os.makedirs(parent, exist_ok=True)
    if ext in _DOC_CREATE_EXT:
        import assistant_tools as at
        at._write_created_document(out_real, translated, fmt=ext)
        return
    try:
        os.chmod(out_real, 0o600)
    except Exception:
        pass
    atomic_write(out_real, translated + ("" if translated.endswith("\n") else "\n"), 0o600)


def tool_translate(args: dict | None = None) -> dict:
    args = args if isinstance(args, dict) else {}
    action = str(args.get("action") or "text").strip().lower()

    if action in ("status", "info"):
        ab = _argos_bin()
        return {
            "ok": True, "action": "status",
            "engines": ["llm", "argos" if ab else None, "mymemory"],
            "argos": ab or "",
            "languages": [{"code": k, "name": v} for k, v in sorted(_LANGS.items())],
            "capabilities": ["text", "document", "audio", "detect"],
        }
    if action in ("languages", "langs"):
        return {
            "ok": True, "action": "languages",
            "languages": [{"code": k, "name": v} for k, v in sorted(_LANGS.items())],
        }
    if action in ("detect", "language"):
        text = clean_text(args.get("text") or args.get("query"), 30000)
        if not text and (args.get("path") or args.get("file")):
            real = _resolve_path(str(args.get("path") or args.get("file")))
            text = _extract_document(real)
        if not text:
            raise ExtraToolError("укажите текст (text) или файл (path)")
        code, conf = detect_language(text)
        name = _LANGS.get(code, code or "неизвестно")
        # уточним через модель, если уверенность низкая? не нужно для простой эвристики
        return {"ok": True, "action": "detect", "language": code, "name": name,
                "confidence": conf, "chars": len(text)}
    if action in ("text", "translate", "string"):
        text = args.get("text")
        if text is None:
            text = args.get("query")
        if text is None:
            raise ExtraToolError("укажите текст для перевода (text)")
        to_raw = args.get("to") or args.get("target") or args.get("language") or args.get("lang")
        from_raw = args.get("from") or args.get("source") or ""
        engine = str(args.get("engine") or "auto").strip().lower()
        if engine not in ("auto", "llm", "argos", "mymemory"):
            raise ExtraToolError(f"неизвестный движок перевода: {engine} (auto, llm, argos, mymemory)")
        res = translate_text(str(text), to_raw, from_raw, engine)
        out = {
            "ok": True, "action": "text", "text": res["text"],
            "from": res["from"], "to": res["to"],
            "from_name": _LANGS.get(res["from"], res["from"]),
            "to_name": _LANGS.get(res["to"], res["to"]),
            "engine": res["engine"], "model": res.get("model") or "",
            "detected": res.get("detected", False),
            "source_chars": len(str(text)), "chars": len(res["text"]),
        }
        return out
    if action in ("document", "file", "doc"):
        raw = args.get("path") or args.get("file")
        if raw in (None, ""):
            raise ExtraToolError("укажите путь к документу (path)")
        real = _resolve_path(str(raw))
        if not os.path.isfile(real):
            raise ExtraToolError(f"файл не найден: {real}")
        to_raw = args.get("to") or args.get("target") or args.get("language") or args.get("lang")
        from_raw = args.get("from") or args.get("source") or ""
        engine = str(args.get("engine") or "auto").strip().lower()
        src_text = _extract_document(real)
        if not src_text.strip():
            raise ExtraToolError("в документе не найден текст")
        if len(src_text) > 250000:
            raise ExtraToolError("документ слишком большой для перевода (более 250 000 символов)")
        res = translate_text(src_text, to_raw, from_raw, engine)
        out_raw = args.get("output_path") or args.get("output") or args.get("save_to")
        base = os.path.splitext(os.path.basename(real))[0]
        ext = os.path.splitext(real)[1]
        if out_raw not in (None, ""):
            out_real = _resolve_path(str(out_raw), default_dir=_workspace_dir())
            if os.path.isdir(out_real):
                out_real = os.path.join(out_real, f"{base}.{res['to']}{ext}")
        else:
            out_real = os.path.join(os.path.dirname(real), f"{base}.{res['to']}{ext}")
        _write_translated_document(out_real, res["text"])
        return {
            "ok": True, "action": "document", "path": real, "output": out_real,
            "from": res["from"], "to": res["to"],
            "from_name": _LANGS.get(res["from"], res["from"]),
            "to_name": _LANGS.get(res["to"], res["to"]),
            "engine": res["engine"], "model": res.get("model") or "",
            "source_chars": len(src_text), "chars": len(res["text"]),
            "chunks": res.get("chunks", 1),
        }
    if action in ("audio", "voice", "speech"):
        raw = args.get("path") or args.get("file") or args.get("audio")
        if raw in (None, ""):
            raise ExtraToolError("укажите путь к аудиофайлу (path)")
        real = _resolve_path(str(raw))
        if not os.path.isfile(real):
            raise ExtraToolError(f"файл не найден: {real}")
        from . import transcribe_tool
        tr = transcribe_tool.transcribe_file(real)
        transcript = tr["text"]
        if not transcript.strip():
            raise ExtraToolError("не удалось распознать речь в аудио")
        to_raw = args.get("to") or args.get("target") or args.get("language") or args.get("lang")
        from_raw = args.get("from") or args.get("source") or ""
        engine = str(args.get("engine") or "auto").strip().lower()
        res = translate_text(transcript, to_raw, from_raw, engine)
        out = {
            "ok": True, "action": "audio", "path": real,
            "transcript": transcript, "text": res["text"],
            "from": res["from"], "to": res["to"],
            "from_name": _LANGS.get(res["from"], res["from"]),
            "to_name": _LANGS.get(res["to"], res["to"]),
            "engine": res["engine"], "model": res.get("model") or "",
            "stt_model": tr.get("model") or "",
        }
        out_audio = args.get("output_audio") or args.get("audio_out")
        play = _truthy(args.get("play"), False)
        if out_audio not in (None, "") or play:
            from . import voice_tool
            if out_audio not in (None, ""):
                sp = voice_tool.synthesize_file(res["text"], str(out_audio))
                out["audio_path"] = sp["path"]
                out["audio_bytes"] = sp["bytes"]
                if play:
                    pl = voice_tool.play_wav(sp["path"])
                    out.update(pl)
            else:
                sp = voice_tool.speak_text(res["text"], play=True)
                out["audio_path"] = sp["path"]
                out["audio_bytes"] = sp["bytes"]
                out["played"] = sp.get("played", False)
        return out
    raise ExtraToolError(
        f"неизвестное действие translate: {action} (status, languages, detect, text, document, audio)"
    )
