"""38. Голос TTS: выбор голоса Piper, скорости, громкости, голосовые уведомления.

Настройки сохраняются в ~/.config/voice-assistant/settings.json (права 600):
tts_model / tts_voice, tts_length_scale, tts_volume, tts_enabled,
tts_notify_voice, tts_notify_sound. Бэкенд читает их при каждом запуске озвучки.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from ._common import (
    ExtraToolError, _CONFIG_LOCK, atomic_write, clean_text, load_settings,
    redact_all, save_settings, settings_path,
)
from system_tools import _as_float, _as_int, _resolve_path, _truthy, _which, _workspace_dir

_NAMES_RU = {
    "irina": "Ирина", "denis": "Денис", "dmitri": "Дмитрий", "dmitry": "Дмитрий",
    "ruslan": "Руслан", "anna": "Анна", "elena": "Елена", "pavel": "Павел",
    "alena": "Алёна", "marina": "Марина", "sergey": "Сергей", "svetlana": "Светлана",
    "alexandr": "Александр", "alexander": "Александр", "kirill": "Кирилл",
    "maxim": "Максим", "natalia": "Наталья", "tatiana": "Татьяна", "yuri": "Юрий",
    "olga": "Ольга", "mikhail": "Михаил", "andrey": "Андрей", "andrei": "Андрей",
    "vladimir": "Владимир", "ekaterina": "Екатерина", "ksenia": "Ксения",
}
_LANG_RU = {
    "ru": "русский", "en": "английский", "de": "немецкий", "fr": "французский",
    "es": "испанский", "it": "итальянский", "pl": "польский", "uk": "украинский",
    "tr": "турецкий", "zh": "китайский", "ja": "японский",
}


def default_voices_dir() -> str:
    return os.path.join(os.path.expanduser("~"), ".local", "share", "piper-voices")


def voices_dirs() -> list[str]:
    out: list[str] = []
    env = os.environ.get("VOICE_ASSISTANT_VOICES_DIR")
    if env:
        for p in env.split(os.pathsep):
            p = os.path.expanduser(p.strip())
            if p and p not in out:
                out.append(p)
    d = default_voices_dir()
    if d not in out:
        out.append(d)
    return out


def piper_bin() -> str:
    env = os.environ.get("VOICE_ASSISTANT_PIPER")
    if env:
        return os.path.realpath(os.path.abspath(os.path.expanduser(env)))
    found = shutil.which("piper")
    if found:
        return found
    return os.path.join(os.path.expanduser("~"), ".local", "bin", "piper")


def paplay_bin() -> str | None:
    env = os.environ.get("VOICE_ASSISTANT_PAPLAY")
    if env:
        p = os.path.realpath(os.path.abspath(os.path.expanduser(env)))
        return p if os.path.isfile(p) and os.access(p, os.X_OK) else None
    return shutil.which("paplay")


def _stem(path: str) -> str:
    base = os.path.basename(path)
    if base.endswith(".onnx"):
        base = base[:-5]
    return base


def _friendly(stem: str) -> str:
    parts = stem.split("-")
    name_key = " ".join(parts[1:2]).lower()
    name = _NAMES_RU.get(name_key, parts[1].capitalize() if len(parts) > 1 else stem)
    lang = parts[0].replace("_", "-") if parts else ""
    quality = parts[-1] if len(parts) >= 3 else ""
    extra = ", ".join(x for x in (lang, quality) if x)
    return f"{name} ({extra})" if extra else name


def _voice_info(path: str) -> dict:
    path = os.path.realpath(path)
    stem = _stem(path)
    info: dict = {
        "id": stem,
        "name": _friendly(stem),
        "path": path,
        "exists": os.path.isfile(path),
        "sample_rate": 22050,
        "num_speakers": 1,
        "language": "",
        "quality": stem.split("-")[-1] if "-" in stem else "",
        "bytes": os.path.getsize(path) if os.path.isfile(path) else 0,
    }
    parts = stem.split("-")
    if len(parts) >= 2:
        code = parts[0].split("_")[0].lower()
        info["language"] = code
        info["language_name"] = _LANG_RU.get(code, code)
    cfg_path = path + ".json"
    try:
        with open(cfg_path, encoding="utf-8") as f:
            cfg = json.load(f)
        if isinstance(cfg, dict):
            audio = cfg.get("audio") if isinstance(cfg.get("audio"), dict) else {}
            sr = audio.get("sample_rate")
            if isinstance(sr, int) and sr > 0:
                info["sample_rate"] = sr
            sp = cfg.get("num_speakers")
            if isinstance(sp, int) and sp > 0:
                info["num_speakers"] = sp
            if isinstance(cfg.get("language"), dict) and cfg["language"].get("code"):
                code = str(cfg["language"]["code"]).split("_")[0].lower()
                info["language"] = code
                info["language_name"] = _LANG_RU.get(code, code)
    except Exception:
        pass
    return info


def list_voices() -> list[dict]:
    seen: dict[str, str] = {}
    for d in voices_dirs():
        if not os.path.isdir(d):
            continue
        try:
            names = sorted(os.listdir(d))
        except Exception:
            continue
        for name in names:
            if not name.endswith(".onnx"):
                continue
            p = os.path.realpath(os.path.join(d, name))
            if os.path.isfile(p) and p not in seen:
                seen[p] = name
    return [_voice_info(p) for p in seen]


def resolve_voice(raw) -> str:
    s = clean_text(raw, 1000)
    if not s:
        raise ExtraToolError("укажите голос (voice) или id из списка voice → voices")
    candidates = []
    if s.endswith(".onnx") or os.sep in s or "/" in s:
        p = os.path.expanduser(s)
        if not os.path.isabs(p):
            for d in voices_dirs():
                cand = os.path.join(d, p)
                if os.path.isfile(cand):
                    p = cand
                    break
        p = os.path.realpath(os.path.abspath(p))
        if not os.path.isfile(p):
            raise ExtraToolError(f"файл голоса не найден: {s}")
        return p
    voices = list_voices()
    low = s.lower()
    stem_target = low[:-5] if low.endswith(".onnx") else low
    # точное совпадение id/имени файла
    for v in voices:
        if v["id"].lower() == stem_target or os.path.basename(v["path"]).lower() == low:
            return v["path"]
    # совпадение по имени (Ирина / irina) и языке
    wanted = stem_target.replace("-", " ").replace("_", " ")
    matches = []
    for v in voices:
        hay = (v["id"] + " " + v["name"] + " " + os.path.basename(v["path"])).lower().replace("-", " ").replace("_", " ")
        parts = [x for x in re.split(r"\s+", wanted) if x]
        if parts and all(p in hay for p in parts):
            matches.append(v)
    if len(matches) == 1:
        return matches[0]["path"]
    if len(matches) > 1:
        # предпочитаем более короткое имя файла
        matches.sort(key=lambda v: len(v["id"]))
        return matches[0]["path"]
    avail = ", ".join(v["id"] for v in voices[:20]) or "голоса не найдены"
    raise ExtraToolError(f"голос не найден: {s}; доступны: {avail}")


def _default_model() -> str:
    env = os.environ.get("VOICE_ASSISTANT_TTS_MODEL")
    if env:
        return os.path.realpath(os.path.abspath(os.path.expanduser(env)))
    return os.path.join(default_voices_dir(), "ru_RU-irina-medium.onnx")


def _config() -> dict:
    st = load_settings()
    ls = st.get("tts_length_scale")
    if not isinstance(ls, (int, float)) or not (0.3 <= float(ls) <= 3.0):
        try:
            ls = float(os.environ.get("VOICE_ASSISTANT_TTS_LENGTH_SCALE", "1.0"))
        except Exception:
            ls = 1.0
        ls = min(3.0, max(0.3, ls))
    vol = st.get("tts_volume")
    if not isinstance(vol, (int, float)):
        vol = 1.0
    vol = min(1.0, max(0.0, float(vol)))
    model = ""
    for key in ("tts_model", "tts_voice"):
        val = st.get(key)
        if isinstance(val, str) and val.strip():
            try:
                model = resolve_voice(val)
                break
            except ExtraToolError:
                continue
    if not model:
        cand = _default_model()
        if os.path.isfile(cand):
            model = os.path.realpath(cand)
        else:
            vs = list_voices()
            model = vs[0]["path"] if vs else cand
    enabled = st.get("tts_enabled")
    if not isinstance(enabled, bool):
        enabled = os.environ.get("VOICE_ASSISTANT_TTS", "1").lower() in ("1", "true", "yes", "on")
    notify_voice = st.get("tts_notify_voice")
    if not isinstance(notify_voice, bool):
        notify_voice = True
    notify_sound = st.get("tts_notify_sound")
    if not isinstance(notify_sound, bool):
        notify_sound = True
    return {
        "model": model,
        "length_scale": round(float(ls), 3),
        "speed": round(1.0 / float(ls), 3),
        "volume": round(float(vol), 3),
        "enabled": bool(enabled),
        "notify_voice": bool(notify_voice),
        "notify_sound": bool(notify_sound),
        "output_device": clean_text(st.get("output_device"), 200),
    }


def _public_config() -> dict:
    c = _config()
    info = _voice_info(c["model"])
    pb = piper_bin()
    return {
        "ok": True,
        "voice": info,
        "voice_id": info["id"],
        "voice_name": info["name"],
        "model": c["model"],
        "speed": c["speed"],
        "length_scale": c["length_scale"],
        "volume": c["volume"],
        "enabled": c["enabled"],
        "notify_voice": c["notify_voice"],
        "notify_sound": c["notify_sound"],
        "output_device": c["output_device"],
        "piper": pb,
        "piper_available": os.path.isfile(pb) and os.access(pb, os.X_OK),
        "settings_path": settings_path(),
    }


def _save_updates(updates: dict) -> None:
    for k, v in updates.items():
        if isinstance(v, str) and len(v) > 500:
            raise ExtraToolError(f"слишком длинное значение параметра {k}")
    save_settings(updates)


def synthesize_file(text: str, out_path: str = "", *, voice: str | None = None,
                    speed=None, length_scale=None, volume=None, timeout: int = 180) -> dict:
    """Озвучить текст в WAV-файл выбранным голосом. Возвращает описание файла."""
    text = clean_text(text, 4000)
    if not text:
        raise ExtraToolError("укажите текст для озвучки (text)")
    cfg = _config()
    model = resolve_voice(voice) if voice else cfg["model"]
    if not os.path.isfile(model):
        raise ExtraToolError(
            f"файл голоса не найден: {model}. Установите голос Piper или выберите другой через voice set"
        )
    pb = piper_bin()
    if not (os.path.isfile(pb) and os.access(pb, os.X_OK)):
        raise ExtraToolError(f"Piper не найден: {pb}")
    if length_scale is not None:
        ls = _as_float(length_scale, cfg["length_scale"], 0.3, 3.0)
    elif speed is not None:
        sp = _as_float(speed, cfg["speed"], 0.3, 3.3)
        ls = round(1.0 / sp, 3)
    else:
        ls = cfg["length_scale"]
    ls = max(0.3, min(3.0, float(ls)))
    if volume is None:
        vol = cfg["volume"]
    else:
        vol = _as_float(volume, cfg["volume"], 0.0, 1.0)
    if out_path:
        out = _resolve_path(out_path, default_dir=os.path.join(_workspace_dir(), "tts"))
    else:
        stamp = time.strftime("%Y%m%d-%H%M%S")
        out = os.path.join(_workspace_dir(), "tts", f"tts-{stamp}-{os.getpid()}.wav")
    parent = os.path.dirname(out) or "."
    os.makedirs(parent, exist_ok=True)
    if os.path.isdir(out):
        raise ExtraToolError(f"путь является папкой: {out}")
    fd_in, in_path = tempfile.mkstemp(prefix="ornit-tts-", suffix=".txt")
    try:
        with os.fdopen(fd_in, "w", encoding="utf-8") as f:
            f.write(text + "\n")
        cmd = [
            pb, "-m", model, "-i", in_path, "-f", out,
            "--length-scale", str(ls), "--volume", str(vol),
        ]
        try:
            r = subprocess.run(
                cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, text=True, errors="replace",
                timeout=max(5, min(int(timeout), 900)),
            )
        except subprocess.TimeoutExpired:
            raise ExtraToolError(f"Piper не уложился в {timeout} с")
        except FileNotFoundError:
            raise ExtraToolError(f"Piper не найден: {pb}")
        if r.returncode != 0 or not os.path.isfile(out) or os.path.getsize(out) == 0:
            err = redact_all((r.stderr or r.stdout or "").strip())[:300]
            try:
                if os.path.isfile(out):
                    os.unlink(out)
            except Exception:
                pass
            raise ExtraToolError(f"Piper не смог синтезировать речь: {err or 'код ' + str(r.returncode)}")
        return {
            "path": out,
            "bytes": os.path.getsize(out),
            "voice": model,
            "voice_id": _stem(model),
            "speed": round(1.0 / ls, 3),
            "length_scale": ls,
            "volume": vol,
            "chars": len(text),
        }
    finally:
        try:
            os.unlink(in_path)
        except OSError:
            pass


def play_wav(path: str, output_device: str = "", timeout: int = 120) -> dict:
    player = paplay_bin()
    if not player:
        return {"played": False, "play_error": "paplay не найден (PipeWire/PulseAudio)"}
    cmd = [player]
    device = clean_text(output_device, 200) or _config().get("output_device") or ""
    if device:
        cmd.append(f"--device={device}")
    cmd.append(path)
    try:
        r = subprocess.run(
            cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True, errors="replace",
            timeout=max(5, min(int(timeout), 600)),
        )
    except subprocess.TimeoutExpired:
        return {"played": False, "play_error": "paplay не завершился вовремя"}
    except FileNotFoundError:
        return {"played": False, "play_error": "paplay не найден"}
    if r.returncode != 0:
        err = redact_all((r.stderr or r.stdout or "").strip())[:200]
        return {"played": False, "play_error": err or f"код {r.returncode}"}
    return {"played": True}


def speak_text(text: str, *, play: bool = True, out_path: str = "",
               output_device: str = "", voice: str | None = None,
               speed=None, volume=None) -> dict:
    """Синтезировать и (по желанию) проиграть текст; используется другими инструментами."""
    info = synthesize_file(text, out_path, voice=voice, speed=speed, volume=volume)
    info["ok"] = True
    info["action"] = "speak"
    if play:
        pl = play_wav(info["path"], output_device)
        info.update(pl)
    else:
        info["played"] = False
    return info


def tool_voice(args: dict | None = None) -> dict:
    args = args if isinstance(args, dict) else {}
    action = str(args.get("action") or "status").strip().lower()

    if action in ("status", "current", "config"):
        out = _public_config()
        c = _config()
        out["action"] = "status"
        out["available_voices"] = len(list_voices())
        out["voices_dirs"] = [d for d in voices_dirs() if os.path.isdir(d)]
        out["notifications"] = {
            "voice": c["notify_voice"], "sound": c["notify_sound"],
            "tts_enabled": c["enabled"],
        }
        return out
    if action in ("voices", "list", "list_voices"):
        voices = list_voices()
        active = _config()["model"]
        for v in voices:
            v["active"] = os.path.realpath(v["path"]) == os.path.realpath(active)
        return {
            "ok": True, "action": "voices", "count": len(voices),
            "voices": voices, "dirs": voices_dirs(),
            "active": os.path.basename(active),
        }
    if action in ("set", "save", "update", "choose", "select"):
        updates: dict = {}
        if args.get("voice") is not None or args.get("voice_id") is not None or args.get("model") is not None:
            raw = args.get("voice") if args.get("voice") is not None else (
                args.get("voice_id") if args.get("voice_id") is not None else args.get("model")
            )
            path = resolve_voice(raw)
            updates["tts_model"] = path
            updates["tts_voice"] = _stem(path)
        if args.get("length_scale") is not None:
            ls = _as_float(args.get("length_scale"), 1.0, 0.3, 3.0)
            updates["tts_length_scale"] = round(ls, 3)
        elif args.get("speed") is not None or args.get("rate") is not None:
            sp = _as_float(args.get("speed") if args.get("speed") is not None else args.get("rate"), 1.0, 0.3, 3.3)
            updates["tts_length_scale"] = round(1.0 / sp, 3)
        if args.get("volume") is not None:
            updates["tts_volume"] = round(_as_float(args.get("volume"), 1.0, 0.0, 1.0), 3)
        if args.get("enabled") is not None:
            updates["tts_enabled"] = _truthy(args.get("enabled"), True)
        if args.get("notify_voice") is not None:
            updates["tts_notify_voice"] = _truthy(args.get("notify_voice"), True)
        if args.get("notify_sound") is not None:
            updates["tts_notify_sound"] = _truthy(args.get("notify_sound"), True)
        if not updates:
            raise ExtraToolError(
                "нечего менять: укажите voice, speed/length_scale, volume, enabled, notify_voice или notify_sound"
            )
        _save_updates(updates)
        out = _public_config()
        out["action"] = "set"
        out["updated"] = sorted(updates)
        out["message"] = "настройки голоса сохранены"
        return out
    if action in ("reset", "default"):
        with _CONFIG_LOCK:
            st = load_settings()
            removed = []
            for k in ("tts_model", "tts_voice", "tts_length_scale", "tts_volume",
                      "tts_notify_voice", "tts_notify_sound"):
                if k in st:
                    st.pop(k, None)
                    removed.append(k)
            atomic_write(settings_path(), json.dumps(st, ensure_ascii=False, indent=2) + "\n", 0o600)
        out = _public_config()
        out.update({"action": "reset", "removed": removed})
        return out
    if action in ("speak", "say", "notify", "preview"):
        text = clean_text(args.get("text") or args.get("message"), 4000)
        if action == "preview" and not text:
            text = "Привет! Это голосовой ассистент Орнит. Я готов помочь."
        if not text:
            raise ExtraToolError("укажите текст (text)")
        if action == "preview":
            play = not (args.get("play") is False or str(args.get("play")).lower() in ("0", "false", "no", "нет"))
        else:
            play = _truthy(args.get("play"), True)
        out_path = args.get("save_to") or args.get("output") or args.get("path") or ""
        out = speak_text(
            text, play=play, out_path=out_path,
            output_device=clean_text(args.get("output_device") or args.get("device"), 200),
            voice=args.get("voice"), speed=args.get("speed"),
            volume=args.get("volume"),
        )
        out["action"] = action
        if action == "notify":
            out["notification"] = True
        return out
    raise ExtraToolError(
        f"неизвестное действие voice: {action} (status, voices, set, reset, speak, say, notify, preview)"
    )
