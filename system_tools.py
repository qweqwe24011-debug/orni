#!/usr/bin/env python3
"""Системные инструменты голосового ассистента (функции 17–23).

* power — питание и сессия: выключение, перезагрузка, сон, гибернация, блокировка,
  отмена запланированного выключения, статус;
* media — громкость, mute, яркость и медиаплеер (MPRIS через playerctl);
* apps — список окон, поиск и запуск приложений, управление окнами, завершение приложений;
* recording — запись экрана, звука (микрофон/система) и диктофон;
* system — мониторинг ПК: CPU, RAM, диск, батарея, температура, процессы, завершение процессов;
* packages — поиск/список/установка/удаление/обновление/очистка кэша apt и flatpak;
* printer — принтеры, печать, очередь заданий, отмена, сканирование (SANE/scanimage).

Все действия выполняются сразу, без подтверждения в приложении. Для привилегированных
операций apt/flatpak используется `sudo -n` (если настроен без пароля) или `pkexec`.
"""
from __future__ import annotations

import datetime as _dt
import fcntl
from contextlib import contextmanager
import glob
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import threading
import time
import uuid

try:  # psutil есть на большинстве Linux-систем, но инструмент должен работать и без него
    import psutil  # type: ignore
except Exception:  # pragma: no cover
    psutil = None

TOOL_NAMES = ("power", "media", "apps", "recording", "system", "packages", "printer")
MAX_TEXT = 6000
MAX_OUTPUT = 12000
_PROCS: dict[str, subprocess.Popen] = {}
_REC_LOCK = threading.RLock()


class SystemToolError(Exception):
    """Ошибка системного инструмента (показывается модели как текст)."""


# ------------------------------------------------------------------ общие утилиты
def _truthy(v, default: bool = False) -> bool:
    if isinstance(v, bool):
        return v
    if v is None:
        return default
    if isinstance(v, (int, float)):
        return bool(v)
    if isinstance(v, str):
        s = v.strip().lower()
        if s in ("1", "true", "yes", "y", "on", "да", "вкл", "включить", "истина"):
            return True
        if s in ("0", "false", "no", "n", "off", "нет", "выкл", "выключить", "ложь", ""):
            return False
    return bool(v)


def _as_int(v, default: int, lo: int | None = None, hi: int | None = None) -> int:
    try:
        if isinstance(v, bool):
            raise ValueError
        if isinstance(v, str):
            m = re.search(r"-?\d+", v)
            if not m:
                raise ValueError
            n = int(m.group(0))
        else:
            n = int(v)
    except Exception:
        n = int(default)
    if lo is not None:
        n = max(lo, n)
    if hi is not None:
        n = min(hi, n)
    return n


def _as_float(v, default: float, lo: float | None = None, hi: float | None = None) -> float:
    try:
        n = float(v)
        if n != n:  # NaN
            raise ValueError
    except Exception:
        n = float(default)
    if lo is not None:
        n = max(lo, n)
    if hi is not None:
        n = min(hi, n)
    return n


def _workspace_dir() -> str:
    raw = os.environ.get("VOICE_ASSISTANT_WORKSPACE") or "~/ornit-workspace"
    path = os.path.realpath(os.path.abspath(os.path.expanduser(raw)))
    try:
        os.makedirs(path, exist_ok=True)
    except Exception:
        pass
    return path


def _cache_dir() -> str:
    raw = os.environ.get("VOICE_ASSISTANT_CACHE")
    if raw:
        path = os.path.realpath(os.path.abspath(os.path.expanduser(raw)))
    else:
        path = os.path.join(os.path.expanduser("~"), ".cache", "voice-assistant")
    try:
        os.makedirs(path, exist_ok=True)
    except Exception:
        pass
    return path


def _home() -> str:
    return os.path.realpath(os.path.expanduser("~"))


def _which(name: str) -> str | None:
    return shutil.which(name)


def _cmd_env(extra: dict | None = None) -> dict:
    env = dict(os.environ)
    env.setdefault("LC_ALL", "C")
    env.setdefault("LANG", "C")
    if extra:
        env.update({str(k): str(v) for k, v in extra.items() if v is not None})
    return env


def _run(cmd: list[str], timeout: int = 30, env: dict | None = None, cwd: str | None = None,
         input_text: str | None = None) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(
            cmd,
            input=input_text,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            errors="replace",
            timeout=max(1, int(timeout)),
            env=_cmd_env(env),
            cwd=cwd,
        )
    except FileNotFoundError:
        raise SystemToolError(f"команда не найдена: {cmd[0]}")
    except PermissionError as e:
        raise SystemToolError(f"нет прав на запуск {cmd[0]}: {e}")
    except subprocess.TimeoutExpired:
        raise SystemToolError(f"команда {cmd[0]} не завершилась за {timeout} с")
    except Exception as e:
        raise SystemToolError(f"не удалось запустить {cmd[0]}: {e}")


def _trim(text: str, limit: int = MAX_TEXT) -> str:
    s = (text or "").strip()
    if len(s) <= limit:
        return s
    return s[:limit].rstrip() + "…[обрезано]"


def _tail(text: str, limit: int = 3000) -> str:
    s = (text or "").strip()
    if len(s) <= limit:
        return s
    return "…" + s[-limit:].lstrip()


def _res_text(r: subprocess.CompletedProcess) -> str:
    parts = []
    if r.stdout and r.stdout.strip():
        parts.append(r.stdout.strip())
    if r.stderr and r.stderr.strip():
        parts.append(r.stderr.strip())
    return "\n".join(parts)


def _fail_from(r: subprocess.CompletedProcess, what: str) -> SystemToolError:
    msg = _res_text(r)
    if msg:
        msg = _trim(msg, 1200)
    else:
        msg = f"код возврата {r.returncode}"
    return SystemToolError(f"{what}: {msg}")


def _polkit_agent_available() -> bool:
    """Есть ли в сеансе GUI/текстовый агент polkit для запроса пароля pkexec."""
    markers = (
        "polkit-gnome", "polkit-kde", "polkit-mate", "lxpolkit", "xfce-polkit",
        "mate-polkit", "budgie-polkit", "cosmic-polkit", "deepin-polkit",
        "pantheon-polkit", "polkit-agent",
    )
    try:
        entries = os.listdir("/proc")
    except Exception:
        return False
    for e in entries:
        if not e.isdigit():
            continue
        pid = int(e)
        if pid == os.getpid():
            continue
        try:
            with open(f"/proc/{pid}/comm", encoding="utf-8", errors="replace") as f:
                comm = f.read().strip()
            if comm.lower() == "polkitd":
                continue
            with open(f"/proc/{pid}/cmdline", "rb") as f:
                raw = f.read()
            cmdline = " ".join(x.decode("utf-8", "replace") for x in raw.split(b"\x00") if x)
        except Exception:
            continue
        text = (comm + " " + cmdline).lower()
        if any(m in text for m in markers) or ("polkit" in comm.lower() and "agent" in comm.lower()):
            return True
    return False


def _run_priv(cmd: list[str], timeout: int = 300, env: dict | None = None) -> subprocess.CompletedProcess:
    """Запустить привилегированную команду: root, sudo -n или pkexec (GUI)."""
    if os.geteuid() == 0:
        return _run(cmd, timeout=timeout, env=env)
    sudo = _which("sudo")
    sudo_err = ""
    if sudo:
        r = _run([sudo, "-n"] + cmd, timeout=timeout, env=env)
        if r.returncode == 0:
            return r
        err = _res_text(r)
        low = err.lower()
        auth_problem = any(x in low for x in (
            "password is required", "a terminal is required", "no tty present",
            "not allowed to execute", "not in the sudoers", "authentication",
            "требуется указать пароль", "пароль",
        ))
        if not auth_problem:
            # команда реально выполнилась с ошибкой (например, пакет не найден) —
            # возвращаем результат вызывающему коду, чтобы он показал её текст
            return r
        sudo_err = _trim(err, 1000)
    pkexec = _which("pkexec")
    if pkexec and _polkit_agent_available() and (
        os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")
    ):
        return _run([pkexec] + cmd, timeout=timeout, env=env)
    msg = "нужны права администратора: sudo без пароля недоступен"
    if sudo_err:
        msg += f" ({sudo_err})"
    if pkexec:
        msg += "; агент polkit для pkexec не найден или не запущен"
    msg += ". Настройте sudo без пароля для этих команд или запустите pkexec/polkit-агент вручную"
    raise SystemToolError(msg)


def _resolve_path(raw, *, default_dir: str | None = None) -> str:
    if not isinstance(raw, str):
        raw = "" if raw is None else str(raw)
    s = raw.strip().replace("\x00", "")
    if not s:
        raise SystemToolError("не указан путь")
    s = os.path.expanduser(s)
    if not os.path.isabs(s):
        base = default_dir or _workspace_dir()
        s = os.path.join(base, s)
    return os.path.abspath(os.path.normpath(s))


def _resolve_output(raw, *, default_dir: str) -> str:
    if raw not in (None, ""):
        path = _resolve_path(raw, default_dir=default_dir)
    else:
        path = default_dir
    if os.path.isdir(path):
        raise SystemToolError(f"путь является папкой: {path}")
    parent = os.path.dirname(path) or "."
    try:
        os.makedirs(parent, exist_ok=True)
    except Exception as e:
        raise SystemToolError(f"не удалось создать папку {parent}: {e}")
    return path


def _as_list(v) -> list[str]:
    if v is None:
        return []
    if isinstance(v, (list, tuple, set)):
        out = []
        for x in v:
            s = str(x).strip()
            if s:
                out.append(s)
        return out
    s = str(v).strip()
    if not s:
        return []
    if "," in s:
        return [x.strip() for x in s.split(",") if x.strip()]
    return [x for x in re.split(r"\s+", s) if x]


# ------------------------------------------------------------------ 17. Питание
def _power_status() -> dict:
    out: dict = {"action": "status"}
    uptime = ""
    if _which("uptime"):
        try:
            r = _run(["uptime", "-p"], timeout=5)
            if r.returncode == 0 and r.stdout.strip():
                uptime = r.stdout.strip()
        except SystemToolError:
            pass
    if not uptime:
        try:
            with open("/proc/uptime", encoding="utf-8") as f:
                secs = int(float(f.read().split()[0]))
            days, rem = divmod(secs, 86400)
            hours, rem = divmod(rem, 3600)
            mins = rem // 60
            parts = []
            if days:
                parts.append(f"{days} дн.")
            if hours:
                parts.append(f"{hours} ч.")
            parts.append(f"{mins} мин.")
            uptime = " ".join(parts)
        except Exception:
            pass
    out["uptime"] = uptime or None
    try:
        with open("/proc/stat", encoding="utf-8") as f:
            btime = None
        if psutil is not None:
            btime = psutil.boot_time()
            out["boot_time"] = _dt.datetime.fromtimestamp(btime).isoformat(timespec="seconds")
    except Exception:
        pass
    if _which("who"):
        try:
            r = _run(["who", "-b"], timeout=5)
            if r.returncode == 0 and r.stdout.strip():
                out["boot"] = r.stdout.strip()
        except SystemToolError:
            pass
    out["session_id"] = os.environ.get("XDG_SESSION_ID") or None
    if _which("systemctl"):
        try:
            r = _run(["systemctl", "is-system-running"], timeout=5)
            state = (r.stdout or "").strip()
            if state:
                out["system_state"] = state
        except SystemToolError:
            pass
    out["transport"] = "logind/systemd"
    return out


def _tool_power(args: dict) -> dict:
    raw_action = str(args.get("action") or "status").strip().lower()
    aliases = {
        "off": "poweroff", "shutdown": "poweroff", "выключить": "poweroff",
        "выключи": "poweroff", "выключение": "poweroff",
        "reboot": "reboot", "restart": "reboot", "перезагрузить": "reboot",
        "перезагрузка": "reboot", "перезагрузи": "reboot",
        "sleep": "suspend", "сон": "suspend", "уснуть": "suspend", "suspend": "suspend",
        "hibernate": "hibernate", "гибернация": "hibernate", "гибернировать": "hibernate",
        "lock": "lock", "блокировка": "lock", "заблокировать": "lock", "заблокируй": "lock",
        "logout": "logout", "выход": "logout", "выйти": "logout",
        "cancel": "cancel_shutdown", "cancel_shutdown": "cancel_shutdown",
        "отмена": "cancel_shutdown", "отменить": "cancel_shutdown",
        "status": "status", "статус": "status", "info": "status",
    }
    action = aliases.get(raw_action, raw_action)

    if action == "status":
        res = _power_status()
        res["ok"] = True
        return res

    delay = _as_int(args.get("delay_minutes") or args.get("delay") or 0, 0, 0, 7 * 24 * 60)

    if action == "cancel_shutdown":
        if not _which("shutdown"):
            raise SystemToolError("команда shutdown не найдена")
        r = _run(["shutdown", "-c"], timeout=10)
        if r.returncode != 0:
            raise _fail_from(r, "не удалось отменить запланированное выключение")
        return {
            "ok": True, "action": "cancel_shutdown",
            "message": "запланированное выключение/перезагрузка отменены",
        }

    if action == "lock":
        if _which("loginctl"):
            sid = str(args.get("session") or os.environ.get("XDG_SESSION_ID") or "").strip()
            cmd = ["loginctl", "lock-session"] + ([sid] if sid else [])
            r = _run(cmd, timeout=10)
            if r.returncode == 0:
                return {"ok": True, "action": "lock", "message": "сеанс заблокирован"}
            # fallback на loginctl lock-sessions (все сеансы пользователя)
            r2 = _run(["loginctl", "lock-sessions"], timeout=10)
            if r2.returncode == 0:
                return {"ok": True, "action": "lock", "message": "сеанс заблокирован"}
            raise _fail_from(r2, "не удалось заблокировать сеанс")
        raise SystemToolError("для блокировки нужна утилита loginctl (systemd-logind)")

    if action == "logout":
        if not _which("loginctl"):
            raise SystemToolError("для выхода из сеанса нужна утилита loginctl")
        sid = str(args.get("session") or os.environ.get("XDG_SESSION_ID") or "").strip()
        if not sid:
            r = _run(["loginctl", "list-sessions", "--no-legend"], timeout=5)
            lines = [ln.split() for ln in (r.stdout or "").splitlines() if ln.strip()]
            for parts in lines:
                if len(parts) >= 3 and parts[2] == os.environ.get("USER"):
                    sid = parts[0]
                    break
        if not sid:
            raise SystemToolError("не удалось определить текущий сеанс (XDG_SESSION_ID)")
        r = _run(["loginctl", "terminate-session", sid], timeout=10)
        if r.returncode != 0:
            raise _fail_from(r, "не удалось завершить сеанс")
        return {"ok": True, "action": "logout", "session": sid,
                "message": "сеанс пользователя завершается"}

    if action not in ("poweroff", "reboot", "suspend", "hibernate"):
        raise SystemToolError(
            "неизвестное действие power: " + raw_action
            + " (poweroff, reboot, suspend, hibernate, lock, logout, cancel_shutdown, status)"
        )

    if action in ("poweroff", "reboot") and delay > 0:
        if not _which("shutdown"):
            raise SystemToolError("команда shutdown не найдена")
        flag = "-h" if action == "poweroff" else "-r"
        r = _run(["shutdown", flag, f"+{delay}"], timeout=10)
        if r.returncode != 0:
            raise _fail_from(r, "не удалось запланировать действие")
        return {
            "ok": True, "action": action, "delay_minutes": delay,
            "message": f"запланировано через {delay} мин. (отмена: action=cancel_shutdown)",
        }

    # Обычные действия через systemd/logind (позволяет polkit-политика активной сессии).
    if _which("systemctl"):
        cmd = ["systemctl", action]
        r = _run(cmd, timeout=15)
        if r.returncode == 0:
            msg = {
                "poweroff": "компьютер выключается",
                "reboot": "компьютер перезагружается",
                "suspend": "компьютер переводится в сон",
                "hibernate": "компьютер переводится в гибернацию",
            }[action]
            return {"ok": True, "action": action, "message": msg, "transport": "systemctl"}
        last = r
    else:
        last = None
    # Fallbacks без systemd.
    if action in ("poweroff", "reboot") and _which("shutdown"):
        r = _run(["shutdown", "-h" if action == "poweroff" else "-r", "now"], timeout=10)
        if r.returncode == 0:
            return {"ok": True, "action": action, "transport": "shutdown"}
        last = r
    if action == "suspend" and _which("loginctl"):
        r = _run(["loginctl", "suspend"], timeout=10)
        if r.returncode == 0:
            return {"ok": True, "action": action, "transport": "loginctl"}
        last = r
    if action == "hibernate" and _which("loginctl"):
        r = _run(["loginctl", "hibernate"], timeout=10)
        if r.returncode == 0:
            return {"ok": True, "action": action, "transport": "loginctl"}
        last = r
    if last is not None:
        raise _fail_from(last, f"не удалось выполнить {action}")
    raise SystemToolError(f"не найдено средство для выполнения {action} (systemctl/loginctl/shutdown)")


# ------------------------------------------------------------------ 18. Медиа
def _volume_target(target: str) -> str:
    t = (target or "").strip().lower()
    return "source" if t in ("source", "mic", "microphone", "input", "микрофон", "вход") else "sink"


def _audio_backend() -> str | None:
    if _which("wpctl"):
        return "wpctl"
    if _which("pactl"):
        return "pactl"
    if _which("amixer"):
        return "amixer"
    return None


def _audio_state(target: str = "sink") -> dict:
    target = _volume_target(target)
    backend = _audio_backend()
    if backend is None:
        raise SystemToolError("не найдены утилиты управления звуком (wpctl, pactl или amixer)")
    if backend == "wpctl":
        dev = "@DEFAULT_AUDIO_SOURCE@" if target == "source" else "@DEFAULT_AUDIO_SINK@"
        r = _run(["wpctl", "get-volume", dev], timeout=5)
        if r.returncode != 0:
            raise _fail_from(r, "не удалось узнать громкость")
        out = r.stdout or ""
        m = re.search(r"Volume:\s*([0-9.]+)", out)
        vol = int(round(float(m.group(1)) * 100)) if m else 0
        muted = "[MUTED]" in out or "MUTED" in out
        return {"backend": backend, "target": target, "volume": max(0, min(150, vol)), "muted": muted}
    if backend == "pactl":
        dev = "@DEFAULT_SOURCE@" if target == "source" else "@DEFAULT_SINK@"
        kind = "source" if target == "source" else "sink"
        rv = _run(["pactl", "get-" + kind + "-volume", dev], timeout=5)
        if rv.returncode != 0:
            raise _fail_from(rv, "не удалось узнать громкость")
        m = re.search(r"(\d+)%", rv.stdout or "")
        vol = int(m.group(1)) if m else 0
        rm = _run(["pactl", "get-" + kind + "-mute", dev], timeout=5)
        muted = bool(re.search(r"\byes\b", (rm.stdout or "").lower()))
        return {"backend": backend, "target": target, "volume": max(0, min(150, vol)), "muted": muted}
    # amixer — только основной выход
    r = _run(["amixer", "get", "Master"], timeout=5)
    if r.returncode != 0:
        raise _fail_from(r, "не удалось узнать громкость")
    out = r.stdout or ""
    m = re.search(r"\[(\d+)%\]", out)
    vol = int(m.group(1)) if m else 0
    muted = bool(re.search(r"\[off\]", out, re.I))
    return {"backend": backend, "target": target, "volume": max(0, min(150, vol)), "muted": muted}


def _audio_set_volume(percent: int, target: str = "sink") -> dict:
    target = _volume_target(target)
    backend = _audio_backend()
    if backend is None:
        raise SystemToolError("не найдены утилиты управления звуком (wpctl, pactl или amixer)")
    pct = max(0, min(150, int(percent)))
    if backend == "wpctl":
        dev = "@DEFAULT_AUDIO_SOURCE@" if target == "source" else "@DEFAULT_AUDIO_SINK@"
        cmd = ["wpctl", "set-volume", dev, f"{pct / 100:.2f}"]
    elif backend == "pactl":
        dev = "@DEFAULT_SOURCE@" if target == "source" else "@DEFAULT_SINK@"
        cmd = ["pactl", "set-" + ("source" if target == "source" else "sink") + "-volume", dev, f"{pct}%"]
    else:
        cmd = ["amixer", "sset", "Master", f"{pct}%"]
    r = _run(cmd, timeout=5)
    if r.returncode != 0:
        raise _fail_from(r, "не удалось изменить громкость")
    st = _audio_state(target)
    st.update({"ok": True, "action": "volume_set", "volume": pct})
    # после установки громкости состояние могло обновиться
    try:
        st.update(_audio_state(target))
    except Exception:
        pass
    return st


def _audio_set_mute(mode: str, target: str = "sink") -> dict:
    target = _volume_target(target)
    backend = _audio_backend()
    if backend is None:
        raise SystemToolError("не найдены утилиты управления звуком (wpctl, pactl или amixer)")
    if mode == "toggle":
        cur = _audio_state(target)["muted"]
        mute = not cur
    else:
        mute = mode == "mute"
    if backend == "wpctl":
        dev = "@DEFAULT_AUDIO_SOURCE@" if target == "source" else "@DEFAULT_AUDIO_SINK@"
        cmd = ["wpctl", "set-mute", dev, "1" if mute else "0"]
    elif backend == "pactl":
        dev = "@DEFAULT_SOURCE@" if target == "source" else "@DEFAULT_SINK@"
        cmd = ["pactl", "set-" + ("source" if target == "source" else "sink") + "-mute", dev, "1" if mute else "0"]
    else:
        cmd = ["amixer", "sset", "Master", "mute" if mute else "unmute"]
    r = _run(cmd, timeout=5)
    if r.returncode != 0:
        raise _fail_from(r, "не удалось изменить mute")
    st = _audio_state(target)
    st.update({"ok": True, "action": "mute" if mute else "unmute"})
    return st


# ---- яркость
def _brightness_devices() -> list[str]:
    return sorted(glob.glob("/sys/class/backlight/*"))


def _brightness_state() -> dict:
    if _which("brightnessctl"):
        r = _run(["brightnessctl", "-m"], timeout=5)
        if r.returncode == 0:
            m = re.search(r"(\d+)%", r.stdout or "")
            if m:
                return {"backend": "brightnessctl", "brightness": int(m.group(1))}
    if _which("light"):
        r = _run(["light", "-G"], timeout=5)
        if r.returncode == 0:
            try:
                return {"backend": "light", "brightness": int(round(float((r.stdout or "").strip())))}
            except Exception:
                pass
    if os.environ.get("DISPLAY") and _which("xbacklight"):
        r = _run(["xbacklight", "-get"], timeout=5)
        if r.returncode == 0:
            try:
                return {"backend": "xbacklight", "brightness": int(round(float((r.stdout or "").strip())))}
            except Exception:
                pass
    for dev in _brightness_devices():
        try:
            with open(os.path.join(dev, "brightness"), encoding="utf-8") as f:
                cur = int(f.read().strip())
            with open(os.path.join(dev, "max_brightness"), encoding="utf-8") as f:
                mx = max(1, int(f.read().strip()))
            return {
                "backend": "sysfs", "brightness": int(round(cur * 100 / mx)),
                "device": os.path.basename(dev), "raw": cur, "max": mx,
            }
        except Exception:
            continue
    raise SystemToolError(
        "не удалось управлять яркостью: нет brightnessctl/light/xbacklight и нет /sys/class/backlight"
    )


def _brightness_set(percent: int) -> dict:
    pct = max(0, min(100, int(percent)))
    st = _brightness_state()
    backend = st["backend"]
    if backend == "brightnessctl":
        r = _run(["brightnessctl", "set", f"{pct}%"], timeout=5)
        if r.returncode != 0:
            raise _fail_from(r, "не удалось изменить яркость")
    elif backend == "light":
        r = _run(["light", "-S", str(max(1, pct))], timeout=5)
        if r.returncode != 0:
            raise _fail_from(r, "не удалось изменить яркость")
    elif backend == "xbacklight":
        r = _run(["xbacklight", "-set", str(pct)], timeout=5)
        if r.returncode != 0:
            raise _fail_from(r, "не удалось изменить яркость")
    else:
        raw_path = os.path.join("/sys/class/backlight", st.get("device") or "", "brightness")
        val = max(1, int(round(pct * int(st.get("max") or 100) / 100))) if pct > 0 else 0
        try:
            with open(raw_path, "w", encoding="utf-8") as f:
                f.write(str(val))
        except PermissionError:
            raise SystemToolError(
                f"нет прав на запись яркости в {raw_path}; добавьте пользователя в группу video "
                "или установите brightnessctl с udev-правилом"
            )
        except Exception as e:
            raise SystemToolError(f"не удалось изменить яркость через {raw_path}: {e}")
    res = _brightness_state()
    res.update({"ok": True, "action": "brightness_set", "brightness": pct})
    return res


# ---- медиаплеер
def _playerctl_base(args: dict) -> list[str]:
    cmd = ["playerctl"]
    player = str(args.get("player") or args.get("player_name") or "").strip()
    if player:
        cmd += ["-p", player]
    return cmd


def _players_list() -> tuple[list[str], bool]:
    r = _run(["playerctl", "-l"], timeout=5)
    names = [ln.strip() for ln in (r.stdout or "").splitlines() if ln.strip()]
    if r.returncode != 0 and not names:
        err = _res_text(r).lower()
        if "no players" in err or "нет" in err or not err:
            return [], True
        raise _fail_from(r, "playerctl не смог получить список плееров")
    return names, True


def _player_status(args: dict) -> dict:
    if not _which("playerctl"):
        raise SystemToolError("playerctl не установлен (нужен для управления медиаплеером)")
    names, _ = _players_list()
    if not names:
        return {
            "ok": True, "action": "player_status", "players": [], "playing": False,
            "status": "no_players", "message": "активных медиаплееров нет",
        }
    fmt = "{{status}}|{{playerName}}|{{artist}}|{{title}}|{{album}}"
    cmd = _playerctl_base(args)
    if "-p" not in cmd:
        cmd.append("-a")
    cmd += ["metadata", "--format", fmt]
    r = _run(cmd, timeout=5)
    if r.returncode != 0:
        return {
            "ok": True, "action": "player_status", "players": names, "playing": False,
            "status": "stopped", "message": _res_text(r) or "нет метаданных",
        }
    players = []
    raw_lines = (r.stdout or "").splitlines()
    for line in raw_lines:
        if not line.strip():
            continue
        parts = line.split("|")
        # playerctl может печатать несколько значений через разделитель — склеиваем хвост в album
        while len(parts) < 5:
            parts.append("")
        players.append({
            "status": parts[0].strip(),
            "player": parts[1].strip(),
            "artist": parts[2].strip(),
            "title": parts[3].strip(),
            "album": "|".join(parts[4:]).strip(),
        })
    # если -p не задан и один плеер, metadata могла не вывести имя? дополним
    if not players:
        for n in names:
            players.append({"status": "unknown", "player": n, "artist": "", "title": "", "album": ""})
    playing = any(p.get("status", "").lower() == "playing" for p in players)
    return {
        "ok": True, "action": "player_status", "players": players,
        "available_players": names, "playing": playing,
        "status": "playing" if playing else (players[0].get("status") or "stopped"),
    }


def _player_command(action: str, args: dict) -> dict:
    if not _which("playerctl"):
        raise SystemToolError("playerctl не установлен (нужен для управления медиаплеером)")
    names, _ = _players_list()
    if not names:
        raise SystemToolError("нет активных медиаплееров (playerctl не нашёл плееров)")
    cmd = _playerctl_base(args)
    if action == "play_pause":
        cmd.append("play-pause")
    elif action in ("play", "pause", "next", "previous", "stop"):
        cmd.append(action)
    else:
        raise SystemToolError(f"неизвестное действие медиаплеера: {action}")
    r = _run(cmd, timeout=5)
    if r.returncode != 0:
        raise _fail_from(r, f"не удалось выполнить {action}")
    res = {"ok": True, "action": action}
    if r.stdout.strip():
        res["output"] = _trim(r.stdout, 1000)
    try:
        res["state"] = _player_status(args)
    except Exception:
        pass
    return res


def _media_action_name(raw: str) -> str:
    a = (raw or "").strip().lower()
    aliases = {
        "get_volume": "volume_get", "volume_get": "volume_get", "volume": "volume_get",
        "громкость": "volume_get",
        "set_volume": "volume_set", "volume_set": "volume_set",
        "громче": "volume_up", "volume_up": "volume_up", "louder": "volume_up", "up": "volume_up",
        "тише": "volume_down", "volume_down": "volume_down", "quieter": "volume_down", "down": "volume_down",
        "mute": "mute", "заглушить": "mute", "выключить звук": "mute",
        "unmute": "unmute", "включить звук": "unmute",
        "toggle_mute": "mute_toggle", "mute_toggle": "mute_toggle",
        "get_brightness": "brightness_get", "brightness_get": "brightness_get",
        "brightness": "brightness_get", "яркость": "brightness_get",
        "set_brightness": "brightness_set", "brightness_set": "brightness_set",
        "brightness_up": "brightness_up", "ярче": "brightness_up",
        "brightness_down": "brightness_down", "темнее": "brightness_down",
        "play_pause": "play_pause", "pause": "pause", "toggle": "play_pause",
        "play": "play", "next": "next", "следующий": "next", "next_track": "next",
        "previous": "previous", "prev": "previous", "предыдущий": "previous",
        "stop": "stop", "status": "player_status", "player_status": "player_status",
        "now_playing": "player_status", "players": "players", "list_players": "players",
    }
    return aliases.get(a, a)


def _tool_media(args: dict) -> dict:
    raw_action = str(args.get("action") or "player_status").strip().lower()
    action = _media_action_name(raw_action)
    target = _volume_target(str(args.get("target") or args.get("device") or "sink"))
    step = _as_int(args.get("step") or args.get("delta") or 5, 5, 1, 100)

    if action == "volume_get":
        st = _audio_state(target)
        st.update({"ok": True, "action": "volume_get"})
        return st
    if action == "volume_set":
        val = args.get("value")
        if val is None:
            val = args.get("volume")
        if val is None:
            raise SystemToolError("для action=volume_set нужен параметр value (проценты 0–150)")
        if isinstance(val, str):
            m = re.search(r"-?\d+", val)
            pct = int(m.group(0)) if m else 50
        else:
            pct = _as_int(val, 50)
        return _audio_set_volume(pct, target)
    if action in ("volume_up", "volume_down"):
        cur = _audio_state(target)["volume"]
        delta = step
        if action == "volume_down":
            delta = -delta
        # если пользователь передал value как шаг — используем его
        if args.get("value") is not None:
            delta = abs(_as_int(args.get("value"), step)) * (1 if action == "volume_up" else -1)
        return _audio_set_volume(cur + delta, target)
    if action in ("mute", "unmute", "mute_toggle"):
        return _audio_set_mute("toggle" if action == "mute_toggle" else action, target)

    if action == "brightness_get":
        st = _brightness_state()
        st.update({"ok": True, "action": "brightness_get"})
        return st
    if action == "brightness_set":
        val = args.get("value")
        if val is None:
            val = args.get("brightness")
        if val is None:
            raise SystemToolError("для action=brightness_set нужен параметр value (0–100)")
        if isinstance(val, str):
            m = re.search(r"-?\d+", val)
            pct = int(m.group(0)) if m else 50
        else:
            pct = _as_int(val, 50)
        return _brightness_set(pct)
    if action in ("brightness_up", "brightness_down"):
        cur = _brightness_state()["brightness"]
        step_b = _as_int(args.get("step") or args.get("value") or 10, 10, 1, 100)
        return _brightness_set(cur + (step_b if action == "brightness_up" else -step_b))

    if action == "players":
        if not _which("playerctl"):
            raise SystemToolError("playerctl не установлен (нужен для управления медиаплеером)")
        names, _ = _players_list()
        return {"ok": True, "action": "players", "players": names, "count": len(names)}
    if action == "player_status":
        return _player_status(args)
    if action in ("play", "pause", "play_pause", "next", "previous", "stop"):
        # pause без активного плеера — понятная ошибка; play_pause тоже
        return _player_command(action, args)
    raise SystemToolError(
        "неизвестное действие media: " + raw_action
        + " (volume_get/set/up/down, mute/unmute/mute_toggle, brightness_get/set/up/down, "
          "play/pause/play_pause/next/previous/stop/player_status/players)"
    )


# ------------------------------------------------------------------ процессы (общее)
_PROTECTED_NAMES = {
    "systemd", "dbus-daemon", "dbus-broker", "cosmic-comp", "cosmic-session",
    "pipewire", "wireplumber", "xwayland", "polkitd", "ssh-agent",
}


def _proc_state(pid: int) -> str | None:
    try:
        with open(f"/proc/{pid}/stat", encoding="utf-8", errors="replace") as f:
            raw = f.read()
        # comm может содержать пробелы и скобки; состояние — после последней ')'
        rest = raw.rsplit(")", 1)[1].split()
        return rest[0] if rest else None
    except Exception:
        return None


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except Exception:
        return False
    state = _proc_state(pid)
    if state is not None and state in ("Z", "X"):
        return False
    return True


def _ancestor_pids() -> set[int]:
    out = {os.getpid(), os.getppid(), 1}
    if psutil is not None:
        try:
            p = psutil.Process(os.getpid())
            while p is not None:
                out.add(p.pid)
                p = p.parent()
        except Exception:
            pass
    else:
        pid = os.getpid()
        for _ in range(64):
            try:
                with open(f"/proc/{pid}/stat", encoding="utf-8", errors="replace") as f:
                    raw = f.read().rsplit(")", 1)[1].split()
                ppid = int(raw[1])
                if ppid <= 1 or ppid in out:
                    break
                out.add(ppid)
                pid = ppid
            except Exception:
                break
    return out


def _proc_uid(pid: int) -> int | None:
    try:
        return os.stat(f"/proc/{pid}").st_uid
    except Exception:
        return None


def _protected_pid(pid: int, name: str = "", cmdline: str = "") -> bool:
    if pid <= 1 or pid in _ancestor_pids():
        return True
    if (name or "").strip().lower() in _PROTECTED_NAMES:
        return True
    project = os.path.dirname(os.path.abspath(__file__)).lower()
    cl = (cmdline or "").lower()
    if project in cl and ("engine.py" in cl or "backend.py" in cl):
        return True
    return False


def _iter_processes(attrs: list[str]):
    """Итератор процессов: psutil, иначе чтение /proc."""
    if psutil is not None:
        for p in psutil.process_iter(attrs=attrs):
            try:
                yield p.info
            except Exception:
                continue
        return
    if "cmdline" in attrs or "name" in attrs:
        me = os.getuid()
        for entry in os.listdir("/proc"):
            if not entry.isdigit():
                continue
            pid = int(entry)
            if _proc_uid(pid) != me and os.geteuid() != 0:
                continue
            name = ""
            try:
                with open(f"/proc/{pid}/comm", encoding="utf-8", errors="replace") as f:
                    name = f.read().strip()
                with open(f"/proc/{pid}/cmdline", "rb") as f:
                    cmdline = " ".join(x.decode("utf-8", "replace") for x in f.read().split(b"\x00") if x)
            except Exception:
                continue
            info = {"pid": pid, "name": name, "cmdline": cmdline}
            if "username" in attrs:
                info["username"] = str(_proc_uid(pid) or "")
            yield info


# ------------------------------------------------------------------ 19. Приложения и окна
def _desktop_dirs() -> list[str]:
    home = _home()
    dirs = [
        os.path.join(home, ".local", "share", "applications"),
        os.path.join(home, ".local", "share", "flatpak", "exports", "share", "applications"),
    ]
    xdg = os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share"
    for d in xdg.split(":"):
        d = d.strip()
        if d:
            dirs.append(os.path.join(d, "applications"))
    dirs += ["/var/lib/flatpak/exports/share/applications", "/var/lib/snapd/desktop/applications",
             "/usr/local/share/applications", "/usr/share/applications"]
    seen = set()
    out = []
    for d in dirs:
        nd = os.path.normpath(d)
        if nd not in seen:
            seen.add(nd)
            out.append(nd)
    return out


def _parse_desktop_file(path: str, entry_id: str) -> dict | None:
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            lines = f.read().splitlines()
    except Exception:
        return None
    data: dict[str, str] = {}
    in_main = False
    for line in lines:
        s = line.strip()
        if s.startswith("[") and s.endswith("]"):
            in_main = s == "[Desktop Entry]"
            continue
        if not in_main or not s or s.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        data[k.strip()] = v.strip()
    if data.get("Type", "Application") != "Application":
        return None
    if _truthy(data.get("NoDisplay", "false")) or _truthy(data.get("Hidden", "false")):
        return None
    name = data.get("Name[ru_RU]") or data.get("Name[ru]") or data.get("Name") or entry_id
    name_en = data.get("Name") or name
    exec_line = data.get("Exec", "")
    comment = data.get("Comment[ru_RU]") or data.get("Comment[ru]") or data.get("Comment") or ""
    keywords = data.get("Keywords[ru]") or data.get("Keywords") or ""
    categories = data.get("Categories") or ""
    return {
        "id": entry_id,
        "name": name,
        "name_en": name_en,
        "comment": comment,
        "exec": exec_line,
        "icon": data.get("Icon") or "",
        "terminal": _truthy(data.get("Terminal", "false")),
        "path": data.get("Path") or "",
        "desktop_file": path,
        "keywords": keywords,
        "categories": categories,
    }


def _desktop_entries() -> list[dict]:
    entries: list[dict] = []
    seen_ids: set[str] = set()
    for d in _desktop_dirs():
        if not os.path.isdir(d):
            continue
        try:
            names = sorted(os.listdir(d))
        except Exception:
            continue
        for fn in names:
            if not fn.endswith(".desktop"):
                continue
            entry_id = fn[:-8]
            if entry_id in seen_ids:
                continue
            p = os.path.join(d, fn)
            if not os.path.isfile(p):
                continue
            e = _parse_desktop_file(p, entry_id)
            if e is not None:
                seen_ids.add(entry_id)
                entries.append(e)
    return entries


def _norm_text(s: str) -> str:
    return " ".join(str(s or "").lower().replace("ё", "е").split())


def _find_app(query: str) -> dict | None:
    q = _norm_text(query)
    if not q:
        return None
    entries = _desktop_entries()
    scored: list[tuple[int, str, dict]] = []
    for e in entries:
        eid = e["id"].lower()
        names = [_norm_text(e.get("name")), _norm_text(e.get("name_en"))]
        words = set(" ".join(names).split())
        score = 0
        if q in (eid, eid.rsplit(".", 1)[-1]) or q in names:
            score = 100
        elif any(n.startswith(q) for n in names) or eid.endswith("." + q):
            score = 80
        elif q in words:
            score = 70
        elif any(q in n for n in names) or q in eid:
            score = 50
        else:
            extra = _norm_text(e.get("keywords") + " " + e.get("comment"))
            if q in extra:
                score = 20
        if score:
            scored.append((score, e.get("name") or e["id"], e))
    if not scored:
        return None
    scored.sort(key=lambda x: (-x[0], x[1].lower()))
    return scored[0][2]


def _desktop_exec_argv(exec_line: str) -> list[str]:
    if not exec_line.strip():
        return []
    try:
        parts = shlex.split(exec_line)
    except Exception:
        parts = exec_line.split()
    out = []
    for tok in parts:
        if tok.startswith("%") and len(tok) == 2 and tok[1] in "fFuUdDnNickvm":
            continue
        tok = re.sub(r"%[fFuUdDnNickvm]", "", tok)
        tok = tok.replace("%%", "%")
        if tok:
            out.append(tok)
    return out


def _launch_app_entry(entry: dict) -> dict:
    errors: list[str] = []
    home = _home()
    cwd = entry.get("path") or home
    if not os.path.isdir(cwd):
        cwd = home
    gtk = _which("gtk-launch")
    if gtk:
        try:
            r = _run([gtk, entry["id"]], timeout=20, cwd=cwd)
            if r.returncode == 0:
                return {"method": "gtk-launch", "pid": None}
            errors.append(_res_text(r)[:300])
        except SystemToolError as e:
            errors.append(str(e))
    gio = _which("gio")
    if gio:
        try:
            r = _run([gio, "launch", entry["desktop_file"]], timeout=20, cwd=cwd)
            if r.returncode == 0:
                return {"method": "gio", "pid": None}
            errors.append(_res_text(r)[:300])
        except SystemToolError as e:
            errors.append(str(e))
    argv = _desktop_exec_argv(entry.get("exec", ""))
    if not argv:
        raise SystemToolError(
            "не удалось запустить приложение: " + ("; ".join(x for x in errors if x) or "пустой Exec")
        )
    try:
        proc = subprocess.Popen(
            argv, cwd=cwd, stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True, env=_cmd_env(),
        )
        # фоновый reaper, чтобы завершившийся потомок не оставался зомби
        threading.Thread(target=proc.wait, daemon=True).start()
        return {"method": "direct", "pid": proc.pid}
    except Exception as e:
        errors.append(str(e))
        raise SystemToolError("не удалось запустить приложение: " + "; ".join(x for x in errors if x))


def _find_processes(query: str, limit: int = 50) -> list[dict]:
    q = _norm_text(query)
    if not q:
        return []
    uid = os.getuid()
    protected = _ancestor_pids()
    matches_exact: list[dict] = []
    matches_part: list[dict] = []
    for info in _iter_processes(["pid", "name", "cmdline", "username"]):
        try:
            pid = int(info.get("pid") or 0)
        except Exception:
            continue
        if pid <= 1 or pid in protected:
            continue
        try:
            if _proc_uid(pid) != uid and os.geteuid() != 0:
                continue
        except Exception:
            pass
        name = str(info.get("name") or "")
        cl = info.get("cmdline")
        if isinstance(cl, (list, tuple)):
            cl = " ".join(str(x) for x in cl)
        cl = str(cl or "")
        if _protected_pid(pid, name, cl):
            continue
        nl = _norm_text(name)
        cln = _norm_text(cl)
        rec = {"pid": pid, "name": name, "cmdline": _trim(cl, 180)}
        if nl == q or q in nl.split():
            matches_exact.append(rec)
        elif q in nl or q in cln:
            matches_part.append(rec)
    res = matches_exact if matches_exact else matches_part
    return res[:limit]


def _terminate_processes(procs: list[dict], force: bool = False, sig_name: str | None = None) -> dict:
    sig_map = {
        "TERM": signal.SIGTERM, "SIGTERM": signal.SIGTERM, "15": signal.SIGTERM,
        "KILL": signal.SIGKILL, "SIGKILL": signal.SIGKILL, "9": signal.SIGKILL,
        "INT": signal.SIGINT, "SIGINT": signal.SIGINT, "2": signal.SIGINT,
        "HUP": signal.SIGHUP, "SIGHUP": signal.SIGHUP, "1": signal.SIGHUP,
        "STOP": signal.SIGSTOP, "SIGSTOP": signal.SIGSTOP,
        "CONT": signal.SIGCONT, "SIGCONT": signal.SIGCONT,
    }
    if sig_name:
        sig = sig_map.get(str(sig_name).strip().upper())
        if sig is None:
            raise SystemToolError(f"неизвестный сигнал: {sig_name}")
    else:
        sig = signal.SIGTERM
    sent: list[int] = []
    failed: list[dict] = []
    for p in procs:
        pid = int(p["pid"])
        if _protected_pid(pid, p.get("name", ""), p.get("cmdline", "")):
            failed.append({"pid": pid, "name": p.get("name"), "error": "защищённый процесс"})
            continue
        try:
            os.kill(pid, sig)
            sent.append(pid)
        except ProcessLookupError:
            failed.append({"pid": pid, "name": p.get("name"), "error": "процесс уже завершён"})
        except PermissionError:
            failed.append({"pid": pid, "name": p.get("name"), "error": "нет прав"})
        except Exception as e:
            failed.append({"pid": pid, "name": p.get("name"), "error": str(e)})
    if sig == signal.SIGKILL and sent:
        time.sleep(0.15)
    if sig in (signal.SIGTERM, signal.SIGINT) and sent:
        deadline = time.time() + (1.5 if force else 0.8)
        while time.time() < deadline and any(_pid_alive(pid) for pid in sent):
            time.sleep(0.08)
        if force:
            for pid in list(sent):
                if _pid_alive(pid):
                    try:
                        os.kill(pid, signal.SIGKILL)
                    except Exception:
                        pass
            time.sleep(0.15)
    still = [pid for pid in sent if _pid_alive(pid)]
    return {"signaled": sent, "killed": [pid for pid in sent if pid not in still],
            "still_running": still, "failed": failed}


def _wayland_windows() -> list[dict]:
    try:
        import assistant_tools as _at  # ленивый импорт, чтобы избежать циклической зависимости
        raw = _at._list_windows_wayland()
        out = []
        for w in raw:
            if not isinstance(w, dict):
                continue
            if _at._is_self_window(w):
                continue
            title = " ".join(str(w.get("title") or "").split())[:200]
            app_id = " ".join(str(w.get("app_id") or "").split())[:120]
            if not title and not app_id:
                continue
            out.append({
                "app_id": app_id, "title": title,
                "active": bool(w.get("active")),
                "minimized": bool(w.get("minimized")),
                "source": "wayland",
            })
        return out
    except Exception as e:
        # запасной вариант для X11/XWayland — wmctrl
        if _which("wmctrl"):
            r = _run(["wmctrl", "-lpG"], timeout=5)
            if r.returncode == 0:
                windows = []
                for line in (r.stdout or "").splitlines():
                    parts = line.split(None, 7)
                    if len(parts) < 8:
                        continue
                    wid, _desk, pid, x, y, ww, hh, rest = parts
                    parts_rest = rest.split(None, 1)
                    host = parts_rest[0] if parts_rest else ""
                    title = parts_rest[1] if len(parts_rest) > 1 else ""
                    app_id = ""
                    try:
                        with open(f"/proc/{int(pid)}/comm", encoding="utf-8") as f:
                            app_id = f.read().strip()
                    except Exception:
                        pass
                    windows.append({
                        "id": wid, "pid": int(pid) if pid.isdigit() else None,
                        "app_id": app_id, "title": title, "active": False,
                        "minimized": False, "geometry": [int(x), int(y), int(ww), int(hh)],
                        "source": "x11",
                    })
                return windows
        raise SystemToolError(f"не удалось получить список окон: {e}")


def _match_window(query: str) -> dict:
    q = _norm_text(query)
    if not q:
        raise SystemToolError("не указано окно (query/title/app_id)")
    wins = _wayland_windows()
    if not wins:
        raise SystemToolError("открытых окон не найдено")
    exact, part = [], []
    for w in wins:
        app = _norm_text(w.get("app_id", ""))
        title = _norm_text(w.get("title", ""))
        if q in (app, title):
            exact.append(w)
        elif q in app or q in title or q in (app + " " + title):
            part.append(w)
    if exact:
        return exact[0]
    if part:
        return part[0]
    # попробуем найти по имени приложения из .desktop
    app = _find_app(query)
    if app:
        for w in wins:
            appn = _norm_text(w.get("app_id", "") + " " + w.get("title", ""))
            for needle in (_norm_text(app.get("name", "")), _norm_text(app.get("name_en", "")), app["id"].lower()):
                if needle and (needle in appn or needle.split(".")[-1] in appn):
                    return w
    raise SystemToolError(
        f"окно «{query}» не найдено; открытые окна: "
        + "; ".join((w.get("app_id") or w.get("title") or "?") for w in wins[:8])
    )


def _x11_window_action(action: str, window: dict, needle: str) -> dict:
    wmctrl = _which("wmctrl")
    xdotool = _which("xdotool")
    wid = window.get("id")
    title = window.get("title") or ""
    app_id = window.get("app_id") or ""
    # для wmctrl подойдёт заголовок или app_id; -i если есть X11 id
    match_arg = title or app_id
    if action == "activate":
        if wmctrl and match_arg:
            cmd = ["wmctrl", "-i", "-a", str(wid)] if wid else ["wmctrl", "-a", match_arg]
            r = _run(cmd, timeout=5)
            if r.returncode == 0:
                return {"method": "wmctrl"}
        if xdotool:
            pat = re.escape(title or app_id)
            r = _run(["xdotool", "search", "--onlyvisible", "--name", pat, "windowactivate", "--sync"], timeout=5)
            if r.returncode == 0:
                return {"method": "xdotool"}
            raise _fail_from(r, "xdotool не смог активировать окно")
    elif action == "minimize":
        if wmctrl and match_arg:
            cmd = ["wmctrl", "-i", "-r", str(wid), "-b", "add,hidden"] if wid else ["wmctrl", "-r", match_arg, "-b", "add,hidden"]
            r = _run(cmd, timeout=5)
            if r.returncode == 0:
                return {"method": "wmctrl"}
        if xdotool:
            pat = re.escape(title or app_id)
            r = _run(["xdotool", "search", "--onlyvisible", "--name", pat, "windowminimize"], timeout=5)
            if r.returncode == 0:
                return {"method": "xdotool"}
            raise _fail_from(r, "xdotool не смог свернуть окно")
    elif action in ("maximize", "restore"):
        if wmctrl and match_arg:
            flag = "add" if action == "maximize" else "remove"
            cmd = (["wmctrl", "-i", "-r", str(wid), "-b", f"{flag},maximized_vert,maximized_horz"]
                   if wid else ["wmctrl", "-r", match_arg, "-b", f"{flag},maximized_vert,maximized_horz"])
            r = _run(cmd, timeout=5)
            if r.returncode == 0:
                return {"method": "wmctrl"}
            raise _fail_from(r, f"wmctrl не смог выполнить {action}")
    elif action == "close":
        if wmctrl and match_arg:
            cmd = ["wmctrl", "-i", "-c", str(wid)] if wid else ["wmctrl", "-r", match_arg, "-c"]
            r = _run(cmd, timeout=5)
            if r.returncode == 0:
                return {"method": "wmctrl"}
        if xdotool:
            pat = re.escape(title or app_id)
            r = _run(["xdotool", "search", "--onlyvisible", "--name", pat, "windowclose"], timeout=5)
            if r.returncode == 0:
                return {"method": "xdotool"}
            raise _fail_from(r, "xdotool не смог закрыть окно")
    elif action == "next":
        if xdotool:
            r = _run(["xdotool", "key", "alt+Tab"], timeout=5)
            if r.returncode == 0:
                return {"method": "xdotool"}
            raise _fail_from(r, "xdotool не смог переключить окно")
    raise SystemToolError(
        "управление окнами на COSMIC Wayland недоступно: нужен wmctrl или xdotool "
        "(они работают только с X11/XWayland окнами). Список окон доступен, "
        "а закрыть зависшее приложение можно через apps action=kill_app"
    )


def _tool_apps(args: dict) -> dict:
    raw_action = str(args.get("action") or "list_apps").strip().lower()
    aliases = {
        "list": "list_apps", "apps": "list_apps", "list_apps": "list_apps",
        "search": "list_apps", "search_apps": "list_apps", "find": "list_apps",
        "launch": "launch", "open": "launch", "run": "launch", "start": "launch", "запустить": "launch",
        "kill": "kill_app", "stop": "kill_app", "kill_app": "kill_app",
        "stop_app": "kill_app", "terminate": "kill_app", "закрыть_приложение": "kill_app",
        "windows": "windows_list", "list_windows": "windows_list", "windows_list": "windows_list",
        "window_list": "windows_list", "окна": "windows_list",
        "activate": "window_activate", "focus": "window_activate", "switch": "window_activate",
        "window_activate": "window_activate", "переключить": "window_activate",
        "minimize": "window_minimize", "window_minimize": "window_minimize", "свернуть": "window_minimize",
        "maximize": "window_maximize", "window_maximize": "window_maximize", "развернуть": "window_maximize",
        "restore": "window_restore", "window_restore": "window_restore", "восстановить": "window_restore",
        "close": "window_close", "close_window": "window_close", "window_close": "window_close",
        "next": "window_next", "next_window": "window_next", "window_next": "window_next",
    }
    action = aliases.get(raw_action, raw_action)

    if action == "list_apps":
        q = _norm_text(str(args.get("query") or args.get("q") or args.get("name") or ""))
        limit = _as_int(args.get("limit") or 80, 80, 1, 300)
        entries = _desktop_entries()
        if q:
            scored = []
            for e in entries:
                hay = _norm_text(" ".join(str(e.get(k) or "") for k in ("id", "name", "name_en", "comment", "keywords", "categories")))
                if q in hay:
                    hay_name = _norm_text(e.get("name", "") + " " + e.get("name_en", "") + " " + e["id"])
                    score = 0 if q == _norm_text(e["id"]) or q in _norm_text(e["name"] + " " + e["name_en"]).split() else (1 if q in hay_name else 2)
                    scored.append((score, e.get("name") or e["id"], e))
            scored.sort(key=lambda x: (x[0], x[1].lower()))
            found = [e for _, _, e in scored]
        else:
            found = sorted(entries, key=lambda e: (e.get("name") or e["id"]).lower())
        apps = [
            {"id": e["id"], "name": e.get("name"), "comment": e.get("comment", ""),
             "exec": e.get("exec", "")}
            for e in found[:limit]
        ]
        return {"ok": True, "action": "list_apps", "query": q or None, "count": len(found),
                "apps": apps, "truncated": len(found) > len(apps)}

    if action == "launch":
        query = str(args.get("app") or args.get("name") or args.get("query") or args.get("id") or "").strip()
        if not query:
            raise SystemToolError("не указано приложение (app/name/query/id)")
        entry = _find_app(query)
        if entry is None:
            raise SystemToolError(f"приложение «{query}» не найдено среди .desktop-записей")
        res = _launch_app_entry(entry)
        return {
            "ok": True, "action": "launch", "app": entry["id"], "name": entry.get("name"),
            "method": res.get("method"), "pid": res.get("pid"),
            "message": f"приложение {entry.get('name') or entry['id']} запускается",
        }

    if action == "kill_app":
        query = str(args.get("query") or args.get("name") or args.get("app") or args.get("process") or "").strip()
        pid_arg = args.get("pid")
        force = _truthy(args.get("force"), False)
        if pid_arg in (None, "") and not query:
            raise SystemToolError("не указано приложение или pid (kill_app)")
        if pid_arg not in (None, ""):
            try:
                pid = int(pid_arg)
            except Exception:
                raise SystemToolError(f"некорректный pid: {pid_arg}")
            if _protected_pid(pid):
                raise SystemToolError("нельзя завершить этот процесс (системный или сам ассистент)")
            procs = [{"pid": pid, "name": str(_proc_name(pid) or ""), "cmdline": ""}]
            if not _pid_alive(pid):
                raise SystemToolError(f"процесс {pid} не найден")
        else:
            procs = _find_processes(query)
            if not procs:
                raise SystemToolError(f"процессы приложения «{query}» не найдены")
        res = _terminate_processes(procs, force=force, sig_name=args.get("signal"))
        out = {
            "ok": not res["failed"] or bool(res["signaled"]), "action": "kill_app",
            "query": query or None, "processes": procs, **res,
        }
        if res["still_running"]:
            out["message"] = "часть процессов ещё работает; повторите с force=true"
        return out

    if action == "windows_list":
        wins = _wayland_windows()
        return {"ok": True, "action": "windows_list", "count": len(wins), "windows": wins}

    if action == "window_next":
        xdotool = _which("xdotool")
        if xdotool:
            r = _run([xdotool, "key", "alt+Tab"], timeout=5)
            if r.returncode == 0:
                return {"ok": True, "action": "window_next", "method": "xdotool"}
            raise _fail_from(r, "xdotool не смог переключить окно")
        raise SystemToolError(
            "переключение окон на COSMIC Wayland недоступно без xdotool; используйте "
            "action=window_activate с названием окна/приложения"
        )

    if action in ("window_activate", "window_minimize", "window_maximize", "window_restore", "window_close"):
        query = str(args.get("query") or args.get("title") or args.get("app") or args.get("app_id") or args.get("window") or "").strip()
        window = _match_window(query)
        try:
            import assistant_tools as _at
            if _at._is_self_window(window):
                raise SystemToolError("нельзя управлять окном самого голосового ассистента")
        except SystemToolError:
            raise
        except Exception:
            pass
        map_act = {
            "window_activate": "activate", "window_minimize": "minimize",
            "window_maximize": "maximize", "window_restore": "restore", "window_close": "close",
        }[action]
        res = _x11_window_action(map_act, window, query)
        return {
            "ok": True, "action": action, "window": window,
            "method": res.get("method"),
            "message": "команда управления окном выполнена",
        }

    raise SystemToolError(
        "неизвестное действие apps: " + raw_action
        + " (list_apps, launch, kill_app, windows_list, window_activate, window_minimize, "
          "window_maximize, window_restore, window_close, window_next)"
    )


def _proc_name(pid: int) -> str:
    try:
        with open(f"/proc/{pid}/comm", encoding="utf-8", errors="replace") as f:
            return f.read().strip()
    except Exception:
        return ""


# ------------------------------------------------------------------ 20. Запись
MAX_RECORDING_SECONDS = 7200


def _rec_state_file() -> str:
    return os.path.join(_cache_dir(), "recordings.json")


def _rec_lock_file() -> str:
    return os.path.join(_cache_dir(), "recordings.lock")


@contextmanager
def _rec_file_lock():
    with _REC_LOCK:
        path = _rec_lock_file()
        fh = None
        try:
            fh = open(path, "a+", encoding="utf-8")
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        except Exception:
            if fh is not None:
                fh.close()
                fh = None
        try:
            yield
        finally:
            if fh is not None:
                try:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
                except Exception:
                    pass
                fh.close()


def _rec_load_raw() -> list[dict]:
    try:
        with open(_rec_state_file(), encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            data = data.get("recordings") or []
        if not isinstance(data, list):
            return []
        return [x for x in data if isinstance(x, dict)]
    except Exception:
        return []


def _rec_save(items: list[dict]):
    path = _rec_state_file()
    tmp = path + ".tmp"
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"recordings": items}, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    except Exception as e:
        raise SystemToolError(f"не удалось сохранить состояние записей: {e}")


def _rec_refresh() -> list[dict]:
    items = _rec_load_raw()
    alive: list[dict] = []
    changed = False
    for r in items:
        rid = str(r.get("id") or "")
        try:
            pid = int(r.get("pid") or 0)
        except Exception:
            pid = 0
        proc = _PROCS.get(rid)
        if proc is not None:
            rc = proc.poll()
            if rc is not None:
                _PROCS.pop(rid, None)
                changed = True
                continue
        if pid > 0 and _pid_alive(pid):
            alive.append(r)
        else:
            if proc is not None:
                _PROCS.pop(rid, None)
            changed = True
    if changed:
        try:
            _rec_save(alive)
        except Exception:
            pass
    return alive


def _norm_rec_kind(v) -> str:
    k = str(v or "").strip().lower()
    if k in ("screen", "video", "экран", "видео", "screenshare", "record_screen"):
        return "screen"
    if k in ("audio", "sound", "звук", "аудио", "record_audio"):
        return "audio"
    if k in ("voice", "dictaphone", "mic", "microphone", "диктофон", "голос", "record_voice"):
        return "voice"
    return k


def _screen_size(display: str) -> tuple[int, int] | None:
    if _which("xdpyinfo"):
        try:
            r = _run(["xdpyinfo", "-display", display], timeout=5)
            if r.returncode == 0:
                m = re.search(r"dimensions:\s*(\d+)x(\d+)\s+pixels", r.stdout or "")
                if m:
                    return int(m.group(1)), int(m.group(2))
        except SystemToolError:
            pass
    if os.environ.get("DISPLAY") and _which("xrandr"):
        try:
            r = _run(["xrandr", "--current"], timeout=5)
            if r.returncode == 0:
                m = re.search(r"current\s+(\d+)\s*x\s*(\d+)", r.stdout or "")
                if m:
                    return int(m.group(1)), int(m.group(2))
        except SystemToolError:
            pass
    return None


def _pulse_device(which: str) -> str:
    if which == "mic":
        if _which("pactl"):
            try:
                r = _run(["pactl", "get-default-source"], timeout=5)
                src = (r.stdout or "").strip().splitlines()[0].strip() if r.stdout.strip() else ""
                if r.returncode == 0 and src:
                    return src
            except SystemToolError:
                pass
        return "default"
    # system output
    if _which("pactl"):
        try:
            r = _run(["pactl", "get-default-sink"], timeout=5)
            sink = (r.stdout or "").strip().splitlines()[0].strip() if r.stdout.strip() else ""
            if r.returncode == 0 and sink:
                return sink + ".monitor"
        except SystemToolError:
            pass
    return "@DEFAULT_MONITOR@"


def _screen_audio_mode(args: dict) -> str:
    if "audio" in args:
        a = args.get("audio")
        if isinstance(a, str):
            s = a.strip().lower()
            if s in ("", "none", "no", "off", "false", "0", "нет", "без звука"):
                return "none"
            if s in ("system", "monitor", "output", "sink", "звук системы", "система"):
                return "system"
            if s in ("both", "all", "mic+system", "mix", "оба", "всё"):
                return "both"
            if s in ("mic", "microphone", "yes", "true", "on", "1", "да", "микрофон"):
                return "mic"
        elif isinstance(a, bool):
            return "mic" if a else "none"
    src = str(args.get("source") or args.get("audio_source") or "").strip().lower()
    if src in ("system", "monitor", "output", "звук системы"):
        return "system"
    if src in ("both", "all", "mic+system"):
        return "both"
    if _truthy(args.get("with_audio"), False):
        return "mic"
    return "none"


def _rec_codec_args(kind: str, out_path: str, source: str = "mic") -> tuple[list[str], str]:
    ext = os.path.splitext(out_path)[1].lower()
    if kind == "screen":
        if ext == ".webm":
            return (["-c:v", "libvpx-vp9", "-b:v", "0", "-crf", "30"], "webm")
        return (["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p"], "mp4")
    if ext in (".mp3",):
        return (["-c:a", "libmp3lame", "-b:a", "160k"], "mp3")
    if ext in (".ogg", ".oga", ".opus"):
        return (["-c:a", "libopus", "-b:a", "96k"], "ogg")
    if ext in (".m4a", ".aac"):
        return (["-c:a", "aac", "-b:a", "160k"], "m4a")
    if ext == ".flac":
        return (["-c:a", "flac"], "flac")
    return (["-c:a", "pcm_s16le"], "wav")


def _build_recording_cmd(args: dict, kind: str, out_path: str) -> tuple[list[str], dict]:
    ffmpeg = _which("ffmpeg")
    if not ffmpeg:
        raise SystemToolError("для записи нужен ffmpeg")
    duration = _as_int(args.get("duration") or args.get("seconds") or args.get("time"), 3600, 1, MAX_RECORDING_SECONDS)
    cmd = [ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y"]
    meta: dict = {"max_duration": duration}

    if kind == "screen":
        display = str(args.get("display") or os.environ.get("DISPLAY") or ":0").strip()
        if not display:
            raise SystemToolError("не задан DISPLAY для записи экрана")
        fps = _as_int(args.get("fps") or 30, 30, 1, 60)
        size = _screen_size(display)
        audio_mode = _screen_audio_mode(args)
        cmd += ["-f", "x11grab", "-framerate", str(fps)]
        if size:
            cmd += ["-video_size", f"{size[0]}x{size[1]}"]
        cmd += ["-i", display]
        audio_inputs = 0
        if audio_mode != "none":
            if audio_mode in ("mic", "both"):
                cmd += ["-f", "pulse", "-i", _pulse_device("mic")]
                audio_inputs += 1
            if audio_mode in ("system", "both"):
                cmd += ["-f", "pulse", "-i", _pulse_device("system")]
                audio_inputs += 1
            if audio_mode == "both":
                cmd += [
                    "-filter_complex", "[1:a][2:a]amix=inputs=2:duration=longest[aout]",
                    "-map", "0:v:0", "-map", "[aout]",
                ]
            else:
                cmd += ["-map", "0:v:0", "-map", "1:a:0"]
        codec, container = _rec_codec_args("screen", out_path)
        cmd += codec
        if audio_mode != "none":
            if container == "webm":
                cmd += ["-c:a", "libopus", "-b:a", "96k"]
            else:
                cmd += ["-c:a", "aac", "-b:a", "128k"]
        if container == "mp4":
            cmd += ["-movflags", "+faststart"]
        cmd += ["-t", str(duration), out_path]
        meta.update({"display": display, "fps": fps, "size": list(size) if size else None, "audio": audio_mode})
        return cmd, meta

    # audio / voice
    source = str(args.get("source") or args.get("audio_source") or "mic").strip().lower()
    if source in ("system", "monitor", "output", "sink", "звук системы"):
        source = "system"
    elif source in ("both", "all", "mix", "mic+system"):
        source = "both"
    else:
        source = "mic"
    if kind == "voice":
        source = "mic"
    if source == "mic":
        cmd += ["-f", "pulse", "-i", _pulse_device("mic")]
    elif source == "system":
        cmd += ["-f", "pulse", "-i", _pulse_device("system")]
    else:
        cmd += ["-f", "pulse", "-i", _pulse_device("mic"), "-f", "pulse", "-i", _pulse_device("system")]
        cmd += ["-filter_complex", "[0:a][1:a]amix=inputs=2:duration=longest[aout]", "-map", "[aout]"]
    codec, container = _rec_codec_args(kind, out_path)
    ar = 16000 if kind == "voice" else 44100
    ac = 1 if kind == "voice" else 2
    if container == "wav":
        cmd += codec + ["-ar", str(ar), "-ac", str(ac)]
    else:
        cmd += codec
    cmd += ["-t", str(duration), out_path]
    meta.update({"source": source, "format": container})
    return cmd, meta


def _start_recording(args: dict, kind: str, default_dir: str | None = None) -> dict:
    kind = _norm_rec_kind(kind)
    if kind not in ("screen", "audio", "voice"):
        raise SystemToolError("неизвестный тип записи (screen, audio, voice)")
    default_dir = default_dir or os.path.join(_workspace_dir(), "recordings")
    raw_path = args.get("path") or args.get("save_to") or args.get("output") or args.get("file")
    if raw_path not in (None, ""):
        out_path = _resolve_output(raw_path, default_dir=default_dir)
    else:
        ext = ".mp4" if kind == "screen" else ".wav"
        stamp = _dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        out_path = os.path.join(default_dir, f"{kind}-{stamp}{ext}")
        out_path = _resolve_output(out_path, default_dir=default_dir)
    base, ext = os.path.splitext(out_path)
    if not ext:
        out_path += ".mp4" if kind == "screen" else ".wav"
    # защитимся от перезаписи уже идущей записи в тот же файл
    active = _rec_refresh()
    for r in active:
        if os.path.realpath(str(r.get("path") or "")) == os.path.realpath(out_path):
            raise SystemToolError(f"файл уже записывается: {out_path}")

    cmd, meta = _build_recording_cmd(args, kind, out_path)
    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
    rid = uuid.uuid4().hex[:8]
    log_path = os.path.join(_cache_dir(), f"recording-{rid}.log")
    try:
        if os.path.exists(out_path) and args.get("overwrite") is False:
            pass
    except Exception:
        pass
    try:
        with open(log_path, "wb") as logf:
            proc = subprocess.Popen(
                cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=logf,
                start_new_session=True, env=_cmd_env(),
            )
    except FileNotFoundError:
        raise SystemToolError("для записи нужен ffmpeg")
    except Exception as e:
        raise SystemToolError(f"не удалось запустить запись: {e}")
    _PROCS[rid] = proc
    # дадим ffmpeg время упасть, если устройство/дисплей недоступны
    time.sleep(0.35)
    rc = proc.poll()
    if rc is not None:
        _PROCS.pop(rid, None)
        log_text = ""
        try:
            with open(log_path, encoding="utf-8", errors="replace") as f:
                log_text = f.read().strip()
        except Exception:
            pass
        try:
            os.unlink(log_path)
        except Exception:
            pass
        if rc == 0 and os.path.isfile(out_path) and os.path.getsize(out_path) > 0:
            return {
                "ok": True, "action": "start", "kind": kind, "id": rid,
                "path": out_path, "bytes": os.path.getsize(out_path),
                "completed": True, "message": "запись завершена",
            }
        # если ffmpeg успел создать пустой файл — уберём
        try:
            if os.path.isfile(out_path) and os.path.getsize(out_path) == 0:
                os.unlink(out_path)
        except Exception:
            pass
        raise SystemToolError(
            f"запись не запустилась (ffmpeg код {rc})"
            + (f": {_trim(log_text, 1200)}" if log_text else "")
        )

    rec = {
        "id": rid, "kind": kind, "path": out_path, "pid": proc.pid,
        "started": _dt.datetime.now().isoformat(timespec="seconds"),
        "started_ts": time.time(), "log": log_path, **meta,
    }
    with _rec_file_lock():
        items = _rec_refresh()
        items.append(rec)
        _rec_save(items)
    return {
        "ok": True, "action": "start", "status": "recording", "id": rid,
        "kind": kind, "path": out_path, "pid": proc.pid, **meta,
        "hint": "остановить: action=stop (можно указать id или kind)",
    }


def _stop_recording_one(rec: dict, delete: bool = False) -> dict:
    rid = str(rec.get("id") or "")
    pid = _as_int(rec.get("pid"), 0)
    path = str(rec.get("path") or "")
    proc = _PROCS.get(rid)
    errors: list[str] = []

    def _pg_signal(sig):
        try:
            os.killpg(pid, sig)
            return True
        except ProcessLookupError:
            return False
        except Exception:
            try:
                os.kill(pid, sig)
                return True
            except Exception:
                return False

    if pid > 1 and _pid_alive(pid):
        _pg_signal(signal.SIGINT)  # ffmpeg корректно закрывает контейнер по SIGINT
        deadline = time.time() + 8.0
        while time.time() < deadline:
            if proc is not None:
                if proc.poll() is not None:
                    break
            elif not _pid_alive(pid):
                break
            time.sleep(0.1)
        if _pid_alive(pid):
            _pg_signal(signal.SIGTERM)
            deadline = time.time() + 3.0
            while time.time() < deadline:
                if proc is not None:
                    if proc.poll() is not None:
                        break
                elif not _pid_alive(pid):
                    break
                time.sleep(0.1)
        if _pid_alive(pid):
            _pg_signal(signal.SIGKILL)
            time.sleep(0.3)
            if _pid_alive(pid):
                errors.append(f"процесс {pid} не завершился")
        if proc is not None:
            try:
                if proc.poll() is None:
                    time.sleep(0.2)
            except Exception:
                pass
    if proc is not None:
        _PROCS.pop(rid, None)
    log_path = rec.get("log")
    log_text = ""
    if log_path:
        try:
            with open(log_path, encoding="utf-8", errors="replace") as f:
                log_text = f.read().strip()
        except Exception:
            pass
        try:
            os.unlink(log_path)
        except Exception:
            pass

    out: dict = {"id": rid, "kind": rec.get("kind"), "path": path}
    if delete:
        try:
            if path and os.path.exists(path):
                os.unlink(path)
            out["deleted"] = True
        except Exception as e:
            out["deleted"] = False
            errors.append(f"не удалось удалить файл: {e}")
    else:
        if path and os.path.isfile(path):
            try:
                out["bytes"] = os.path.getsize(path)
            except Exception:
                out["bytes"] = None
            if not out.get("bytes"):
                errors.append("файл записи пуст")
            out["saved"] = bool(out.get("bytes"))
        else:
            errors.append("файл записи не создан")
            out["saved"] = False
    if log_text:
        out["ffmpeg_log"] = _trim(log_text, 600)
    if errors:
        out["warnings"] = errors
    try:
        dur = time.time() - float(rec.get("started_ts") or 0)
        if dur >= 0:
            out["duration_seconds"] = round(dur, 1)
    except Exception:
        pass
    return out


def _tool_recording(args: dict) -> dict:
    raw_action = str(args.get("action") or "status").strip().lower()
    kind = _norm_rec_kind(args.get("kind") or args.get("type") or "")
    if raw_action.startswith("start") or raw_action in ("record", "записать", "начать"):
        if raw_action in ("start_screen", "record_screen", "screen"):
            kind = "screen"
        elif raw_action in ("start_audio", "record_audio", "audio"):
            kind = "audio"
        elif raw_action in ("start_voice", "record_voice", "voice", "dictaphone"):
            kind = "voice"
        if kind not in ("screen", "audio", "voice"):
            kind = _norm_rec_kind(args.get("mode")) or "audio"
        if kind == "audio" and not args.get("source") and not args.get("audio_source"):
            src = str(args.get("what") or "").strip().lower()
            if src in ("system", "monitor", "звук системы"):
                a = dict(args)
                a["source"] = "system"
                args = a
            elif src in ("both", "all", "mic+system"):
                a = dict(args)
                a["source"] = "both"
                args = a
        return _start_recording(args, kind)

    if raw_action in ("stop", "stop_screen", "stop_audio", "stop_voice", "остановить", "стоп"):
        stop_kind = kind
        if raw_action == "stop_screen":
            stop_kind = "screen"
        elif raw_action == "stop_audio":
            stop_kind = "audio"
        elif raw_action == "stop_voice":
            stop_kind = "voice"
        rid = str(args.get("id") or "").strip()
        stop_all = _truthy(args.get("all"), False)
        with _rec_file_lock():
            active = _rec_refresh()
            if not active:
                raise SystemToolError("нет активных записей")
            target = []
            if rid:
                target = [r for r in active if str(r.get("id")) == rid]
                if not target:
                    raise SystemToolError(f"активная запись с id={rid} не найдена")
            elif stop_all:
                target = list(active)
            elif stop_kind:
                target = [r for r in active if r.get("kind") == stop_kind]
                if not target:
                    raise SystemToolError(f"нет активной записи типа {stop_kind}")
            else:
                # последняя запущенная
                target = [max(active, key=lambda r: float(r.get("started_ts") or 0))]
            stopped = []
            for rec in target:
                stopped.append(_stop_recording_one(rec, delete=False))
            target_ids = {str(r.get("id")) for r in target}
            remaining = [r for r in active if str(r.get("id")) not in target_ids]
            _rec_save(remaining)
        saved = any(x.get("saved") for x in stopped)
        return {
            "ok": saved or all(x.get("deleted") for x in stopped),
            "action": "stop", "stopped": stopped,
            "remaining": len(remaining),
            "message": "запись остановлена и сохранена" if saved else "запись остановлена",
        }

    if raw_action in ("cancel", "discard", "отменить"):
        rid = str(args.get("id") or "").strip()
        stop_kind = kind
        with _rec_file_lock():
            active = _rec_refresh()
            if not active:
                raise SystemToolError("нет активных записей")
            if rid:
                target = [r for r in active if str(r.get("id")) == rid]
            elif stop_kind:
                target = [r for r in active if r.get("kind") == stop_kind]
            else:
                target = [max(active, key=lambda r: float(r.get("started_ts") or 0))]
            if not target:
                raise SystemToolError("подходящая активная запись не найдена")
            stopped = [_stop_recording_one(rec, delete=True) for rec in target]
            tids = {str(r.get("id")) for r in target}
            remaining = [r for r in active if str(r.get("id")) not in tids]
            _rec_save(remaining)
        return {"ok": True, "action": "cancel", "cancelled": stopped, "remaining": len(remaining)}

    if raw_action in ("status", "list", "active", "статус"):
        with _rec_file_lock():
            active = _rec_refresh()
        public = []
        for r in active:
            public.append({
                "id": r.get("id"), "kind": r.get("kind"), "path": r.get("path"),
                "pid": r.get("pid"), "started": r.get("started"),
                "max_duration": r.get("max_duration"),
                "audio": r.get("audio"), "source": r.get("source"),
            })
        return {
            "ok": True, "action": "status", "count": len(public),
            "recordings": public,
            "message": "активных записей нет" if not public else None,
        }
    raise SystemToolError(
        "неизвестное действие recording: " + raw_action
        + " (start/start_screen/start_audio/start_voice, stop, cancel, status)"
    )


# ------------------------------------------------------------------ 21. Мониторинг ПК
def _fmt_bytes(n: float) -> str:
    try:
        n = float(n)
    except Exception:
        return "?"
    units = ["Б", "КБ", "МБ", "ГБ", "ТБ"]
    i = 0
    while n >= 1024 and i < len(units) - 1:
        n /= 1024.0
        i += 1
    if i == 0:
        return f"{int(n)} {units[i]}"
    return f"{n:.1f} {units[i]}"


def _uptime_seconds() -> float | None:
    if psutil is not None:
        try:
            return max(0.0, time.time() - psutil.boot_time())
        except Exception:
            pass
    try:
        with open("/proc/uptime", encoding="utf-8") as f:
            return float(f.read().split()[0])
    except Exception:
        return None


def _human_duration(secs: float | None) -> str | None:
    if secs is None:
        return None
    try:
        s = int(secs)
    except Exception:
        return None
    days, rem = divmod(s, 86400)
    hours, rem = divmod(rem, 3600)
    mins, sec = divmod(rem, 60)
    parts = []
    if days:
        parts.append(f"{days} дн.")
    if hours:
        parts.append(f"{hours} ч.")
    if mins:
        parts.append(f"{mins} мин.")
    if not parts:
        parts.append(f"{sec} с")
    return " ".join(parts)


def _cpu_stats() -> dict:
    load = list(os.getloadavg()) if hasattr(os, "getloadavg") else None
    if psutil is not None:
        try:
            per = psutil.cpu_percent(interval=0.15, percpu=True) or []
            total = round(sum(per) / len(per), 1) if per else round(psutil.cpu_percent(interval=None), 1)
            out = {
                "percent": total,
                "per_core": [round(float(x), 1) for x in per[:32]],
                "cores_logical": psutil.cpu_count(logical=True),
                "cores_physical": psutil.cpu_count(logical=False),
                "load_avg": load,
            }
            try:
                f = psutil.cpu_freq()
                if f and f.current:
                    out["freq_mhz"] = round(float(f.current), 1)
            except Exception:
                pass
            return out
        except Exception:
            pass
    # /proc/stat fallback
    def snap():
        try:
            with open("/proc/stat", encoding="utf-8") as f:
                parts = f.readline().split()[1:]
            vals = [int(x) for x in parts]
            idle = vals[3] + (vals[4] if len(vals) > 4 else 0)
            total = sum(vals)
            return total, idle
        except Exception:
            return None
    a = snap()
    time.sleep(0.15)
    b = snap()
    pct = 0.0
    if a and b:
        dt = b[0] - a[0]
        di = b[1] - a[1]
        if dt > 0:
            pct = round(max(0.0, min(100.0, (dt - di) * 100.0 / dt)), 1)
    cores = os.cpu_count()
    return {"percent": pct, "cores_logical": cores, "load_avg": load}


def _memory_stats() -> dict:
    if psutil is not None:
        try:
            vm = psutil.virtual_memory()
            out = {
                "total": int(vm.total), "available": int(vm.available),
                "used": int(vm.used), "percent": round(float(vm.percent), 1),
                "total_human": _fmt_bytes(vm.total), "used_human": _fmt_bytes(vm.used),
                "available_human": _fmt_bytes(vm.available),
            }
            try:
                sw = psutil.swap_memory()
                out["swap"] = {
                    "total": int(sw.total), "used": int(sw.used),
                    "percent": round(float(sw.percent), 1),
                    "used_human": _fmt_bytes(sw.used), "total_human": _fmt_bytes(sw.total),
                }
            except Exception:
                pass
            return out
        except Exception:
            pass
    info = {}
    try:
        with open("/proc/meminfo", encoding="utf-8") as f:
            for line in f:
                k, _, v = line.partition(":")
                info[k.strip()] = int(v.strip().split()[0]) * 1024
    except Exception:
        pass
    total = info.get("MemTotal", 0)
    avail = info.get("MemAvailable", info.get("MemFree", 0))
    used = max(0, total - avail)
    pct = round(used * 100.0 / total, 1) if total else 0.0
    out = {
        "total": total, "available": avail, "used": used, "percent": pct,
        "total_human": _fmt_bytes(total), "used_human": _fmt_bytes(used),
        "available_human": _fmt_bytes(avail),
    }
    sw_total = info.get("SwapTotal", 0)
    if sw_total:
        sw_free = info.get("SwapFree", 0)
        sw_used = max(0, sw_total - sw_free)
        out["swap"] = {
            "total": sw_total, "used": sw_used,
            "percent": round(sw_used * 100.0 / sw_total, 1),
            "used_human": _fmt_bytes(sw_used), "total_human": _fmt_bytes(sw_total),
        }
    return out


def _disk_stats(extra_path: str | None = None) -> list[dict]:
    paths: list[str] = ["/", _home(), _workspace_dir()]
    if extra_path:
        paths.append(_resolve_path(extra_path))
    out = []
    seen = set()
    for p in paths:
        try:
            rp = os.path.realpath(p)
        except Exception:
            continue
        if rp in seen or not os.path.exists(rp):
            continue
        seen.add(rp)
        try:
            du = shutil.disk_usage(rp)
            out.append({
                "path": rp, "total": int(du.total), "used": int(du.used), "free": int(du.free),
                "percent": round(du.used * 100.0 / du.total, 1) if du.total else 0.0,
                "total_human": _fmt_bytes(du.total), "used_human": _fmt_bytes(du.used),
                "free_human": _fmt_bytes(du.free),
            })
        except Exception:
            continue
    return out


def _battery_info() -> dict | None:
    if psutil is not None:
        try:
            bat = psutil.sensors_battery()
            if bat is not None:
                secs = bat.secsleft
                secs = None if secs in (-1, -2, -3) or secs is None else int(secs)
                return {
                    "percent": round(float(bat.percent), 1),
                    "plugged": bool(bat.power_plugged),
                    "time_left_seconds": secs,
                    "source": "psutil",
                }
        except Exception:
            pass
    for d in sorted(glob.glob("/sys/class/power_supply/*")):
        name = os.path.basename(d)
        if not (name.upper().startswith("BAT") or name.upper().startswith("BATT")):
            continue
        try:
            cap = None
            for fn in ("capacity", "charge_full"):
                try:
                    with open(os.path.join(d, fn), encoding="utf-8") as f:
                        cap = float(f.read().strip())
                    break
                except Exception:
                    continue
            if cap is None:
                try:
                    with open(os.path.join(d, "energy_now"), encoding="utf-8") as f:
                        now = float(f.read().strip())
                    with open(os.path.join(d, "energy_full"), encoding="utf-8") as f:
                        full = float(f.read().strip())
                    cap = now * 100.0 / full if full else None
                except Exception:
                    cap = None
            status = ""
            try:
                with open(os.path.join(d, "status"), encoding="utf-8") as f:
                    status = f.read().strip()
            except Exception:
                pass
            if cap is not None:
                return {
                    "percent": round(cap, 1),
                    "plugged": status.lower() in ("charging", "full"),
                    "status": status or None, "source": d,
                }
        except Exception:
            continue
    return None


def _temperature_info() -> list[dict]:
    out: list[dict] = []
    if psutil is not None and hasattr(psutil, "sensors_temperatures"):
        try:
            data = psutil.sensors_temperatures() or {}
            for chip, entries in data.items():
                for e in entries or []:
                    try:
                        cur = float(e.current)
                    except Exception:
                        continue
                    if not (-40.0 <= cur <= 150.0):
                        continue
                    rec = {"chip": chip, "label": e.label or chip, "current": round(cur, 1)}
                    if getattr(e, "high", None):
                        rec["high"] = round(float(e.high), 1)
                    if getattr(e, "critical", None):
                        rec["critical"] = round(float(e.critical), 1)
                    out.append(rec)
        except Exception:
            pass
    if not out:
        try:
            for zone in sorted(glob.glob("/sys/class/thermal/thermal_zone*"))[:32]:
                try:
                    with open(os.path.join(zone, "temp"), encoding="utf-8") as f:
                        raw = float(f.read().strip())
                    cur = raw / 1000.0 if abs(raw) > 200 else raw
                    label = os.path.basename(zone)
                    try:
                        with open(os.path.join(zone, "type"), encoding="utf-8") as f:
                            label = f.read().strip() or label
                    except Exception:
                        pass
                    if -40.0 <= cur <= 150.0:
                        out.append({"chip": "thermal", "label": label, "current": round(cur, 1)})
                except Exception:
                    continue
        except Exception:
            pass
    if not out:
        try:
            for hw in sorted(glob.glob("/sys/class/hwmon/hwmon*"))[:32]:
                name = os.path.basename(hw)
                try:
                    with open(os.path.join(hw, "name"), encoding="utf-8") as f:
                        name = f.read().strip() or name
                except Exception:
                    pass
                for tf in sorted(glob.glob(os.path.join(hw, "temp*_input")))[:16]:
                    try:
                        with open(tf, encoding="utf-8") as f:
                            raw = float(f.read().strip())
                        cur = raw / 1000.0 if abs(raw) > 200 else raw
                        if -40.0 <= cur <= 150.0:
                            label = os.path.basename(tf).replace("_input", "")
                            try:
                                with open(tf.replace("_input", "_label"), encoding="utf-8") as f:
                                    label = f.read().strip() or label
                            except Exception:
                                pass
                            out.append({"chip": name, "label": label, "current": round(cur, 1)})
                    except Exception:
                        continue
        except Exception:
            pass
    # убираем дубли и ограничиваем вывод
    seen = set()
    uniq = []
    for t in out:
        key = (t.get("chip"), t.get("label"), t.get("current"))
        if key in seen:
            continue
        seen.add(key)
        uniq.append(t)
    return uniq[:32]


def _process_snapshot(include_cpu: bool = False) -> list[dict]:
    """Список процессов для monitoring/поиска."""
    if psutil is not None:
        plist = []
        for p in psutil.process_iter(["pid", "name", "username", "status", "create_time", "cmdline"]):
            plist.append(p)
        if include_cpu:
            for p in plist:
                try:
                    p.cpu_percent(None)
                except Exception:
                    pass
            time.sleep(0.15)
        out = []
        for p in plist:
            try:
                info = p.info
                pid = int(info.get("pid") or 0)
                if pid <= 0:
                    continue
                cl = info.get("cmdline") or []
                if isinstance(cl, (list, tuple)):
                    cl = " ".join(str(x) for x in cl)
                try:
                    cpu = round(float(p.cpu_percent(None)) if include_cpu else 0.0, 1)
                except Exception:
                    cpu = 0.0
                try:
                    mem = round(float(p.memory_percent()), 2)
                except Exception:
                    mem = 0.0
                try:
                    rss = int(p.memory_info().rss)
                except Exception:
                    rss = 0
                out.append({
                    "pid": pid, "name": str(info.get("name") or _proc_name(pid)),
                    "username": str(info.get("username") or ""),
                    "cpu_percent": cpu, "memory_percent": mem, "rss_mb": round(rss / 1048576.0, 1),
                    "status": str(info.get("status") or ""),
                    "cmdline": _trim(str(cl), 220),
                    "create_time": info.get("create_time"),
                })
            except Exception:
                continue
        return out
    if include_cpu:
        r = _run(["ps", "-eo", "pid,user,pcpu,pmem,rss,stat,comm,args", "--sort=-pcpu"], timeout=10)
        if r.returncode != 0:
            raise _fail_from(r, "не удалось получить список процессов (ps)")
        out = []
        for line in (r.stdout or "").splitlines()[1:]:
            parts = line.split(None, 7)
            if len(parts) < 7:
                continue
            try:
                out.append({
                    "pid": int(parts[0]), "username": parts[1],
                    "cpu_percent": float(parts[2]), "memory_percent": float(parts[3]),
                    "rss_mb": round(float(parts[4]) / 1024.0, 1), "status": parts[5],
                    "name": parts[6], "cmdline": parts[7] if len(parts) > 7 else "",
                })
            except Exception:
                continue
        return out
    out = []
    for info in _iter_processes(["pid", "name", "cmdline", "username"]):
        pid = _as_int(info.get("pid"), 0)
        if pid <= 0:
            continue
        cl = info.get("cmdline")
        if isinstance(cl, (list, tuple)):
            cl = " ".join(str(x) for x in cl)
        out.append({
            "pid": pid, "name": str(info.get("name") or ""),
            "username": str(info.get("username") or ""),
            "cpu_percent": 0.0, "memory_percent": 0.0, "rss_mb": 0.0,
            "status": "", "cmdline": str(cl or ""),
        })
    return out


def _tool_system(args: dict) -> dict:
    raw_action = str(args.get("action") or "status").strip().lower()
    aliases = {
        "status": "status", "overview": "status", "info": "status", "stats": "status",
        "статус": "status", "мониторинг": "status", "сводка": "status",
        "processes": "processes", "process": "processes", "top": "processes", "ps": "processes",
        "процессы": "processes",
        "kill_process": "kill_process", "kill": "kill_process", "terminate": "kill_process",
        "kill_pid": "kill_process", "завершить": "kill_process", "убить": "kill_process",
    }
    action = aliases.get(raw_action, raw_action)

    if action == "status":
        up = _uptime_seconds()
        host = os.uname() if hasattr(os, "uname") else None
        out = {
            "ok": True, "action": "status",
            "host": host.nodename if host else os.environ.get("HOSTNAME"),
            "system": (f"{host.sysname} {host.release}" if host else sys.platform),
            "architecture": host.machine if host else None,
            "uptime_seconds": round(up, 1) if up is not None else None,
            "uptime_human": _human_duration(up),
            "cpu": _cpu_stats(),
            "memory": _memory_stats(),
            "disks": _disk_stats(args.get("path") if args.get("path") not in (None, "") else None),
        }
        bat = _battery_info()
        out["battery"] = bat
        if bat is None:
            out["battery_note"] = "батарея не найдена (настольный ПК или нет /sys/class/power_supply/BAT*)"
        temps = _temperature_info()
        out["temperatures"] = temps
        if not temps:
            out["temperature_note"] = "датчики температуры недоступны"
        return out

    if action == "processes":
        query = str(args.get("query") or args.get("name") or args.get("filter") or "").strip()
        limit = _as_int(args.get("limit") or 15, 15, 1, 80)
        sort = str(args.get("sort") or "cpu").strip().lower()
        procs = _process_snapshot(include_cpu=(sort in ("cpu", "mem", "memory")))
        if query:
            q = _norm_text(query)
            procs = [p for p in procs if q in _norm_text(p.get("name", "")) or q in _norm_text(p.get("cmdline", "")) or q == str(p.get("pid"))]
        if sort in ("mem", "memory"):
            procs.sort(key=lambda p: (p.get("memory_percent") or 0, p.get("rss_mb") or 0), reverse=True)
        elif sort in ("pid",):
            procs.sort(key=lambda p: p.get("pid") or 0)
        elif sort in ("name",):
            procs.sort(key=lambda p: (p.get("name") or "").lower())
        else:
            procs.sort(key=lambda p: (p.get("cpu_percent") or 0, p.get("memory_percent") or 0), reverse=True)
        return {
            "ok": True, "action": "processes", "query": query or None,
            "sort": sort, "total": len(procs),
            "processes": procs[:limit],
            "truncated": len(procs) > limit,
        }

    if action == "kill_process":
        pid_arg = args.get("pid")
        if pid_arg is None:
            pid_arg = args.get("process_id")
        query = str(args.get("query") or args.get("name") or args.get("process") or "").strip()
        force = _truthy(args.get("force"), False)
        if pid_arg in (None, "") and not query:
            raise SystemToolError("не указан pid или имя/query процесса")
        if pid_arg not in (None, ""):
            try:
                pid = int(pid_arg)
            except Exception:
                raise SystemToolError(f"некорректный pid: {pid_arg}")
            if pid <= 1:
                raise SystemToolError("нельзя завершить системный процесс (pid <= 1)")
            if not _pid_alive(pid):
                raise SystemToolError(f"процесс {pid} не найден")
            if _proc_uid(pid) != os.getuid() and os.geteuid() != 0:
                raise SystemToolError(f"нет прав на завершение чужого процесса {pid}")
            name = _proc_name(pid)
            cl = ""
            try:
                with open(f"/proc/{pid}/cmdline", "rb") as f:
                    cl = " ".join(x.decode("utf-8", "replace") for x in f.read().split(b"\x00") if x)
            except Exception:
                pass
            if _protected_pid(pid, name, cl):
                raise SystemToolError("нельзя завершить этот процесс (системный или сам ассистент)")
            procs = [{"pid": pid, "name": name, "cmdline": _trim(cl, 220)}]
        else:
            procs = _find_processes(query, limit=100)
            if not procs:
                raise SystemToolError(f"процессы «{query}» не найдены (или защищены)")
        res = _terminate_processes(procs, force=force, sig_name=args.get("signal"))
        out = {
            "ok": bool(res["signaled"]), "action": "kill_process",
            "query": query or None, "processes": procs, **res,
        }
        if res["still_running"]:
            out["message"] = "часть процессов ещё работает; повторите с force=true"
        if not res["signaled"] and res["failed"]:
            out["error"] = "не удалось завершить процесс: " + "; ".join(
                f"{x.get('pid')}: {x.get('error')}" for x in res["failed"][:5]
            )
        return out

    raise SystemToolError(
        "неизвестное действие system: " + raw_action
        + " (status, processes, kill_process)"
    )


# ------------------------------------------------------------------ 22. Пакеты и обновления
_APT_PKG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9+._:-]*(=[A-Za-z0-9.+:~_-]+)?$")
_FLATPAK_REF_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/+-]*$")
_APT_ENV = {"DEBIAN_FRONTEND": "noninteractive"}


def _valid_apt_pkg(pkg: str) -> str:
    p = str(pkg or "").strip()
    if not p or p.startswith("-") or not _APT_PKG_RE.match(p):
        raise SystemToolError(f"некорректное имя пакета apt: {pkg!r}")
    return p


def _valid_flatpak_ref(pkg: str) -> str:
    p = str(pkg or "").strip()
    if not p or p.startswith("-") or not _FLATPAK_REF_RE.match(p):
        raise SystemToolError(f"некорректное имя flatpak-приложения: {pkg!r}")
    return p


def _valid_remote(remote: str | None) -> str | None:
    if remote in (None, ""):
        return None
    r = str(remote).strip()
    if not r or r.startswith("-") or not re.match(r"^[A-Za-z0-9][A-Za-z0-9._-]*$", r):
        raise SystemToolError(f"некорректное имя flatpak-репозитория: {remote!r}")
    return r


def _pkg_values(args: dict) -> list[str]:
    for key in ("packages", "package", "pkg", "pkgs", "name", "names"):
        if key in args and args.get(key) not in (None, ""):
            vals = _as_list(args.get(key))
            if vals:
                return vals
    return []


def _looks_flatpak(s: str) -> bool:
    t = str(s or "").strip()
    if not t:
        return False
    if re.match(r"^(org|com|io|net|dev|app|page|ch|ar|ru|de|fr|uk|jp|me|tv|info|edu|gov)\.[A-Za-z0-9._-]+$", t):
        return True
    return (len(t.split(".")) >= 3 and " " not in t) or ("/" in t and "." in t.split("/")[0])


def _pkg_manager(args: dict, action: str, values: list[str]) -> str:
    raw = str(args.get("manager") or args.get("backend") or "auto").strip().lower()
    if raw in ("apt", "apt-get", "aptitude", "deb", "dpkg", "ubuntu", "debian", "система"):
        return "apt"
    if raw in ("flatpak", "flathub", "флатпак"):
        return "flatpak"
    # auto
    if values:
        if any(_looks_flatpak(v) for v in values):
            return "flatpak"
        return "apt"
    query = str(args.get("query") or args.get("q") or args.get("search") or "").strip()
    if query and _looks_flatpak(query):
        return "flatpak"
    # для установки/обновления без явного имени: если flatpak доступен и есть пользовательские
    # репозитории, а apt требует root — всё равно по умолчанию apt, если не указан manager.
    return "apt"


def _flatpak_scope(args: dict, *, module_action: str = "") -> str:
    raw = str(args.get("scope") or args.get("installation") or "").strip().lower()
    if raw in ("user", "пользователь", "пользовательская"):
        return "user"
    if raw in ("system", "система", "системная", "global"):
        return "system"
    if raw in ("all", "both", "все", "оба"):
        return "all"
    if _which("flatpak"):
        try:
            r = _run(["flatpak", "remotes", "--user", "--columns=name"], timeout=5)
            if r.returncode == 0 and (r.stdout or "").strip():
                return "user"
            r2 = _run(["flatpak", "remotes", "--system", "--columns=name"], timeout=5)
            if r2.returncode == 0 and (r2.stdout or "").strip():
                return "system"
        except SystemToolError:
            pass
    return "user"


def _flatpak_scope_flags(scope: str) -> list[str]:
    if scope == "user":
        return ["--user"]
    if scope == "system":
        return ["--system"]
    return []


def _flatpak_remotes(scope: str) -> list[str]:
    if not _which("flatpak"):
        return []
    try:
        r = _run(["flatpak", "remotes", "--columns=name"] + _flatpak_scope_flags(scope), timeout=8)
        if r.returncode != 0:
            return []
        return [ln.strip() for ln in (r.stdout or "").splitlines() if ln.strip()]
    except SystemToolError:
        return []


def _flatpak_run(cmd_tail: list[str], scope: str, timeout: int = 900) -> subprocess.CompletedProcess:
    """Запуск flatpak: user — напрямую, system — через права администратора."""
    flatpak = _which("flatpak")
    if not flatpak:
        raise SystemToolError("flatpak не установлен")
    cmd = [flatpak] + cmd_tail
    if scope == "system" and os.geteuid() != 0:
        return _run_priv(cmd, timeout=timeout)
    return _run(cmd, timeout=timeout)


def _parse_flatpak_lines(stdout: str) -> list[list[str]]:
    rows = []
    for line in (stdout or "").splitlines():
        if not line.strip():
            continue
        if "\t" in line:
            cols = [c.strip() for c in line.split("\t")]
        else:
            # запасной разбор: первый столбец — id приложения (с точками)
            cols = line.split(None, 1)
            if len(cols) == 2:
                cols = [cols[0], cols[1].strip()]
        rows.append(cols)
    return rows


def _flatpak_search(query: str, limit: int, scope: str) -> list[dict]:
    if not _which("flatpak"):
        raise SystemToolError("flatpak не установлен")
    q = str(query or "").strip()
    if not q:
        raise SystemToolError("пустой поисковый запрос")
    res = []
    scopes = [scope] if scope != "all" else ["user", "system"]
    seen = set()
    for sc in scopes:
        cmd = ["flatpak", "search", "--columns=application,name,description,version,remotes"]
        cmd += _flatpak_scope_flags(sc) + [q]
        r = _run(cmd, timeout=45)
        if r.returncode != 0:
            if sc == "system" and scope == "all":
                continue
            err = _res_text(r)
            if "No matches" in err or "no matches" in err or "совпадений" in err.lower():
                continue
            raise _fail_from(r, "поиск flatpak не удался")
        for cols in _parse_flatpak_lines(r.stdout or ""):
            if not cols:
                continue
            app = cols[0].strip()
            if not app or app.lower() in ("application", "id") or "." not in app:
                continue
            key = (app, sc)
            if key in seen:
                continue
            seen.add(key)
            res.append({
                "id": app,
                "name": cols[1] if len(cols) > 1 else "",
                "description": cols[2] if len(cols) > 2 else "",
                "version": cols[3] if len(cols) > 3 else "",
                "remotes": cols[4] if len(cols) > 4 else "",
                "scope": sc,
            })
            if len(res) >= limit:
                return res
    return res


def _flatpak_list(query: str, limit: int) -> list[dict]:
    if not _which("flatpak"):
        raise SystemToolError("flatpak не установлен")
    cmd = ["flatpak", "list", "--app", "--columns=application,name,version,installation"]
    r = _run(cmd, timeout=30)
    if r.returncode != 0:
        raise _fail_from(r, "не удалось получить список flatpak-приложений")
    q = _norm_text(query)
    out = []
    for cols in _parse_flatpak_lines(r.stdout or ""):
        if not cols or "." not in cols[0]:
            continue
        app = cols[0].strip()
        name = cols[1].strip() if len(cols) > 1 else ""
        if q and q not in _norm_text(app + " " + name):
            continue
        out.append({
            "id": app, "name": name,
            "version": cols[2].strip() if len(cols) > 2 else "",
            "installation": cols[3].strip() if len(cols) > 3 else "",
        })
        if len(out) >= limit:
            break
    return out


def _flatpak_installation_of(pkg: str) -> str | None:
    if not _which("flatpak"):
        return None
    base = str(pkg).strip().split("/")[0]
    try:
        r = _run(["flatpak", "list", "--app", "--columns=application,installation"], timeout=20)
        if r.returncode != 0:
            return None
        for cols in _parse_flatpak_lines(r.stdout or ""):
            if len(cols) >= 2 and cols[0].strip() == base:
                val = cols[1].strip().lower()
                if val in ("user", "system"):
                    return val
    except SystemToolError:
        pass
    return None


def _flatpak_install(pkg: str, remote: str | None, scope: str) -> subprocess.CompletedProcess:
    raw = str(pkg or "").strip()
    if not raw or raw.startswith("-") or any(c in raw for c in "\r\n\x00"):
        raise SystemToolError(f"некорректное имя flatpak-приложения: {pkg!r}")
    rmt = _valid_remote(remote)
    ref = raw
    # если передано человеческое имя ("Blender") — ищем id через flatpak search
    if "." not in raw or " " in raw:
        found = _flatpak_search(raw, 1, scope if scope != "all" else "user")
        if not found:
            raise SystemToolError(f"приложение flatpak «{pkg}» не найдено в подключённых репозиториях")
        ref = _valid_flatpak_ref(found[0]["id"])
        if rmt is None and found[0].get("remotes"):
            candidates = [x.strip() for x in str(found[0]["remotes"]).split(",") if x.strip()]
            rmt = candidates[0] if candidates else None
    else:
        ref = _valid_flatpak_ref(raw)
    if rmt is None:
        remotes = _flatpak_remotes(scope)
        for pref in ("flathub", "cosmic"):
            if pref in remotes:
                rmt = pref
                break
    if scope == "all":
        scope = "user"
    cmd_tail = ["install", "-y", "--noninteractive"] + _flatpak_scope_flags(scope)
    if rmt:
        cmd_tail.append(rmt)
    cmd_tail.append(ref)
    return _flatpak_run(cmd_tail, scope, timeout=1800)


def _apt_packages_installed(query: str, limit: int) -> list[dict]:
    r = _run(
        ["dpkg-query", "-W", "-f=${binary:Package}\t${Version}\t${binary:Summary}\n"],
        timeout=30,
    )
    if r.returncode != 0 and not (r.stdout or "").strip():
        raise _fail_from(r, "не удалось получить список установленных пакетов (dpkg-query)")
    q = _norm_text(query)
    out = []
    for line in (r.stdout or "").splitlines():
        parts = line.split("\t")
        if not parts or not parts[0].strip():
            continue
        name = parts[0].strip()
        ver = parts[1].strip() if len(parts) > 1 else ""
        summary = parts[2].strip() if len(parts) > 2 else ""
        if q and q not in _norm_text(name + " " + summary):
            continue
        out.append({"name": name, "version": ver, "summary": summary})
    out.sort(key=lambda x: x["name"].lower())
    return out[:limit]


def _apt_search(query: str, limit: int) -> list[dict]:
    q = str(query or "").strip()
    if not q:
        raise SystemToolError("пустой поисковый запрос")
    if not _which("apt-cache"):
        raise SystemToolError("apt-cache не найден")
    r = _run(["apt-cache", "search", "--names-only", q], timeout=30)
    if r.returncode != 0 or not (r.stdout or "").strip():
        r2 = _run(["apt-cache", "search", q], timeout=30)
        if r2.returncode == 0 and (r2.stdout or "").strip():
            r = r2
    if r.returncode != 0:
        raise _fail_from(r, "поиск apt не удался")
    out = []
    for line in (r.stdout or "").splitlines():
        if " - " not in line:
            continue
        name, desc = line.split(" - ", 1)
        name = name.strip()
        if not name or " " in name:
            continue
        out.append({"name": name, "summary": desc.strip()})
        if len(out) >= limit:
            break
    return out


def _apt_check_updates() -> list[dict]:
    if not _which("apt-get"):
        raise SystemToolError("apt-get не найден")
    r = _run(["apt-get", "-s", "upgrade"], timeout=90, env=_APT_ENV)
    out = []
    if r.returncode == 0:
        for line in (r.stdout or "").splitlines():
            if not line.startswith("Inst "):
                continue
            m = re.match(r"^Inst\s+(\S+)(?:\s+\[([^\]]+)\])?\s+\(([^ )]+)", line)
            if m:
                out.append({
                    "name": m.group(1), "current": m.group(2) or "",
                    "available": m.group(3) or "",
                })
        if out:
            return out
    # fallback: apt list --upgradable
    if _which("apt"):
        r2 = _run(["apt", "list", "--upgradable"], timeout=90, env=_APT_ENV)
        if r2.returncode == 0:
            for line in (r2.stdout or "").splitlines():
                if "/" not in line or "upgradable from:" not in line:
                    continue
                m = re.match(r"^([^/]+)/\S+\s+(\S+)\s+\S+\s+\[upgradable from:\s*([^\]]+)\]", line.strip())
                if m:
                    out.append({
                        "name": m.group(1), "available": m.group(2),
                        "current": m.group(3).strip(),
                    })
            return out
    if r.returncode != 0:
        raise _fail_from(r, "не удалось проверить обновления apt")
    return out


def _apt_run_action(action: str, args: dict, pkgs: list[str]) -> dict:
    if not _which("apt-get"):
        raise SystemToolError("apt-get не найден")
    env = dict(_APT_ENV)
    if action in ("install", "remove"):
        if not pkgs:
            raise SystemToolError(f"для {action} нужен хотя бы один пакет (package/packages)")
        valid = [_valid_apt_pkg(p) for p in pkgs]
        if action == "install":
            cmd = ["apt-get", "install", "-y"] + valid
            what = "установка пакетов apt"
        else:
            purge = _truthy(args.get("purge"), False)
            cmd = ["apt-get", "purge" if purge else "remove", "-y"] + valid
            what = "удаление пакетов apt"
        r = _run_priv(cmd, timeout=1800, env=env)
        if r.returncode != 0:
            raise _fail_from(r, what)
        return {"ok": True, "action": action, "manager": "apt", "packages": valid,
                "returncode": r.returncode, "output": _tail(_res_text(r), 3000)}
    if action == "refresh":
        r = _run_priv(["apt-get", "update"], timeout=600, env=env)
        if r.returncode != 0:
            raise _fail_from(r, "не удалось обновить список пакетов apt")
        return {"ok": True, "action": "refresh", "manager": "apt",
                "returncode": r.returncode, "output": _tail(_res_text(r), 3000)}
    if action == "upgrade":
        r1 = _run_priv(["apt-get", "update"], timeout=600, env=env)
        if r1.returncode != 0:
            raise _fail_from(r1, "не удалось обновить список пакетов apt")
        full = _truthy(args.get("full_upgrade"), False)
        sub = "dist-upgrade" if full else "upgrade"
        r2 = _run_priv(["apt-get", sub, "-y"], timeout=2400, env=env)
        if r2.returncode != 0:
            raise _fail_from(r2, "не удалось обновить пакеты apt")
        return {"ok": True, "action": "upgrade", "manager": "apt",
                "mode": sub, "returncode": r2.returncode,
                "output": _tail(_res_text(r1) + "\n" + _res_text(r2), 4000)}
    if action == "check_updates":
        updates = _apt_check_updates()
        return {"ok": True, "action": "check_updates", "manager": "apt",
                "count": len(updates), "updates": updates[:200]}
    if action == "clean":
        outputs = []
        r = _run_priv(["apt-get", "clean"], timeout=300, env=env)
        if r.returncode != 0:
            raise _fail_from(r, "не удалось очистить кэш apt")
        outputs.append(_res_text(r))
        if _truthy(args.get("autoremove"), False):
            r2 = _run_priv(["apt-get", "autoremove", "-y"], timeout=900, env=env)
            if r2.returncode != 0:
                raise _fail_from(r2, "не удалось удалить ненужные пакеты apt")
            outputs.append(_res_text(r2))
        return {"ok": True, "action": "clean", "manager": "apt",
                "output": _tail("\n".join(x for x in outputs if x), 3000)}
    raise SystemToolError(f"неизвестное действие apt: {action}")


def _flatpak_run_action(action: str, args: dict, pkgs: list[str]) -> dict:
    if not _which("flatpak"):
        raise SystemToolError("flatpak не установлен")
    # ранняя проверка аргументов до запуска внешних команд
    if action in ("install", "remove") and not pkgs:
        raise SystemToolError(f"для {'установки' if action == 'install' else 'удаления'} flatpak нужен параметр package/packages")
    if action == "remove":
        for p in pkgs:
            _valid_flatpak_ref(p)
    elif action == "install":
        for p in pkgs:
            raw = str(p or "").strip()
            if not raw or raw.startswith("-") or any(c in raw for c in "\r\n\x00"):
                raise SystemToolError(f"некорректное имя flatpak-приложения: {p!r}")
    scope = _flatpak_scope(args, module_action=action)
    if action == "search":
        query = str(args.get("query") or args.get("q") or (pkgs[0] if pkgs else "")).strip()
        limit = _as_int(args.get("limit") or 30, 30, 1, 100)
        found = _flatpak_search(query, limit, scope if scope != "all" else "all")
        return {"ok": True, "action": "search", "manager": "flatpak", "query": query,
                "scope": scope, "count": len(found), "packages": found}
    if action == "list":
        query = str(args.get("query") or args.get("q") or "").strip()
        limit = _as_int(args.get("limit") or 200, 200, 1, 500)
        found = _flatpak_list(query, limit)
        return {"ok": True, "action": "list", "manager": "flatpak",
                "query": query or None, "count": len(found), "packages": found}
    if action == "install":
        remote = _valid_remote(args.get("remote"))
        results = []
        for pkg in pkgs:
            r = _flatpak_install(pkg, remote, scope)
            if r.returncode != 0:
                raise _fail_from(r, f"не удалось установить flatpak {pkg}")
            results.append(_tail(_res_text(r), 1200))
        return {"ok": True, "action": "install", "manager": "flatpak", "scope": scope,
                "packages": pkgs, "output": _tail("\n".join(x for x in results if x), 3000)}
    if action == "remove":
        valid = [_valid_flatpak_ref(p) for p in pkgs]
        outputs = []
        for pkg in valid:
            sc = scope
            if scope == "all" or not args.get("scope"):
                inst = _flatpak_installation_of(pkg)
                if inst:
                    sc = inst
                elif scope == "all":
                    sc = "user"
            if sc == "all":
                sc = "user"
            delete_data = _truthy(args.get("delete_data"), False)
            cmd_tail = ["uninstall", "-y", "--noninteractive"] + _flatpak_scope_flags(sc)
            if delete_data:
                cmd_tail.append("--delete-data")
            cmd_tail.append(pkg)
            r = _flatpak_run(cmd_tail, sc, timeout=900)
            if r.returncode != 0:
                raise _fail_from(r, f"не удалось удалить flatpak {pkg}")
            outputs.append(_tail(_res_text(r), 1200))
        return {"ok": True, "action": "remove", "manager": "flatpak",
                "packages": valid, "output": _tail("\n".join(x for x in outputs if x), 3000)}
    if action in ("refresh", "upgrade"):
        scopes = [scope] if scope != "all" else ["user", "system"]
        outputs = []
        errors = []
        for sc in scopes:
            try:
                if action == "refresh":
                    cmd_tail = ["update", "--appstream", "-y", "--noninteractive"] + _flatpak_scope_flags(sc)
                else:
                    cmd_tail = ["update", "-y", "--noninteractive"] + _flatpak_scope_flags(sc)
                r = _flatpak_run(cmd_tail, sc, timeout=1800)
                if r.returncode != 0:
                    msg = _trim(_res_text(r), 1200)
                    if scope == "all":
                        errors.append(f"{sc}: {msg}")
                    else:
                        raise _fail_from(r, f"не удалось выполнить {action} flatpak")
                else:
                    outputs.append(_res_text(r))
            except SystemToolError as e:
                if scope == "all":
                    errors.append(f"{sc}: {e}")
                else:
                    raise
        if errors and not outputs and scope != "all":
            raise SystemToolError("; ".join(errors))
        return {"ok": bool(outputs) or not errors, "action": action, "manager": "flatpak",
                "scope": scope, "output": _tail("\n".join(x for x in outputs if x), 4000),
                "errors": errors or None}
    if action == "check_updates":
        scopes = [scope] if scope != "all" else ["user", "system"]
        updates = []
        for sc in scopes:
            cmd = ["flatpak", "remote-ls", "--updates", "--columns=application,name,version,installation"]
            cmd += _flatpak_scope_flags(sc)
            r = _run(cmd, timeout=120)
            if r.returncode != 0:
                if scope == "all" and sc == "system":
                    continue
                err = _res_text(r)
                if "No updates" in err or not err:
                    continue
                raise _fail_from(r, "не удалось проверить обновления flatpak")
            for cols in _parse_flatpak_lines(r.stdout or ""):
                if not cols or "." not in cols[0]:
                    continue
                updates.append({
                    "id": cols[0].strip(),
                    "name": cols[1].strip() if len(cols) > 1 else "",
                    "version": cols[2].strip() if len(cols) > 2 else "",
                    "installation": cols[3].strip() if len(cols) > 3 else sc,
                })
        return {"ok": True, "action": "check_updates", "manager": "flatpak",
                "scope": scope, "count": len(updates), "updates": updates}
    if action == "clean":
        scopes = [scope] if scope != "all" else ["user", "system"]
        outputs = []
        errors = []
        for sc in scopes:
            try:
                cmd_tail = ["uninstall", "--unused", "-y", "--noninteractive"] + _flatpak_scope_flags(sc)
                r = _flatpak_run(cmd_tail, sc, timeout=900)
                if r.returncode != 0:
                    msg = _trim(_res_text(r), 1200)
                    if scope == "all":
                        errors.append(f"{sc}: {msg}")
                    else:
                        raise _fail_from(r, "не удалось очистить неиспользуемые flatpak")
                else:
                    outputs.append(_res_text(r))
            except SystemToolError as e:
                if scope == "all":
                    errors.append(f"{sc}: {e}")
                else:
                    raise
        if errors and not outputs and scope != "all":
            raise SystemToolError("; ".join(errors))
        return {"ok": bool(outputs) or not errors, "action": "clean", "manager": "flatpak",
                "scope": scope, "output": _tail("\n".join(x for x in outputs if x), 3000),
                "errors": errors or None}
    raise SystemToolError(f"неизвестное действие flatpak: {action}")


def _tool_packages(args: dict) -> dict:
    raw_action = str(args.get("action") or "list").strip().lower()
    aliases = {
        "search": "search", "find": "search", "искать": "search", "найти": "search",
        "list": "list", "installed": "list", "список": "list",
        "install": "install", "add": "install", "установить": "install",
        "remove": "remove", "uninstall": "remove", "delete": "remove", "purge": "remove",
        "удалить": "remove",
        "refresh": "refresh", "refresh_index": "refresh", "update_index": "refresh",
        "update_indexes": "refresh", "обновить_список": "refresh",
        "upgrade": "upgrade", "update": "upgrade", "update_all": "upgrade", "upgrade_all": "upgrade",
        "обновить": "upgrade", "обновление": "upgrade",
        "check_updates": "check_updates", "updates": "check_updates", "outdated": "check_updates",
        "check": "check_updates", "проверить_обновления": "check_updates",
        "clean": "clean", "cleanup": "clean", "clear_cache": "clean", "autoremove": "clean",
        "очистить": "clean", "очистка": "clean",
    }
    action = aliases.get(raw_action, raw_action)
    if action not in ("search", "list", "install", "remove", "refresh", "upgrade", "check_updates", "clean"):
        raise SystemToolError(
            "неизвестное действие packages: " + raw_action
            + " (search, list, install, remove, refresh, upgrade, check_updates, clean)"
        )
    pkgs = _pkg_values(args)
    manager = _pkg_manager(args, action, pkgs)
    if manager == "flatpak":
        return _flatpak_run_action(action, args, pkgs)
    # apt
    if action == "search":
        query = str(args.get("query") or args.get("q") or (pkgs[0] if pkgs else "")).strip()
        limit = _as_int(args.get("limit") or 30, 30, 1, 100)
        found = _apt_search(query, limit)
        return {"ok": True, "action": "search", "manager": "apt", "query": query,
                "count": len(found), "packages": found}
    if action == "list":
        query = str(args.get("query") or args.get("q") or (pkgs[0] if pkgs else "")).strip()
        limit = _as_int(args.get("limit") or 200, 200, 1, 500)
        found = _apt_packages_installed(query, limit)
        return {"ok": True, "action": "list", "manager": "apt",
                "query": query or None, "count": len(found), "packages": found}
    return _apt_run_action(action, args, pkgs)


# ------------------------------------------------------------------ 23. Принтер и сканер
def _lpstat_printers() -> tuple[list[dict], str | None]:
    if not _which("lpstat"):
        raise SystemToolError("lpstat не найден (CUPS не установлен)")
    rp = _run(["lpstat", "-p"], timeout=10)
    text = _res_text(rp)
    no_printers = ("no destinations added" in text.lower() or "нет принтеров" in text.lower()
                   or "no system default destination" in text.lower())
    printers: list[dict] = []
    if rp.returncode == 0:
        for line in (rp.stdout or "").splitlines():
            m = re.match(r"^printer\s+(\S+)\s+(.*)$", line.strip())
            if not m:
                continue
            name = m.group(1)
            state = m.group(2)
            enabled = not re.search(r"\bdisabled\b", state)
            printers.append({"name": name, "status": state, "enabled": enabled})
    elif not no_printers and (rp.stdout or "").strip():
        raise _fail_from(rp, "не удалось получить список принтеров")
    elif not no_printers and text and "no destinations" not in text.lower():
        # lpstat может вернуть 1 при отсутствии очередей — не считаем это ошибкой,
        # если вывод пустой или содержит только служебное сообщение
        pass
    default = None
    rd = _run(["lpstat", "-d"], timeout=10)
    if rd.returncode == 0:
        m = re.search(r"system default destination:\s*(\S+)", rd.stdout or "", re.I)
        if m:
            default = m.group(1)
    # адреса устройств (необязательно)
    rv = _run(["lpstat", "-v"], timeout=10)
    if rv.returncode == 0:
        uris = {}
        for line in (rv.stdout or "").splitlines():
            m = re.match(r"^device for\s+(\S+):\s*(.*)$", line.strip())
            if m:
                uris[m.group(1)] = m.group(2).strip()
        for p in printers:
            if p["name"] in uris:
                p["device"] = uris[p["name"]]
    return printers, default


def _printer_jobs() -> list[dict]:
    if not _which("lpstat"):
        raise SystemToolError("lpstat не найден (CUPS не установлен)")
    r = _run(["lpstat", "-o"], timeout=10)
    if r.returncode != 0:
        txt = _res_text(r).lower()
        if "no entries" in txt or not txt.strip():
            return []
        # отсутствие активных заданий иногда возвращает 0; ошибку отдаём только при явной проблеме
        if "scheduler is not running" in txt or "cups" in txt and "not" in txt:
            raise _fail_from(r, "не удалось получить очередь печати")
    jobs = []
    for line in (r.stdout or "").splitlines():
        if not line.strip():
            continue
        parts = line.split(None, 2)
        job_id = parts[0]
        user = parts[1] if len(parts) > 1 else ""
        rest = parts[2] if len(parts) > 2 else ""
        jobs.append({"job": job_id, "user": user, "info": rest})
    return jobs


def _print_files(args: dict) -> dict:
    raw_files: list[str] = []
    for key in ("files", "paths"):
        if key in args and args.get(key) not in (None, ""):
            raw_files += _as_list(args.get(key))
    for key in ("file", "path", "document"):
        if args.get(key) not in (None, "") and not raw_files:
            v = args.get(key)
            if isinstance(v, (list, tuple)):
                raw_files += _as_list(v)
            else:
                raw_files.append(str(v))
    if not raw_files:
        raise SystemToolError("не указан файл для печати (file/path/files)")
    files = []
    for f in raw_files:
        p = _resolve_path(f)
        if not os.path.exists(p):
            raise SystemToolError(f"файл не найден: {f}")
        if os.path.isdir(p):
            raise SystemToolError(f"нельзя напечатать папку: {f}")
        files.append(p)
    printer = str(args.get("printer") or args.get("destination") or "").strip()
    if printer and (printer.startswith("-") or not re.match(r"^[A-Za-z0-9_.-]+$", printer)):
        raise SystemToolError(f"некорректное имя принтера: {printer}")
    copies = _as_int(args.get("copies") or 1, 1, 1, 99)
    title = str(args.get("title") or "").strip()
    sides = str(args.get("sides") or "").strip().lower()
    sides_map = {
        "one-sided": "one-sided", "simplex": "one-sided", "односторонняя": "one-sided",
        "two-sided-long-edge": "two-sided-long-edge", "duplex": "two-sided-long-edge",
        "two-sided-short-edge": "two-sided-short-edge",
    }
    if sides:
        sides = sides_map.get(sides, sides)
        if sides not in ("one-sided", "two-sided-long-edge", "two-sided-short-edge"):
            raise SystemToolError(f"некорректный параметр sides: {args.get('sides')!r}")
    media = str(args.get("media") or "").strip()
    if media and (media.startswith("-") or not re.match(r"^[A-Za-z0-9_.-]+$", media)):
        raise SystemToolError(f"некорректный формат бумаги media: {media!r}")
    number_up = args.get("number_up")
    if number_up not in (None, ""):
        number_up = _as_int(number_up, 1)
        if number_up not in (1, 2, 4, 6, 9, 16):
            raise SystemToolError("number_up должно быть одним из 1, 2, 4, 6, 9, 16")
    else:
        number_up = None

    lp = _which("lp")
    lpr = _which("lpr")
    if not lp and not lpr:
        raise SystemToolError("не найдены утилиты печати lp/lpr (CUPS-клиент не установлен)")
    if lp:
        cmd = [lp]
        if printer:
            cmd += ["-d", printer]
        if copies != 1:
            cmd += ["-n", str(copies)]
        if title:
            cmd += ["-t", title]
        if sides:
            cmd += ["-o", f"sides={sides}"]
        if media:
            cmd += ["-o", f"media={media}"]
        if number_up:
            cmd += ["-o", f"number-up={number_up}"]
        cmd += ["--"] + files
    else:
        cmd = [lpr]
        if printer:
            cmd += ["-P" + printer]
        if copies != 1:
            cmd += ["-#" + str(copies)]
        if title:
            cmd += ["-t", title]
        if sides:
            cmd += ["-o", f"sides={sides}"]
        if media:
            cmd += ["-o", f"media={media}"]
        if number_up:
            cmd += ["-o", f"number-up={number_up}"]
        cmd += files
    r = _run(cmd, timeout=60)
    if r.returncode != 0:
        raise _fail_from(r, "не удалось отправить документ на печать")
    text = _res_text(r)
    job_id = None
    m = re.search(r"request id is\s+(\S+)", text, re.I)
    if m:
        job_id = m.group(1).rstrip(".,")
    else:
        m = re.search(r"\bjob\s+(\S+)", text, re.I)
        if m:
            job_id = m.group(1).strip(".,")
    return {
        "ok": True, "action": "print", "files": files, "printer": printer or None,
        "copies": copies, "job_id": job_id, "output": _trim(text, 1200),
    }


def _cancel_print(args: dict) -> dict:
    if not _which("cancel"):
        raise SystemToolError("утилита cancel не найдена (CUPS не установлен)")
    all_jobs = _truthy(args.get("all"), False)
    job = str(args.get("job") or args.get("job_id") or args.get("id") or "").strip()
    printer = str(args.get("printer") or args.get("destination") or "").strip()
    if printer and (printer.startswith("-") or not re.match(r"^[A-Za-z0-9_.-]+$", printer)):
        raise SystemToolError(f"некорректное имя принтера: {printer}")
    if job:
        if not re.match(r"^[A-Za-z0-9_.:-]+$", job):
            raise SystemToolError(f"некорректный id задания: {job!r}")
        cmd = ["cancel", job]
    elif all_jobs or printer:
        cmd = ["cancel", "-a"]
        if printer:
            cmd.append(printer)
    else:
        raise SystemToolError("укажите job (id задания), printer или all=true для отмены печати")
    r = _run(cmd, timeout=15)
    if r.returncode != 0:
        raise _fail_from(r, "не удалось отменить задание печати")
    return {"ok": True, "action": "cancel", "job": job or None,
            "printer": printer or None, "all": all_jobs,
            "output": _trim(_res_text(r), 800)}


def _scanner_devices() -> tuple[list[dict], str]:
    if not _which("scanimage"):
        raise SystemToolError("scanimage не найден (SANE не установлен)")
    r = _run(["scanimage", "-L"], timeout=20)
    text = _res_text(r)
    low = text.lower()
    if ("no sane devices" in low or "no scanners" in low or "no devices" in low
            or "не найдено" in low and "устройств" in low):
        return [], text
    devices = []
    for line in (r.stdout or "").splitlines():
        m = re.search(r"device\s+[`']([^`']+)[`']\s+is\s+a\s+(.+)", line.strip())
        if m:
            devices.append({"device": m.group(1).strip(), "description": m.group(2).strip()})
    if r.returncode != 0 and not devices:
        # некоторые версии scanimage пишут ошибку в stderr с кодом 0/1
        if low.strip():
            return [], text
        raise _fail_from(r, "не удалось получить список сканеров")
    return devices, text


def _scan_document(args: dict) -> dict:
    if not _which("scanimage"):
        raise SystemToolError("scanimage не найден (SANE не установлен)")
    device = str(args.get("device") or args.get("scanner") or "").strip()
    if not device:
        devices, _ = _scanner_devices()
        if not devices:
            raise SystemToolError("сканеры не найдены (scanimage -L не нашёл устройств)")
        if len(devices) == 1:
            device = devices[0]["device"]
        else:
            raise SystemToolError(
                "подключено несколько сканеров — укажите device: "
                + "; ".join(d["device"] for d in devices)
            )
    if not re.match(r"^[A-Za-z0-9_.:/@+-]+$", device):
        raise SystemToolError(f"некорректное имя сканера: {device!r}")
    fmt_raw = str(args.get("format") or args.get("type") or "png").strip().lower()
    fmt_map = {"jpg": "jpeg", "jpeg": "jpeg", "png": "png", "tif": "tiff", "tiff": "tiff",
               "pdf": "pdf", "pnm": "pnm"}
    fmt = fmt_map.get(fmt_raw)
    if not fmt:
        raise SystemToolError("формат сканирования: png, jpeg, tiff, pdf или pnm")
    ext = ".jpg" if fmt == "jpeg" else f".{fmt}"
    res = _as_int(args.get("resolution") or args.get("dpi") or 300, 300, 50, 4800)
    pages = _as_int(args.get("pages") or args.get("count") or 1, 1, 1, 50)
    if pages > 1 and fmt in ("pdf",):
        raise SystemToolError("многостраничное сканирование в PDF не поддерживается; используйте png/jpeg/tiff")
    mode = str(args.get("mode") or "").strip()
    source = str(args.get("source") or "").strip()
    if mode and not re.match(r"^[A-Za-z0-9_. -]+$", mode):
        raise SystemToolError(f"некорректный режим сканирования: {mode!r}")
    if source and not re.match(r"^[A-Za-z0-9_. -]+$", source):
        raise SystemToolError(f"некорректный источник сканирования: {source!r}")
    default_dir = os.path.join(_workspace_dir(), "scans")
    raw_path = args.get("path") or args.get("save_to") or args.get("output") or args.get("file")
    stamp = _dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    cmd = ["scanimage", "-d", device, f"--format={fmt}", f"--resolution={res}"]
    if mode:
        cmd.append(f"--mode={mode}")
    if source:
        cmd.append(f"--source={source}")
    files: list[str] = []
    if pages == 1:
        if raw_path not in (None, ""):
            out_path = _resolve_output(raw_path, default_dir=default_dir)
            if not os.path.splitext(out_path)[1]:
                out_path += ext
        else:
            out_path = os.path.join(default_dir, f"scan-{stamp}{ext}")
            _resolve_output(out_path, default_dir=default_dir)
        cmd += ["-o", out_path]
        r = _run(cmd, timeout=240)
        if r.returncode != 0:
            raise _fail_from(r, "сканирование не удалось")
        if not os.path.isfile(out_path) or os.path.getsize(out_path) == 0:
            raise SystemToolError("scanimage завершился, но файл скана не создан или пуст")
        files = [out_path]
    else:
        if raw_path not in (None, ""):
            raw_s = str(raw_path)
            if "%d" in os.path.basename(raw_s):
                pattern = _resolve_path(raw_s, default_dir=default_dir)
            else:
                base = _resolve_path(raw_s, default_dir=default_dir)
                if not os.path.splitext(base)[1]:
                    base += ext
                root, ex = os.path.splitext(base)
                pattern = f"{root}-%d{ex or ext}"
            os.makedirs(os.path.dirname(pattern) or ".", exist_ok=True)
        else:
            pattern = os.path.join(default_dir, f"scan-{stamp}-%d{ext}")
            os.makedirs(os.path.dirname(pattern), exist_ok=True)
        cmd += [f"--batch={pattern}", "--batch-start=1", f"--batch-count={pages}", "--batch-print"]
        r = _run(cmd, timeout=min(1200, 120 + pages * 90))
        if r.returncode != 0:
            raise _fail_from(r, "сканирование не удалось")
        files = []
        for i in range(1, pages + 1):
            p = pattern.replace("%d", str(i))
            if os.path.isfile(p) and os.path.getsize(p) > 0:
                files.append(p)
        if not files:
            raise SystemToolError("scanimage завершился, но файлы скана не созданы")
    return {
        "ok": True, "action": "scan", "device": device, "format": fmt,
        "resolution": res, "pages_requested": pages,
        "files": [{"path": p, "bytes": os.path.getsize(p)} for p in files],
        "count": len(files),
        "output": _trim(_res_text(r), 1000),
    }


def _tool_printer(args: dict) -> dict:
    raw_action = str(args.get("action") or "printers").strip().lower()
    aliases = {
        "printers": "printers", "list_printers": "printers", "list": "printers",
        "принтеры": "printers", "printer_list": "printers",
        "print": "print", "печать": "print", "напечатать": "print", "send": "print",
        "jobs": "jobs", "queue": "jobs", "list_jobs": "jobs", "очередь": "jobs",
        "cancel": "cancel", "cancel_job": "cancel", "отмена": "cancel", "отменить": "cancel",
        "scanners": "scanners", "list_scanners": "scanners", "сканеры": "scanners",
        "scan": "scan", "сканировать": "scan", "сканирование": "scan",
    }
    action = aliases.get(raw_action, raw_action)
    if action == "printers":
        printers, default = _lpstat_printers()
        return {
            "ok": True, "action": "printers", "printers": printers,
            "default": default, "count": len(printers),
            "message": "принтеры не найдены" if not printers else None,
        }
    if action == "print":
        return _print_files(args)
    if action == "jobs":
        jobs = _printer_jobs()
        return {"ok": True, "action": "jobs", "jobs": jobs, "count": len(jobs)}
    if action == "cancel":
        return _cancel_print(args)
    if action == "scanners":
        devices, text = _scanner_devices()
        return {
            "ok": True, "action": "scanners", "scanners": devices,
            "count": len(devices),
            "message": "сканеры не найдены" if not devices else None,
            "raw": _trim(text, 800) if not devices else None,
        }
    if action == "scan":
        return _scan_document(args)
    raise SystemToolError(
        "неизвестное действие printer: " + raw_action
        + " (printers, print, jobs, cancel, scanners, scan)"
    )


# ------------------------------------------------------------------ схемы инструментов
def get_schemas() -> list[dict]:
    def f(name: str, description: str, props: dict, required: list[str]) -> dict:
        return {
            "type": "function",
            "function": {
                "name": name,
                "description": description,
                "parameters": {
                    "type": "object",
                    "properties": props,
                    "required": required,
                },
            },
        }

    return [
        f(
            "power",
            "Питание компьютера и управление сеансом: action=poweroff (выключить), reboot "
            "(перезагрузить), suspend (сон), hibernate (гибернация), lock (заблокировать экран), "
            "logout (выйти из сеанса), cancel_shutdown (отменить запланированное выключение), "
            "status. delay_minutes откладывает выключение/перезагрузку на N минут. Действия "
            "выполняются сразу, без подтверждения в приложении.",
            {
                "action": {"type": "string", "enum": ["poweroff", "reboot", "suspend", "hibernate", "lock", "logout", "cancel_shutdown", "status"], "description": "Что сделать с компьютером"},
                "delay_minutes": {"type": "integer", "description": "Отложить выключение/перезагрузку на N минут"},
                "session": {"type": "string", "description": "ID сеанса для lock/logout (обычно не нужно)"},
            },
            ["action"],
        ),
        f(
            "media",
            "Громкость, звук, яркость и медиаплеер. action=volume_get/volume_set/volume_up/"
            "volume_down, mute/unmute/mute_toggle (target=sink — выход, source — микрофон), "
            "brightness_get/brightness_set/brightness_up/brightness_down, play/pause/play_pause/"
            "next/previous/stop для текущего медиаплеера (MPRIS через playerctl), player_status "
            "(что играет), players (список плееров). value — проценты для set, step — шаг для "
            "up/down (по умолчанию 5% громкость, 10% яркость).",
            {
                "action": {"type": "string", "enum": ["volume_get", "volume_set", "volume_up", "volume_down", "mute", "unmute", "mute_toggle", "brightness_get", "brightness_set", "brightness_up", "brightness_down", "play", "pause", "play_pause", "next", "previous", "stop", "player_status", "players"], "description": "Действие"},
                "value": {"type": "number", "description": "Абсолютное значение в процентах (0–150 громкость, 0–100 яркость)"},
                "step": {"type": "number", "description": "Шаг изменения в процентах"},
                "target": {"type": "string", "enum": ["sink", "source"], "description": "Выход или микрофон (по умолчанию sink)"},
                "player": {"type": "string", "description": "Имя плеера для playerctl (если их несколько)"},
            },
            ["action"],
        ),
        f(
            "apps",
            "Приложения и окна. action=list_apps (поиск/список .desktop-приложений, query), launch "
            "(запустить приложение по имени/названию/ID из app/name/query), kill_app (завершить "
            "процессы приложения по query/name или pid; force=true — SIGKILL), windows_list "
            "(список открытых окон), window_activate/window_minimize/window_maximize/"
            "window_restore/window_close (управление окном по query/title/app_id; на COSMIC "
            "Wayland доступно только при наличии wmctrl/xdotool для X11-окон), window_next. "
            "Голосовые команды «открой/запусти приложение», «закрой приложение», «сверни окно».",
            {
                "action": {"type": "string", "enum": ["list_apps", "launch", "kill_app", "windows_list", "window_activate", "window_minimize", "window_maximize", "window_restore", "window_close", "window_next"], "description": "Действие"},
                "query": {"type": "string", "description": "Название/часть названия приложения или окна"},
                "app": {"type": "string", "description": "Приложение для запуска (имя или ID)"},
                "name": {"type": "string", "description": "Имя приложения"},
                "id": {"type": "string", "description": "ID .desktop-приложения"},
                "title": {"type": "string", "description": "Заголовок окна"},
                "app_id": {"type": "string", "description": "app_id окна"},
                "pid": {"type": "integer", "description": "PID процесса для kill_app"},
                "force": {"type": "boolean", "description": "Принудительно завершить (SIGKILL)"},
                "signal": {"type": "string", "description": "Сигнал: TERM, KILL, INT, HUP"},
                "limit": {"type": "integer", "description": "Сколько приложений вернуть (по умолчанию 80)"},
            },
            ["action"],
        ),
        f(
            "recording",
            "Запись экрана, звука и диктофон: action=start (kind=screen/audio/voice) или "
            "start_screen/start_audio/start_voice, stop (остановить и сохранить; id или kind, по "
            "умолчанию последнюю запись), cancel (остановить и удалить), status (активные записи). "
            "Файлы сохраняются в рабочую папку recordings/ (путь можно задать path). Для экрана: "
            "fps, duration (секунды, по умолчанию 3600), audio=none/mic/system/both. Для audio/"
            "voice: source=mic/system/both, voice — диктофон (микрофон, 16 кГц моно WAV). "
            "Запись идёт в фоне до stop или duration.",
            {
                "action": {"type": "string", "enum": ["start", "start_screen", "start_audio", "start_voice", "stop", "cancel", "status"], "description": "Действие"},
                "kind": {"type": "string", "enum": ["screen", "audio", "voice"], "description": "Тип записи"},
                "path": {"type": "string", "description": "Куда сохранить файл (по умолчанию workspace/recordings)"},
                "duration": {"type": "integer", "description": "Максимальная длительность в секундах (1–7200, по умолчанию 3600)"},
                "fps": {"type": "integer", "description": "Кадров в секунду для записи экрана (по умолчанию 30)"},
                "audio": {"type": "string", "enum": ["none", "mic", "system", "both"], "description": "Звук при записи экрана"},
                "source": {"type": "string", "enum": ["mic", "system", "both"], "description": "Источник звука для audio/voice"},
                "all": {"type": "boolean", "description": "Остановить все активные записи"},
                "id": {"type": "string", "description": "ID записи для stop/cancel"},
            },
            ["action"],
        ),
        f(
            "system",
            "Мониторинг компьютера и процессы: action=status (CPU, load average, RAM/swap, диски, "
            "батарея, температуры, uptime), processes (список процессов: query, limit, sort=cpu/mem/"
            "pid/name), kill_process (завершить зависший процесс по pid или query/name; force=true "
            "— SIGKILL). Системные процессы и сам ассистент защищены.",
            {
                "action": {"type": "string", "enum": ["status", "processes", "kill_process"], "description": "Действие"},
                "query": {"type": "string", "description": "Фильтр процессов по имени/командной строке"},
                "name": {"type": "string", "description": "Имя процесса для kill_process"},
                "pid": {"type": "integer", "description": "PID процесса для kill_process"},
                "sort": {"type": "string", "enum": ["cpu", "mem", "pid", "name"], "description": "Сортировка processes (по умолчанию cpu)"},
                "limit": {"type": "integer", "description": "Сколько процессов показать (по умолчанию 15)"},
                "force": {"type": "boolean", "description": "Принудительно завершить (SIGKILL)"},
                "signal": {"type": "string", "description": "Сигнал: TERM, KILL, INT, HUP"},
                "path": {"type": "string", "description": "Дополнительный путь для отчёта о диске"},
            },
            ["action"],
        ),
        f(
            "packages",
            "Пакеты и обновления через apt и flatpak. action=search (query), list (установленные, "
            "query), install (package/packages), remove (package/packages; purge=true для apt, "
            "delete_data=true для flatpak), refresh (обновить индексы/метаданные), upgrade "
            "(обновить пакеты; full_upgrade=true для apt dist-upgrade), check_updates (показать "
            "доступные обновления), clean (очистить кэш apt / удалить неиспользуемые flatpak; "
            "autoremove=true для apt). manager=apt|flatpak|auto (auto по виду имени пакета). "
            "scope=user|system|all для flatpak. apt выполняется через sudo -n или pkexec — "
            "действия сразу, без подтверждения в приложении.",
            {
                "action": {"type": "string", "enum": ["search", "list", "install", "remove", "refresh", "upgrade", "check_updates", "clean"], "description": "Действие"},
                "manager": {"type": "string", "enum": ["auto", "apt", "flatpak"], "description": "Пакетный менеджер (по умолчанию auto)"},
                "package": {"type": "string", "description": "Имя пакета/приложения"},
                "packages": {"type": "array", "items": {"type": "string"}, "description": "Несколько пакетов"},
                "query": {"type": "string", "description": "Поисковый запрос для search/list"},
                "limit": {"type": "integer", "description": "Ограничение числа результатов"},
                "scope": {"type": "string", "enum": ["user", "system", "all"], "description": "Область установки flatpak (по умолчанию user)"},
                "remote": {"type": "string", "description": "Flatpak-репозиторий (например flathub)"},
                "purge": {"type": "boolean", "description": "Удалить пакет apt вместе с конфигами"},
                "full_upgrade": {"type": "boolean", "description": "apt dist-upgrade вместо upgrade"},
                "delete_data": {"type": "boolean", "description": "Удалить данные flatpak-приложения"},
                "autoremove": {"type": "boolean", "description": "Удалить ненужные зависимости apt при clean"},
            },
            ["action"],
        ),
        f(
            "printer",
            "Принтер и сканер: action=printers (список принтеров и принтер по умолчанию), print "
            "(печать файла: file/path или files, printer, copies, sides=one-sided/two-sided-long-edge/"
            "two-sided-short-edge, media, number_up, title), jobs (очередь печати), cancel (отменить "
            "задание: job/id, printer или all=true), scanners (список сканеров SANE), scan "
            "(сканировать: device, resolution=300, format=png/jpeg/tiff/pdf/pnm, mode, source, "
            "pages, path). Сканы сохраняются в workspace/scans/ (или path). Если принтер/сканер "
            "не найден, инструмент вернёт понятную ошибку.",
            {
                "action": {"type": "string", "enum": ["printers", "print", "jobs", "cancel", "scanners", "scan"], "description": "Действие"},
                "file": {"type": "string", "description": "Файл для печати"},
                "files": {"type": "array", "items": {"type": "string"}, "description": "Несколько файлов для печати"},
                "path": {"type": "string", "description": "Путь для сохранения скана"},
                "printer": {"type": "string", "description": "Имя принтера"},
                "copies": {"type": "integer", "description": "Количество копий (1–99)"},
                "sides": {"type": "string", "enum": ["one-sided", "two-sided-long-edge", "two-sided-short-edge"], "description": "Односторонняя/двусторонняя печать"},
                "media": {"type": "string", "description": "Формат бумаги (A4, A3, Letter и т.п.)"},
                "number_up": {"type": "integer", "enum": [1, 2, 4, 6, 9, 16], "description": "Страниц на листе"},
                "title": {"type": "string", "description": "Название задания печати"},
                "job": {"type": "string", "description": "ID задания для отмены"},
                "all": {"type": "boolean", "description": "Отменить все задания"},
                "device": {"type": "string", "description": "Имя сканера SANE (по умолчанию единственный найденный)"},
                "resolution": {"type": "integer", "description": "Разрешение сканирования, dpi (по умолчанию 300)"},
                "format": {"type": "string", "enum": ["png", "jpeg", "tiff", "pdf", "pnm"], "description": "Формат скана"},
                "mode": {"type": "string", "description": "Режим сканирования (Color/Gray/Lineart)"},
                "source": {"type": "string", "description": "Источник (Flatbed/ADF)"},
                "pages": {"type": "integer", "description": "Сколько страниц сканировать (по умолчанию 1)"},
            },
            ["action"],
        ),
    ]


SCHEMAS = get_schemas()


def action_label(name: str, args: dict) -> str:
    args = args if isinstance(args, dict) else {}
    a = str(args.get("action") or "").strip().lower()
    if name == "power":
        labels = {
            "poweroff": "выключаю компьютер", "reboot": "перезагружаю компьютер",
            "suspend": "перевожу компьютер в сон", "hibernate": "перевожу компьютер в гибернацию",
            "lock": "блокирую экран", "logout": "выхожу из сеанса",
            "cancel_shutdown": "отменяю запланированное выключение", "status": "смотрю состояние питания",
        }
        return labels.get(a, "управляю питанием компьютера")
    if name == "media":
        labels = {
            "volume_get": "смотрю громкость", "volume_set": "меняю громкость",
            "volume_up": "делаю громче", "volume_down": "делаю тише",
            "mute": "выключаю звук", "unmute": "включаю звук", "mute_toggle": "переключаю звук",
            "brightness_get": "смотрю яркость", "brightness_set": "меняю яркость",
            "brightness_up": "делаю ярче", "brightness_down": "делаю темнее",
            "play": "включаю воспроизведение", "pause": "ставлю на паузу",
            "play_pause": "переключаю воспроизведение", "next": "включаю следующий трек",
            "previous": "включаю предыдущий трек", "stop": "останавливаю воспроизведение",
            "player_status": "смотрю, что играет", "players": "смотрю медиаплееры",
        }
        return labels.get(a, "управляю медиа")
    if name == "apps":
        if a in ("launch", "open", "run", "start"):
            app = str(args.get("app") or args.get("name") or args.get("query") or "?").strip()
            return f"запускаю приложение {app}"
        if a in ("kill_app", "kill", "stop", "terminate"):
            q = str(args.get("query") or args.get("name") or args.get("app") or args.get("pid") or "?").strip()
            return f"закрываю приложение {q}"
        if a in ("windows_list", "windows", "list_windows"):
            return "смотрю открытые окна"
        if a.startswith("window_"):
            q = str(args.get("query") or args.get("title") or args.get("app") or args.get("app_id") or "").strip()
            act = a.replace("window_", "")
            names = {"activate": "переключаюсь на окно", "minimize": "сворачиваю окно",
                     "maximize": "разворачиваю окно", "restore": "восстанавливаю окно",
                     "close": "закрываю окно", "next": "переключаю окно"}
            return names.get(act, "управляю окном") + (f" {q}" if q else "")
        return "смотрю приложения"
    if name == "recording":
        kind = str(args.get("kind") or "").strip().lower()
        if a.startswith("start") or a in ("record",):
            if "screen" in a or kind == "screen":
                return "записываю экран"
            if "voice" in a or kind == "voice":
                return "записываю на диктофон"
            return "записываю звук"
        if a in ("stop", "stop_screen", "stop_audio", "stop_voice"):
            return "останавливаю запись"
        if a in ("cancel", "discard"):
            return "отменяю запись"
        return "смотрю активные записи"
    if name == "system":
        if a in ("processes", "process", "top", "ps"):
            return "смотрю процессы"
        if a.startswith("kill"):
            return "завершаю процесс"
        return "проверяю состояние компьютера"
    if name == "packages":
        verb = {
            "search": "ищу пакет", "list": "смотрю установленные пакеты",
            "install": "устанавливаю пакет", "remove": "удаляю пакет",
            "refresh": "обновляю список пакетов", "upgrade": "обновляю пакеты",
            "check_updates": "проверяю обновления", "clean": "очищаю кэш пакетов",
        }.get(a, "работаю с пакетами")
        pkg = args.get("package")
        if not pkg and isinstance(args.get("packages"), list) and args.get("packages"):
            pkg = ", ".join(str(x) for x in args["packages"][:3])
        if not pkg:
            pkg = args.get("query") or ""
        return verb + (f" {pkg}" if pkg else "")
    if name == "printer":
        verb = {
            "printers": "смотрю принтеры", "print": "отправляю документ на печать",
            "jobs": "смотрю очередь печати", "cancel": "отменяю задание печати",
            "scanners": "смотрю сканеры", "scan": "сканирую документ",
        }.get(a, "работаю с принтером")
        if a == "print":
            f = args.get("file") or args.get("path") or ""
            if f:
                verb += f" {f}"
        return verb
    return f"инструмент {name}"


_EXECUTORS = {
    "power": _tool_power,
    "media": _tool_media,
    "apps": _tool_apps,
    "recording": _tool_recording,
    "system": _tool_system,
    "packages": _tool_packages,
    "printer": _tool_printer,
}


def execute_tool(name: str, args: dict | None = None) -> dict:
    args = args if isinstance(args, dict) else {}
    fn = _EXECUTORS.get(name)
    if fn is None:
        return {"ok": False, "error": f"неизвестный системный инструмент: {name}"}
    try:
        res = fn(args)
        return res if isinstance(res, dict) else {"ok": True, "result": res}
    except SystemToolError as e:
        return {"ok": False, "error": str(e)}
    except Exception as e:
        return {"ok": False, "error": f"ошибка инструмента {name}: {e}"}

