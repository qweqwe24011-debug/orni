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
import base64
import collections
import copy
import hashlib
import http.client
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
from email.message import Message as _EmailMessage
from email.utils import collapse_rfc2231_value
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlsplit, urlunsplit

import assistant_tools
import organizer as organizer_mod
import web_tool
from chat_store import ChatStore, new_chat as new_blank_chat

OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")
# Новые модели из библиотеки Ollama (например mimo-v2.6:9b) требуют свежую
# версию Ollama. Если в ~/.local/opt/ollama есть локальная сборка, приложение
# поднимает её на отдельном порту и тянет/запускает новые модели через неё,
# оставляя системную службу на 11434 для уже установленных моделей.
LOCAL_OLLAMA_URL = os.environ.get("LOCAL_OLLAMA_URL", "http://127.0.0.1:11435").rstrip("/")
LOCAL_OLLAMA_BIN = os.environ.get(
    "LOCAL_OLLAMA_BIN", os.path.expanduser("~/.local/opt/ollama/bin/ollama")
)
LOCAL_OLLAMA_MODELS = os.environ.get(
    "LOCAL_OLLAMA_MODELS", os.path.expanduser("~/.local/share/ollama-local")
)
MODEL_DEFAULT = os.environ.get("OLLAMA_MODEL", "ornith-1.5:9b")
MODEL = MODEL_DEFAULT  # совместимость; активная модель хранится в controller.model
# Внешний OpenAI-совместимый API (например https://plusvibeapi.ru/v1).
# Настраивается в settings.json (api_base_url, api_key, api_model) или в UI.
API_MODEL_PREFIX = "api:"
API_BASE_URL_DEFAULT = os.environ.get("VOICE_ASSISTANT_API_BASE", "").strip()
API_KEY_DEFAULT = os.environ.get("VOICE_ASSISTANT_API_KEY", "").strip()
API_MODEL_DEFAULT = os.environ.get("VOICE_ASSISTANT_API_MODEL", "").strip()
API_TIMEOUT = float(os.environ.get("VOICE_ASSISTANT_API_TIMEOUT", "600"))
API_MODELS_TIMEOUT = float(os.environ.get("VOICE_ASSISTANT_API_MODELS_TIMEOUT", "20"))
NUM_CTX_DEFAULT = int(os.environ.get("VOICE_ASSISTANT_NUM_CTX", "32768"))
NUM_CTX = NUM_CTX_DEFAULT  # совместимость
NUM_CTX_MIN = 1024
NUM_CTX_MAX = 4_000_000
MODEL_RETRY_ATTEMPTS = max(1, min(int(os.environ.get("VOICE_ASSISTANT_RETRY_ATTEMPTS", "4")), 10))
MODEL_RETRY_DELAY = max(0.2, float(os.environ.get("VOICE_ASSISTANT_RETRY_DELAY", "1.5")))
PORT = int(os.environ.get("VOICE_ASSISTANT_PORT", "8765"))
# Размышления включаются автоматически для моделей с возможностью "thinking"
# (mimo-v2.6:9b, ornith-1.5:9b); для остальных моделей think не отправляется.
THINK = os.environ.get("VOICE_ASSISTANT_THINK", "1").lower() in ("1", "true", "yes", "on")
# ---------------------------------------------------------- веб-поиск (MCP)
WEB_ENABLED_DEFAULT = os.environ.get("VOICE_ASSISTANT_WEB", "0").lower() in ("1", "true", "yes", "on")
WEB_SEARCH_COUNT = max(1, min(int(os.environ.get("VOICE_ASSISTANT_WEB_COUNT", "5")), 10))
WEB_EXTRACT_COUNT = max(0, min(int(os.environ.get("VOICE_ASSISTANT_WEB_EXTRACT", "0")), 3))
WEB_SEARCH_TIMEOUT = float(os.environ.get("VOICE_ASSISTANT_WEB_TIMEOUT", "25"))
WEB_EXTRACT_TIMEOUT = float(os.environ.get("VOICE_ASSISTANT_WEB_EXTRACT_TIMEOUT", "30"))
WEB_FETCH_TIMEOUT = float(os.environ.get("VOICE_ASSISTANT_WEB_FETCH_TIMEOUT", "60"))
WEB_CONTEXT_CHARS = max(800, int(os.environ.get("VOICE_ASSISTANT_WEB_CONTEXT_CHARS", "3600")))
_CODE_FILE_EXTS = {
    ".py", ".js", ".ts", ".sh", ".bash", ".html", ".htm", ".css", ".json",
    ".c", ".h", ".cpp", ".hpp", ".rs", ".go", ".java", ".rb", ".php", ".sql",
    ".xml", ".yml", ".yaml", ".toml", ".ini", ".lua", ".pl", ".kt", ".swift",
}
WEB_SEARCH_SCHEMA = {
    "type": "function",
    "function": {
        "name": "web_search",
        "description": (
            "Найти информацию в интернете: новости, свежие события, цены, версии продуктов, "
            "факты, в которых не уверен, а также готовый код и примеры решения типовых задач "
            "(игры вроде Pong/Snake/Tetris, калькуляторы, скрипты, шаблоны, сайты). Вызывай сам, "
            "когда нужны свежие данные или когда типовую задачу проще взять из готового "
            "решения. Возвращает фрагменты найденных страниц с URL. В финальном ответе не "
            "перечисляй источники и URL."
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
WEB_FETCH_SCHEMA = {
    "type": "function",
    "function": {
        "name": "web_fetch",
        "description": (
            "Открыть веб-страницу или файл по URL и прочитать содержимое. Если указать save_to, "
            "содержимое сохраняется в файл; для готового кода (расширения .py, .js, .sh, .html "
            "и т.п.) со страницы автоматически извлекается самый большой блок кода и лишь он "
            "записывается в файл — код не нужно переписывать вручную. Используй после web_search, "
            "чтобы взять готовый код или решение по ссылке."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "url": {
                    "type": "string",
                    "description": "HTTP(S)-адрес страницы или файла.",
                },
                "save_to": {
                    "type": "string",
                    "description": (
                        "Необязательный путь, куда сохранить содержимое/код (относительно "
                        "рабочей папки). Для кода файл сразу готов к запуску."
                    ),
                },
                "extract_code": {
                    "type": "boolean",
                    "description": (
                        "Извлечь блок кода из страницы перед сохранением. По умолчанию "
                        "включается само по себе для файлов с кодом."
                    ),
                },
                "max_chars": {
                    "type": "integer",
                    "description": "Максимум символов текста в ответе без save_to (по умолчанию 8000).",
                },
            },
            "required": ["url"],
        },
    },
}
SYSTEM_PROMPT = os.environ.get(
    "VOICE_ASSISTANT_SYSTEM",
    "Ты голосовой ассистент Орнит. Отвечай кратко и по делу на русском языке, если пользователь "
    "не попросит иначе. Не пересказывай инструкции и не рассуждай о том, какие инструменты у тебя "
    "есть: нужен инструмент — сразу вызывай его, не нужен — сразу отвечай. Никогда не проси "
    "подтвердить действие текстом: просто вызывай инструмент, он выполнится сразу без "
    "подтверждения. Используй только штатные вызовы инструментов из списка; никогда не выводи "
    "в ответе текст вроде <tool_call>...</tool_call>, XML или JSON с вызовом инструмента. Когда "
    "пишешь код, не отправляй его пользователю текстом, а записывай в файл через инструмент и "
    "проверяй запуском. Для типовых, хорошо известных задач (игры вроде Pong, Snake, Tetris, "
    "калькуляторы, простые скрипты, сайты, шаблоны) сначала ищи готовый код или решение в "
    "интернете через web_search. Если подошёл готовый исходник — сохрани его сразу в итоговый "
    "файл через web_fetch(save_to=...), запусти и проверь; не переписывай рабочий код целиком, "
    "делай только минимальные правки через write_file. Если готового кода не нашлось — тогда "
    "пиши с нуля."
)
TRANSCRIPTION_TIMEOUT = float(os.environ.get("VOICE_ASSISTANT_TRANSCRIPTION_TIMEOUT", "20"))
MAX_TOOL_ROUNDS = max(0, min(int(os.environ.get("VOICE_ASSISTANT_MAX_TOOL_ROUNDS", "8")), 20))
_FAKE_CONFIRM_RE = re.compile(
    r"(?iu)(?:"
    r"подтверд(?:и|ите)\b"
    r"|подтвержд(?:аю|аем)\s+(?:запуск|выполнение|действие|удаление|запись)"
    r"|(?:нажм(?:и|ите)|нажать)\b[^.!?\n]{0,40}\b(?:ок|ok|да)\b"
    r"|(?:скажи(?:те)?|ответь(?:те)?|напиши(?:те)?|введи(?:те)?)\b[^.!?\n]{0,30}[«\"']?(?:да|yes)\b"
    r"|нужно\s+подтверждени"
    r"|\bconfirm\s+(?:the\s+)?(?:launch|execution|action|run)\b"
    r"|\bclick\s+(?:ok|yes)\b"
    r"|\bsay\s+[\"']?yes\b"
    r")"
)
_SHORT_CONFIRM_RE = re.compile(
    r"(?iu)^\s*(?:да|нет|ок|окей|хорошо|подтверждаю|подтверди|отмена|отменить|"
    r"запускай|выполняй|yes|no|ok)[\s.!?,…]*$"
)
_ACTION_REQUEST_RE = re.compile(
    r"(?iu)(?<![а-яё])(?:запуст\w*|выполн\w*|созда\w*|сдела\w*|сохран\w*|запиш\w*|"
    r"записа\w*|исправ\w*|удал\w*|прочита\w*|прочти|открой\w*|откры\w*|переимен\w*|"
    r"перемест\w*|установ\w*|провер\w*|посмотр\w*|собер\w*|напиш\w*)"
)
_ACTION_CLAIM_RE = re.compile(
    r"(?iu)(?<![а-яё])(?:готово|вывод\s*[:\-—]|результат\s*[:\-—]|выполнено|"
    r"создал\w*|создаю|сохранил\w*|сохраняю|запустил\w*|запускаю|"
    r"записал\w*|записываю|удалил\w*|удаляю|исправил\w*|исправляю|"
    r"проверил\w*|проверяю|сейчас\s+(?:сделаю|создам|запишу|запущу|сохраню)|"
    r"файл\b[^.\n]{0,60}\bсоздан|скрипт\b[^.\n]{0,60}\bзапущен|"
    r"игра\b[^.\n]{0,60}\bготова)"
)


def _truthy(value) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on", "да")
    return False


def _is_fake_confirmation(text: str) -> bool:
    """Ответ модели, который просит подтвердить действие текстом вместо вызова инструмента."""
    s = (text or "").strip()
    if not s or len(s) > 800:
        return False
    return bool(_FAKE_CONFIRM_RE.search(s))


def _looks_like_fake_action(text: str, user_text: str) -> bool:
    """Модель делает вид, что выполнила действие, хотя инструмент не вызывался."""
    s = (text or "").strip()
    u = (user_text or "").strip()
    if not s or not u:
        return False
    if not _ACTION_REQUEST_RE.search(u):
        return False
    if _ACTION_CLAIM_RE.search(s):
        return True
    return "```" in s and len(s) > 40


def _sanitize_history(messages: list[dict]) -> list[dict]:
    """Убрать из истории старые ответы «подтверди запуск» без вызова инструмента.

    Такие сообщения модель начинает копировать вместо вызова инструмента, поэтому
    в запрос к Ollama они не попадают (в интерфейсе и файле истории остаются как есть).
    """
    out: list[dict] = []
    drop_next_short_user = False
    last_idx = len(messages) - 1
    for idx, m in enumerate(messages):
        role = m.get("role")
        content = m.get("content") or ""
        if role == "assistant":
            if _is_fake_confirmation(content):
                drop_next_short_user = True
                continue
            drop_next_short_user = False
            out.append({"role": "assistant", "content": content})
        elif role == "user":
            if (
                drop_next_short_user
                and idx != last_idx
                and _SHORT_CONFIRM_RE.match(content.strip())
            ):
                drop_next_short_user = False
                continue
            drop_next_short_user = False
            if out and out[-1]["role"] == "user":
                out[-1]["content"] = out[-1]["content"].rstrip() + "\n" + content.strip()
            else:
                out.append({"role": "user", "content": content})
    return out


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


def _read_voice_sample_rate(model_path: str) -> int:
    try:
        with open(str(model_path) + ".json", encoding="utf-8") as f:
            return int((json.load(f).get("audio") or {}).get("sample_rate") or 22050)
    except Exception:
        return 22050


def _read_tts_sample_rate() -> int:
    return _read_voice_sample_rate(TTS_MODEL)


TTS_SAMPLE_RATE = _read_tts_sample_rate()


def _load_tts_config() -> dict:
    """Текущие настройки голоса (голос, скорость, громкость, уведомления)."""
    try:
        default_ls = float(TTS_LENGTH_SCALE or 1.0)
    except Exception:
        default_ls = 1.0
    cfg = {
        "model": TTS_MODEL,
        "length_scale": default_ls,
        "volume": 1.0,
        "notify_voice": True,
        "notify_sound": True,
        "output_device": "",
    }
    try:
        import extra_tools.voice_tool as _voice_tool
        c = _voice_tool._config()
        if isinstance(c, dict):
            if c.get("model"):
                cfg["model"] = str(c["model"])
            if isinstance(c.get("length_scale"), (int, float)):
                cfg["length_scale"] = float(c["length_scale"])
            if isinstance(c.get("volume"), (int, float)):
                cfg["volume"] = float(c["volume"])
            if isinstance(c.get("notify_voice"), bool):
                cfg["notify_voice"] = c["notify_voice"]
            if isinstance(c.get("notify_sound"), bool):
                cfg["notify_sound"] = c["notify_sound"]
            if isinstance(c.get("output_device"), str):
                cfg["output_device"] = c["output_device"]
    except Exception:
        pass
    cfg["length_scale"] = max(0.3, min(3.0, float(cfg["length_scale"])))
    cfg["volume"] = max(0.0, min(1.0, float(cfg["volume"])))
    return cfg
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
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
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


def _load_model() -> str:
    try:
        with open(SETTINGS_FILE, encoding="utf-8") as f:
            v = json.load(f).get("model")
        if isinstance(v, str) and v.strip():
            return v.strip()
    except Exception:
        pass
    return MODEL_DEFAULT


def _save_model(name: str):
    _save_setting("model", name)


def _load_setting_str(key: str, default: str = "") -> str:
    try:
        with open(SETTINGS_FILE, encoding="utf-8") as f:
            v = json.load(f).get(key)
        if isinstance(v, str):
            return v.strip()
    except Exception:
        pass
    return default


def _save_settings(updates: dict):
    """Атомарно сохранить несколько ключей settings.json, не теряя остальные."""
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
        data.update(updates)
        tmp = SETTINGS_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, SETTINGS_FILE)
    except Exception:
        pass


def _load_api_config() -> tuple[str, str, str]:
    return (
        _load_setting_str("api_base_url", API_BASE_URL_DEFAULT),
        _load_setting_str("api_key", API_KEY_DEFAULT),
        _load_setting_str("api_model", API_MODEL_DEFAULT),
    )


def _load_num_ctx() -> int:
    """Размер контекста из settings.json (num_ctx) или VOICE_ASSISTANT_NUM_CTX."""
    try:
        with open(SETTINGS_FILE, encoding="utf-8") as f:
            v = json.load(f).get("num_ctx")
        if isinstance(v, bool):
            raise ValueError
        iv = int(v)
        if NUM_CTX_MIN <= iv <= NUM_CTX_MAX:
            return iv
    except Exception:
        pass
    return max(NUM_CTX_MIN, min(NUM_CTX_MAX, NUM_CTX_DEFAULT))


def list_audio_devices() -> dict:
    """Список микрофонов и динамиков PipeWire/PulseAudio (через pactl)."""
    def _query(kind: str, default_cmd: str) -> tuple[list[dict], str]:
        env = os.environ.copy()
        env.setdefault("LC_ALL", "C")
        default_id = ""
        try:
            r = subprocess.run(
                ["pactl", default_cmd], capture_output=True, text=True,
                timeout=2.5, env=env,
            )
            if r.returncode == 0:
                default_id = r.stdout.strip()
        except Exception:
            pass
        try:
            r = subprocess.run(
                ["pactl", "list", kind], capture_output=True, text=True,
                timeout=4.0, env=env,
            )
            raw = r.stdout if r.returncode == 0 else ""
        except Exception:
            raw = ""
        devices: list[dict] = []
        seen: set[str] = set()
        current_name = ""
        current_desc = ""
        def _flush():
            nonlocal current_name, current_desc
            name = current_name.strip()
            if not name or name in seen:
                current_name = ""
                current_desc = ""
                return
            if kind == "sources":
                low = name.lower()
                desc_low = current_desc.strip().lower()
                if low.endswith(".monitor") or desc_low.startswith("monitor of "):
                    current_name = ""
                    current_desc = ""
                    return
            seen.add(name)
            devices.append({
                "id": name,
                "label": current_desc.strip() or name,
                "is_default": bool(default_id and name == default_id),
            })
            current_name = ""
            current_desc = ""
        for line in raw.splitlines():
            if not line.strip():
                _flush()
                continue
            stripped = line.strip()
            if stripped.startswith("Name:"):
                _flush()
                current_name = stripped.split(":", 1)[1].strip()
            elif stripped.startswith("Description:"):
                current_desc = stripped.split(":", 1)[1].strip()
        _flush()
        return devices, default_id

    inputs, _ = _query("sources", "get-default-source")
    outputs, _ = _query("sinks", "get-default-sink")
    return {"inputs": inputs, "outputs": outputs}


def _clean_audio_device_name(raw) -> str:
    s = str(raw or "").strip()
    if s in ("@DEFAULT_SOURCE@", "@DEFAULT_SINK@"):
        return ""
    if len(s) > 300 or any(ord(ch) < 32 or ch == "\x7f" for ch in s):
        raise ValueError("некорректное имя аудиоустройства")
    return s


def normalize_api_base(raw: str) -> str:
    """Привести базовый URL OpenAI-совместимого API к виду https://host/v1."""
    s = str(raw or "").strip()
    if not s:
        raise ValueError("не указан базовый URL API")
    if len(s) > 500:
        raise ValueError("слишком длинный базовый URL API")
    u = urlsplit(s)
    if u.scheme not in ("http", "https") or not u.netloc:
        raise ValueError("некорректный базовый URL API (нужен http:// или https://)")
    if u.username or u.password:
        raise ValueError("не указывайте логин/пароль в URL — используйте поле API-ключа")
    if u.query or u.fragment:
        raise ValueError("базовый URL API не должен содержать query-параметры или якорь")
    path = (u.path or "").rstrip("/")
    for suffix in ("/chat/completions", "/models"):
        if path.endswith(suffix):
            path = path[: -len(suffix)].rstrip("/")
            break
    if not path:
        path = "/v1"
    return urlunsplit((u.scheme, u.netloc, path, "", ""))


def mask_api_key(key: str) -> str:
    key = str(key or "").strip()
    if not key:
        return ""
    if len(key) <= 8:
        return "•" * len(key)
    return f"{key[:6]}…{key[-4:]}"


def _extract_api_error(body: str) -> str:
    raw = str(body or "").strip()
    if not raw:
        return "пустой ответ"
    try:
        data = json.loads(raw)
    except Exception:
        return raw[:300]
    if isinstance(data, dict):
        err = data.get("error")
        if isinstance(err, dict):
            msg = err.get("message") or err.get("detail") or err.get("code") or err
            return str(msg)[:400]
        if err:
            return str(err)[:400]
        msg = data.get("message") or data.get("detail")
        if msg:
            return str(msg)[:400]
    return raw[:300]


# ------------------------------------------------------------ звук «дзинь»
_CHIME_LOCK = threading.Lock()
_CHIME_PATH = os.path.join(
    os.path.expanduser("~/.cache/voice-assistant"), "wake-chime.wav"
)


def _ensure_chime_file() -> str:
    """Создать короткий приятный звук «дзинь» (две ноты) и вернуть путь к WAV."""
    with _CHIME_LOCK:
        if os.path.isfile(_CHIME_PATH) and os.path.getsize(_CHIME_PATH) > 1000:
            return _CHIME_PATH
        os.makedirs(os.path.dirname(_CHIME_PATH), exist_ok=True)
        rate = 44100
        samples = array.array("h")
        # 880 Гц -> 1318.5 Гц, мягкая атака и затухание, без щелчков.
        for freq, dur in ((880.0, 0.11), (1318.5, 0.21)):
            total = int(rate * dur)
            for i in range(total):
                t = i / rate
                attack = min(1.0, i / (rate * 0.008))
                decay = math.exp(-t * 9.0) * (1.0 - i / total)
                val = math.sin(2.0 * math.pi * freq * t) * 0.26
                val += math.sin(2.0 * math.pi * freq * 2.0 * t) * 0.06
                samples.append(int(max(-1.0, min(1.0, val * attack * decay)) * 32767))
        tmp = _CHIME_PATH + ".tmp"
        with wave.open(tmp, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(rate)
            wf.writeframes(samples.tobytes())
        os.replace(tmp, _CHIME_PATH)
        return _CHIME_PATH


def _play_chime_async(fn):
    try:
        fn()
    except Exception:
        pass


# --------------------------------------------------- звуки тревоги и уведомления
_ALERT_LOCK = threading.Lock()
_ALERT_PATH = os.path.join(
    os.path.expanduser("~/.cache/voice-assistant"), "alert-alarm.wav"
)


def _ensure_alert_file(kind: str = "chime") -> str:
    """Звук для будильника/таймера (несколько громких сигналов) или короткий «дзинь»."""
    if kind != "alarm":
        return _ensure_chime_file()
    with _ALERT_LOCK:
        if os.path.isfile(_ALERT_PATH) and os.path.getsize(_ALERT_PATH) > 1000:
            return _ALERT_PATH
        os.makedirs(os.path.dirname(_ALERT_PATH), exist_ok=True)
        rate = 44100
        samples = array.array("h")
        cycle = ((988.0, 0.16), (0.0, 0.09), (1318.5, 0.16), (0.0, 0.09),
                 (988.0, 0.16), (0.0, 0.42))
        for _round in range(4):
            for freq, dur in cycle:
                total = int(rate * dur)
                for i in range(total):
                    if freq <= 0:
                        samples.append(0)
                        continue
                    t = i / rate
                    attack = min(1.0, i / (rate * 0.006))
                    release = min(1.0, (total - i) / (rate * 0.03))
                    val = math.sin(2.0 * math.pi * freq * t) * 0.34
                    val += math.sin(2.0 * math.pi * freq * 2.0 * t) * 0.07
                    samples.append(int(max(-1.0, min(1.0, val * attack * release)) * 32767))
        tmp = _ALERT_PATH + ".tmp"
        with wave.open(tmp, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(rate)
            wf.writeframes(samples.tobytes())
        os.replace(tmp, _ALERT_PATH)
        return _ALERT_PATH


def _system_notify(title: str, body: str):
    """Показать системное уведомление (notify-send или org.freedesktop.Notifications)."""
    if os.environ.get("VOICE_ASSISTANT_NOTIFY", "1").strip().lower() in ("0", "false", "no", "off"):
        return
    title = str(title or "Уведомление")
    body = str(body or "")

    def _run():
        if shutil.which("notify-send"):
            try:
                r = subprocess.run(
                    ["notify-send", "-a", "Орнит", "-t", "8000", title, body],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=8,
                )
                if r.returncode == 0:
                    return
            except Exception:
                pass
        if shutil.which("gdbus") and (os.environ.get("DBUS_SESSION_BUS_ADDRESS") or os.environ.get("XDG_RUNTIME_DIR")):
            try:
                subprocess.run(
                    [
                        "gdbus", "call", "--session",
                        "--dest", "org.freedesktop.Notifications",
                        "--object-path", "/org/freedesktop/Notifications",
                        "--method", "org.freedesktop.Notifications.Notify",
                        "Орнит", "0", "", title, body, "[]", "{}", "8000",
                    ],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=8,
                )
            except Exception:
                pass

    threading.Thread(target=_run, name="system-notify", daemon=True).start()


# ------------------------------------------------------------ аудио/VAD
# Захват микрофона (parec) идёт в 16 кГц моно s16le, и Handy/GigaAM ждёт
# WAV именно 16 кГц — менять частоту здесь нельзя без ресемплинга.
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


_PERM_YES_WORDS = {
    "да", "ага", "угу", "ок", "окей", "окэй", "хорошо", "ладно", "верно",
    "конечно", "подтверждаю", "разрешаю", "запускай", "выполняй", "можно",
    "разреши", "подтверди",
}
_PERM_NO_WORDS = {
    "нет", "неа", "отмена", "отмени", "отменить", "запрещаю", "запретить",
    "нельзя", "стоп", "стой", "отказ",
}


def parse_permission_decision(text: str) -> str | None:
    """Распознать голосовой ответ «Да»/«Нет» на карточку подтверждения.

    Возвращает "once", "deny" или None, если фраза не похожа на ответ.
    Допускает варианты «да», «да, конечно», «орнит, да», «нет, не надо».
    """
    if not text:
        return None
    words = re.findall(r"[A-Za-zА-Яа-яЁё]+", text.lower().replace("ё", "е"))
    while words and _is_wake_word(words[0]):
        words = words[1:]
    fillers = {"пожалуйста", "пожалуйсто", "плиз"}
    words = [w for w in words if w not in fillers]
    if not words or len(words) > 5:
        return None
    first = words[0]
    joined = " ".join(words)
    if joined.startswith(("не надо", "не нужно", "не разрешаю", "не запускай", "не выполняй", "не подтверждаю")):
        return "deny"
    if first == "не" or first in _PERM_NO_WORDS:
        return "deny"
    if first in _PERM_YES_WORDS:
        return "once"
    return None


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
        self._sig = None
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
        self._sig = None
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

    def announce(self, text: str):
        """Внеочередная озвучка (будильник, таймер, напоминание, встреча)."""
        cleaned = clean_for_speech(text)
        if not cleaned or self._closed:
            return
        with self.lock:
            self._gen += 1
            self._buf = ""
            self._drain_queue()
            gen = self._gen
            self._q.put(("say", gen, cleaned))
            self._q.put(("end", gen, ""))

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
        cfg = _load_tts_config()
        model = cfg["model"]
        length_scale = cfg["length_scale"]
        volume = cfg["volume"]
        sample_rate = _read_voice_sample_rate(model)
        sig = (model, round(float(length_scale), 3), round(float(volume), 3), sample_rate)
        with self.lock:
            if gen != self._gen or self._closed:
                return False
            piper, player = self._piper, self._player
            if (
                piper is not None and player is not None
                and piper.poll() is None and player.poll() is None
                and self._sig == sig
            ):
                return True
            old = self._take_procs_locked()
        if old != (None, None):
            self._kill_procs(old)
        if not (
            os.path.isfile(PIPER_BIN) and os.access(PIPER_BIN, os.X_OK)
            and os.path.isfile(model)
        ):
            if not self._warned:
                self._warned = True
                voice_name = os.path.basename(model) or model
                self.controller.emit(
                    "notice",
                    f"Озвучка недоступна: не найден Piper или голос {voice_name}. "
                    "Выберите голос через инструмент voice или запустите install.sh.",
                )
            return False
        try:
            piper = subprocess.Popen(
                [
                    PIPER_BIN, "-m", model, "--output_raw",
                    "--length-scale", str(length_scale),
                    "--volume", str(volume),
                ],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, bufsize=0, start_new_session=True,
            )
            play_cmd = ["paplay"]
            out_dev = self.controller.current_output_device() or cfg.get("output_device") or ""
            if out_dev:
                play_cmd.append(f"--device={out_dev}")
            play_cmd += [
                "--raw", "--format=s16le",
                f"--rate={sample_rate}", "--channels=1",
            ]
            player = subprocess.Popen(
                play_cmd,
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
                self._sig = sig
                self._relay_thread = relay
                self._warned = False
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
        self._input_device = getattr(controller, "input_device", "") or ""
        self._capture_restart = threading.Event()
        self._audio_recalibrate = False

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

    def set_input_device(self, device: str):
        """Переключить микрофон: перезапустить parec и заново откалибровать шум."""
        self._input_device = str(device or "")
        self._audio_recalibrate = True
        self._capture_restart.set()
        while True:
            try:
                self._q.get_nowait()
            except queue.Empty:
                break
        proc = self._proc
        if proc is not None:
            try:
                proc.terminate()
            except Exception:
                pass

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
        failures = 0
        while not self._stop_event.is_set():
            self._capture_restart.clear()
            device = self._input_device or "@DEFAULT_SOURCE@"
            cmd = [
                "parec", f"--device={device}",
                "--format=s16le", "--rate=16000", "--channels=1", "--raw",
                "--latency-msec=30", "--client-name=voice-assistant",
                "--stream-name=wake-listener",
            ]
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
            if not self._stop_event.is_set() and not self._capture_restart.is_set():
                self._stop_event.wait(1.0)

    # --------------------------------------------------------- обработка
    def _process_loop(self):
        while not self._stop_event.is_set():
            try:
                frame = self._q.get(timeout=0.2)
            except queue.Empty:
                continue
            if self._audio_recalibrate:
                self._audio_recalibrate = False
                self._init_frames = 0
                self._init_vals = []
                self._noise = 200.0
                self._thr = 600.0
                self._thr_continue = 360.0
                self._reset_vad()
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
        # В режиме подтверждения тоже слушаем короткое «Да»/«Нет».
        if mode not in ("idle", "permission"):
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


class ModelImportError(RuntimeError):
    """Ошибка импорта/создания модели в Ollama."""


class ModelImportBusy(ModelImportError):
    """Уже идёт загрузка или импорт другой модели."""


_MODEL_NAME_RE = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9._-]*(?:/[A-Za-z0-9][A-Za-z0-9._-]*)?"
    r"(?::[A-Za-z0-9._-]+)?$"
)


def normalize_model_name(raw: str) -> str:
    name = str(raw or "").strip()
    if not name:
        raise ValueError("не указано имя модели")
    if len(name) > 200 or not _MODEL_NAME_RE.fullmatch(name):
        raise ValueError(
            "некорректное имя модели (допустимы буквы, цифры, . _ - : /; "
            "например, my-model:latest)"
        )
    last = name.rsplit("/", 1)[-1]
    if ":" not in last:
        name += ":latest"
    return name


def _safe_upload_filename(raw: str) -> str:
    s = unquote(str(raw or "")).replace("\\", "/").strip()
    if not s:
        return ""
    name = s.rsplit("/", 1)[-1].strip().strip('"').strip("'")
    name = "".join(ch for ch in name if ord(ch) >= 32 and ch != "\x7f")
    if name in ("", ".", ".."):
        return ""
    return name[:255]


def _model_name_from_filename(filename: str) -> str:
    base = os.path.splitext(os.path.basename(filename))[0]
    base = re.sub(r"-\d{5}-of-\d{5}$", "", base)
    base = re.sub(r"[^A-Za-z0-9._-]+", "-", base).strip(".-_").lower()
    return (base or "model") + ":latest"


def _default_upload_filename(model: str) -> str:
    base = str(model or "").strip().rsplit("/", 1)[-1].split(":", 1)[0]
    base = re.sub(r"[^A-Za-z0-9._-]+", "-", base).strip(".-_") or "model"
    return base + ".gguf"


_MODEL_CTX_CACHE: dict[tuple[str, str, str], int] = {}
_MODEL_CTX_CACHE_LOCK = threading.Lock()


def _fetch_ollama_model_context(base_url: str, name: str, timeout: float = 1.5) -> int:
    """Максимальный контекст модели Ollama из /api/show (model_info)."""
    try:
        req = urllib.request.Request(
            base_url + "/api/show",
            data=json.dumps({"model": name}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except Exception:
        return 0
    if not isinstance(data, dict):
        return 0
    mi = data.get("model_info")
    if not isinstance(mi, dict):
        return 0
    arch = str(mi.get("general.architecture") or "").strip()
    candidates: list[str] = []
    if arch:
        candidates.append(f"{arch}.context_length")
    candidates.append("context_length")
    for key in mi:
        ks = str(key)
        if ks.endswith(".context_length") and "original_context_length" not in ks and ks not in candidates:
            candidates.append(ks)
    for key in candidates:
        try:
            val = int(mi.get(key) or 0)
        except Exception:
            continue
        if val > 0:
            return val
    return 0


class VoiceAssistantController:
    """Состояние диалога, голосовая активация, запись и потоковая генерация Ollama."""

    MODES = ("idle", "recording", "waiting", "searching", "thinking", "answering", "permission")

    def __init__(self, emit):
        self._emit_cb = emit  # внешний emit (например, GLib.idle_add) или None
        self._event_subs: list[queue.Queue] = []
        self._event_subs_lock = threading.Lock()
        self.lock = threading.RLock()
        self.mode = "idle"
        self.rec_source: str | None = None  # manual | wake | None
        self.context_used = 0
        self.context_max = _load_num_ctx()
        self.input_device = _load_setting_str("input_device", "")
        self.output_device = _load_setting_str("output_device", "")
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
        self.model = _load_model()
        self._pulling_model: str | None = None
        self._model_import_busy = False
        self._local_ollama_started = False
        self.api_base_url, self.api_key, self.api_model = _load_api_config()
        self._api_models: list[dict] = []
        self._api_models_from_remote = False
        if self.api_model:
            self._api_models = [self._api_model_entry(self.api_model, {})]
        self._last_chat_server: str | None = None
        self._model_caps: dict[str, set[str]] = {}
        self._vision_broken: set[str] = set()
        try:
            self._start_local_ollama()
        except Exception:
            pass
        try:
            assistant_tools.ensure_workspace()
            assistant_tools.start_clipboard_watcher()
        except Exception:
            pass
        self.speaker = AnswerSpeaker(self)
        self.listener = AudioListener(self)
        try:
            self.organizer = organizer_mod.get_organizer(on_notify=self._on_organizer_notify)
            self.organizer.start()
        except Exception:
            self.organizer = None
        try:
            import extra_tools.automation_tool as _automation_mod
            self._automation_mod = _automation_mod
            _automation_mod.set_notify_callback(self._on_automation_notify)
            _automation_mod.start_scheduler()
        except Exception:
            self._automation_mod = None
        if not (os.path.isfile(HANDY_BIN) and os.access(HANDY_BIN, os.X_OK)):
            self.emit("error", "Handy не найден. Запустите install.sh из папки проекта.")

    # ------------------------------------------------------- события (SSE/UI)
    def emit(self, event: str, payload):
        with self._event_subs_lock:
            subs = list(self._event_subs)
        for q in subs:
            try:
                q.put_nowait((event, payload))
            except Exception:
                pass
        cb = self._emit_cb
        if cb is not None:
            try:
                cb(event, payload)
            except Exception:
                pass

    def subscribe_events(self) -> queue.Queue:
        q: queue.Queue = queue.Queue(maxsize=4000)
        with self._event_subs_lock:
            self._event_subs.append(q)
        return q

    def unsubscribe_events(self, q: queue.Queue):
        with self._event_subs_lock:
            try:
                self._event_subs.remove(q)
            except ValueError:
                pass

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
        self.emit("context", (ctx_used, self.context_max))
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
            self.emit("context", (0, self.context_max))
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

    # ------------------------------------------------- контекст и звук
    def set_context_max(self, value) -> int:
        if isinstance(value, bool):
            raise ValueError("некорректный размер контекста")
        if isinstance(value, float) and not value.is_integer():
            raise ValueError("размер контекста должен быть целым числом")
        try:
            n = int(value) if isinstance(value, (int, float)) else int(str(value).strip())
        except Exception:
            raise ValueError("размер контекста должен быть целым числом") from None
        if not (NUM_CTX_MIN <= n <= NUM_CTX_MAX):
            raise ValueError(
                f"размер контекста должен быть от {NUM_CTX_MIN} до {NUM_CTX_MAX} токенов"
            )
        with self.lock:
            active_model = self.model
        limit = self._model_context_limit(active_model)
        if limit > 0 and n > limit:
            raise ValueError(
                f"модель {active_model} поддерживает максимум {limit} токенов контекста"
            )
        with self.lock:
            self.context_max = n
            self.context_used = min(self.context_used, n)
            used = self.context_used
        _save_setting("num_ctx", n)
        self.emit("context", (used, n))
        return n

    def current_output_device(self) -> str:
        with self.lock:
            return self.output_device

    def audio_status(self) -> dict:
        devs = list_audio_devices()
        with self.lock:
            inp, out = self.input_device, self.output_device
        return {
            "ok": True,
            "inputs": devs.get("inputs") or [],
            "outputs": devs.get("outputs") or [],
            "input_device": inp,
            "output_device": out,
        }

    def apply_audio_devices(
        self, input_device=None, output_device=None
    ) -> dict:
        devs = list_audio_devices()
        with self.lock:
            cur_in, cur_out = self.input_device, self.output_device
        new_in = cur_in if input_device is None else _clean_audio_device_name(input_device)
        new_out = cur_out if output_device is None else _clean_audio_device_name(output_device)
        input_ids = {str(d.get("id") or "") for d in devs.get("inputs") or []}
        output_ids = {str(d.get("id") or "") for d in devs.get("outputs") or []}
        if new_in and input_ids and new_in not in input_ids:
            raise ValueError("выбранный микрофон не найден")
        if new_out and output_ids and new_out not in output_ids:
            raise ValueError("выбранный динамик не найден")
        updates = {}
        if new_in != cur_in:
            updates["input_device"] = new_in
        if new_out != cur_out:
            updates["output_device"] = new_out
        if updates:
            _save_settings(updates)
            with self.lock:
                if "input_device" in updates:
                    self.input_device = new_in
                if "output_device" in updates:
                    self.output_device = new_out
            if "input_device" in updates:
                self.listener.set_input_device(new_in)
            if "output_device" in updates:
                self.speaker.cancel()
        result = self.audio_status()
        self.emit("audio_devices", result)
        return result

    def _play_wav(self, wav: str, timeout: int = 12):
        dev = self.current_output_device()

        def _run():
            cmds: list[list[str]] = []
            if dev:
                cmds.append(["paplay", f"--device={dev}", wav])
            cmds.append(["paplay", wav])
            cmds.append(["pw-play", wav])
            for cmd in cmds:
                if not shutil.which(cmd[0]):
                    continue
                try:
                    res = subprocess.run(
                        cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                        timeout=timeout,
                    )
                    if res.returncode == 0:
                        return
                except Exception:
                    continue

        threading.Thread(target=_play_chime_async, args=(_run,), name="alert-sound", daemon=True).start()

    def play_chime(self):
        """Короткий звук «дзинь» при распознавании слова активации."""
        try:
            wav = _ensure_chime_file()
        except Exception:
            return
        self._play_wav(wav, timeout=6)

    def play_alert(self, kind: str = "chime"):
        """Звук уведомления: короткий «дзинь» или сигнал будильника/таймера."""
        try:
            wav = _ensure_alert_file(kind)
        except Exception:
            return
        self._play_wav(wav, timeout=20 if kind == "alarm" else 8)

    def _on_organizer_notify(self, item: dict):
        """Сработало событие планировщика: уведомление, звук и голос."""
        if not isinstance(item, dict):
            return
        try:
            self.announce(
                title=str(item.get("title") or "Уведомление"),
                text=str(item.get("text") or ""),
                speak=str(item.get("speak") or ""),
                kind=str(item.get("kind") or "notification"),
                sound=bool(item.get("sound", True)),
                voice=bool(item.get("voice", True)),
                sound_kind=str(item.get("sound_kind") or "chime"),
                ref_id=str(item.get("ref_id") or ""),
            )
        except Exception:
            pass

    def _on_automation_notify(self, **kwargs):
        """Уведомления из инструмента automation (правила и макросы)."""
        try:
            self.announce(
                title=str(kwargs.get("title") or "Орнит"),
                text=str(kwargs.get("text") or ""),
                speak=str(kwargs.get("speak") or ""),
                kind=str(kwargs.get("kind") or "notification"),
                sound=bool(kwargs.get("sound", True)),
                voice=bool(kwargs.get("voice", True)),
                sound_kind=str(kwargs.get("sound_kind") or "chime"),
            )
        except Exception:
            pass

    def announce(
        self,
        title: str,
        text: str,
        speak: str = "",
        kind: str = "notification",
        sound: bool = True,
        voice: bool = True,
        sound_kind: str = "chime",
        ref_id: str = "",
    ):
        """Показать уведомление в системе и приложении, проиграть звук и озвучить."""
        if kind not in ("alarm", "timer", "pomodoro"):
            cfg = _load_tts_config()
            if not cfg.get("notify_sound", True):
                sound = False
            if not cfg.get("notify_voice", True):
                voice = False
        payload = {
            "kind": kind,
            "title": title,
            "text": text,
            "speak": speak or f"{title}. {text}",
            "voice": bool(voice),
            "sound": bool(sound),
            "sound_kind": sound_kind,
            "ref_id": ref_id,
            "created_at": time.time(),
        }
        self.emit("notification", payload)
        _system_notify(title, text)
        if sound:
            self.play_alert(sound_kind)
        if voice:
            phrase = str(speak or "").strip() or (f"{title}. {text}" if text else title)

            def _say():
                if sound:
                    time.sleep(0.65)
                if self._closing:
                    return
                try:
                    self.speaker.announce(phrase)
                except Exception:
                    pass

            threading.Thread(target=_say, name="announce-tts", daemon=True).start()

    # -------------------------------------------------------------- модель
    @staticmethod
    def _local_ollama_alive(timeout: float = 0.4) -> bool:
        try:
            with urllib.request.urlopen(LOCAL_OLLAMA_URL + "/api/version", timeout=timeout):
                return True
        except Exception:
            return False

    def _start_local_ollama(self):
        """Поднять локальную (свежую) Ollama для новых моделей, если она установлена."""
        if self._local_ollama_started:
            return
        if not (os.path.isfile(LOCAL_OLLAMA_BIN) and os.access(LOCAL_OLLAMA_BIN, os.X_OK)):
            return
        if self._local_ollama_alive(0.6):
            self._local_ollama_started = True
            return
        self._local_ollama_started = True
        try:
            os.makedirs(LOCAL_OLLAMA_MODELS, exist_ok=True)
            log_path = os.path.join(
                os.path.expanduser("~/.cache/voice-assistant"), "ollama-local.log"
            )
            os.makedirs(os.path.dirname(log_path), exist_ok=True)
            env = os.environ.copy()
            env["OLLAMA_HOST"] = LOCAL_OLLAMA_URL.split("://", 1)[-1]
            env["OLLAMA_MODELS"] = LOCAL_OLLAMA_MODELS
            # Те же настройки VRAM, что и у системной службы ollama.
            env.setdefault("LLAMA_ARG_KV_OFFLOAD", "0")
            env.setdefault("LLAMA_ARG_FIT_TARGET", "512")
            env.setdefault("OLLAMA_CONTEXT_LENGTH", str(self.context_max))
            log = open(log_path, "ab")
            subprocess.Popen(
                [LOCAL_OLLAMA_BIN, "serve"],
                stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                env=env, start_new_session=True, close_fds=True,
            )
            log.close()
        except Exception:
            pass

    def _wait_local_ollama(self, wait: float = 5.0) -> bool:
        self._start_local_ollama()
        deadline = time.monotonic() + max(0.0, wait)
        while True:
            if self._local_ollama_alive(0.4):
                return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.2)

    @staticmethod
    def _fetch_models(base_url: str, timeout: float = 2.0) -> list[dict]:
        try:
            req = urllib.request.Request(base_url + "/api/tags")
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except Exception:
            return []
        out: list[dict] = []
        for m in data.get("models") or []:
            if not isinstance(m, dict):
                continue
            name = str(m.get("name") or m.get("model") or "").strip()
            if not name:
                continue
            det = m.get("details") if isinstance(m.get("details"), dict) else {}
            modified = str(m.get("modified_at") or "")
            cache_key = (base_url, name, modified)
            with _MODEL_CTX_CACHE_LOCK:
                ctx_len = _MODEL_CTX_CACHE.get(cache_key)
            if ctx_len is None:
                ctx_len = _fetch_ollama_model_context(base_url, name)
                with _MODEL_CTX_CACHE_LOCK:
                    if len(_MODEL_CTX_CACHE) > 256:
                        _MODEL_CTX_CACHE.clear()
                    _MODEL_CTX_CACHE[cache_key] = ctx_len
            out.append({
                "name": name,
                "size": int(m.get("size") or 0),
                "parameter_size": str(det.get("parameter_size") or ""),
                "quantization": str(det.get("quantization_level") or ""),
                "capabilities": list(m.get("capabilities") or []),
                "context_length": ctx_len,
            })
        return out

    def _resolve_model(self, model: str) -> tuple[str, dict]:
        """Найти сервер Ollama с моделью и её описание (включая capabilities)."""
        for base in (LOCAL_OLLAMA_URL, OLLAMA_URL):
            models = self._fetch_models(base, timeout=1.5)
            for m in models:
                caps = set(m.get("capabilities") or [])
                self._model_caps[m["name"]] = caps
                if m.get("name") == model:
                    return base, m
        return OLLAMA_URL, {}

    def _ollama_url_for_model(self, model: str) -> str:
        """Выбрать сервер Ollama, на котором установлена модель."""
        return self._resolve_model(model)[0]

    def think_enabled(self, model_name: str | None = None) -> bool:
        """Размышления включены, только если модель их поддерживает."""
        if not THINK:
            return False
        name = model_name or self.model
        if name not in self._model_caps:
            self._resolve_model(name)
        return "thinking" in self._model_caps.get(name, set())

    @staticmethod
    def _unload_ollama_models(base_url: str):
        """Выгрузить модели с другого сервера Ollama, чтобы освободить VRAM."""
        try:
            with urllib.request.urlopen(base_url + "/api/ps", timeout=1.5) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            for m in data.get("models") or []:
                name = str(m.get("name") or m.get("model") or "")
                if not name:
                    continue
                req = urllib.request.Request(
                    base_url + "/api/generate",
                    data=json.dumps({"model": name, "keep_alive": 0}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                )
                try:
                    with urllib.request.urlopen(req, timeout=5):
                        pass
                except Exception:
                    pass
        except Exception:
            pass

    @staticmethod
    def _api_model_entry(model_id: str, raw: dict | None = None) -> dict:
        raw = raw if isinstance(raw, dict) else {}

        def _int(v):
            try:
                return int(v or 0)
            except Exception:
                return 0

        arch = raw.get("architecture") if isinstance(raw.get("architecture"), dict) else {}
        topology = raw.get("topology") if isinstance(raw.get("topology"), dict) else {}
        top_provider = raw.get("top_provider") if isinstance(raw.get("top_provider"), dict) else {}
        limits = raw.get("limits") if isinstance(raw.get("limits"), dict) else {}
        ctx = _int(
            raw.get("context_length")
            or raw.get("context_window")
            or raw.get("max_context_length")
            or raw.get("max_input_tokens")
            or raw.get("input_token_limit")
            or raw.get("context_size")
            or raw.get("context")
            or topology.get("context_length")
            or top_provider.get("context_length")
            or limits.get("context_length")
            or limits.get("context")
            or limits.get("max_input_tokens")
        )
        display = str(raw.get("display_name") or raw.get("name") or model_id)
        caps = ["completion"]
        if "tools" in (raw.get("capabilities") or []) or raw.get("supports_tools"):
            caps.append("tools")
        entry = {
            "name": API_MODEL_PREFIX + model_id,
            "id": model_id,
            "display_name": display,
            "provider": "api",
            "size": 0,
            "parameter_size": "",
            "quantization": "",
            "capabilities": caps,
        }
        if ctx > 0:
            entry["context_length"] = ctx
        if arch.get("input_modalities"):
            entry["input_modalities"] = list(arch.get("input_modalities") or [])
        return entry

    def _redact_api(self, text: str) -> str:
        out = str(text or "")
        with self.lock:
            key = self.api_key
        if key and len(key) >= 6:
            out = out.replace(key, "***")
        return out

    def _api_get_config(self) -> tuple[str, str, str]:
        with self.lock:
            return self.api_base_url, self.api_key, self.api_model

    def fetch_api_models(self, timeout: float | None = None) -> list[dict]:
        """Получить список моделей внешнего OpenAI-совместимого API (GET /models)."""
        base, key, preferred = self._api_get_config()
        if not base or not key:
            raise RuntimeError(
                "внешний API не настроен: укажите базовый URL и API-ключ в настройках"
            )
        url = base.rstrip("/") + "/models"
        req = urllib.request.Request(
            url,
            headers={
                "Authorization": "Bearer " + key,
                "Accept": "application/json",
                "User-Agent": "voice-assistant/1.0",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=float(timeout or API_MODELS_TIMEOUT)) as resp:
                raw_body = resp.read()
        except urllib.error.HTTPError as e:
            try:
                err_body = e.read().decode("utf-8", "replace")
            except Exception:
                err_body = ""
            raise RuntimeError(
                self._redact_api(f"API вернул ошибку {e.code}: {_extract_api_error(err_body)}")
            ) from e
        except urllib.error.URLError as e:
            raise RuntimeError(
                f"не удалось подключиться к API ({url}): {e.reason}"
            ) from e
        except Exception as e:
            raise RuntimeError(f"ошибка запроса списка моделей API: {e}") from e
        try:
            data = json.loads(raw_body.decode("utf-8", "replace"))
        except Exception as e:
            raise RuntimeError(f"API вернул не JSON в списке моделей: {e}") from e
        if isinstance(data, dict):
            items = data.get("data")
            if not isinstance(items, list):
                items = data.get("models")
            if not isinstance(items, list):
                raise RuntimeError("API вернул неожиданный формат списка моделей")
        elif isinstance(data, list):
            items = data
        else:
            raise RuntimeError("API вернул неожиданный формат списка моделей")
        out: list[dict] = []
        seen: set[str] = set()
        for item in items:
            if isinstance(item, str):
                mid = item.strip()
                raw = {}
            elif isinstance(item, dict):
                mid = str(item.get("id") or item.get("name") or item.get("model") or "").strip()
                raw = item
            else:
                continue
            if not mid or mid in seen:
                continue
            seen.add(mid)
            out.append(self._api_model_entry(mid, raw))
        with self.lock:
            self._api_models = list(out)
            self._api_models_from_remote = True
        return [dict(m) for m in out]

    def api_status(self) -> dict:
        with self.lock:
            base, key, preferred, current = (
                self.api_base_url, self.api_key, self.api_model, self.model
            )
            cached = [
                {
                    "name": m.get("name"),
                    "id": m.get("id"),
                    "display_name": m.get("display_name"),
                    "context_length": m.get("context_length"),
                }
                for m in self._api_models
            ]
        return {
            "ok": True,
            "configured": bool(base and key),
            "base_url": base,
            "api_key": mask_api_key(key),
            "key_set": bool(key),
            "model": preferred,
            "current": current,
            "models": cached,
        }

    def configure_api(
        self,
        base_url: str | None = None,
        api_key: str | None = None,
        model: str | None = None,
        select: bool = False,
        fetch: bool = True,
    ) -> dict:
        """Сохранить адрес/ключ/модель внешнего API и при желании проверить список моделей."""
        cur_base, cur_key, cur_model = self._api_get_config()
        raw_base = str(base_url).strip() if base_url is not None else ""
        if not raw_base:
            if cur_base:
                new_base = cur_base
            elif base_url is not None:
                raise ValueError("не указан базовый URL API")
            else:
                new_base = cur_base
        else:
            new_base = normalize_api_base(raw_base)
        if not new_base:
            raise ValueError("не указан базовый URL API")
        new_key = cur_key
        if api_key is not None:
            cand = str(api_key).strip()
            if cand:
                if len(cand) > 1000 or any(ch.isspace() or ord(ch) < 32 for ch in cand):
                    raise ValueError("некорректный API-ключ")
                new_key = cand
        if not new_key:
            raise ValueError("не указан API-ключ")
        new_model = cur_model
        if model is not None and str(model).strip():
            cand_m = str(model).strip()
            if cand_m.startswith(API_MODEL_PREFIX):
                cand_m = cand_m[len(API_MODEL_PREFIX):]
            if len(cand_m) > 300 or any(ord(ch) < 32 for ch in cand_m):
                raise ValueError("некорректное имя API-модели")
            new_model = cand_m
        if select and not new_model:
            raise ValueError("для выбора API-модели укажите model")
        updates = {
            "api_base_url": new_base,
            "api_key": new_key,
            "api_model": new_model,
        }
        if new_base != cur_base or new_key != cur_key or new_model != cur_model:
            _save_settings(updates)
            with self.lock:
                self.api_base_url = new_base
                self.api_key = new_key
                self.api_model = new_model
        models: list[dict] = []
        models_error = ""
        if fetch:
            try:
                models = self.fetch_api_models()
            except Exception as e:
                models_error = self._redact_api(str(e))
        selected = False
        if select:
            selected = bool(self.set_model(API_MODEL_PREFIX + new_model))
        result = self.api_status()
        result["models_fetched"] = models
        result["models_error"] = models_error
        result["selected"] = selected
        self.emit("api_config", {k: v for k, v in result.items() if k != "models_fetched"})
        self.emit("models_changed", None)
        return result

    def _normalize_active_model_name(self, name: str) -> str:
        s = str(name or "").strip()
        if not s:
            return ""
        if s.startswith(API_MODEL_PREFIX):
            return s
        with self.lock:
            known: set[str] = set()
            if self.api_model:
                known.add(self.api_model)
            for m in self._api_models:
                if m.get("id"):
                    known.add(str(m["id"]))
        if s in known:
            return API_MODEL_PREFIX + s
        return s

    def list_models(self) -> list[dict]:
        """Список моделей: обе Ollama (локальная и системная) + внешний API."""
        merged: dict[str, dict] = {}
        for base in (LOCAL_OLLAMA_URL, OLLAMA_URL):
            for m in self._fetch_models(base):
                m.setdefault("provider", "ollama")
                self._model_caps[m["name"]] = set(m.get("capabilities") or [])
                merged.setdefault(m["name"], m)
        with self.lock:
            api_on = bool(self.api_base_url and self.api_key)
            cached = [dict(m) for m in self._api_models]
            cloud_model = self.api_model
            current = self.model
        if api_on:
            if not cached and cloud_model:
                cached = [self._api_model_entry(cloud_model, {})]
            for m in cached:
                name = str(m.get("name") or "")
                if name:
                    m.setdefault("provider", "api")
                    merged.setdefault(name, m)
            if cloud_model:
                key = API_MODEL_PREFIX + cloud_model
                merged.setdefault(key, self._api_model_entry(cloud_model, {}))
        if current.startswith(API_MODEL_PREFIX):
            merged.setdefault(current, self._api_model_entry(current[len(API_MODEL_PREFIX):], {}))
        return sorted(merged.values(), key=lambda x: x["name"].lower())

    def set_model(self, name: str) -> bool:
        name = self._normalize_active_model_name(name)
        if not name:
            return False
        if name.startswith(API_MODEL_PREFIX):
            mid = name[len(API_MODEL_PREFIX):].strip()
            with self.lock:
                configured = bool(self.api_base_url and self.api_key)
            if not mid or not configured:
                return False
        with self.lock:
            if self.model == name:
                return True
            self.model = name
        _save_model(name)
        self.emit("model", name)
        # Ограничить контекст максимумом новой модели, чтобы не отправлять
        # Ollama/API значение, которое она не поддерживает.
        limit = self._model_context_limit(name)
        if limit > 0:
            with self.lock:
                clamped = self.context_max > limit
                if clamped:
                    self.context_max = limit
                    self.context_used = min(self.context_used, limit)
                used, new_max = self.context_used, self.context_max
            if clamped:
                _save_setting("num_ctx", new_max)
                self.emit("context", (used, new_max))
        return True

    def _find_model_server(self, name: str) -> tuple[str | None, dict]:
        for base in (LOCAL_OLLAMA_URL, OLLAMA_URL):
            for m in self._fetch_models(base, timeout=1.5):
                if m.get("name") == name:
                    return base, m
        return None, {}

    def _model_context_limit(self, name: str) -> int:
        name = str(name or "").strip()
        if not name:
            return 0
        if name.startswith(API_MODEL_PREFIX):
            mid = name[len(API_MODEL_PREFIX):].strip()
            with self.lock:
                cached = [dict(m) for m in self._api_models]
                cloud = self.api_model
            for m in cached:
                if str(m.get("id") or "") == mid or str(m.get("name") or "") == name:
                    try:
                        return max(0, int(m.get("context_length") or 0))
                    except Exception:
                        return 0
            if cloud == mid:
                try:
                    return max(0, int(self._api_model_entry(mid, {}).get("context_length") or 0))
                except Exception:
                    return 0
            return 0
        _base, info = self._find_model_server(name)
        try:
            return max(0, int(info.get("context_length") or 0))
        except Exception:
            return 0

    def delete_model(self, name: str) -> dict:
        """Удалить установленную модель Ollama. Активную модель переключает на другую."""
        raw = str(name or "").strip()
        if not raw:
            raise ValueError("не указано имя модели")
        if raw.startswith(API_MODEL_PREFIX):
            raise ValueError("модели внешнего API нельзя удалить")
        base, _info = self._find_model_server(raw)
        if not base:
            raise ValueError(f"модель {raw} не найдена")
        payload = json.dumps({"model": raw, "name": raw}).encode("utf-8")
        req = urllib.request.Request(
            base.rstrip("/") + "/api/delete",
            data=payload,
            method="DELETE",
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                resp.read()
        except urllib.error.HTTPError as e:
            try:
                body = e.read().decode("utf-8", "replace")
                msg = _extract_api_error(body) or body
            except Exception:
                msg = str(e)
            raise RuntimeError(f"Ollama не смогла удалить модель ({e.code}): {msg}")
        except Exception as e:
            raise RuntimeError(f"ошибка удаления модели: {e}")
        switched = ""
        with self.lock:
            was_active = self.model == raw
        if was_active:
            remaining: list[str] = []
            for srv in (LOCAL_OLLAMA_URL, OLLAMA_URL):
                for m in self._fetch_models(srv, timeout=2.0):
                    nm = str(m.get("name") or "")
                    if nm and nm != raw and nm not in remaining:
                        remaining.append(nm)
            if remaining:
                switched = remaining[0]
                self.set_model(switched)
        self.emit("models_changed", None)
        return {
            "ok": True,
            "model": raw,
            "current": self.model,
            "switched_to": switched,
        }

    def pull_model(self, name: str) -> bool:
        name = str(name or "").strip()
        if not name:
            return False
        with self.lock:
            if self._pulling_model or getattr(self, "_model_import_busy", False):
                return False
            self._pulling_model = name
        threading.Thread(
            target=self._bg_pull_model, args=(name,), name="pull-model", daemon=True
        ).start()
        return True

    def _bg_pull_model(self, name: str):
        status_map = {
            "pulling manifest": "Получение манифеста…",
            "verifying sha256 digest": "Проверка целостности…",
            "writing manifest": "Сохранение манифеста…",
            "removing any unused layers": "Очистка…",
            "success": "Готово",
        }
        ok = False
        last_status = "Загрузка…"
        try:
            self.emit("model_pull", {
                "model": name, "status": last_status, "percent": 0, "done": False,
            })
            # Новые модели (mimo-v2.6 и др.) требуют свежую Ollama — качаем
            # через локальный сервер, если он доступен, иначе через системный.
            base_url = LOCAL_OLLAMA_URL if self._wait_local_ollama(6.0) else OLLAMA_URL
            payload = json.dumps({"model": name, "stream": True}).encode("utf-8")
            req = urllib.request.Request(
                base_url + "/api/pull", data=payload,
                headers={"Content-Type": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=1800) as resp:
                for raw in resp:
                    line = raw.strip()
                    if not line:
                        continue
                    try:
                        ch = json.loads(line.decode("utf-8"))
                    except Exception:
                        continue
                    if ch.get("error"):
                        raise RuntimeError(str(ch["error"]))
                    raw_status = str(ch.get("status") or "").strip()
                    if raw_status.startswith("pulling "):
                        status = "Загрузка модели…"
                    else:
                        status = status_map.get(raw_status, raw_status or "Загрузка…")
                    completed = int(ch.get("completed") or 0)
                    total = int(ch.get("total") or 0)
                    percent = int(round(100.0 * completed / total)) if total > 0 else 0
                    if percent:
                        last_status = f"{status} {percent}%"
                    elif raw_status == "success":
                        status = "Готово"
                        last_status = status
                    else:
                        last_status = status
                    self.emit("model_pull", {
                        "model": name, "status": last_status,
                        "percent": percent, "done": False,
                    })
                    if raw_status == "success":
                        ok = True
                        break
            if not ok:
                raise RuntimeError("сервер Ollama завершил загрузку без подтверждения")
            self.emit("model_pull", {
                "model": name, "status": "Модель установлена", "percent": 100,
                "done": True, "ok": True,
            })
        except Exception as e:
            self.emit("model_pull", {
                "model": name, "status": str(e), "percent": 0,
                "done": True, "ok": False,
            })
        finally:
            with self.lock:
                self._pulling_model = None
            self.emit("models_changed", None)

    @staticmethod
    def _ollama_connection(base_url: str, timeout: float = 1800.0):
        u = urlsplit(base_url)
        if u.scheme not in ("http", "https") or not u.hostname:
            raise ModelImportError(f"некорректный адрес Ollama: {base_url}")
        cls = http.client.HTTPSConnection if u.scheme == "https" else http.client.HTTPConnection
        return cls(u.hostname, u.port or (443 if u.scheme == "https" else 80), timeout=timeout)

    @classmethod
    def _upload_ollama_blob(
        cls, base_url: str, path: str, digest: str, size: int
    ) -> str:
        """Загрузить файл в Ollama как blob (по SHA-256). Возвращает exists/uploaded."""
        u = urlsplit(base_url)
        prefix = u.path.rstrip("/")
        ref = "sha256:" + digest
        try:
            conn = cls._ollama_connection(base_url, timeout=30.0)
            try:
                conn.request("HEAD", f"{prefix}/api/blobs/{ref}")
                resp = conn.getresponse()
                resp.read()
                exists_status = resp.status
            finally:
                conn.close()
        except ModelImportError:
            raise
        except Exception as e:
            raise ModelImportError(f"Ollama недоступна ({base_url}): {e}")
        if exists_status == 200:
            return "exists"

        try:
            conn = cls._ollama_connection(base_url)
            try:
                conn.putrequest("POST", f"{prefix}/api/blobs/{ref}")
                conn.putheader("Content-Type", "application/octet-stream")
                conn.putheader("Content-Length", str(size))
                conn.endheaders()
                with open(path, "rb") as fh:
                    while True:
                        chunk = fh.read(1024 * 1024)
                        if not chunk:
                            break
                        conn.send(chunk)
                resp = conn.getresponse()
                body = resp.read().decode("utf-8", "replace").strip()
                if resp.status not in (200, 201):
                    raise ModelImportError(
                        f"Ollama не приняла файл модели (HTTP {resp.status}): {body[:400]}"
                    )
                return "uploaded"
            finally:
                conn.close()
        except ModelImportError:
            raise
        except Exception as e:
            raise ModelImportError(f"не удалось передать файл в Ollama: {e}")

    @classmethod
    def _create_ollama_model(cls, base_url: str, name: str, file_map: dict) -> str:
        """Создать модель в Ollama из загруженных blob-файлов."""
        u = urlsplit(base_url)
        prefix = u.path.rstrip("/")
        payload = json.dumps(
            {"model": name, "files": file_map, "stream": True},
            ensure_ascii=False,
        ).encode("utf-8")
        last_status = ""
        try:
            conn = cls._ollama_connection(base_url)
            try:
                conn.request(
                    "POST",
                    f"{prefix}/api/create",
                    body=payload,
                    headers={"Content-Type": "application/json"},
                )
                resp = conn.getresponse()
                if resp.status != 200:
                    body = resp.read().decode("utf-8", "replace").strip()
                    raise ModelImportError(
                        f"Ollama не создала модель (HTTP {resp.status}): {body[:500]}"
                    )
                for raw_line in resp:
                    line = raw_line.strip()
                    if not line:
                        continue
                    try:
                        chunk = json.loads(line.decode("utf-8"))
                    except Exception:
                        continue
                    if isinstance(chunk, dict):
                        if chunk.get("error"):
                            raise ModelImportError(f"Ollama: {chunk['error']}")
                        if chunk.get("status"):
                            last_status = str(chunk["status"])
                return last_status
            finally:
                conn.close()
        except ModelImportError:
            raise
        except Exception as e:
            raise ModelImportError(f"ошибка создания модели в Ollama: {e}")

    def import_model_files(
        self, name: str, files: list[dict], select: bool = False
    ) -> dict:
        """Импортировать GGUF-файлы в Ollama и создать модель (API /api/models/upload)."""
        model = normalize_model_name(name)
        if not isinstance(files, list) or not files:
            raise ValueError("не передан ни один файл модели")
        prepared: list[dict] = []
        seen: set[str] = set()
        for item in files:
            item = item if isinstance(item, dict) else {}
            path = str(item.get("path") or "")
            fname = _safe_upload_filename(str(item.get("name") or ""))
            if not path or not os.path.isfile(path):
                raise ValueError("временный файл загрузки не найден")
            if not fname:
                raise ValueError("некорректное имя файла модели")
            if not fname.lower().endswith(".gguf"):
                raise ValueError("поддерживаются только модели в формате .gguf (GGUF)")
            if fname in seen:
                raise ValueError(f"файл {fname} передан дважды")
            seen.add(fname)
            size = int(item.get("size") or os.path.getsize(path))
            if size <= 0:
                raise ValueError(f"файл {fname} пустой")
            digest = str(item.get("sha256") or "").strip().lower()
            if not re.fullmatch(r"[0-9a-f]{64}", digest):
                h = hashlib.sha256()
                with open(path, "rb") as fh:
                    for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                        h.update(chunk)
                digest = h.hexdigest()
            prepared.append({
                "path": path, "name": fname, "sha256": digest, "size": size,
            })

        with self.lock:
            if getattr(self, "_pulling_model", None) or getattr(
                self, "_model_import_busy", False
            ):
                raise ModelImportBusy("уже выполняется загрузка или импорт модели")
            self._model_import_busy = True
        try:
            base_url = (
                LOCAL_OLLAMA_URL if self._wait_local_ollama(6.0) else OLLAMA_URL
            )
            blob_results = []
            for item in prepared:
                status = self._upload_ollama_blob(
                    base_url, item["path"], item["sha256"], item["size"]
                )
                blob_results.append({
                    "name": item["name"],
                    "sha256": item["sha256"],
                    "status": status,
                })
            file_map = {
                item["name"]: "sha256:" + item["sha256"] for item in prepared
            }
            self._create_ollama_model(base_url, model, file_map)
            resolved_name = model
            try:
                norm = model.lower()
                for m in self._fetch_models(base_url, timeout=3.0):
                    nm = str(m.get("name") or "")
                    lname = nm.lower()
                    if lname == norm or (
                        lname.endswith(":latest")
                        and norm.endswith(":latest")
                        and lname[:-7] == norm[:-7]
                    ):
                        resolved_name = nm
                        break
            except Exception:
                pass
            selected = False
            if select:
                selected = bool(self.set_model(resolved_name))
            total_size = sum(item["size"] for item in prepared)
            return {
                "ok": True,
                "model": resolved_name,
                "server": base_url,
                "files": [
                    {
                        "name": item["name"],
                        "size": item["size"],
                        "sha256": item["sha256"],
                    }
                    for item in prepared
                ],
                "blobs": blob_results,
                "size": total_size,
                "selected": selected,
                "current": getattr(self, "model", resolved_name if selected else ""),
            }
        except ModelImportError:
            raise
        except Exception as e:
            raise ModelImportError(f"не удалось импортировать модель: {e}") from e
        finally:
            with self.lock:
                self._model_import_busy = False
            try:
                self.emit("models_changed", None)
            except Exception:
                pass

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
        """Фраза в режиме ожидания: проверяем «Орнит» или ответ «Да»/«Нет» на подтверждение."""
        try:
            text = transcribe_pcm(audio)
        except Exception:
            return
        with self.lock:
            in_permission = self.mode == "permission"
        if in_permission:
            decision = parse_permission_decision(text)
            if decision and self.resolve_permission(None, decision):
                self.emit(
                    "tool",
                    "действие разрешено" if decision == "once" else "действие отклонено",
                )
            return
        rest = extract_wake_command(text)
        if rest is None:
            return
        self.play_chime()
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
        self.emit("context", (0, self.context_max))
        self.emit("mode", "idle")
        self._emit_chats()

    def shutdown(self):
        self._closing = True
        try:
            if getattr(self, "organizer", None) is not None:
                self.organizer.stop()
        except Exception:
            pass
        try:
            if getattr(self, "_automation_mod", None) is not None:
                self._automation_mod.set_notify_callback(None)
                self._automation_mod.stop_scheduler()
        except Exception:
            pass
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

    def _friendly_api_error(self, exc: Exception) -> str:
        if isinstance(exc, urllib.error.HTTPError):
            try:
                body = exc.read().decode("utf-8", "replace")
                msg = _extract_api_error(body)
            except Exception:
                msg = str(exc)
            return self._redact_api(f"API вернул ошибку {exc.code}: {msg}")
        if isinstance(exc, urllib.error.URLError):
            return self._redact_api(f"API-сервис недоступен: {exc.reason}")
        return self._redact_api(f"Ошибка запроса к API: {exc}")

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
            "Используй эти факты, отвечая на последний вопрос пользователя. Если нужен готовый "
            "код/решение для типовой задачи и среди ссылок есть подходящий исходник — вызови "
            "web_fetch(url=..., save_to=...) и сохрани код прямо в файл (для страниц с блоками "
            "кода он извлечётся автоматически), затем проверь запуском и при необходимости "
            "адаптируй; не переписывай готовый код с нуля. Не перечисляй источники и не пиши "
            "URL в тексте ответа. Не выдумывай факты и ссылки; если в результатах нет ответа, "
            "честно скажи об этом. Будь краток.",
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
        try:
            self.speaker.cancel()
        except Exception:
            pass
        try:
            self.listener.reset()
        except Exception:
            pass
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

    @staticmethod
    def _extract_largest_code_block(text: str) -> str | None:
        blocks = re.findall(r"```[^\n]*\n(.*?)```", text or "", flags=re.S)
        if not blocks:
            return None
        return max(blocks, key=len)

    def _execute_web_fetch(self, req_id, cancel_event, args, started):
        """Инструмент web_fetch: открыть страницу/файл по URL и при желании сохранить код."""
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
                "error": "Веб-поиск выключен пользователем. Ответь без интернета или предложи включить кнопку «Веб».",
            }, ensure_ascii=False), False
        if not web_available:
            return json.dumps({
                "ok": False,
                "error": "Веб-поиск недоступен: web-search-plus-mcp не установлен.",
            }, ensure_ascii=False), False
        args = args if isinstance(args, dict) else {}
        url = str(args.get("url") or "").strip()
        if not url.startswith(("http://", "https://")):
            return json.dumps({
                "ok": False,
                "error": "Нужен корректный http(s)-URL в параметре url.",
            }, ensure_ascii=False), False
        with self.lock:
            if self._active_req != req_id or cancel_event.is_set():
                return None, True
            self.mode = "searching"
        self.emit("web_query", url[:300])
        self.emit("mode", "searching")
        try:
            try:
                pages = web_tool.extract([url], timeout=WEB_FETCH_TIMEOUT, cancel_event=cancel_event)
            except web_tool.WebSearchCancelled:
                return None, True
            except Exception as e:
                if cancel_event.is_set():
                    return None, True
                out = json.dumps({
                    "ok": False, "url": url, "error": f"не удалось открыть страницу: {e}",
                }, ensure_ascii=False)
            else:
                if cancel_event.is_set():
                    return None, True
                page = pages[0] if pages else {}
                content = str(page.get("content") or "").strip()
                title = str(page.get("title") or "")
                if not content:
                    out = json.dumps({
                        "ok": False, "url": url,
                        "error": "страница пустая или не удалось получить её содержимое",
                    }, ensure_ascii=False)
                else:
                    save_to = args.get("save_to")
                    saved_to = ""
                    saved_text = ""
                    extracted_code = False
                    if save_to not in (None, ""):
                        real = assistant_tools._resolve(save_to, allowed_roots=("/",))
                        disp = assistant_tools._rel(real)
                        ext = os.path.splitext(real)[1].lower()
                        want_extract = (
                            _truthy(args.get("extract_code"))
                            if "extract_code" in args
                            else (ext in _CODE_FILE_EXTS)
                        )
                        saved_text = content + "\n"
                        if want_extract:
                            block = self._extract_largest_code_block(content)
                            if block and block.strip():
                                saved_text = block.strip() + "\n"
                                extracted_code = True
                        parent = os.path.dirname(real)
                        if parent:
                            os.makedirs(parent, exist_ok=True)
                        with open(real, "w", encoding="utf-8") as f:
                            f.write(saved_text)
                        saved_to = disp
                    if saved_to:
                        data = {
                            "ok": True, "url": url, "title": title,
                            "chars": len(content), "saved_to": saved_to,
                            "saved_bytes": len(saved_text.encode("utf-8")),
                            "saved_lines": len(saved_text.splitlines()),
                            "extracted_code": extracted_code,
                            "preview": saved_text[:800],
                        }
                    else:
                        try:
                            max_chars = int(args.get("max_chars") or 8000)
                        except Exception:
                            max_chars = 8000
                        max_chars = max(500, min(max_chars, 20000))
                        truncated = len(content) > max_chars
                        data = {
                            "ok": True, "url": url, "title": title,
                            "chars": len(content), "truncated": truncated,
                            "content": content[:max_chars]
                            + ("\n…[обрезано]" if truncated else ""),
                        }
                    out = json.dumps(data, ensure_ascii=False)
        finally:
            active_ok = False
            with self.lock:
                if self._active_req == req_id and not cancel_event.is_set():
                    if self.mode == "searching":
                        active_ok = True
            if active_ok:
                with self.lock:
                    if self._active_req == req_id and self.mode == "searching":
                        self.mode = prev_mode
                self.emit("mode", prev_mode)
        return out, False

    # ------------------------------------------------ зрение: картинки, OCR, скриншоты
    def _vision_candidates(self) -> list[tuple[str, str]]:
        """Модели с поддержкой зрения в порядке предпочтения: текущая, затем резервные."""
        with self.lock:
            current = self.model
            broken = set(self._vision_broken)
        models = self.list_models()
        caps_by_name = {
            str(m.get("name") or ""): set(m.get("capabilities") or []) for m in models
        }
        ordered: list[str] = []
        if current and "vision" in caps_by_name.get(current, set()):
            ordered.append(current)
        for pref in ("mimo-v2.6:9b", "ministral-3:8b", "ornith-1.5:9b"):
            if pref in caps_by_name and "vision" in caps_by_name.get(pref, set()):
                if pref not in ordered:
                    ordered.append(pref)
        for m in models:
            name = str(m.get("name") or "")
            if name and "vision" in caps_by_name.get(name, set()) and name not in ordered:
                ordered.append(name)
        ordered = [n for n in ordered if n not in broken]
        out: list[tuple[str, str]] = []
        for name in ordered:
            base, _info = self._resolve_model(name)
            out.append((name, base))
        if not out:
            raise assistant_tools.ToolError(
                "нет установленной модели с поддержкой изображений (нужна capability vision)"
            )
        return out

    @staticmethod
    def _prepare_vision_image(real_path: str) -> tuple[str, str]:
        """Подготовить изображение к отправке в Ollama: (формат, base64)."""
        ext = os.path.splitext(real_path)[1].lower()
        try:
            size = os.path.getsize(real_path)
        except OSError as e:
            raise assistant_tools.ToolError(f"не удалось прочитать изображение: {e}")
        if size <= 0:
            raise assistant_tools.ToolError("файл изображения пуст")
        if size <= 12 * 1024 * 1024 and ext in (".png", ".jpg", ".jpeg"):
            with open(real_path, "rb") as f:
                raw = f.read()
            if raw[:8] == b"\x89PNG\r\n\x1a\n":
                return "png", base64.b64encode(raw).decode("ascii")
            if raw[:2] == b"\xff\xd8":
                return "jpeg", base64.b64encode(raw).decode("ascii")
        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg:
            raise assistant_tools.ToolError(
                "формат изображения не поддерживается напрямую, а ffmpeg не найден"
            )
        cache_dir = os.path.join(os.path.expanduser("~/.cache/voice-assistant"), "vision")
        os.makedirs(cache_dir, exist_ok=True)
        fd, tmp_path = tempfile.mkstemp(prefix="img_", suffix=".png", dir=cache_dir)
        os.close(fd)
        try:
            vf = "scale='min(2048,iw)':'min(2048,ih)':force_original_aspect_ratio=decrease"
            cmd = [
                ffmpeg, "-v", "error", "-y", "-i", real_path,
                "-vf", vf, "-frames:v", "1", "-f", "image2", tmp_path,
            ]
            r = subprocess.run(
                cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=45,
            )
            if r.returncode != 0 or not os.path.isfile(tmp_path) or os.path.getsize(tmp_path) == 0:
                err = (r.stderr or b"").decode("utf-8", "replace").strip()
                raise assistant_tools.ToolError(
                    "не удалось прочитать изображение (нужен PNG/JPEG/WEBP/GIF/BMP/TIFF): "
                    + (err[:200] or "ffmpeg не смог преобразовать файл")
                )
            with open(tmp_path, "rb") as f:
                raw = f.read()
            return "png", base64.b64encode(raw).decode("ascii")
        finally:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass

    def _vision_ask(self, image_path: str, prompt: str, cancel_event: threading.Event) -> tuple[str, str]:
        if cancel_event.is_set():
            raise assistant_tools.ToolError("отменено")
        real = os.path.realpath(image_path)
        if not os.path.isfile(real):
            raise assistant_tools.ToolError(f"файл не найден: {image_path}")
        _fmt, b64 = self._prepare_vision_image(real)
        candidates = self._vision_candidates()
        last_error = "модель зрения не ответила"
        tried: list[str] = []
        for idx, (model_name, base_url) in enumerate(candidates):
            if cancel_event.is_set():
                raise assistant_tools.ToolError("отменено")
            if idx > 0:
                # Освобождаем VRAM на других серверах Ollama перед резервной моделью.
                for other in (LOCAL_OLLAMA_URL, OLLAMA_URL):
                    if other != base_url:
                        self._unload_ollama_models(other)
            payload = {
                "model": model_name,
                "messages": [{
                    "role": "user",
                    "content": prompt,
                    "images": [b64],
                }],
                "stream": False,
                "think": False,
                "options": {"num_ctx": self.context_max},
            }
            req = urllib.request.Request(
                base_url + "/api/chat",
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json"},
            )
            try:
                with urllib.request.urlopen(req, timeout=300) as resp:
                    data = json.loads(resp.read().decode("utf-8", "replace"))
            except urllib.error.HTTPError as e:
                body = ""
                try:
                    body = e.read().decode("utf-8", "replace")
                except Exception:
                    pass
                last_error = f"{model_name}: ошибка {e.code} {body[:220]}"
                tried.append(model_name)
                with self.lock:
                    self._vision_broken.add(model_name)
                continue
            except Exception as e:
                if cancel_event.is_set():
                    raise assistant_tools.ToolError("отменено")
                last_error = f"{model_name}: {e}"
                tried.append(model_name)
                with self.lock:
                    self._vision_broken.add(model_name)
                continue
            if cancel_event.is_set():
                raise assistant_tools.ToolError("отменено")
            if isinstance(data, dict) and data.get("error"):
                last_error = f"{model_name}: {data['error']}"
                tried.append(model_name)
                with self.lock:
                    self._vision_broken.add(model_name)
                continue
            msg = data.get("message") if isinstance(data, dict) else {}
            if not isinstance(msg, dict):
                msg = {}
            text = str(msg.get("content") or "").strip()
            if not text:
                text = str(msg.get("thinking") or "").strip()
            if not text:
                last_error = f"{model_name}: пустой ответ"
                tried.append(model_name)
                with self.lock:
                    self._vision_broken.add(model_name)
                continue
            with self.lock:
                self._last_chat_server = base_url
            return text, model_name
        raise assistant_tools.ToolError(
            "не удалось распознать изображение: " + last_error
            + (f" (пробовал: {', '.join(tried)})" if tried else "")
        )

    def _execute_media_tool(self, name: str, args: dict, cancel_event: threading.Event) -> str:
        try:
            if name == "take_screenshot":
                raw = assistant_tools.execute(
                    name, args, allowed_roots=("/",), cancel_event=cancel_event
                )
                out = json.loads(raw)
                if out.get("ok") and (
                    _truthy(args.get("analyze")) or str(args.get("question") or "").strip()
                ):
                    if cancel_event.is_set():
                        raise assistant_tools.ToolError("отменено")
                    shot_path = out.get("absolute_path") or out.get("path")
                    real = assistant_tools._resolve(shot_path, allowed_roots=("/",))
                    q = str(args.get("question") or "").strip() or (
                        "Опиши, что изображено на скриншоте. Кратко и по делу, на русском языке; "
                        "если есть важный текст — передай его суть."
                    )
                    text, model_name = self._vision_ask(real, q, cancel_event)
                    truncated = len(text) > 12000
                    out["analysis"] = text[:12000] + ("\n…[обрезано]" if truncated else "")
                    out["analysis_model"] = model_name
                    out["analysis_truncated"] = truncated
                return json.dumps(out, ensure_ascii=False)
            if name == "read_image":
                raw_path = args.get("path")
                if raw_path in (None, ""):
                    raise assistant_tools.ToolError("нужен параметр path — путь к изображению")
                real = assistant_tools._resolve(raw_path, allowed_roots=("/",))
                disp = assistant_tools._rel(real)
                q = str(args.get("question") or "").strip() or (
                    "Подробно опиши изображение на русском языке: что на нём, объекты, люди, "
                    "детали, важный текст. Если это скриншот интерфейса — опиши, что показано."
                )
                text, model_name = self._vision_ask(real, q, cancel_event)
                truncated = len(text) > 12000
                return json.dumps({
                    "ok": True,
                    "path": disp,
                    "question": q,
                    "description": text[:12000] + ("\n…[обрезано]" if truncated else ""),
                    "chars": len(text),
                    "truncated": truncated,
                    "model": model_name,
                }, ensure_ascii=False)
            if name == "ocr_image":
                raw_path = args.get("path")
                if raw_path in (None, ""):
                    raise assistant_tools.ToolError("нужен параметр path — путь к изображению или скану")
                real = assistant_tools._resolve(raw_path, allowed_roots=("/",))
                disp = assistant_tools._rel(real)
                prompt = (
                    "Распознай и выпиши весь текст с изображения дословно, сохраняя порядок строк "
                    "и структуру (абзацы, списки, таблицы). Не добавляй комментарии, пояснения и "
                    "описания картинки — верни только распознанный текст."
                )
                text, model_name = self._vision_ask(real, prompt, cancel_event)
                truncated = len(text) > 16000
                out = {
                    "ok": True,
                    "path": disp,
                    "text": text[:16000] + ("\n…[обрезано]" if truncated else ""),
                    "chars": len(text),
                    "truncated": truncated,
                    "model": model_name,
                }
                save_to = args.get("save_to")
                if save_to not in (None, ""):
                    res = json.loads(assistant_tools.execute(
                        "write_file", {"path": save_to, "content": text},
                        allowed_roots=("/",),
                    ))
                    if res.get("ok"):
                        out["saved_to"] = res.get("path")
                    else:
                        out["save_error"] = res.get("error")
                return json.dumps(out, ensure_ascii=False)
        except Exception as e:
            return json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False)
        return json.dumps({"ok": False, "error": f"неизвестный медиа-инструмент: {name}"}, ensure_ascii=False)

    def _execute_tool(self, req_id, cancel_event, name, args, denied_paths, started):
        """Выполнить инструмент сразу, без запроса разрешения."""
        if name == "web_search":
            return self._execute_web_search(req_id, cancel_event, args, started)
        if name == "web_fetch":
            return self._execute_web_fetch(req_id, cancel_event, args, started)
        with self.lock:
            if self._active_req != req_id or cancel_event.is_set():
                return None, True
        if cancel_event.is_set():
            return None, True
        self.emit("tool", assistant_tools.action_label(name, args))
        if name in ("read_image", "ocr_image", "take_screenshot"):
            out = self._execute_media_tool(name, args, cancel_event)
            if cancel_event.is_set():
                return None, True
            return out, False
        return assistant_tools.execute(
            name, args, allowed_roots=("/",), cancel_event=cancel_event
        ), False

    def _openai_messages(self, system: str, working: list[dict]) -> list[dict]:
        """Конвертировать внутреннюю историю (Ollama-формат) в сообщения OpenAI API."""
        out: list[dict] = [{"role": "system", "content": system}]
        pending_ids: list[str] = []
        for idx, m in enumerate(working):
            role = m.get("role")
            if role == "assistant":
                content = str(m.get("content") or "")
                raw_tcs = m.get("tool_calls") or []
                norm: list[dict] = []
                ids: list[str] = []
                if isinstance(raw_tcs, list):
                    for ti, tc in enumerate(raw_tcs):
                        if not isinstance(tc, dict):
                            continue
                        fn = tc.get("function") if isinstance(tc.get("function"), dict) else {}
                        name = str(fn.get("name") or tc.get("name") or "").strip()
                        if not name:
                            continue
                        args = fn.get("arguments", tc.get("arguments", ""))
                        if isinstance(args, (dict, list)):
                            args_str = json.dumps(args, ensure_ascii=False)
                        elif args is None:
                            args_str = ""
                        else:
                            args_str = str(args)
                        tid = str(tc.get("id") or f"call_{idx}_{ti}")
                        norm.append({
                            "id": tid,
                            "type": "function",
                            "function": {"name": name, "arguments": args_str},
                        })
                        ids.append(tid)
                pending_ids = ids
                if norm:
                    out.append({
                        "role": "assistant",
                        "content": content if content else None,
                        "tool_calls": norm,
                    })
                else:
                    out.append({"role": "assistant", "content": content})
            elif role == "tool":
                tid = str(m.get("tool_call_id") or "")
                if tid and tid in pending_ids:
                    pending_ids.remove(tid)
                elif pending_ids:
                    tid = pending_ids.pop(0)
                elif not tid:
                    tid = f"call_{idx}"
                out.append({
                    "role": "tool",
                    "tool_call_id": tid,
                    "content": str(m.get("content") or ""),
                })
            elif role == "user":
                pending_ids = []
                out.append({"role": "user", "content": str(m.get("content") or "")})
            else:
                out.append({
                    "role": str(role or "user"),
                    "content": str(m.get("content") or ""),
                })
        return out

    @staticmethod
    def _iter_openai_stream(resp, cancel_event: threading.Event):
        """Разобрать SSE-поток OpenAI /chat/completions в нормализованные события."""
        tool_parts: dict[int, dict] = {}
        usage: dict = {}
        finish_reason = ""

        def _error_text(err) -> str:
            if isinstance(err, dict):
                return str(err.get("message") or err.get("detail") or err.get("code") or err)
            return str(err)

        def _process(chunk) -> list[tuple[str, object]]:
            nonlocal usage, finish_reason
            events: list[tuple[str, object]] = []
            if not isinstance(chunk, dict):
                return events
            if chunk.get("error"):
                raise RuntimeError(_error_text(chunk.get("error")))
            if isinstance(chunk.get("usage"), dict):
                usage = chunk["usage"]
            choices = chunk.get("choices")
            if not isinstance(choices, list):
                return events
            for choice in choices:
                if not isinstance(choice, dict):
                    continue
                delta = choice.get("delta")
                if not isinstance(delta, dict):
                    delta = choice.get("message") if isinstance(choice.get("message"), dict) else {}
                reasoning = delta.get("reasoning_content") or delta.get("reasoning")
                if reasoning:
                    events.append(("thinking", str(reasoning)))
                content = delta.get("content")
                if isinstance(content, list):
                    content = "".join(
                        str(p.get("text") or p.get("content") or "")
                        for p in content if isinstance(p, dict)
                    )
                if content:
                    events.append(("content", str(content)))
                tcs = delta.get("tool_calls")
                if isinstance(tcs, list):
                    for ti, tc in enumerate(tcs):
                        if not isinstance(tc, dict):
                            continue
                        raw_idx = tc.get("index")
                        try:
                            idx = int(raw_idx) if raw_idx is not None else ti
                        except Exception:
                            idx = ti
                        part = tool_parts.setdefault(
                            idx, {"id": "", "function": {"name": "", "arguments": ""}}
                        )
                        tid = str(tc.get("id") or "")
                        if tid:
                            part["id"] = tid
                        fn = tc.get("function") if isinstance(tc.get("function"), dict) else {}
                        nm = str(fn.get("name") or tc.get("name") or "")
                        if nm:
                            cur = part["function"]["name"]
                            if not cur:
                                part["function"]["name"] = nm
                            elif nm != cur and not cur.endswith(nm):
                                part["function"]["name"] = cur + nm
                        args = fn.get("arguments", tc.get("arguments"))
                        if args is not None:
                            if isinstance(args, (dict, list)):
                                args = json.dumps(args, ensure_ascii=False)
                            part["function"]["arguments"] += str(args)
                fr = choice.get("finish_reason")
                if fr:
                    finish_reason = str(fr)
            return events

        data_lines: list[str] = []
        done = False
        while not done and not cancel_event.is_set():
            raw = resp.readline()
            if not raw:
                break
            line = raw.decode("utf-8", "replace").rstrip("\r\n")
            if not line:
                if data_lines:
                    data_text = "\n".join(data_lines).strip()
                    data_lines.clear()
                    if data_text == "[DONE]":
                        done = True
                        break
                    if data_text:
                        try:
                            chunk = json.loads(data_text)
                        except Exception:
                            chunk = None
                        if chunk is not None:
                            for ev in _process(chunk):
                                yield ev
                continue
            if line.startswith(":"):
                continue
            if line.startswith("data:"):
                payload = line[5:].strip()
                if not payload:
                    continue
                if payload == "[DONE]":
                    data_lines.clear()
                    done = True
                    break
                try:
                    chunk = json.loads(payload)
                except Exception:
                    data_lines.append(payload)
                    continue
                for ev in _process(chunk):
                    yield ev
                continue
            if line.startswith("event:") or line.startswith("id:") or line.startswith("retry:"):
                continue
            # Некоторые прокси игнорируют stream и отдают обычный JSON построчно.
            try:
                chunk = json.loads(line)
            except Exception:
                continue
            for ev in _process(chunk):
                yield ev
        if not cancel_event.is_set():
            if data_lines:
                data_text = "\n".join(data_lines).strip()
                data_lines.clear()
                if data_text and data_text != "[DONE]":
                    try:
                        chunk = json.loads(data_text)
                    except Exception:
                        chunk = None
                    if chunk is not None:
                        for ev in _process(chunk):
                            yield ev
            if tool_parts:
                out_tcs: list[dict] = []
                for idx in sorted(tool_parts):
                    part = tool_parts[idx]
                    args = str(part["function"].get("arguments") or "")
                    if not args.strip():
                        args = "{}"
                    name = str(part["function"].get("name") or "")
                    if not name:
                        continue
                    out_tcs.append({
                        "id": str(part.get("id") or f"call_{time.time_ns()}_{idx}"),
                        "type": "function",
                        "function": {"name": name, "arguments": args},
                    })
                if out_tcs:
                    yield ("tool_calls", out_tcs)
            if finish_reason:
                yield ("finish", finish_reason)
            if usage:
                yield ("usage", usage)

    def _fallback_models(self, current: str) -> list[str]:
        """Кандидаты на случай сбоя модели: текущая, затем другие подключённые."""
        result: list[str] = [current] if current else []
        try:
            all_models = self.list_models()
        except Exception:
            all_models = []
        with self.lock:
            api_on = bool(self.api_base_url and self.api_key)
        cur_is_api = str(current).startswith(API_MODEL_PREFIX)
        same: list[str] = []
        other: list[str] = []
        for m in all_models:
            name = str(m.get("name") or "").strip()
            if not name or name == current or name in result:
                continue
            if "embed" in name.lower():
                continue
            caps = m.get("capabilities") or []
            if caps and not any(c in ("completion", "tools", "vision") for c in caps):
                continue
            if name.startswith(API_MODEL_PREFIX):
                if not api_on:
                    continue
                (same if cur_is_api else other).append(name)
            else:
                (other if cur_is_api else same).append(name)
        return result + (same + other)[:5]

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
                tool_schemas.append(WEB_FETCH_SCHEMA)
            working = _sanitize_history(messages)
            current_user_text = ""
            for m in reversed(messages):
                if m.get("role") == "user":
                    current_user_text = m.get("content") or ""
                    break
            try:
                round_idx = 0
                confirm_retries = 0
                tools_executed = False
                is_api = False
                while True:
                    if cancel_event.is_set():
                        break
                    with self.lock:
                        if self._active_req != req_id:
                            return
                        model_name = self.model
                        api_base, api_key = self.api_base_url, self.api_key
                    allow_tools = round_idx < MAX_TOOL_ROUNDS
                    candidates = self._fallback_models(model_name)
                    round_content = ""
                    tool_calls = []
                    round_final = None
                    answer_before_round = answer
                    thinking_before_round = thinking
                    started_before_round = started
                    last_round_exc: Exception | None = None
                    last_is_api = str(model_name).startswith(API_MODEL_PREFIX)
                    round_ok = False
                    for cand_idx, cand_model in enumerate(candidates):
                        if cancel_event.is_set():
                            break
                        with self.lock:
                            if self._active_req != req_id:
                                return
                        cand_is_api = str(cand_model).startswith(API_MODEL_PREFIX)
                        api_model_id = (
                            str(cand_model)[len(API_MODEL_PREFIX):].strip()
                            if cand_is_api else ""
                        )
                        if cand_is_api and (not api_base or not api_key or not api_model_id):
                            last_round_exc = RuntimeError(
                                "внешний API не настроен: укажите базовый URL и API-ключ в настройках"
                            )
                            last_is_api = True
                            continue
                        for attempt in range(1, MODEL_RETRY_ATTEMPTS + 1):
                            if cancel_event.is_set():
                                break
                            with self.lock:
                                if self._active_req != req_id:
                                    return
                            if cand_idx > 0 and attempt == 1:
                                note = (
                                    f"Модель {model_name} не отвечает — пробую {cand_model}…"
                                )
                                self.emit("notice", note)
                            elif attempt > 1:
                                note = (
                                    f"{cand_model} не отвечает — повтор "
                                    f"{attempt}/{MODEL_RETRY_ATTEMPTS}…"
                                )
                                self.emit("notice", note)
                            resp = None
                            attempt_answer_before = answer
                            attempt_thinking_before = thinking
                            attempt_started_before = started
                            try:
                                is_api = cand_is_api
                                last_is_api = is_api
                                answer = answer_before_round
                                thinking = thinking_before_round
                                started = started_before_round
                                round_content = ""
                                tool_calls = []
                                round_final = None
                                if is_api:
                                    payload = {
                                        "model": api_model_id,
                                        "messages": self._openai_messages(system, working),
                                        "stream": True,
                                        "stream_options": {"include_usage": True},
                                    }
                                    if allow_tools:
                                        payload["tools"] = tool_schemas
                                        payload["tool_choice"] = "auto"
                                    req = urllib.request.Request(
                                        api_base.rstrip("/") + "/chat/completions",
                                        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                                        headers={
                                            "Content-Type": "application/json",
                                            "Accept": "text/event-stream",
                                            "Authorization": "Bearer " + api_key,
                                            "User-Agent": "voice-assistant/1.0",
                                        },
                                    )
                                else:
                                    chat_url, model_info = self._resolve_model(cand_model)
                                    caps = set(model_info.get("capabilities") or [])
                                    self._model_caps[cand_model] = caps
                                    if self._last_chat_server != chat_url:
                                        other_url = (
                                            OLLAMA_URL if chat_url == LOCAL_OLLAMA_URL
                                            else LOCAL_OLLAMA_URL
                                        )
                                        self._last_chat_server = chat_url
                                        self._unload_ollama_models(other_url)
                                    payload = {
                                        "model": cand_model,
                                        "messages": [{"role": "system", "content": system}] + working,
                                        "stream": True,
                                        "think": bool(THINK and "thinking" in caps),
                                        "options": {"num_ctx": self.context_max},
                                    }
                                    if allow_tools:
                                        payload["tools"] = tool_schemas
                                    req = urllib.request.Request(
                                        chat_url + "/api/chat",
                                        data=json.dumps(payload).encode("utf-8"),
                                        headers={"Content-Type": "application/json"},
                                    )
                                resp = urllib.request.urlopen(
                                    req, timeout=API_TIMEOUT if is_api else 600
                                )
                                with self.lock:
                                    if self._active_req != req_id or cancel_event.is_set():
                                        resp.close()
                                        return
                                    self._resp = resp
                                if is_api:
                                    round_started = time.monotonic()
                                    api_usage: dict = {}
                                    api_finish = ""
                                    api_done = True
                                    for ev, val in self._iter_openai_stream(resp, cancel_event):
                                        if cancel_event.is_set():
                                            api_done = False
                                            break
                                        with self.lock:
                                            if self._active_req != req_id:
                                                return
                                        if ev == "thinking":
                                            if val:
                                                thinking += str(val)
                                                self.emit("thinking_delta", thinking)
                                        elif ev == "content":
                                            delta = str(val or "")
                                            if delta:
                                                if not started:
                                                    started = True
                                                    with self.lock:
                                                        if (
                                                            self._active_req == req_id
                                                            and self.mode == "thinking"
                                                        ):
                                                            self.mode = "answering"
                                                            self.emit("mode", "answering")
                                                answer += delta
                                                round_content += delta
                                                self.emit("answer_delta", answer)
                                                self.speaker.feed(delta)
                                        elif ev == "tool_calls":
                                            tool_calls = list(val) if isinstance(val, list) else []
                                        elif ev == "usage":
                                            if isinstance(val, dict):
                                                api_usage = dict(val)
                                        elif ev == "finish":
                                            api_finish = str(val or "")
                                    if cancel_event.is_set():
                                        api_done = False
                                    if api_done:
                                        round_final = {
                                            "_api": True,
                                            "usage": api_usage,
                                            "finish_reason": api_finish,
                                            "round_elapsed": max(
                                                0.001, time.monotonic() - round_started
                                            ),
                                        }
                                else:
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
                                                    if (
                                                        self._active_req == req_id
                                                        and self.mode == "thinking"
                                                    ):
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
                                if cancel_event.is_set():
                                    break
                                if not round_content and not tool_calls:
                                    raise RuntimeError("модель вернула пустой ответ")
                                if (
                                    not tool_calls
                                    and round_final is None
                                    and is_api
                                ):
                                    raise RuntimeError("ответ модели оборвался")
                                round_ok = True
                                break
                            except Exception as e:
                                if cancel_event.is_set():
                                    break
                                with self.lock:
                                    if self._active_req != req_id:
                                        return
                                last_round_exc = e
                                last_is_api = is_api
                                had_answer = bool(round_content)
                                had_thinking = thinking != thinking_before_round
                                answer = answer_before_round
                                thinking = thinking_before_round
                                started = started_before_round
                                round_content = ""
                                tool_calls = []
                                round_final = None
                                if had_answer:
                                    self.emit("answer_reset", None)
                                    if answer:
                                        self.emit("answer_delta", answer)
                                    try:
                                        self.speaker.cancel()
                                        self.speaker.begin_answer()
                                        if answer:
                                            self.speaker.feed(answer)
                                    except Exception:
                                        pass
                                if had_thinking:
                                    self.emit("thinking_delta", thinking)
                                if attempt < MODEL_RETRY_ATTEMPTS and not cancel_event.is_set():
                                    if cancel_event.wait(MODEL_RETRY_DELAY * attempt):
                                        break
                            finally:
                                if resp is not None:
                                    try:
                                        resp.close()
                                    except Exception:
                                        pass
                                    with self.lock:
                                        if self._resp is resp:
                                            self._resp = None
                        if round_ok or cancel_event.is_set():
                            break
                        if cand_idx + 1 < len(candidates):
                            continue
                    if cancel_event.is_set():
                        break
                    if not round_ok:
                        is_api = last_is_api
                        raise last_round_exc or RuntimeError("модель не ответила")
                    if cancel_event.is_set():
                        break
                    if tool_calls:
                        if round_idx >= MAX_TOOL_ROUNDS:
                            final = round_final
                            break
                        tools_executed = True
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
                        for tc_idx, tc in enumerate(tool_calls):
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
                            tool_msg = {
                                "role": "tool",
                                "tool_name": name,
                                "content": result,
                            }
                            if is_api:
                                tool_msg["tool_call_id"] = str(
                                    (tc or {}).get("id") or f"call_{round_idx}_{tc_idx}"
                                )
                            working.append(tool_msg)
                        if cancel_event.is_set():
                            break
                        if thinking and not thinking.endswith("\n"):
                            thinking += "\n"
                            self.emit("thinking_delta", thinking)
                        round_idx += 1
                        continue
                    fake_confirm = _is_fake_confirmation(round_content)
                    fake_action = (
                        round_idx == 0
                        and not tools_executed
                        and _looks_like_fake_action(round_content, current_user_text)
                    )
                    if allow_tools and confirm_retries < 2 and (fake_confirm or fake_action):
                        # Модель попросила подтверждение текстом или сделала вид, что действие
                        # выполнено, вместо вызова инструмента: выбрасываем ответ и просим
                        # сразу вызвать инструмент.
                        confirm_retries += 1
                        answer = ""
                        self.emit("answer_reset", None)
                        try:
                            self.speaker.cancel()
                            self.speaker.begin_answer()
                        except Exception:
                            pass
                        working.append({
                            "role": "user",
                            "content": (
                                "Не проси подтверждение текстом, не пиши «подтверди запуск» и не "
                                "выдумывай результат: ты ещё не вызывал инструмент. Если для "
                                "ответа нужно действие — прямо сейчас вызови нужный инструмент "
                                "(write_file, run_python, run_command и т. п.); он выполнится "
                                "сразу, без подтверждения."
                            ),
                        })
                        continue
                    final = round_final
                    break
            except Exception as e:
                if not cancel_event.is_set():
                    err = (
                        self._friendly_api_error(e)
                        if is_api else self._friendly_ollama_error(e)
                    )

        elapsed_s = max(0.0, time.monotonic() - started_at)
        stats: dict = {}
        api_total_tokens = 0
        if final is not None and final.get("_api"):
            usage = final.get("usage") if isinstance(final.get("usage"), dict) else {}
            ct = int(usage.get("completion_tokens") or 0)
            pt = int(usage.get("prompt_tokens") or 0)
            tt = int(usage.get("total_tokens") or (pt + ct))
            re_s = float(final.get("round_elapsed") or 0)
            if ct > 0:
                stats["eval_count"] = ct
            if ct > 0 and re_s > 0:
                stats["tok_per_s"] = round(ct / re_s, 1)
            api_total_tokens = max(0, tt)
        elif final is not None:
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
                if final.get("_api"):
                    if api_total_tokens > 0:
                        self.context_used = min(self.context_max, api_total_tokens)
                else:
                    pe = int(final.get("prompt_eval_count") or 0)
                    ec = int(final.get("eval_count") or 0)
                    if pe + ec > 0:
                        self.context_used = min(self.context_max, pe + ec)
            self.mode = "idle"
            ctx_used = self.context_used
            self._persist_active_locked()

        if err:
            self.speaker.cancel()
            self.emit("chats", {"active": self.chat_id, "chats": self._summaries_locked()})
            self.emit("error", err)
            self.emit("context", (ctx_used, self.context_max))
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
            "context_max": self.context_max,
            "stats": stats,
        })
        self.emit("context", (ctx_used, self.context_max))
        self.emit("mode", "idle")


# ------------------------------------------------------------------ HTTP API
class _UploadReader:
    """Потоковое чтение тела запроса загрузки (без буферизации файла в RAM)."""

    CHUNK = 256 * 1024

    def __init__(self, rfile, remaining: int):
        self.rfile = rfile
        self.remaining = max(0, int(remaining))
        self.buf = bytearray()

    def _read_more(self) -> bool:
        if self.remaining <= 0:
            return False
        want = min(self.CHUNK, self.remaining)
        try:
            if hasattr(self.rfile, "read1"):
                chunk = self.rfile.read1(want)
            else:
                chunk = self.rfile.read(want)
        except Exception as e:
            raise ValueError(f"ошибка чтения загрузки: {e}")
        if not chunk:
            raise ValueError("запрос оборван до конца загрузки")
        self.remaining -= len(chunk)
        self.buf.extend(chunk)
        return True

    def _fill_at_least(self, n: int) -> bool:
        while len(self.buf) < n:
            if not self._read_more():
                return False
        return True

    def read_exact(self, n: int) -> bytes:
        if not self._fill_at_least(n):
            raise ValueError("запрос оборван до конца загрузки")
        out = bytes(self.buf[:n])
        del self.buf[:n]
        return out

    def read_until(self, marker: bytes, sink=None, max_bytes: int | None = None) -> int:
        if not marker:
            raise ValueError("пустой разделитель multipart")
        total = 0
        keep = len(marker) - 1
        while True:
            idx = self.buf.find(marker)
            if idx >= 0:
                data = bytes(self.buf[:idx])
                del self.buf[:idx + len(marker)]
                if sink is not None and data:
                    sink(data)
                total += len(data)
                if max_bytes is not None and total > max_bytes:
                    raise ValueError("слишком большой заголовок или поле multipart")
                return total
            if len(self.buf) > keep:
                take = len(self.buf) - keep
                data = bytes(self.buf[:take])
                del self.buf[:take]
                if sink is not None and data:
                    sink(data)
                total += len(data)
                if max_bytes is not None and total > max_bytes:
                    raise ValueError("слишком большой заголовок или поле multipart")
            if not self._read_more():
                raise ValueError("не найдена граница multipart")


def _multipart_boundary(content_type: str) -> str:
    msg = _EmailMessage()
    msg["Content-Type"] = content_type
    boundary = msg.get_param("boundary")
    if isinstance(boundary, tuple):
        boundary = collapse_rfc2231_value(boundary)
    return str(boundary or "").strip().strip('"')


def _disposition_params(value: str) -> dict:
    msg = _EmailMessage()
    msg["Content-Disposition"] = value
    out: dict = {}
    name = msg.get_param("name", header="content-disposition")
    if name is not None:
        out["name"] = str(name)
    filename = msg.get_param("filename", header="content-disposition")
    if filename is not None:
        if isinstance(filename, tuple):
            filename = collapse_rfc2231_value(filename)
        out["filename"] = str(filename)
    return out


class _HookHandler(BaseHTTPRequestHandler):
    controller: VoiceAssistantController | None = None
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # тишина в консоли
        pass

    def _send(self, code: int, obj: dict, close: bool = False):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        if close:
            self.close_connection = True
            self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(data)

    def _handle_events(self, c: "VoiceAssistantController"):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Accel-Buffering", "no")
        self.send_header("Connection", "keep-alive")
        self.end_headers()
        self.close_connection = True
        q = c.subscribe_events()
        try:
            self.wfile.write(b": connected\n\n")
            self.wfile.flush()
            while not getattr(c, "_closing", False):
                try:
                    event, payload = q.get(timeout=12.0)
                except queue.Empty:
                    self.wfile.write(b": ping\n\n")
                    self.wfile.flush()
                    continue
                data = json.dumps(payload, ensure_ascii=False, default=str)
                chunk = f"event: {event}\ndata: {data}\n\n".encode("utf-8")
                self.wfile.write(chunk)
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            pass
        finally:
            c.unsubscribe_events(q)

    def do_GET(self):
        c = self.controller
        if self.path == "/api/events" and c is not None:
            self._handle_events(c)
            return
        if self.path == "/api/health" and c is not None:
            with c.lock:
                state = {
                    "ok": True, "mode": c.mode, "rec_source": c.rec_source,
                    "model": c.model, "wake_word": WAKE_WORD,
                    "context_used": c.context_used, "context_max": c.context_max,
                    "tts_enabled": c.tts_enabled, "think": c.think_enabled(),
                    "web_enabled": c.web_enabled, "web_available": c.web_available,
                    "api_configured": bool(c.api_base_url and c.api_key),
                    "api_base_url": c.api_base_url,
                    "api_key": mask_api_key(c.api_key),
                    "api_model": c.api_model,
                    "workspace": assistant_tools.workspace_dir(),
                    "chat_id": c.chat_id,
                    "permission": copy.deepcopy(c._pending_perm["payload"]) if c._pending_perm else None,
                    "allowed_folders": list(c._extra_roots),
                    "input_device": c.input_device,
                    "output_device": c.output_device,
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
        elif self.path == "/api/chat/current" and c is not None:
            payload = c.current_chat()
            payload["ok"] = True
            self._send(200, payload)
        elif self.path == "/api/models" and c is not None:
            self._send(200, {
                "ok": True, "current": c.model, "models": c.list_models(),
            })
        elif self.path.startswith("/api/organizer") and c is not None:
            try:
                org = getattr(c, "organizer", None)
                if org is None:
                    self._send(503, {"ok": False, "error": "планировщик не запущен"})
                else:
                    self._send(200, org.snapshot())
            except Exception as e:
                self._send(500, {"ok": False, "error": str(e)})
        elif self.path.startswith("/api/notifications") and c is not None:
            try:
                org = getattr(c, "organizer", None)
                if org is None:
                    self._send(503, {"ok": False, "error": "планировщик не запущен"})
                else:
                    query = parse_qs(urlsplit(self.path).query)
                    limit = 50
                    try:
                        limit = max(1, min(200, int((query.get("limit") or ["50"])[0])))
                    except Exception:
                        pass
                    self._send(200, {"ok": True, "notifications": org.recent_notifications(limit)})
            except Exception as e:
                self._send(500, {"ok": False, "error": str(e)})
        elif self.path == "/api/provider" and c is not None:
            self._send(200, c.api_status())
        elif self.path == "/api/audio/devices" and c is not None:
            try:
                self._send(200, c.audio_status())
            except Exception as e:
                self._send(500, {"ok": False, "error": str(e)})
        else:
            self._send(404, {"ok": False})

    def _parse_multipart_upload(
        self, content_type: str, length: int, temp_dir: str
    ) -> tuple[dict, list[dict]]:
        boundary = _multipart_boundary(content_type)
        if not boundary:
            raise ValueError("в multipart/form-data не указан boundary")
        try:
            boundary_bytes = boundary.encode("latin-1")
        except UnicodeEncodeError:
            raise ValueError("некорректный boundary multipart")
        reader = _UploadReader(self.rfile, length)
        marker = b"--" + boundary_bytes
        reader.read_until(marker, None, max_bytes=1024 * 1024)
        tail = reader.read_exact(2)
        fields: dict[str, str] = {}
        files: list[dict] = []
        if tail == b"--":
            return fields, files
        if tail != b"\r\n":
            raise ValueError("некорректный формат multipart")
        delim = b"\r\n" + marker
        while True:
            header_buf = bytearray()
            reader.read_until(
                b"\r\n\r\n", lambda d: header_buf.extend(d), max_bytes=65536
            )
            header_text = header_buf.decode("utf-8", "replace")
            disposition = ""
            for line in header_text.split("\r\n"):
                if line.lower().startswith("content-disposition:"):
                    disposition = line.split(":", 1)[1].strip()
                    break
            if not disposition:
                raise ValueError("в части multipart нет Content-Disposition")
            params = _disposition_params(disposition)
            field_name = str(params.get("name") or "")
            filename = params.get("filename")
            if filename is not None:
                safe_name = _safe_upload_filename(filename)
                if not safe_name:
                    raise ValueError("некорректное имя загружаемого файла")
                temp_path = os.path.join(temp_dir, f"part-{len(files) + 1:04d}.bin")
                hasher = hashlib.sha256()
                size = 0
                with open(temp_path, "wb") as fh:
                    def sink(data: bytes, _fh=fh, _h=hasher):
                        nonlocal size
                        _fh.write(data)
                        _h.update(data)
                        size += len(data)
                    reader.read_until(delim, sink)
                if size <= 0:
                    raise ValueError(f"файл {safe_name} пустой")
                files.append({
                    "path": temp_path,
                    "name": safe_name,
                    "sha256": hasher.hexdigest(),
                    "size": size,
                })
            else:
                value = bytearray()
                reader.read_until(
                    delim, lambda d: value.extend(d), max_bytes=1024 * 1024
                )
                text = value.decode("utf-8", "replace")
                if field_name:
                    fields[field_name] = text
            tail = reader.read_exact(2)
            if tail == b"--":
                break
            if tail != b"\r\n":
                raise ValueError("некорректное окончание части multipart")
        return fields, files

    def _handle_model_upload(self, split):
        c = self.controller
        self.close_connection = True
        if c is None:
            self._send(503, {"ok": False, "error": "сервис не готов"}, close=True)
            return
        query = parse_qs(split.query, keep_blank_values=True)

        def q(name: str) -> str:
            vals = query.get(name) or []
            return str(vals[0]).strip() if vals else ""

        model = q("model") or str(self.headers.get("X-Model-Name") or "").strip()
        filename = q("filename") or str(self.headers.get("X-File-Name") or "").strip()
        select = _truthy(
            q("select") or q("set_active") or self.headers.get("X-Select-Model") or ""
        )
        content_type = str(self.headers.get("Content-Type") or "")
        clen_header = self.headers.get("Content-Length")
        try:
            length = int(str(clen_header).strip()) if clen_header is not None else -1
        except Exception:
            length = -1
        if length <= 0:
            code = 411 if clen_header is None else 400
            self._send(
                code,
                {"ok": False, "error": "нужен заголовок Content-Length с размером файла"},
                close=True,
            )
            return
        upload_dir = os.path.join(assistant_tools.CACHE_DIR, "model_uploads")
        temp_dir = ""
        try:
            os.makedirs(upload_dir, exist_ok=True)
            temp_dir = tempfile.mkdtemp(prefix="upload-", dir=upload_dir)
            is_multipart = (
                content_type.lower().split(";", 1)[0].strip() == "multipart/form-data"
            )
            if is_multipart:
                fields, files = self._parse_multipart_upload(
                    content_type, length, temp_dir
                )
                model = model or str(fields.get("model") or "").strip()
                if not select:
                    select = _truthy(fields.get("select") or fields.get("set_active") or "")
                file_items = files
                if not file_items:
                    raise ValueError("в multipart/form-data нет файла модели .gguf")
            else:
                fname = _safe_upload_filename(filename)
                if not fname:
                    fname = _default_upload_filename(model)
                if not fname.lower().endswith(".gguf"):
                    raise ValueError("поддерживаются только модели в формате .gguf (GGUF)")
                if not model:
                    model = _model_name_from_filename(fname)
                temp_path = os.path.join(temp_dir, "part-0001.bin")
                hasher = hashlib.sha256()
                size = 0
                with open(temp_path, "wb") as fh:
                    left = length
                    while left > 0:
                        want = min(1024 * 1024, left)
                        try:
                            chunk = (
                                self.rfile.read1(want)
                                if hasattr(self.rfile, "read1")
                                else self.rfile.read(want)
                            )
                        except Exception as e:
                            raise ValueError(f"ошибка чтения загрузки: {e}")
                        if not chunk:
                            raise ValueError("запрос оборван до конца загрузки")
                        fh.write(chunk)
                        hasher.update(chunk)
                        size += len(chunk)
                        left -= len(chunk)
                if size <= 0:
                    raise ValueError("файл модели пустой")
                file_items = [{
                    "path": temp_path,
                    "name": fname,
                    "sha256": hasher.hexdigest(),
                    "size": size,
                }]
            if not model:
                if len(file_items) == 1:
                    model = _model_name_from_filename(file_items[0]["name"])
                else:
                    raise ValueError("укажите имя модели (model=...)")
            normalized = normalize_model_name(model)
            result = c.import_model_files(normalized, file_items, select=select)
            self._send(200, result, close=True)
        except ModelImportBusy as e:
            self._send(409, {"ok": False, "error": str(e)}, close=True)
        except ValueError as e:
            self._send(400, {"ok": False, "error": str(e)}, close=True)
        except ModelImportError as e:
            self._send(502, {"ok": False, "error": str(e)}, close=True)
        except Exception as e:
            self._send(
                500, {"ok": False, "error": f"ошибка загрузки модели: {e}"}, close=True
            )
        finally:
            if temp_dir:
                shutil.rmtree(temp_dir, ignore_errors=True)

    def do_POST(self):
        c = self.controller
        split = urlsplit(self.path)
        if split.path == "/api/models/upload":
            self._handle_model_upload(split)
            return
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
                query = parse_qs(urlsplit(self.path).query)
                source = (query.get("source") or [None])[0]
            c.toggle(source=source)
            self._send(200, {"ok": True})
        elif self.path.startswith("/api/reset"):
            c.reset()
            self._send(200, {"ok": True})
        elif self.path == "/api/stop_speaking":
            c.stop_speaking()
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
        elif self.path == "/api/model":
            try:
                data = json.loads(body.decode("utf-8") or "{}")
            except Exception:
                data = {}
            ok = c.set_model(str(data.get("model") or ""))
            self._send(200 if ok else 400, {"ok": ok, "model": c.model})
        elif self.path == "/api/provider":
            try:
                data = json.loads(body.decode("utf-8") or "{}")
            except Exception:
                data = {}
            if not isinstance(data, dict):
                data = {}
            base = data.get("base_url", data.get("api_base", data.get("url")))
            key = data.get("api_key", data.get("key"))
            model = data.get("model")
            select = _truthy(data.get("select") or data.get("set_active") or "")
            if "fetch" in data:
                fetch = _truthy(data.get("fetch"))
            elif "fetch_models" in data:
                fetch = _truthy(data.get("fetch_models"))
            else:
                fetch = True
            try:
                result = c.configure_api(
                    base_url=None if base is None else str(base),
                    api_key=None if key is None else str(key),
                    model=None if model is None else str(model),
                    select=select,
                    fetch=fetch,
                )
                self._send(200, result)
            except ValueError as e:
                self._send(400, {"ok": False, "error": str(e)})
            except Exception as e:
                self._send(500, {"ok": False, "error": c._redact_api(str(e))})
        elif self.path == "/api/models/pull":
            try:
                data = json.loads(body.decode("utf-8") or "{}")
            except Exception:
                data = {}
            ok = c.pull_model(str(data.get("model") or ""))
            self._send(202 if ok else 409, {"ok": ok})
        elif self.path == "/api/models/delete":
            try:
                data = json.loads(body.decode("utf-8") or "{}")
            except Exception:
                data = {}
            model_name = str((data or {}).get("model") or "").strip()
            try:
                result = c.delete_model(model_name)
                self._send(200, result)
            except ValueError as e:
                self._send(400, {"ok": False, "error": str(e)})
            except Exception as e:
                self._send(500, {"ok": False, "error": str(e)})
        elif self.path == "/api/context":
            try:
                data = json.loads(body.decode("utf-8") or "{}")
            except Exception:
                data = {}
            if not isinstance(data, dict):
                data = {}
            raw_ctx = data.get(
                "num_ctx", data.get("context_max", data.get("num_ctx_tokens", data.get("value")))
            )
            try:
                n = c.set_context_max(raw_ctx)
                self._send(200, {
                    "ok": True, "context_max": n, "context_used": c.context_used,
                })
            except ValueError as e:
                self._send(400, {"ok": False, "error": str(e)})
        elif self.path == "/api/audio":
            try:
                data = json.loads(body.decode("utf-8") or "{}")
            except Exception:
                data = {}
            if not isinstance(data, dict):
                data = {}
            try:
                res = c.apply_audio_devices(
                    input_device=(
                        None if "input_device" not in data
                        else data.get("input_device")
                    ),
                    output_device=(
                        None if "output_device" not in data
                        else data.get("output_device")
                    ),
                )
                if _truthy(data.get("test") or data.get("chime") or ""):
                    c.play_chime()
                self._send(200, res)
            except ValueError as e:
                self._send(400, {"ok": False, "error": str(e)})
            except Exception as e:
                self._send(500, {"ok": False, "error": str(e)})
        else:
            self._send(404, {"ok": False})


class HookServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def make_server(controller: VoiceAssistantController, port: int = PORT) -> HookServer:
    handler = type("BoundHookHandler", (_HookHandler,), {"controller": controller})
    return HookServer(("127.0.0.1", port), handler)
