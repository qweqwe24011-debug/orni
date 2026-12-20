#!/usr/bin/env python3
"""Бэкенд голосового ассистента.

Цепочка: микрофон -> VAD/запись -> Handy CLI (GigaAM v3) -> Ollama (ornith-1.5:9b).

Активация:
* голосом — постоянно слушаем микрофон; услышав в начале фразы слово «орнит»
  (или «орнит, <вопрос>»), отправляем вопрос модели;
* кнопкой — круг в интерфейсе, правый Ctrl или Esc.
"""
from __future__ import annotations

import array
import collections
import copy
import json
import math
import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import assistant_tools
import web_tool
from chat_store import ChatStore, new_chat as new_blank_chat

OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")
MODEL = os.environ.get("OLLAMA_MODEL", "ornith-1.5:9b")
NUM_CTX = int(os.environ.get("VOICE_ASSISTANT_NUM_CTX", "16384"))
PORT = int(os.environ.get("VOICE_ASSISTANT_PORT", "8765"))
THINK = os.environ.get("VOICE_ASSISTANT_THINK", "1").lower() in ("1", "true", "yes", "on")
# ---------------------------------------------------------- веб-поиск (MCP)
WEB_ENABLED_DEFAULT = os.environ.get("VOICE_ASSISTANT_WEB", "0").lower() in ("1", "true", "yes", "on")
WEB_SEARCH_COUNT = max(1, min(int(os.environ.get("VOICE_ASSISTANT_WEB_COUNT", "5")), 10))
WEB_EXTRACT_COUNT = max(0, min(int(os.environ.get("VOICE_ASSISTANT_WEB_EXTRACT", "0")), 3))
WEB_SEARCH_TIMEOUT = float(os.environ.get("VOICE_ASSISTANT_WEB_TIMEOUT", "25"))
WEB_EXTRACT_TIMEOUT = float(os.environ.get("VOICE_ASSISTANT_WEB_EXTRACT_TIMEOUT", "30"))
WEB_CONTEXT_CHARS = max(800, int(os.environ.get("VOICE_ASSISTANT_WEB_CONTEXT_CHARS", "3600")))
WEB_SEARCH_SCHEMA = {
    "type": "function",
    "function": {
        "name": "web_search",
        "description": (
            "Найти актуальную информацию в интернете: новости, свежие события, цены, версии "
            "продуктов, факты, в которых не уверен. Вызывай сам, когда без интернета ответ "
            "может быть устаревшим; для общих знаний и вычислений поиск не нужен. Возвращает "
            "фрагменты найденных страниц. Не перечисляй источники и URL в ответе."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Поисковый запрос (кратко и по существу).",
                },
            },
            "required": ["query"],
        },
    },
}
SYSTEM_PROMPT = os.environ.get(
    "VOICE_ASSISTANT_SYSTEM",
    "Ты голосовой ассистент Орнит. Отвечай кратко и по делу на русском языке, если пользователь "
    "не попросит иначе. Не пересказывай инструкции и не рассуждай о том, какие инструменты у тебя "
    "есть: нужен инструмент — сразу вызывай его, не нужен — сразу отвечай.",
)
TRANSCRIPTION_TIMEOUT = float(os.environ.get("VOICE_ASSISTANT_TRANSCRIPTION_TIMEOUT", "20"))
MAX_TOOL_ROUNDS = max(0, min(int(os.environ.get("VOICE_ASSISTANT_MAX_TOOL_ROUNDS", "8")), 20))
TOOL_DEBUG = os.environ.get("VOICE_ASSISTANT_DEBUG_TOOLS", "0").lower() in ("1", "true", "yes", "on")

HANDY_BIN = shutil.which("handy") or os.path.expanduser("~/.local/bin/handy")
STT_MODEL = os.environ.get(
    "VOICE_ASSISTANT_STT_MODEL",
    "handy-computer/gigaam-v3-e2e-rnnt-gguf/gigaam-v3-e2e-rnnt-Q8_0.gguf",
)
WAKE_WORD = os.environ.get("VOICE_ASSISTANT_WAKE_WORD", "орнит").strip().lower()
WAKE_VARIANTS = {
    "орнит", "орнид", "арнит", "арнид", "орнет", "орнэт", "орни", "оринт", "орныт", "орнат",
    "ардит", "ордит", "арвит", "орвит", "арлит", "орлит", "онрит", "ornit", "hornit",
}

# ------------------------------------------------------------ озвучка (Piper)
PIPER_BIN = os.environ.get(
    "VOICE_ASSISTANT_PIPER",
    shutil.which("piper") or os.path.expanduser("~/.local/bin/piper"),
)
TTS_MODEL = os.environ.get(
    "VOICE_ASSISTANT_TTS_MODEL",
    os.path.expanduser("~/.local/share/piper-voices/ru_RU-irina-medium.onnx"),
)
TTS_LENGTH_SCALE = os.environ.get("VOICE_ASSISTANT_TTS_LENGTH_SCALE", "1.0")
TTS_ENABLED_DEFAULT = os.environ.get("VOICE_ASSISTANT_TTS", "1").lower() in ("1", "true", "yes", "on")


def _read_tts_sample_rate() -> int:
    try:
        with open(TTS_MODEL + ".json", encoding="utf-8") as f:
            return int((json.load(f).get("audio") or {}).get("sample_rate") or 22050)
    except Exception:
        return 22050


TTS_SAMPLE_RATE = _read_tts_sample_rate()
SETTINGS_FILE = os.environ.get(
    "VOICE_ASSISTANT_SETTINGS",
    os.path.expanduser("~/.config/voice-assistant/settings.json"),
)


def _load_bool_setting(key: str, default: bool) -> bool:
    try:
        with open(SETTINGS_FILE, encoding="utf-8") as f:
            v = json.load(f).get(key)
        if isinstance(v, bool):
            return v
    except Exception:
        pass
    return default


def _save_setting(key: str, value):
    try:
        os.makedirs(os.path.dirname(SETTINGS_FILE), exist_ok=True)
        data = {}
        try:
            with open(SETTINGS_FILE, encoding="utf-8") as f:
                loaded = json.load(f)
            if isinstance(loaded, dict):
                data = loaded
        except Exception:
            pass
        data[key] = value
        tmp = SETTINGS_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, SETTINGS_FILE)
    except Exception:
        pass


def _load_tts_enabled() -> bool:
    return _load_bool_setting("tts_enabled", TTS_ENABLED_DEFAULT)


def _save_tts_enabled(enabled: bool):
    _save_setting("tts_enabled", bool(enabled))


def _load_web_enabled() -> bool:
    return _load_bool_setting("web_enabled", WEB_ENABLED_DEFAULT)


def _save_web_enabled(enabled: bool):
    _save_setting("web_enabled", bool(enabled))

# ------------------------------------------------------------ аудио/VAD
SAMPLE_RATE = 16000
FRAME_MS = 30
FRAME_BYTES = SAMPLE_RATE * 2 * FRAME_MS // 1000  # 960 байт = 30 мс s16le моно
SILENCE_SEC = float(os.environ.get("VOICE_ASSISTANT_VAD_SILENCE", "2.0"))
SILENCE_FRAMES = max(1, int(round(SILENCE_SEC * 1000 / FRAME_MS)))
# Короткая пауза только для короткой фразы-активатора «Орнит»: интерфейс
# переключается в «Слушаю вопрос…» быстро, не дожидаясь 2 секунд.
WAKE_WORD_SILENCE_SEC = float(os.environ.get("VOICE_ASSISTANT_WAKE_WORD_SILENCE", "0.65"))
WAKE_WORD_SILENCE_FRAMES = max(1, int(round(WAKE_WORD_SILENCE_SEC * 1000 / FRAME_MS)))
SHORT_SPEECH_FRAMES = max(1, int(round(0.8 * 1000 / FRAME_MS)))
# Столько кадров подряд громче порога продолжения считаем возобновлением речи;
# одиночные щелчки/всплески фонового шума не сбрасывают отсчёт тишины.
SPEECH_CONFIRM_FRAMES = 3
SPEECH_CONTINUE_FRAMES = 4
WAKE_TIMEOUT = float(os.environ.get("VOICE_ASSISTANT_WAKE_TIMEOUT", "10"))
DEBUG_AUDIO = os.environ.get("VOICE_ASSISTANT_DEBUG_AUDIO", "0").lower() in ("1", "true", "yes", "on")
WAKE_TIMEOUT_FRAMES = max(1, int(round(WAKE_TIMEOUT * 1000 / FRAME_MS)))
MAX_UTT_BYTES = SAMPLE_RATE * 2 * 60          # максимум 60 с на фразу
MAX_MANUAL_BYTES = SAMPLE_RATE * 2 * 60       # максимум 60 с ручной записи
MIN_UTT_BYTES = SAMPLE_RATE * 2 * 25 // 100   # 0.25 с
CALIBRATION_FRAMES = 24                       # ~0.7 с калибровки шума
CALIBRATION_SKIP = 8                          # первые 0.24 с отбрасываем (щелчок старта)


def _frame_rms(frame: bytes) -> float:
    samples = array.array("h")
    samples.frombytes(frame)
    if not samples:
        return 0.0
    total = 0
    for value in samples:
        total += value * value
    return math.sqrt(total / len(samples))


def transcribe_pcm(pcm: bytes) -> str:
    """Распознать PCM (16 кГц, моно, s16le) через Handy CLI + GigaAM v3."""
    if not (os.path.isfile(HANDY_BIN) and os.access(HANDY_BIN, os.X_OK)):
        raise RuntimeError("Handy не найден. Запустите install.sh из папки проекта.")
    tmp = tempfile.NamedTemporaryFile(prefix="voice_assistant_", suffix=".wav", delete=False)
    path = tmp.name
    tmp.close()
    try:
        with wave.open(path, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(SAMPLE_RATE)
            wf.writeframes(pcm)
        env = os.environ.copy()
        env["PATH"] = os.path.expanduser("~/.local/bin") + os.pathsep + env.get("PATH", "")
        proc = subprocess.run(
            [HANDY_BIN, "--transcribe-file", path, "--model", STT_MODEL, "--json"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=max(5.0, TRANSCRIPTION_TIMEOUT),
            env=env,
        )
        if proc.returncode != 0:
            lines = (proc.stderr or proc.stdout or "").strip().splitlines()
            tail = lines[-1][:200] if lines else f"код {proc.returncode}"
            raise RuntimeError(tail)
        for line in reversed((proc.stdout or "").strip().splitlines()):
            line = line.strip()
            if line.startswith("{"):
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    continue
                return (obj.get("text") or "").strip()
        return ""
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


def _levenshtein(a: str, b: str) -> int:
    if a == b:
        return 0
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def _is_wake_word(token: str) -> bool:
    t = token.lower().replace("ё", "е")
    if t in WAKE_VARIANTS or t == WAKE_WORD:
        return True
    if len(t) >= 4 and WAKE_WORD.startswith(t):
        return True
    if _levenshtein(t, WAKE_WORD) <= 1:
        return True
    # GigaAM на слове «Орнит» иногда выдаёт близкие формы вроде «Ардит»,
    # «Арвит», «Арлит»: сравниваем «скелет» из согласных.
    if 4 <= len(t) <= 6 and t[0] in "аоеэи":
        vowels = "аеёиоуыэюя"
        cons = [c for c in t if c not in vowels]
        if (
            len(cons) == 3
            and cons[0] in "рл"
            and cons[2] in "тд"
            and cons[1] in "ндтвлр"
        ):
            return True
    return False


def extract_wake_command(text: str) -> str | None:
    """Вернуть текст после слова-активатора или None, если активатора нет.

    «Орнит» -> "" (ждём вопрос), «Орнит, расскажи о Волге» -> «расскажи о Волге».
    """
    if not text:
        return None
    m = re.search(r"[A-Za-zА-Яа-яЁё]+", text)
    if not m or not _is_wake_word(m.group(0)):
        return None
    rest = text[m.end():]
    rest = rest.lstrip(" \t\n\r,.:;!—–-«»\"'()")
    return rest.strip()


# --------------------------------------------------- разбиение текста на фразы
_ABBREV = {
    "т.е", "т.д", "т.п", "т.к", "напр", "см", "ср", "г", "гг", "в", "вв", "ул", "д", "кв",
    "руб", "тыс", "млн", "млрд", "проф", "акад", "им", "др", "пр", "рис", "стр", "мин", "сек",
    "mr", "mrs", "ms", "dr", "etc", "e.g", "i.e", "vs",
}
_SENT_CLOSERS = "\"»)]'*_”’"


def _find_sentence_boundary(buf: str, final: bool) -> int | None:
    """Индекс конца очередной фразы в buf (или None, если фраза ещё не закончена)."""
    n = len(buf)
    i = 0
    while i < n:
        ch = buf[i]
        if ch == "\n":
            line = buf[:i].strip()
            if line and (len(line) >= 25 or line[-1] in ".!?…:;"):
                return i + 1
            i += 1
            continue
        if ch in ".!?…":
            j = i
            while j + 1 < n and buf[j + 1] in ".!?…":
                j += 1
            k = j + 1
            while k < n and buf[k] in _SENT_CLOSERS:
                k += 1
            if k >= n:
                break  # ждём пробел/продолжение или final
            if not buf[k].isspace():
                i = j + 1
                continue
            prefix = buf[:i].rstrip()
            m = re.search(r"([A-Za-zА-Яа-яЁё0-9.]+)$", prefix)
            word = m.group(1) if m else ""
            nxt_idx = k
            while nxt_idx < n and buf[nxt_idx].isspace():
                nxt_idx += 1
            nxt = buf[nxt_idx] if nxt_idx < n else ""
            skip = False
            if word.lower() in _ABBREV or word.lower().rstrip(".") in _ABBREV:
                skip = True
            elif len(word) == 1 and word.isalpha() and word.isupper():
                skip = True  # инициалы: «А. С. Пушкин»
            elif word.isdigit() and (nxt.islower() if nxt else False):
                skip = True  # «1. пункт списка»
            elif word.isdigit() and i <= 3 and nxt and nxt.isalpha():
                skip = True  # «1. Пункт списка» в начале строки
            if not skip:
                return k
            i = j + 1
            continue
        i += 1
    if final:
        return n if n > 0 else None
    # Нет знаков препинания слишком долго — режем по запятой/пробелу.
    if n >= 180:
        cut = max(buf.rfind(", ", 0, 180), buf.rfind(" ", 0, 180))
        if cut > 80:
            return cut + 1
    return None


def split_sentences(buffer: str, final: bool = False) -> tuple[list[str], str]:
    out: list[str] = []
    buf = buffer
    while buf:
        end = _find_sentence_boundary(buf, final)
        if end is None or end <= 0:
            break
        chunk = buf[:end].strip()
        buf = buf[end:].lstrip()
        if chunk:
            out.append(chunk)
        if final and end >= len(buffer) + 1:
            break
    return out, buf


def _plural_word(number: str, one: str, few: str, many: str) -> str:
    """Русская форма слова после числа: 1 процент, 2 процента, 5 процентов."""
    try:
        num = number.replace(",", ".")
        if "." in num:
            return few
        n = abs(int(num)) % 100
        if 11 <= n <= 14:
            return many
        n %= 10
        if n == 1:
            return one
        if 2 <= n <= 4:
            return few
    except Exception:
        pass
    return many


def _percent_word(number: str) -> str:
    return _plural_word(number, "процент", "процента", "процентов")


def _fix_unit_plurals(t: str) -> str:
    forms = (
        ("долларов США", "доллар США", "доллара США"),
        ("долларов", "доллар", "доллара"),
        ("рублей", "рубль", "рубля"),
        ("фунтов", "фунт", "фунта"),
        ("иен", "иена", "иены"),
        ("градусов Цельсия", "градус Цельсия", "градуса Цельсия"),
        ("градусов Фаренгейта", "градус Фаренгейта", "градуса Фаренгейта"),
        ("градусов", "градус", "градуса"),
        ("метров в секунду", "метр в секунду", "метра в секунду"),
        ("километров в час", "километр в час", "километра в час"),
    )
    for many, one, few in forms:
        t = re.sub(
            r"(\d+(?:[.,]\d+)?)\s+" + re.escape(many) + r"\b",
            lambda m, one=one, few=few, many=many: (
                f"{m.group(1)} {_plural_word(m.group(1), one, few, many)}"
            ),
            t,
        )
    return t


def clean_for_speech(text: str) -> str:
    """Подготовить текст ответа к озвучке: убрать разметку/эмодзи и заменить
    спецсимволы (математика, валюты, проценты, градусы и т.п.) русскими словами,
    чтобы Piper не читал «звёздочку», «косую черту» или «собаку»."""
    t = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    # код, ссылки, картинки, HTML
    t = re.sub(r"```.*?```", " ", t, flags=re.S)
    t = re.sub(r"`([^`]*)`", r"\1", t)
    t = re.sub(r"!\[([^\]]*)\]\([^)]*\)", r"\1", t)
    t = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", t)
    t = re.sub(r"</?[A-Za-z][^>]*>", " ", t)
    t = (
        t.replace("&nbsp;", " ").replace("&amp;", " и ")
        .replace("&lt;", " меньше ").replace("&gt;", " больше ")
        .replace("&quot;", " ")
    )
    t = re.sub(r"(?:https?://|ftp://|www\.)\S+", " ", t, flags=re.I)
    t = re.sub(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+\b", " ", t)
    # markdown-разметка строк
    t = re.sub(r"^\s{0,3}#{1,6}\s*", "", t, flags=re.M)
    t = re.sub(r"^\s{0,3}>\s?", "", t, flags=re.M)
    t = re.sub(r"^\s*\|?(?:\s*:?-{2,}:?\s*\|)+\s*:?-{0,}:?\s*$", " ", t, flags=re.M)
    t = re.sub(r"^\s*(?:[-*+•●▪◦]|\d+[.)])\s+", "", t, flags=re.M)
    t = re.sub(r"^\s*([-*_]\s*){3,}$", " ", t, flags=re.M)
    t = t.replace("|", " ")
    # пробелы и невидимые символы
    t = t.replace("\u00a0", " ").replace("\u202f", " ").replace("\u2009", " ")
    t = re.sub(r"[\u200b-\u200f\u202a-\u202e\u2060\ufeff]", "", t)
    # дроби и степени
    for a, b in (("½", " одна вторая "), ("¼", " одна четвёртая "), ("¾", " три четвёртых ")):
        t = t.replace(a, b)
    t = t.replace("²", " в квадрате ").replace("³", " в кубе ")
    # проценты
    t = re.sub(r"(\d+(?:[.,]\d+)?)\s*%", lambda m: f"{m.group(1)} {_percent_word(m.group(1))}", t)
    # диапазоны времени и чисел: 12:30–13:45, 100–200 -> от 100 до 200
    t = re.sub(
        r"(?<!\d)(\d{1,2}:\d{2})\s*[–—-]\s*(\d{1,2}:\d{2})(?!\d)",
        r"с \1 до \2", t,
    )
    t = re.sub(
        r"(?<![\d.,:])(\d+(?:[.,]\d+)?)\s*(?:–\s*|—(?=\d))(?=\d)(\d+(?:[.,]\d+)?)",
        r"от \1 до \2", t,
    )
    # единицы и валюты
    t = re.sub(r"°\s*[CС]", " градусов Цельсия ", t)
    t = re.sub(r"°\s*F", " градусов Фаренгейта ", t)
    t = t.replace("°", " градусов ")
    t = re.sub(r"\$\s*(\d+(?:[.,]\d+)?)", r"\1 долларов", t)
    t = re.sub(r"€\s*(\d+(?:[.,]\d+)?)", r"\1 евро", t)
    t = re.sub(r"₽\s*(\d+(?:[.,]\d+)?)", r"\1 рублей", t)
    t = re.sub(r"£\s*(\d+(?:[.,]\d+)?)", r"\1 фунтов", t)
    t = re.sub(r"¥\s*(\d+(?:[.,]\d+)?)", r"\1 иен", t)
    for sym, word in (
        ("$", " долларов "), ("€", " евро "), ("₽", " рублей "),
        ("£", " фунтов "), ("¥", " иен "),
    ):
        t = t.replace(sym, word)
    for code, word in (
        ("USD", " долларов США "), ("RUB", " рублей "), ("EUR", " евро "),
        ("GBP", " фунтов "), ("CNY", " юаней "),
    ):
        t = t.replace(code, word)
    t = re.sub(r"\bруб(?:\.|(?=\s|$|\d))", " рублей ", t)
    t = re.sub(r"\bт\.\s*е\.?", " то есть ", t, flags=re.I)
    t = re.sub(r"\bт\.\s*к\.?", " так как ", t, flags=re.I)
    t = re.sub(r"\bт\.\s*д\.?", " и так далее ", t, flags=re.I)
    t = re.sub(r"\bт\.\s*п\.?", " и тому подобное ", t, flags=re.I)
    t = re.sub(r"мм\s+рт\.?\s*ст\.?", " миллиметров ртутного столба ", t, flags=re.I)
    t = t.replace("№", " номер ")
    t = re.sub(r"#\s*(?=\d)", " номер ", t)
    t = t.replace("#", " ")
    t = t.replace("&", " и ").replace("@", " ")
    # единицы скорости/частоты
    t = re.sub(r"км\s*/\s*ч", " километров в час ", t, flags=re.I)
    t = re.sub(r"м\s*/\s*с", " метров в секунду ", t, flags=re.I)
    # математика
    t = re.sub(r"(?<=\d)\s*[×*·]\s*(?=\d)", " умножить на ", t)
    t = t.replace("×", " умножить на ").replace("·", " ")
    t = re.sub(r"(?<=\d)\s*[/÷]\s*(?=\d)", " разделить на ", t)
    t = t.replace("÷", " разделить на ")
    t = re.sub(r"(?<=\d)\s*\^\s*(?=\d)", " в степени ", t)
    t = re.sub(r"(?<=\d)\s*\+\s*(?=\d)", " плюс ", t)
    t = t.replace("+", " плюс ")
    t = re.sub(r"(?<=\d)\s*=\s*(?=\d)", " равно ", t)
    t = t.replace("=", " равно ")
    t = t.replace("−", " минус ")
    t = re.sub(r"(?<=\d)\s*[-–—]\s*(?=\d)", " минус ", t)
    t = re.sub(r"(?<![\w])-(?=\d)", " минус ", t)
    for sym, word in (
        ("±", " плюс-минус "), ("≈", " примерно "), ("≠", " не равно "),
        ("≤", " меньше или равно "), ("≥", " больше или равно "),
        ("√", " корень из "), ("∞", " бесконечность "), ("π", " пи "),
        ("→", " "), ("←", " "), ("↑", " "), ("↓", " "), ("↔", " "),
        ("⇒", " "), ("⇐", " "), ("⇔", " "),
    ):
        t = t.replace(sym, word)
    t = t.replace("~", " примерно ").replace("^", " ")
    t = re.sub(r"\s*<\s*", " меньше ", t).replace("<", " меньше ")
    t = re.sub(r"\s*>\s*", " больше ", t).replace(">", " больше ")
    t = t.replace("/", " ").replace("\\", " ")
    # оставшиеся тире — пауза
    t = re.sub(r"\s*[–—]\s*", ", ", t)
    # markdown-выделение и подчёркивания
    t = re.sub(r"(\*\*|__|~~|\*|_)", " ", t)
    # только буквы, цифры и безопасная пунктуация
    keep_punct = ".,!?;:…-()«»\"'"
    out = []
    for ch in t:
        if ch.isalnum() or ch.isspace():
            out.append(ch)
        elif ch in keep_punct:
            out.append(ch)
        else:
            out.append(" ")
    t = "".join(out)
    t = re.sub(r"\s+", " ", t)
    t = re.sub(r"\s+([.,!?;:…])", r"\1", t)
    t = re.sub(r",\s*,+", ",", t)
    t = re.sub(r",\s*([.!?;:…])", r"\1", t)
    t = _fix_unit_plurals(t)
    t = t.strip(" ,;:")
    if not any(ch.isalnum() for ch in t):
        return ""
    return t


class AnswerSpeaker:
    """Озвучка ответа по предложениям: Piper (потоковый PCM) → paplay."""

    def __init__(self, controller: "VoiceAssistantController"):
        self.controller = controller
        self.lock = threading.Lock()
        self._gen = 0
        self._buf = ""
        self._q: queue.Queue[tuple[str, int, str]] = queue.Queue()
        self._speaking = False
        self._closed = False
        self._warned = False
        self._piper = None
        self._player = None
        self._relay_thread: threading.Thread | None = None
        self._worker = threading.Thread(target=self._worker_loop, name="tts", daemon=True)
        self._worker.start()

    # ------------------------------------------------------------ внешнее API
    def is_speaking(self) -> bool:
        with self.lock:
            return self._speaking

    def _set_speaking(self, value: bool):
        with self.lock:
            if self._speaking == value:
                return
            self._speaking = value
        self.controller.emit("speaking", value)

    def _drain_queue(self):
        while True:
            try:
                self._q.get_nowait()
            except queue.Empty:
                break

    def _take_procs_locked(self):
        procs = (self._piper, self._player)
        self._piper = None
        self._player = None
        self._relay_thread = None
        return procs

    @staticmethod
    def _kill_procs(procs):
        for p in procs:
            if p is not None:
                try:
                    p.terminate()
                except Exception:
                    pass
        for p in procs:
            if p is not None:
                try:
                    p.wait(timeout=0.4)
                except Exception:
                    try:
                        p.kill()
                    except Exception:
                        pass

    def begin_answer(self):
        self.cancel()
        with self.lock:
            self._gen += 1
            self._buf = ""
            gen = self._gen
        if self.controller.tts_enabled:
            # Прогреваем Piper, пока модель думает, — первая фраза зазвучит сразу.
            self._q.put(("prewarm", gen, ""))

    def cancel(self):
        with self.lock:
            self._gen += 1
            self._buf = ""
            self._drain_queue()
            procs = self._take_procs_locked()
            was = self._speaking
            self._speaking = False
        self._kill_procs(procs)
        if was:
            self.controller.emit("speaking", False)

    def feed(self, delta: str):
        if not delta or not self.controller.tts_enabled:
            return
        with self.lock:
            gen = self._gen
            self._buf += delta
            sentences, self._buf = split_sentences(self._buf, final=False)
        for s in sentences:
            text = clean_for_speech(s)
            if text:
                self._q.put(("say", gen, text))

    def finish(self):
        if not self.controller.tts_enabled:
            with self.lock:
                self._buf = ""
            return
        with self.lock:
            gen = self._gen
            rem = self._buf
            self._buf = ""
        parts, _ = split_sentences(rem, final=True)
        for s in parts:
            text = clean_for_speech(s)
            if text:
                self._q.put(("say", gen, text))
        self._q.put(("end", gen, ""))

    def shutdown(self):
        self._closed = True
        self.cancel()
        self._q.put(("stop", 0, ""))

    # -------------------------------------------------------------- воркер
    def _worker_loop(self):
        while True:
            kind, gen, text = self._q.get()
            if kind == "stop":
                break
            with self.lock:
                if gen != self._gen:
                    continue
            if kind == "prewarm":
                if self.controller.tts_enabled:
                    self._ensure_pipeline(gen)
                continue
            if kind == "say":
                if not self._ensure_pipeline(gen):
                    continue
                with self.lock:
                    piper = self._piper
                    if gen != self._gen or piper is None:
                        continue
                try:
                    self._set_speaking(True)
                    piper.stdin.write((text + "\n").encode("utf-8"))
                    piper.stdin.flush()
                except Exception as e:
                    with self.lock:
                        current = gen == self._gen
                    if current:
                        self._pipeline_error(f"Ошибка озвучки: {e}")
            elif kind == "end":
                self._finish_pipeline(gen)

    def _pipeline_error(self, message: str):
        with self.lock:
            procs = self._take_procs_locked()
            was = self._speaking
            self._speaking = False
        self._kill_procs(procs)
        if was:
            self.controller.emit("speaking", False)
        if not self._warned:
            self._warned = True
            self.controller.emit("notice", message)

    def _ensure_pipeline(self, gen: int) -> bool:
        with self.lock:
            if gen != self._gen or self._closed:
                return False
            piper, player = self._piper, self._player
            if (
                piper is not None and player is not None
                and piper.poll() is None and player.poll() is None
            ):
                return True
            old = self._take_procs_locked()
        if old != (None, None):
            self._kill_procs(old)
        if not (
            os.path.isfile(PIPER_BIN) and os.access(PIPER_BIN, os.X_OK)
            and os.path.isfile(TTS_MODEL)
        ):
            if not self._warned:
                self._warned = True
                self.controller.emit(
                    "notice",
                    "Озвучка недоступна: не найден Piper или голос Ирина. Запустите install.sh.",
                )
            return False
        try:
            piper = subprocess.Popen(
                [
                    PIPER_BIN, "-m", TTS_MODEL, "--output_raw",
                    "--length-scale", str(TTS_LENGTH_SCALE),
                ],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, bufsize=0, start_new_session=True,
            )
            player = subprocess.Popen(
                [
                    "paplay", "--raw", "--format=s16le",
                    f"--rate={TTS_SAMPLE_RATE}", "--channels=1",
                ],
                stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, bufsize=0, start_new_session=True,
            )
        except Exception as e:
            self.controller.emit("notice", f"Не удалось запустить озвучку: {e}")
            return False
        relay = threading.Thread(
            target=self._relay, args=(piper, player), name="tts-relay", daemon=True
        )
        relay.start()
        with self.lock:
            if gen != self._gen or self._closed:
                stale = True
            else:
                stale = False
                self._piper = piper
                self._player = player
                self._relay_thread = relay
        if stale:
            self._kill_procs((piper, player))
            return False
        return True

    @staticmethod
    def _relay(piper, player):
        try:
            while True:
                data = piper.stdout.read(4096)
                if not data:
                    break
                try:
                    player.stdin.write(data)
                    player.stdin.flush()
                except Exception:
                    break
        except Exception:
            pass
        finally:
            for f in (player.stdin, piper.stdout):
                try:
                    f.close()
                except Exception:
                    pass

    def _finish_pipeline(self, gen: int):
        with self.lock:
            if gen != self._gen:
                return
            piper, player, relay = self._piper, self._player, self._relay_thread
        if piper is None or player is None:
            self._set_speaking(False)
            return
        try:
            piper.stdin.close()
        except Exception:
            pass
        try:
            piper.wait(timeout=120)
        except Exception:
            pass
        if relay is not None:
            relay.join(timeout=10)
        try:
            player.wait(timeout=300)
        except Exception:
            pass
        with self.lock:
            current = gen == self._gen
            if current and self._piper is piper:
                self._piper = None
                self._player = None
                self._relay_thread = None
        if current:
            self._set_speaking(False)


# ------------------------------------------------------------ прослушивание
class AudioListener:
    """Постоянный захват микрофона: VAD, wake word и запись команд."""

    def __init__(self, controller: "VoiceAssistantController"):
        self.controller = controller
        self._q: queue.Queue[bytes] = queue.Queue(maxsize=3000)
        self._stop_event = threading.Event()
        self._proc = None

        # Буфер записи (общий для потока обработки и UI-потока)
        self._rec_lock = threading.RLock()
        self._rec_kind: str | None = None
        self._rec_buf = bytearray()
        self._wake_speech = False
        self._wake_speech_run = 0
        self._wake_silence = 0
        self._wake_cont_run = 0
        self._wake_elapsed_frames = 0

        # VAD в режиме ожидания
        self._init_frames = 0
        self._init_vals: list[float] = []
        self._noise = 200.0
        self._thr = 600.0
        self._thr_continue = 360.0
        self._pre: collections.deque[bytes] = collections.deque(maxlen=10)
        self._collecting = False
        self._utt = bytearray()
        self._speech_run = 0
        self._speech_frames = 0
        self._cont_run = 0
        self._silence = 0

        self._reader = threading.Thread(target=self._reader_loop, name="audio-reader", daemon=True)
        self._worker = threading.Thread(target=self._process_loop, name="audio-vad", daemon=True)
        self._reader.start()
        self._worker.start()

    # ------------------------------------------------------ внешний интерфейс
    def begin_recording(self, kind: str):
        with self._rec_lock:
            self._rec_kind = kind
            self._rec_buf = bytearray()
            self._wake_speech = False
            self._wake_speech_run = 0
            self._wake_silence = 0
            self._wake_cont_run = 0
            self._wake_elapsed_frames = 0

    def take_recording(self) -> bytes:
        with self._rec_lock:
            data = bytes(self._rec_buf)
            self._rec_kind = None
            self._rec_buf.clear()
            return data

    def reset(self):
        self.take_recording()
        self._reset_vad()

    def stop(self):
        self._stop_event.set()
        proc = self._proc
        if proc is not None:
            try:
                proc.terminate()
            except Exception:
                pass

    # ------------------------------------------------------------- захват
    def _reader_loop(self):
        env = os.environ.copy()
        cmd = [
            "parec", "--device=@DEFAULT_SOURCE@",
            "--format=s16le", "--rate=16000", "--channels=1", "--raw",
            "--latency-msec=30", "--client-name=voice-assistant",
            "--stream-name=wake-listener",
        ]
        failures = 0
        while not self._stop_event.is_set():
            try:
                proc = subprocess.Popen(
                    cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL, bufsize=0, env=env,
                    start_new_session=True,
                )
            except Exception as e:
                failures += 1
                if failures == 1:
                    self.controller.emit("error", f"Не удалось запустить захват микрофона: {e}")
                self._stop_event.wait(2.0)
                continue
            failures = 0
            self._proc = proc
            buf = bytearray()
            try:
                while not self._stop_event.is_set():
                    chunk = proc.stdout.read(4096)
                    if not chunk:
                        break
                    buf.extend(chunk)
                    while len(buf) >= FRAME_BYTES:
                        frame = bytes(buf[:FRAME_BYTES])
                        del buf[:FRAME_BYTES]
                        try:
                            self._q.put(frame, timeout=1.0)
                        except queue.Full:
                            pass
            finally:
                try:
                    proc.terminate()
                except Exception:
                    pass
                try:
                    proc.wait(timeout=1.0)
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass
                self._proc = None
            if not self._stop_event.is_set():
                self._stop_event.wait(1.0)

    # --------------------------------------------------------- обработка
    def _process_loop(self):
        while not self._stop_event.is_set():
            try:
                frame = self._q.get(timeout=0.2)
            except queue.Empty:
                continue
            try:
                self._process_frame(frame)
            except Exception:
                pass

    def _entry_threshold(self) -> float:
        return max(self._noise * 3.0, 500.0)

    def _continue_threshold(self) -> float:
        return max(self._noise * 1.8 + 60.0, 240.0)

    def _dbg(self, msg: str):
        if DEBUG_AUDIO:
            print(f"[audio {time.strftime('%H:%M:%S')}] {msg}", file=sys.stderr, flush=True)

    def stats(self) -> dict:
        with self._rec_lock:
            return {
                "noise": round(self._noise, 1),
                "threshold": round(self._thr, 1),
                "threshold_continue": round(self._thr_continue, 1),
                "collecting": bool(self._collecting),
                "silence_s": round(self._silence * FRAME_MS / 1000.0, 2),
                "wake_speech": bool(self._wake_speech),
                "wake_mode": self._rec_kind,
            }

    def _reset_vad(self):
        self._pre.clear()
        self._collecting = False
        self._utt = bytearray()
        self._speech_run = 0
        self._speech_frames = 0
        self._cont_run = 0
        self._silence = 0

    def _process_frame(self, frame: bytes):
        with self.controller.lock:
            mode = self.controller.mode
            rec_source = self.controller.rec_source
        if mode == "recording" and rec_source in ("manual", "wake"):
            if rec_source == "manual":
                with self._rec_lock:
                    if self._rec_kind == "manual" and len(self._rec_buf) < MAX_MANUAL_BYTES:
                        self._rec_buf.extend(frame)
            else:
                self._process_wake_recording(frame, _frame_rms(frame))
            return
        # Пока ассистент говорит, не слушаем микрофон (иначе «Орнит» сработает от колонок).
        if self.controller.speaker.is_speaking():
            self._reset_vad()
            return
        if mode != "idle":
            self._reset_vad()
            return
        self._process_idle_frame(frame, _frame_rms(frame))

    # --- режим ожидания: ищем фразу с wake word
    def _process_idle_frame(self, frame: bytes, rms: float):
        if self._init_frames < CALIBRATION_FRAMES:
            self._init_frames += 1
            if self._init_frames > CALIBRATION_SKIP:
                self._init_vals.append(rms)
            if self._init_frames == CALIBRATION_FRAMES:
                vals = sorted(self._init_vals) or [150.0]
                median = vals[len(vals) // 2]
                self._noise = max(30.0, min(2500.0, median))
                self._thr = self._entry_threshold()
                self._thr_continue = self._continue_threshold()
                self._dbg(f"calibrated noise={self._noise:.0f} thr={self._thr:.0f} cont={self._thr_continue:.0f}")
            return
        thr = self._thr
        if not self._collecting:
            self._pre.append(frame)
            if rms > thr:
                self._speech_run += 1
            else:
                self._speech_run = 0
                if rms < self._noise:
                    # быстро опускаем оценку шума после стартового всплеска
                    self._noise = self._noise * 0.80 + rms * 0.20
                else:
                    self._noise = self._noise * 0.97 + rms * 0.03
                self._noise = max(30.0, min(3000.0, self._noise))
                self._thr = self._entry_threshold()
                self._thr_continue = self._continue_threshold()
            if self._speech_run >= SPEECH_CONFIRM_FRAMES:
                self._collecting = True
                self._utt = bytearray()
                for f in self._pre:
                    self._utt.extend(f)
                self._pre.clear()
                self._speech_run = 0
                self._speech_frames = 0
                self._cont_run = 0
                self._silence = 0
                self._dbg(
                    f"idle speech start rms={rms:.0f} noise={self._noise:.0f} "
                    f"thr={self._thr:.0f} cont={self._thr_continue:.0f}"
                )
            return
        self._utt.extend(frame)
        # Продолжение речи считаем по более низкому порогу (гистерезис): тихие
        # окончания слов и короткие паузы не должны обрывать фразу. Сбросить
        # отсчёт тишины может только достаточно длинный участок речи, а не
        # одиночный всплеск фонового шума.
        if rms > self._thr_continue:
            self._cont_run += 1
            self._speech_frames += 1
        else:
            self._cont_run = 0
        if self._cont_run >= SPEECH_CONTINUE_FRAMES:
            self._silence = 0
        elif rms <= self._thr_continue:
            self._silence += 1
        short = self._speech_frames <= SHORT_SPEECH_FRAMES
        need = WAKE_WORD_SILENCE_FRAMES if short else SILENCE_FRAMES
        if self._silence >= need or len(self._utt) >= MAX_UTT_BYTES:
            utt = bytes(self._utt)
            dur = len(utt) / (SAMPLE_RATE * 2)
            reason = "max" if self._silence < need else ("short" if short else "silence")
            self._collecting = False
            self._utt = bytearray()
            self._silence = 0
            self._cont_run = 0
            self._speech_frames = 0
            self._pre.clear()
            self._dbg(
                f"idle utterance done dur={dur:.2f}s reason={reason} "
                f"noise={self._noise:.0f} thr={self._thr:.0f} cont={self._thr_continue:.0f}"
            )
            if len(utt) >= MIN_UTT_BYTES:
                self.controller.on_idle_utterance(utt)

    # --- запись после «орнит» (без вопроса в той же фразе)
    def _process_wake_recording(self, frame: bytes, rms: float):
        finished: bytes | None = None
        timed_out = False
        with self._rec_lock:
            if self._rec_kind != "wake":
                return
            self._rec_buf.extend(frame)
            self._wake_elapsed_frames += 1
            thr = self._thr
            if not self._wake_speech:
                if rms > thr:
                    self._wake_speech_run += 1
                else:
                    self._wake_speech_run = 0
                if self._wake_speech_run >= SPEECH_CONFIRM_FRAMES:
                    self._wake_speech = True
                    self._wake_silence = 0
                    self._wake_cont_run = 0
                    self._dbg(
                        f"wake speech start rms={rms:.0f} noise={self._noise:.0f} "
                        f"thr={self._thr:.0f} cont={self._thr_continue:.0f}"
                    )
                elif self._wake_elapsed_frames >= WAKE_TIMEOUT_FRAMES:
                    timed_out = True
                    self._rec_kind = None
                    self._rec_buf.clear()
            if self._wake_speech and not timed_out:
                # После начала речи используем низкий порог продолжения,
                # чтобы тихие слоги и паузы не обрезали вопрос.
                if rms > self._thr_continue:
                    self._wake_cont_run += 1
                else:
                    self._wake_cont_run = 0
                if self._wake_cont_run >= SPEECH_CONTINUE_FRAMES:
                    self._wake_silence = 0
                elif rms <= self._thr_continue:
                    self._wake_silence += 1
                if self._wake_silence >= SILENCE_FRAMES or len(self._rec_buf) >= MAX_UTT_BYTES:
                    finished = bytes(self._rec_buf)
                    self._rec_kind = None
                    self._rec_buf.clear()
        if timed_out:
            self._dbg("wake timeout (no speech)")
            self.controller.on_wake_timeout()
        elif finished is not None:
            self._dbg(
                f"wake utterance done dur={len(finished)/(SAMPLE_RATE*2):.2f}s "
                f"noise={self._noise:.0f} thr={self._thr:.0f} cont={self._thr_continue:.0f}"
            )
            self.controller.on_wake_utterance_done(finished)


class VoiceAssistantController:
    """Состояние диалога, голосовая активация, запись и потоковая генерация Ollama."""

    MODES = ("idle", "recording", "waiting", "searching", "thinking", "answering", "permission")

    def __init__(self, emit):
        self.emit = emit  # emit(event: str, payload) — потокобезопасно (GLib.idle_add)
        self.lock = threading.RLock()
        self.mode = "idle"
        self.rec_source: str | None = None  # manual | wake | None
        self.context_used = 0
        self.context_max = NUM_CTX
        # История чатов: при запуске открываем последний диалог (если он есть).
        self.store = ChatStore()
        latest = self.store.latest()
        if latest is not None:
            self._active_chat = latest
        else:
            self._active_chat = new_blank_chat()
        self.chat_id: str = self._active_chat["id"]
        self.messages: list[dict] = [dict(m) for m in self._active_chat.get("messages") or []]
        self.context_used = int(self._active_chat.get("context_used") or 0)

        self._req_seq = 0
        self._active_req = 0
        self._cancel_event: threading.Event | None = None
        self._resp = None
        self._perm_seq = 0
        self._pending_perm: dict | None = None
        self._extra_roots: list[str] = []

        self._wait_seq = 0
        self._closing = False
        self._last_rctrl_toggle = 0.0

        self.tts_enabled = _load_tts_enabled()
        self.web_enabled = _load_web_enabled()
        self.web_available = web_tool.available()
        try:
            assistant_tools.ensure_workspace()
        except Exception:
            pass
        self.speaker = AnswerSpeaker(self)
        self.listener = AudioListener(self)
        if not (os.path.isfile(HANDY_BIN) and os.access(HANDY_BIN, os.X_OK)):
            self.emit("error", "Handy не найден. Запустите install.sh из папки проекта.")

    # ----------------------------------------------------------- история чатов
    def _summaries_locked(self) -> list[dict]:
        return self.store.summaries()

    def _emit_chats(self):
        with self.lock:
            payload = {"active": self.chat_id, "chats": self._summaries_locked()}
        self.emit("chats", payload)

    @staticmethod
    def _stored_message(m: dict) -> dict:
        out = {"role": m["role"], "content": m["content"]}
        st = m.get("stats")
        if m.get("role") == "assistant" and isinstance(st, dict):
            clean = {}
            for key in ("tok_per_s", "elapsed_s", "eval_count"):
                val = st.get(key)
                if isinstance(val, (int, float)) and not isinstance(val, bool):
                    clean[key] = val
            if clean:
                out["stats"] = clean
        return out

    def _persist_active_locked(self):
        """Сохранить текущий диалог в хранилище (вызывать под self.lock)."""
        msgs = [self._stored_message(m) for m in self.messages]
        if not msgs:
            self.store.delete(self.chat_id)
            blank = new_blank_chat()
            blank["id"] = self.chat_id
            self._active_chat = blank
            return
        chat = dict(self._active_chat)
        chat["id"] = self.chat_id
        chat["messages"] = msgs
        chat["context_used"] = self.context_used
        chat["updated_at"] = time.time()
        if not chat.get("title"):
            first = next((m["content"] for m in msgs if m["role"] == "user"), "")
            t = " ".join(first.split())
            chat["title"] = (t[:44] + "…") if len(t) > 44 else (t or "Диалог")
        self._active_chat = chat
        self.store.upsert(chat)

    def chat_list(self) -> list[dict]:
        with self.lock:
            return self._summaries_locked()

    def current_chat(self) -> dict:
        with self.lock:
            chat = copy.deepcopy(self._active_chat)
            chat["messages"] = [dict(m) for m in self.messages]
            chat["context_used"] = self.context_used
            return chat

    def open_chat(self, chat_id: str) -> bool:
        chat = self.store.get(chat_id)
        if chat is None:
            return False
        with self.lock:
            self._wait_seq += 1
            resp = self._abort_active_locked()
            self._persist_active_locked()
            self._active_chat = chat
            self.chat_id = chat["id"]
            self.messages = [dict(m) for m in chat.get("messages") or []]
            self.context_used = int(chat.get("context_used") or 0)
            self._extra_roots = []
            self.mode = "idle"
            self.rec_source = None
            self.listener.reset()
            ctx_used = self.context_used
            payload = copy.deepcopy(chat)
        self.speaker.cancel()
        if resp is not None:
            try:
                resp.close()
            except Exception:
                pass
        self.emit("chat_loaded", payload)
        self.emit("rec_source", None)
        self.emit("context", (ctx_used, NUM_CTX))
        self.emit("mode", "idle")
        self._emit_chats()
        return True

    def delete_chat(self, chat_id: str) -> bool:
        with self.lock:
            active = chat_id == self.chat_id
            if active:
                self._wait_seq += 1
                resp = self._abort_active_locked()
                self.store.delete(chat_id)
                self._active_chat = new_blank_chat()
                self.chat_id = self._active_chat["id"]
                self.messages = []
                self.context_used = 0
                self._extra_roots = []
                self.mode = "idle"
                self.rec_source = None
                self.listener.reset()
            else:
                resp = None
                if not self.store.delete(chat_id):
                    return False
        if active:
            self.speaker.cancel()
            if resp is not None:
                try:
                    resp.close()
                except Exception:
                    pass
            self.emit("reset", None)
            self.emit("rec_source", None)
            self.emit("context", (0, NUM_CTX))
            self.emit("mode", "idle")
        self._emit_chats()
        return True

    # ------------------------------------------------------------- управление
    def set_tts_enabled(self, enabled: bool):
        enabled = bool(enabled)
        with self.lock:
            if self.tts_enabled == enabled:
                return
            self.tts_enabled = enabled
        if not enabled:
            self.speaker.cancel()
        _save_tts_enabled(enabled)
        self.emit("tts", enabled)

    def set_web_enabled(self, enabled: bool):
        enabled = bool(enabled)
        with self.lock:
            if self.web_enabled == enabled:
                return
            self.web_enabled = enabled
        _save_web_enabled(enabled)
        self.emit("web", enabled)

    def stop_speaking(self):
        self.speaker.cancel()

    def resolve_permission(self, perm_id=None, decision: str = "deny") -> bool:
        """Ответ пользователя на запрос доступа к пути вне рабочей папки."""
        aliases = {
            "once": "once", "allow": "once", "allow_once": "once", "yes": "once",
            "true": "once", "да": "once", "разрешить": "once",
            "folder": "folder", "allow_folder": "folder", "папка": "folder",
            "deny": "deny", "reject": "deny", "no": "deny", "false": "deny",
            "нет": "deny", "запретить": "deny",
        }
        dec = aliases.get(str(decision if decision is not None else "").strip().lower())
        if dec is None:
            return False
        with self.lock:
            entry = self._pending_perm
            if entry is None or entry.get("decision") is not None:
                return False
            if perm_id is not None and str(perm_id) != str(entry["id"]):
                return False
            if dec == "folder" and not entry["payload"].get("can_grant_folder"):
                return False
            entry["decision"] = dec
            self._pending_perm = None
            entry["event"].set()
        return True

    def _cancel_pending_permission_locked(self):
        perm = self._pending_perm
        if perm is not None:
            if perm.get("decision") is None:
                perm["decision"] = "cancel"
            perm["event"].set()
            self._pending_perm = None

    def toggle(self, source: str | None = None):
        now = time.monotonic()
        with self.lock:
            # Правый Ctrl может прийти дважды: из GTK (окно в фокусе) и из
            # глобального ярлыка COSMIC — склеиваем такие события в одно.
            if source == "rctrl":
                if now - self._last_rctrl_toggle < 0.35:
                    return
                self._last_rctrl_toggle = now
            mode = self.mode
        if mode == "idle":
            # Если ассистент ещё говорит — замолкает и сразу начинаем запись.
            self.speaker.cancel()
            self._start_manual_recording()
        elif mode == "recording":
            self._stop_recording()
        elif mode == "waiting":
            self._cancel_waiting()
        else:  # thinking / answering
            self._stop_generation()

    def _start_manual_recording(self):
        with self.lock:
            if self.mode != "idle":
                return
            self._wait_seq += 1
            self.listener.begin_recording("manual")
            self.mode = "recording"
            self.rec_source = "manual"
        self.emit("rec_source", "manual")
        self.emit("mode", "recording")

    def _arm_wake_recording(self) -> bool:
        with self.lock:
            if self.mode != "idle":
                return False
            self._wait_seq += 1
            self.listener.begin_recording("wake")
            self.mode = "recording"
            self.rec_source = "wake"
        self.emit("rec_source", "wake")
        self.emit("mode", "recording")
        return True

    def _stop_recording(self):
        with self.lock:
            if self.mode != "recording":
                return
            self._wait_seq += 1
            seq = self._wait_seq
            self.mode = "waiting"
            self.rec_source = None
            audio = self.listener.take_recording()
        self.emit("rec_source", None)
        self.emit("mode", "waiting")
        if len(audio) < MIN_UTT_BYTES:
            self._finish_waiting_error(seq, "Слишком короткая запись. Попробуйте ещё раз.")
            return
        self._launch_transcription(seq, audio)

    def _cancel_waiting(self):
        with self.lock:
            if self.mode != "waiting":
                return
            self._wait_seq += 1
            self.mode = "idle"
            self.rec_source = None
        self.emit("mode", "idle")

    def _finish_waiting_error(self, seq: int, message: str):
        with self.lock:
            if self.mode != "waiting" or self._wait_seq != seq:
                return
            self.mode = "idle"
            self.rec_source = None
        self.emit("error", message)
        self.emit("mode", "idle")

    def _launch_transcription(self, seq: int, audio: bytes):
        timer = threading.Timer(TRANSCRIPTION_TIMEOUT, self._transcribe_timeout, args=(seq,))
        timer.daemon = True
        timer.start()
        threading.Thread(
            target=self._bg_transcribe, args=(seq, audio), name="transcribe", daemon=True
        ).start()

    def _transcribe_timeout(self, seq: int):
        self._finish_waiting_error(seq, "Превышено время распознавания речи. Попробуйте ещё раз.")

    def _bg_transcribe(self, seq: int, audio: bytes):
        try:
            text = transcribe_pcm(audio)
        except Exception as e:
            self._finish_waiting_error(seq, f"Ошибка распознавания речи: {e}")
            return
        with self.lock:
            if self.mode != "waiting" or self._wait_seq != seq:
                return  # отменено или заменено
        text = (text or "").strip()
        if not text:
            self._finish_waiting_error(seq, "Речь не распознана. Попробуйте ещё раз.")
            return
        self.on_transcription(text)

    # ------------------------------------ события от прослушивания (wake)
    def on_idle_utterance(self, audio: bytes):
        """Фраза в режиме ожидания: проверяем, начинается ли она со слова «орнит»."""
        try:
            text = transcribe_pcm(audio)
        except Exception:
            return
        rest = extract_wake_command(text)
        if rest is None:
            return
        if rest:
            with self.lock:
                if self.mode != "idle":
                    return
            self.on_transcription(rest)
        else:
            self._arm_wake_recording()

    def on_wake_utterance_done(self, audio: bytes):
        with self.lock:
            if self.mode != "recording" or self.rec_source != "wake":
                return
            self._wait_seq += 1
            seq = self._wait_seq
            self.mode = "waiting"
            self.rec_source = None
        self.emit("rec_source", None)
        self.emit("mode", "waiting")
        if len(audio) < MIN_UTT_BYTES:
            self._finish_waiting_error(seq, "Речь не распознана. Попробуйте ещё раз.")
            return
        self._launch_transcription(seq, audio)

    def on_wake_timeout(self):
        with self.lock:
            if self.mode != "recording" or self.rec_source != "wake":
                return
            self.mode = "idle"
            self.rec_source = None
        self.emit("rec_source", None)
        self.emit("mode", "idle")

    # ----------------------------------------------------- генерация Ollama
    def _abort_active_locked(self):
        """Сбросить активный запрос к Ollama. Вызывать под lock. Возвращает resp."""
        self._req_seq += 1
        self._active_req = 0
        if self._cancel_event is not None:
            self._cancel_event.set()
        self._cancel_pending_permission_locked()
        resp = self._resp
        self._resp = None
        if self.messages and self.messages[-1].get("role") == "user":
            self.messages.pop()
        return resp

    def _stop_generation(self):
        with self.lock:
            if self.mode not in ("searching", "thinking", "answering", "permission"):
                return
            if self._cancel_event is not None:
                self._cancel_event.set()
            resp = self._resp
        # Останавливаем и генерацию, и озвучку уже сказанного.
        self.speaker.cancel()
        if resp is not None:
            try:
                resp.close()
            except Exception:
                pass

    def reset(self):
        """Новый диалог: текущий чат остаётся в истории слева, начинается пустой."""
        with self.lock:
            self._wait_seq += 1
            resp = self._abort_active_locked()
            self._persist_active_locked()
            if self.messages:
                self._active_chat = new_blank_chat()
                self.chat_id = self._active_chat["id"]
                self.messages = []
                self.context_used = 0
            self._extra_roots = []
            self.mode = "idle"
            self.rec_source = None
            self.listener.reset()
        self.speaker.cancel()
        if resp is not None:
            try:
                resp.close()
            except Exception:
                pass
        self.emit("reset", None)
        self.emit("rec_source", None)
        self.emit("context", (0, NUM_CTX))
        self.emit("mode", "idle")
        self._emit_chats()

    def shutdown(self):
        self._closing = True
        self.listener.stop()
        self.speaker.shutdown()
        with self.lock:
            self._wait_seq += 1
            resp = self._abort_active_locked()
            self._persist_active_locked()
        if resp is not None:
            try:
                resp.close()
            except Exception:
                pass

    # --------------------------------------------------- Транскрипция -> LLM
    def on_transcription(self, text: str) -> bool:
        text = (text or "").strip()
        if not text:
            return False
        with self.lock:
            self._wait_seq += 1  # гасим watchdog/ожидание
            old_resp = None
            if self.mode in ("searching", "thinking", "answering", "permission"):
                old_resp = self._abort_active_locked()
            self.rec_source = None
            self.messages.append({"role": "user", "content": text})
            self._req_seq += 1
            req_id = self._req_seq
            self._active_req = req_id
            cancel = threading.Event()
            self._cancel_event = cancel
            self.mode = "thinking"
            self._persist_active_locked()
            snapshot = [{"role": m["role"], "content": m["content"]} for m in self.messages]
        if old_resp is not None:
            try:
                old_resp.close()
            except Exception:
                pass
        self.emit("rec_source", None)
        self._emit_chats()
        self.emit("user_text", text)
        self.emit("mode", "thinking")
        self.speaker.begin_answer()
        threading.Thread(
            target=self._stream_answer, args=(req_id, snapshot, cancel), daemon=True
        ).start()
        return True

    @staticmethod
    def _friendly_ollama_error(exc: Exception) -> str:
        if isinstance(exc, urllib.error.HTTPError):
            try:
                body = exc.read().decode("utf-8", "replace")
                msg = json.loads(body).get("error") or body
            except Exception:
                msg = str(exc)
            return f"Ollama вернула ошибку {exc.code}: {msg}"
        if isinstance(exc, urllib.error.URLError):
            return "Ollama недоступна. Проверьте, что служба ollama запущена."
        return f"Ошибка запроса к Ollama: {exc}"

    def _web_lookup(self, query: str, cancel_event: threading.Event) -> str:
        """Веб-поиск через web-search-plus-mcp: контекст для модели."""
        res = web_tool.search(
            query,
            count=WEB_SEARCH_COUNT,
            timeout=WEB_SEARCH_TIMEOUT,
            cancel_event=cancel_event,
        )
        results = res.get("results") or []
        if not results:
            return ""
        pages: list[dict] = []
        if WEB_EXTRACT_COUNT > 0:
            try:
                pages = web_tool.extract(
                    [r["url"] for r in results[:WEB_EXTRACT_COUNT]],
                    timeout=WEB_EXTRACT_TIMEOUT,
                    cancel_event=cancel_event,
                )
            except web_tool.WebSearchCancelled:
                raise
            except Exception:
                pages = []
        now = time.strftime("%d.%m.%Y %H:%M")
        lines = [
            f"Результаты веб-поиска ({now}) по запросу: «{query[:300]}».",
            "Используй эти факты, отвечая на последний вопрос пользователя. Не перечисляй "
            "источники и не пиши URL в тексте ответа. Не выдумывай факты и ссылки; если в "
            "результатах нет ответа, честно скажи об этом. Будь краток.",
            "",
        ]
        budget = WEB_CONTEXT_CHARS
        for i, r in enumerate(results[:6], 1):
            if budget <= 0:
                break
            title = (r.get("title") or r.get("url") or "").strip()
            snippet = (r.get("snippet") or "").strip()
            if len(snippet) > 700:
                snippet = snippet[:700].rstrip() + "…"
            block = f"[{i}] {title}\nURL: {r['url']}\n{snippet}\n"
            if len(block) > budget and budget > 200:
                block = block[:budget].rstrip() + "…\n"
            lines.append(block)
            budget -= len(block)
        for page in pages:
            if budget <= 200:
                break
            content = (page.get("content") or "").strip()
            if not content:
                continue
            limit = min(2200, budget)
            if len(content) > limit:
                content = content[:limit].rstrip() + "…"
            lines.append(f"Страница {page.get('url') or ''}:\n{content}\n")
            budget -= len(content)
        return "\n".join(lines).strip()

    @staticmethod
    def _parse_tool_args(raw) -> dict:
        if isinstance(raw, dict):
            return raw
        if isinstance(raw, str):
            raw = raw.strip()
            if not raw:
                return {}
            try:
                parsed = json.loads(raw)
            except Exception:
                return {}
            return parsed if isinstance(parsed, dict) else {}
        return {}

    def _request_permission(self, req_id, cancel_event, info, resume_mode="thinking"):
        """Показать в интерфейсе запрос разрешения и дождаться ответа пользователя."""
        with self.lock:
            if self._active_req != req_id or cancel_event.is_set():
                return "cancel"
            if self._pending_perm is not None:
                self._cancel_pending_permission_locked()
            self._perm_seq += 1
            pid = self._perm_seq
            payload = dict(info)
            payload["id"] = pid
            payload["paths"] = list(payload.get("paths") or [])
            payload["folders"] = list(payload.get("folders") or [])
            entry = {"id": pid, "event": threading.Event(), "decision": None, "payload": payload}
            self._pending_perm = entry
            prev_mode = self.mode if self.mode in ("thinking", "answering") else resume_mode
            self.mode = "permission"
        self.emit("permission_request", payload)
        self.emit("mode", "permission")
        while not entry["event"].wait(0.1):
            if cancel_event.is_set():
                break
            with self.lock:
                if self._active_req != req_id:
                    break
        with self.lock:
            if entry.get("decision") is None:
                entry["decision"] = "cancel"
            decision = entry["decision"]
            if self._pending_perm is entry:
                self._pending_perm = None
            active_ok = self._active_req == req_id and not cancel_event.is_set()
            if not active_ok:
                decision = "cancel"
            if active_ok and decision == "folder" and payload.get("can_grant_folder"):
                for folder in payload.get("folders") or []:
                    if folder and folder not in self._extra_roots:
                        self._extra_roots.append(folder)
            if active_ok and decision in ("once", "folder", "deny"):
                self.mode = prev_mode
            else:
                decision = "cancel"
        self.emit("permission_closed", pid)
        if active_ok and decision in ("once", "folder", "deny"):
            self.emit("mode", prev_mode)
        return decision

    def _execute_web_search(self, req_id, cancel_event, args, started):
        """Инструмент web_search: модель сама решает, когда и что искать в интернете."""
        with self.lock:
            if self._active_req != req_id or cancel_event.is_set():
                return None, True
            web_on = self.web_enabled
            web_available = self.web_available
            prev_mode = self.mode
            if prev_mode not in ("thinking", "answering", "searching"):
                prev_mode = "answering" if started else "thinking"
        if not web_on:
            return json.dumps({
                "ok": False,
                "error": "Веб-поиск выключен пользователем. Ответь без поиска или предложи включить кнопку «Веб».",
            }, ensure_ascii=False), False
        if not web_available:
            return json.dumps({
                "ok": False,
                "error": "Веб-поиск недоступен: web-search-plus-mcp не установлен.",
            }, ensure_ascii=False), False
        args = args if isinstance(args, dict) else {}
        query = " ".join(str(args.get("query") or args.get("q") or "").split())[:400]
        if not query:
            return json.dumps({
                "ok": False,
                "error": "Пустой поисковый запрос: укажи query.",
            }, ensure_ascii=False), False
        with self.lock:
            if self._active_req != req_id or cancel_event.is_set():
                return None, True
            self.mode = "searching"
        self.emit("web_query", query)
        self.emit("mode", "searching")
        try:
            text = self._web_lookup(query, cancel_event)
        except web_tool.WebSearchCancelled:
            return None, True
        except Exception as e:
            if cancel_event.is_set():
                return None, True
            self.emit("notice", f"Веб-поиск не сработал: {e}")
            out = json.dumps({
                "ok": False, "query": query, "error": f"веб-поиск не сработал: {e}",
            }, ensure_ascii=False)
        else:
            if cancel_event.is_set():
                return None, True
            if text:
                out = json.dumps({
                    "ok": True, "query": query, "content": text,
                }, ensure_ascii=False)
            else:
                out = json.dumps({
                    "ok": True, "query": query, "results": 0,
                    "note": "Поиск не дал результатов. Не выдумывай факты — честно скажи, что найти не удалось.",
                }, ensure_ascii=False)
        finally:
            active_ok = False
            with self.lock:
                if self._active_req == req_id and not cancel_event.is_set():
                    active_ok = True
                    if self.mode == "searching":
                        self.mode = prev_mode
            if active_ok:
                self.emit("mode", prev_mode)
        return out, False

    def _execute_tool(self, req_id, cancel_event, name, args, denied_paths, started):
        """Выполнить инструмент, при необходимости спросив разрешение на внешние пути."""
        if name == "web_search":
            return self._execute_web_search(req_id, cancel_event, args, started)
        with self.lock:
            if self._active_req != req_id or cancel_event.is_set():
                return None, True
            extra_roots = tuple(self._extra_roots)
        needs = assistant_tools.preflight(name, args, allowed_roots=extra_roots)
        if needs:
            def need_key(n):
                return n.get("key") or n.get("path")

            blocked = [n for n in needs if need_key(n) in denied_paths]
            if blocked:
                labels = [b.get("command") or b.get("path") or b.get("key") or "" for b in blocked]
                return json.dumps({
                    "ok": False,
                    "error": "Пользователь уже запретил доступ к: " + ", ".join(labels)
                    + ". Действие не выполнено; не пытайся обойти запрет.",
                    "permission_denied": True,
                }, ensure_ascii=False), False
            info = assistant_tools.permission_info(name, args, needs)
            if TOOL_DEBUG:
                print(
                    f"[tool] permission request {name} args={json.dumps(args, ensure_ascii=False)} "
                    f"info={json.dumps(info, ensure_ascii=False)}",
                    file=sys.stderr, flush=True,
                )
            decision = self._request_permission(
                req_id, cancel_event, info,
                resume_mode="answering" if started else "thinking",
            )
            if decision == "cancel":
                return None, True
            if decision == "deny":
                for n in needs:
                    k = need_key(n)
                    if k:
                        denied_paths.add(k)
                self.emit("tool", "доступ запрещён пользователем")
                what = info.get("command") or ", ".join(info.get("paths") or [])
                return json.dumps({
                    "ok": False,
                    "error": "Пользователь запретил доступ к: " + what
                    + ". Действие не выполнено; не пытайся обойти запрет.",
                    "permission_denied": True,
                }, ensure_ascii=False), False
            if decision == "once":
                self.emit("tool", assistant_tools.action_label(name, args))
                return assistant_tools.execute(
                    name, args, allowed_roots=extra_roots, exact_paths=info["paths"],
                    cancel_event=cancel_event,
                ), False
            if decision == "folder":
                with self.lock:
                    extra_roots = tuple(self._extra_roots)
                self.emit("tool", assistant_tools.action_label(name, args))
                return assistant_tools.execute(
                    name, args, allowed_roots=extra_roots, cancel_event=cancel_event
                ), False
        if cancel_event.is_set():
            return None, True
        with self.lock:
            if self._active_req != req_id:
                return None, True
        self.emit("tool", assistant_tools.action_label(name, args))
        return assistant_tools.execute(
            name, args, allowed_roots=extra_roots, cancel_event=cancel_event
        ), False

    def _stream_answer(
        self,
        req_id: int,
        messages: list[dict],
        cancel_event: threading.Event,
    ):
        started_at = time.monotonic()
        answer = ""
        thinking = ""
        final = None
        err = None
        started = False
        denied_paths: set[str] = set()
        if not cancel_event.is_set():
            with self.lock:
                extra_roots_snapshot = list(self._extra_roots)
                web_tool_on = bool(self.web_enabled and self.web_available)
            try:
                local_context = assistant_tools.system_context(
                    extra_roots=extra_roots_snapshot, web_enabled=web_tool_on
                )
            except Exception as e:
                local_context = (
                    f"Рабочая папка: {assistant_tools.workspace_dir()}. "
                    f"Сведения о времени/активности недоступны: {e}"
                )
            system = "\n\n".join([SYSTEM_PROMPT, local_context])
            tool_schemas = list(assistant_tools.TOOL_SCHEMAS)
            if web_tool_on:
                tool_schemas.append(WEB_SEARCH_SCHEMA)
            working = [{"role": m["role"], "content": m["content"]} for m in messages]
            try:
                round_idx = 0
                while True:
                    if cancel_event.is_set():
                        break
                    with self.lock:
                        if self._active_req != req_id:
                            return
                    payload = {
                        "model": MODEL,
                        "messages": [{"role": "system", "content": system}] + working,
                        "stream": True,
                        "think": THINK,
                        "options": {"num_ctx": NUM_CTX},
                    }
                    allow_tools = round_idx < MAX_TOOL_ROUNDS
                    if allow_tools:
                        payload["tools"] = tool_schemas
                    req = urllib.request.Request(
                        OLLAMA_URL + "/api/chat",
                        data=json.dumps(payload).encode("utf-8"),
                        headers={"Content-Type": "application/json"},
                    )
                    resp = urllib.request.urlopen(req, timeout=600)
                    with self.lock:
                        if self._active_req != req_id or cancel_event.is_set():
                            resp.close()
                            return
                        self._resp = resp
                    round_content = ""
                    tool_calls: list = []
                    round_final = None
                    try:
                        for raw in resp:
                            if cancel_event.is_set():
                                break
                            with self.lock:
                                if self._active_req != req_id:
                                    return
                            raw = raw.strip()
                            if not raw:
                                continue
                            try:
                                chunk = json.loads(raw)
                            except json.JSONDecodeError:
                                continue
                            if isinstance(chunk, dict) and chunk.get("error"):
                                raise RuntimeError(str(chunk["error"]))
                            msg = chunk.get("message") or {}
                            think_delta = msg.get("thinking") or ""
                            if think_delta:
                                thinking += think_delta
                                self.emit("thinking_delta", thinking)
                            delta = msg.get("content") or ""
                            if delta:
                                if not started:
                                    started = True
                                    with self.lock:
                                        if self._active_req == req_id and self.mode == "thinking":
                                            self.mode = "answering"
                                            self.emit("mode", "answering")
                                answer += delta
                                round_content += delta
                                self.emit("answer_delta", answer)
                                self.speaker.feed(delta)
                            tcs = msg.get("tool_calls")
                            if tcs:
                                tool_calls.extend(tcs)
                            if chunk.get("done"):
                                round_final = chunk
                                break
                    finally:
                        try:
                            resp.close()
                        except Exception:
                            pass
                    with self.lock:
                        if self._resp is resp:
                            self._resp = None
                    if cancel_event.is_set():
                        break
                    if tool_calls:
                        if round_idx >= MAX_TOOL_ROUNDS:
                            final = round_final
                            break
                        with self.lock:
                            if self._active_req != req_id:
                                return
                        if round_content:
                            # Ответ-преамбула перед вызовом инструмента отделяем от финального ответа.
                            answer += "\n"
                            self.emit("answer_delta", answer)
                            self.speaker.feed("\n")
                        working.append({
                            "role": "assistant",
                            "content": round_content,
                            "tool_calls": tool_calls,
                        })
                        for tc in tool_calls:
                            if cancel_event.is_set():
                                break
                            with self.lock:
                                if self._active_req != req_id:
                                    return
                            fn = tc.get("function") if isinstance(tc, dict) else None
                            if not isinstance(fn, dict):
                                fn = {}
                            name = str(fn.get("name") or "")
                            args = self._parse_tool_args(fn.get("arguments"))
                            result, cancelled = self._execute_tool(
                                req_id, cancel_event, name, args, denied_paths, started
                            )
                            if cancelled or cancel_event.is_set():
                                break
                            if TOOL_DEBUG:
                                print(
                                    f"[tool] {name} args={json.dumps(args, ensure_ascii=False)} "
                                    f"-> {result[:500]}",
                                    file=sys.stderr, flush=True,
                                )
                            working.append({
                                "role": "tool",
                                "tool_name": name,
                                "content": result,
                            })
                        if cancel_event.is_set():
                            break
                        if thinking and not thinking.endswith("\n"):
                            thinking += "\n"
                            self.emit("thinking_delta", thinking)
                        round_idx += 1
                        continue
                    final = round_final
                    break
            except Exception as e:
                if not cancel_event.is_set():
                    err = self._friendly_ollama_error(e)

        elapsed_s = max(0.0, time.monotonic() - started_at)
        stats: dict = {}
        if final is not None:
            ec = int(final.get("eval_count") or 0)
            ed = float(final.get("eval_duration") or 0)
            if ec > 0:
                stats["eval_count"] = ec
            if ec > 0 and ed > 0:
                stats["tok_per_s"] = round(ec / (ed / 1e9), 1)
        stats["elapsed_s"] = round(elapsed_s, 2)
        stopped = bool(cancel_event.is_set()) and final is None

        with self.lock:
            if self._active_req != req_id:
                return  # запрос заменён новым вопросом или сброшен
            self._resp = None
            if answer.strip():
                msg = {"role": "assistant", "content": answer}
                if not err and (final is not None or stopped) and stats:
                    msg["stats"] = dict(stats)
                self.messages.append(msg)
            else:
                if self.messages and self.messages[-1].get("role") == "user":
                    self.messages.pop()
            if final is not None:
                pe = int(final.get("prompt_eval_count") or 0)
                ec = int(final.get("eval_count") or 0)
                if pe + ec > 0:
                    self.context_used = min(NUM_CTX, pe + ec)
            self.mode = "idle"
            ctx_used = self.context_used
            self._persist_active_locked()

        if err:
            self.speaker.cancel()
            self.emit("chats", {"active": self.chat_id, "chats": self._summaries_locked()})
            self.emit("error", err)
            self.emit("context", (ctx_used, NUM_CTX))
            self.emit("mode", "idle")
            return
        if stopped:
            self.speaker.cancel()
        else:
            self.speaker.finish()
        self.emit("chats", {"active": self.chat_id, "chats": self._summaries_locked()})
        self.emit("answer_done", {
            "text": answer,
            "thinking": thinking,
            "stopped": stopped,
            "context_used": ctx_used,
            "context_max": NUM_CTX,
            "stats": stats,
        })
        self.emit("context", (ctx_used, NUM_CTX))
        self.emit("mode", "idle")


# ------------------------------------------------------------------ HTTP API
class _HookHandler(BaseHTTPRequestHandler):
    controller: VoiceAssistantController | None = None

    def log_message(self, fmt, *args):  # тишина в консоли
        pass

    def _send(self, code: int, obj: dict):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        c = self.controller
        if self.path == "/api/health" and c is not None:
            with c.lock:
                state = {
                    "ok": True, "mode": c.mode, "rec_source": c.rec_source,
                    "model": MODEL, "wake_word": WAKE_WORD,
                    "context_used": c.context_used, "context_max": NUM_CTX,
                    "tts_enabled": c.tts_enabled, "think": THINK,
                    "web_enabled": c.web_enabled, "web_available": c.web_available,
                    "workspace": assistant_tools.workspace_dir(),
                    "chat_id": c.chat_id,
                    "permission": copy.deepcopy(c._pending_perm["payload"]) if c._pending_perm else None,
                    "allowed_folders": list(c._extra_roots),
                }
            state["speaking"] = c.speaker.is_speaking()
            try:
                state["audio"] = c.listener.stats()
            except Exception:
                state["audio"] = None
            self._send(200, state)
        elif self.path == "/api/chats" and c is not None:
            with c.lock:
                payload = {"ok": True, "active": c.chat_id, "chats": c.chat_list()}
            self._send(200, payload)
        else:
            self._send(404, {"ok": False})

    def do_POST(self):
        c = self.controller
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = 0
        body = self.rfile.read(n) if n > 0 else b""
        if c is None:
            self._send(503, {"ok": False})
            return
        if self.path == "/api/transcription":
            try:
                data = json.loads(body.decode("utf-8") or "{}")
            except Exception:
                self._send(400, {"ok": False, "error": "bad json"})
                return
            text = (data.get("text") or "").strip()
            if not text:
                self._send(200, {"ok": True, "accepted": False})
                return
            c.on_transcription(text)
            self._send(200, {"ok": True, "accepted": True})
        elif self.path.startswith("/api/toggle"):
            source = None
            if "?" in self.path:
                from urllib.parse import parse_qs, urlsplit

                query = parse_qs(urlsplit(self.path).query)
                source = (query.get("source") or [None])[0]
            c.toggle(source=source)
            self._send(200, {"ok": True})
        elif self.path.startswith("/api/reset"):
            c.reset()
            self._send(200, {"ok": True})
        elif self.path.startswith("/api/chats"):
            try:
                data = json.loads(body.decode("utf-8") or "{}")
            except Exception:
                data = {}
            if self.path == "/api/chats/new":
                c.reset()
                self._send(200, {"ok": True, "chat_id": c.chat_id})
            elif self.path == "/api/chats/open":
                chat_id = str(data.get("id") or "")
                ok = c.open_chat(chat_id)
                self._send(200 if ok else 404, {"ok": ok, "chat_id": c.chat_id})
            elif self.path == "/api/chats/delete":
                chat_id = str(data.get("id") or "")
                ok = c.delete_chat(chat_id)
                self._send(200 if ok else 404, {"ok": ok, "chat_id": c.chat_id})
            else:
                self._send(404, {"ok": False})
        elif self.path.startswith("/api/permission"):
            try:
                data = json.loads(body.decode("utf-8") or "{}")
            except Exception:
                data = {}
            decision = data.get("decision", data.get("allow", "deny"))
            ok = c.resolve_permission(data.get("id"), decision)
            self._send(200 if ok else 409, {"ok": ok})
        elif self.path.startswith("/api/tts"):
            try:
                data = json.loads(body.decode("utf-8") or "{}")
            except Exception:
                data = {}
            if "enabled" in data:
                enabled = bool(data.get("enabled"))
            else:
                enabled = not c.tts_enabled
            c.set_tts_enabled(enabled)
            self._send(200, {"ok": True, "tts_enabled": c.tts_enabled})
        elif self.path.startswith("/api/web"):
            try:
                data = json.loads(body.decode("utf-8") or "{}")
            except Exception:
                data = {}
            if "enabled" in data:
                enabled = bool(data.get("enabled"))
            else:
                enabled = not c.web_enabled
            c.set_web_enabled(enabled)
            self._send(200, {"ok": True, "web_enabled": c.web_enabled})
        else:
            self._send(404, {"ok": False})


class HookServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def make_server(controller: VoiceAssistantController, port: int = PORT) -> HookServer:
    handler = type("BoundHookHandler", (_HookHandler,), {"controller": controller})
    return HookServer(("127.0.0.1", port), handler)
