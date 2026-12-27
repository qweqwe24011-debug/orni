"""Общие утилиты инструментов 37–45 (память, голос, транскрибация, перевод,
разработка, автоматизация, бэкапы и сейф).

Пароли, токены и ключи API хранятся только локально в
~/.config/voice-assistant/extra.json (права 600; путь меняется переменной
VOICE_ASSISTANT_EXTRA) и не возвращаются в ответах инструментов.
"""
from __future__ import annotations

import json
import os
import re
import tempfile
import threading

from system_tools import (
    SystemToolError,
    _as_float,
    _as_int,
    _cache_dir,
    _resolve_path,
    _run,
    _trim,
    _truthy,
    _which,
    _workspace_dir,
)

# HTTP/HTML/текстовые помощники уже реализованы для коммуникаций — переиспользуем.
from comm_tools._common import (  # noqa: F401
    MAX_HTTP_BYTES,
    clean_text,
    http_json,
    http_request,
    parse_html_page,
    redact,
    strip_html,
    valid_url,
)

MAX_TEXT = 12000
_CONFIG_LOCK = threading.RLock()
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"


class ExtraToolError(SystemToolError):
    """Ошибка инструмента 37–45 (показывается модели как текст)."""


# ------------------------------------------------------------------ конфиг
def config_path() -> str:
    raw = os.environ.get("VOICE_ASSISTANT_EXTRA")
    if raw:
        return os.path.realpath(os.path.abspath(os.path.expanduser(raw)))
    return os.path.join(os.path.expanduser("~"), ".config", "voice-assistant", "extra.json")


def load_config() -> dict:
    path = config_path()
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        try:
            os.chmod(path, 0o600)
        except Exception:
            pass
        return data if isinstance(data, dict) else {}
    except FileNotFoundError:
        return {}
    except Exception:
        return {}


def save_config(cfg: dict) -> None:
    path = config_path()
    parent = os.path.dirname(path) or "."
    os.makedirs(parent, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".extra-", suffix=".tmp", dir=parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
            f.write("\n")
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
        try:
            os.chmod(path, 0o600)
        except Exception:
            pass
    except Exception:
        try:
            os.unlink(tmp)
        except Exception:
            pass
        raise


def atomic_write(path: str, text: str, mode: int = 0o600) -> None:
    parent = os.path.dirname(path) or "."
    os.makedirs(parent, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", suffix=".tmp", dir=parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        try:
            os.chmod(tmp, mode)
        except Exception:
            pass
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except Exception:
            pass
        raise


def settings_path() -> str:
    raw = os.environ.get("VOICE_ASSISTANT_SETTINGS")
    if raw:
        return os.path.realpath(os.path.abspath(os.path.expanduser(raw)))
    return os.path.join(os.path.expanduser("~"), ".config", "voice-assistant", "settings.json")


def load_settings() -> dict:
    try:
        with open(settings_path(), encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_settings(updates: dict) -> dict:
    path = settings_path()
    with _CONFIG_LOCK:
        data = load_settings()
        data.update(updates or {})
        atomic_write(path, json.dumps(data, ensure_ascii=False, indent=2), 0o600)
        return data


# ------------------------------------------------------------------ секреты
SECRET_KEY_HINTS = (
    "password", "passwd", "token", "secret", "api_key", "apikey", "access_key",
    "private_key", "auth", "credential", "totp_secret", "master_password",
)


def is_secret_key(key: str) -> bool:
    lk = str(key or "").lower()
    if any(h in lk for h in SECRET_KEY_HINTS):
        return True
    if lk in ("key", "keys"):
        return True
    if lk.endswith("_key") and "public" not in lk:
        return True
    return False


def find_secret_values(obj, skip_keys=("has_password", "has_token", "has_key", "key_set")) -> list[str]:
    out: list[str] = []

    def walk(x, key=""):
        if isinstance(x, dict):
            for k, v in x.items():
                lk = str(k).lower()
                if any(sk in lk for sk in skip_keys):
                    continue
                if is_secret_key(k) and isinstance(v, str) and v:
                    out.append(v)
                else:
                    walk(v, k)
        elif isinstance(x, list):
            for v in x:
                walk(v, key)

    walk(obj)
    return out


def all_secrets() -> list[str]:
    vals: list[str] = []
    try:
        vals.extend(find_secret_values(load_config()))
    except Exception:
        pass
    try:
        st = load_settings()
        for k, v in st.items():
            if is_secret_key(k) and isinstance(v, str) and v:
                vals.append(v)
    except Exception:
        pass
    # дедупликация, длинные раньше
    uniq = sorted({str(v) for v in vals if v and len(str(v)) >= 3}, key=len, reverse=True)
    return uniq


def redact_all(text) -> str:
    return redact(text, all_secrets())


def clean_list(v, limit: int = 50) -> list[str]:
    if v is None or v == "":
        return []
    if isinstance(v, (list, tuple)):
        items = [str(x).strip() for x in v]
    else:
        items = [p.strip() for p in re.split(r"[,;\n]+", str(v)) if p.strip()]
    out = []
    seen = set()
    for it in items:
        if it and it not in seen:
            seen.add(it)
            out.append(it[:300])
        if len(out) >= limit:
            break
    return out


def as_dict(v, what: str = "параметр") -> dict:
    if isinstance(v, dict):
        return v
    if isinstance(v, str) and v.strip():
        try:
            obj = json.loads(v)
            if isinstance(obj, dict):
                return obj
        except Exception:
            pass
    raise ExtraToolError(f"{what} должен быть объектом JSON")


def valid_name(raw, what: str = "имя", limit: int = 80) -> str:
    s = clean_text(raw, limit)
    if not s:
        raise ExtraToolError(f"не указано {what}")
    if not re.match(r"^[\w .@+:/()#-]+$", s, re.UNICODE):
        raise ExtraToolError(f"некорректное {what}: {raw!r}")
    return s


def safe_filename(raw, what: str = "имя файла", default: str = "") -> str:
    s = clean_text(raw, 160) or default
    if not s:
        raise ExtraToolError(f"не указано {what}")
    if "/" in s or "\\" in s or s in (".", "..") or any(c in s for c in "\r\n\x00"):
        raise ExtraToolError(f"некорректное {what}: {raw!r}")
    return s


def now_iso() -> str:
    import datetime as _dt
    return _dt.datetime.now().astimezone().isoformat(timespec="seconds")


# ------------------------------------------------------------------ LLM (Ollama / API)
def ollama_url() -> str:
    return (os.environ.get("OLLAMA_URL") or "http://127.0.0.1:11434").rstrip("/")


def llm_generate(prompt: str, system: str = "", model: str | None = None,
                 timeout: float = 120.0, temperature: float = 0.1, max_tokens: int = 2000) -> dict:
    """Сгенерировать текст локальной Ollama, запасной путь — внешний API из settings."""
    prompt = str(prompt or "").strip()
    if not prompt:
        raise ExtraToolError("пустой запрос к модели")
    st = load_settings()
    candidates: list[str] = []
    if model:
        candidates.append(str(model))
    for cand in (st.get("model"), os.environ.get("OLLAMA_MODEL"), "ornith-1.5:9b", "ministral-3:8b"):
        if isinstance(cand, str) and cand.strip() and cand.strip() not in candidates:
            candidates.append(cand.strip())
    errors: list[str] = []
    for mdl in candidates:
        if mdl.startswith("api:"):
            continue
        body = {
            "model": mdl,
            "messages": ([{"role": "system", "content": system}] if system else [])
            + [{"role": "user", "content": prompt}],
            "stream": False,
            "options": {"temperature": temperature, "num_predict": max_tokens},
        }
        try:
            data, _ = http_json(ollama_url() + "/api/chat", method="POST", json_body=body,
                                timeout=timeout, secrets=all_secrets())
            msg = (data or {}).get("message") if isinstance(data, dict) else None
            text = (msg or {}).get("content") if isinstance(msg, dict) else ""
            if isinstance(text, str) and text.strip():
                return {"text": text.strip(), "model": mdl, "engine": "ollama"}
            errors.append(f"{mdl}: пустой ответ")
        except Exception as e:
            errors.append(f"{mdl}: {redact_all(str(e))[:160]}")
    # Внешний API (OpenAI-совместимый)
    api_base = str(st.get("api_base_url") or os.environ.get("VOICE_ASSISTANT_API_BASE") or "").strip()
    api_key = str(st.get("api_key") or os.environ.get("VOICE_ASSISTANT_API_KEY") or "").strip()
    api_model = str(model or st.get("api_model") or os.environ.get("VOICE_ASSISTANT_API_MODEL") or "").strip()
    if api_base and api_key and api_model:
        base = api_base.rstrip("/")
        for suffix in ("/chat/completions", "/responses"):
            if base.endswith(suffix):
                base = base[: -len(suffix)]
        url = base + "/chat/completions"
        body = {
            "model": api_model,
            "messages": ([{"role": "system", "content": system}] if system else [])
            + [{"role": "user", "content": prompt}],
            "temperature": temperature,
            "stream": False,
        }
        try:
            data, _ = http_json(url, method="POST",
                                headers={"Authorization": f"Bearer {api_key}"},
                                json_body=body, timeout=timeout, secrets=[api_key])
            choices = (data or {}).get("choices") if isinstance(data, dict) else None
            if isinstance(choices, list) and choices:
                text = ((choices[0] or {}).get("message") or {}).get("content") or ""
                if isinstance(text, str) and text.strip():
                    return {"text": text.strip(), "model": api_model, "engine": "api"}
            errors.append("api: пустой ответ")
        except Exception as e:
            errors.append(f"api: {redact_all(str(e))[:160]}")
    raise ExtraToolError("не удалось выполнить запрос к модели: " + "; ".join(errors[:6]))
