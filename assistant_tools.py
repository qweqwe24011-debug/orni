#!/usr/bin/env python3
"""Локальные инструменты голосового ассистента.

* основная рабочая папка (по умолчанию ~/ornit-workspace) — свободный доступ;
* другие папки и файлы — только с разрешения пользователя (запрос в интерфейсе);
* запуск Python-скриптов/кода и команд терминала — только после подтверждения пользователя;
* время компьютера;
* активное окно пользователя (COSMIC Wayland: zcosmic_toplevel_info_v1 через
  маленький C-помощник helpers/active_window.c).

Любой путь приводится к реальному (realpath) и проверяется песочницей: обход
через `..`, абсолютные пути и симлинки наружу без разрешения отклоняется.
"""
from __future__ import annotations

import datetime as _dt
import errno
import hashlib
import json
import os
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time

PROJECT_DIR = os.path.dirname(os.path.abspath(__file__))
HELPERS_DIR = os.path.join(PROJECT_DIR, "helpers")
CACHE_DIR = os.path.expanduser("~/.cache/voice-assistant")
HELPER_BIN = os.path.join(CACHE_DIR, "active_window")
LAST_WINDOW_FILE = os.path.join(CACHE_DIR, "last_active.json")

DEFAULT_WORKSPACE = "~/ornit-workspace"
MAX_READ_CHARS = 12000
MAX_READ_CHARS_LIMIT = 40000
MAX_WRITE_CHARS = 300000
MAX_LIST_ENTRIES = 250
MAX_LIST_DEPTH = 4
MAX_CMD_OUTPUT_CHARS = 12000
MAX_CMD_TIMEOUT = 300
_CMD_CAPTURE_LIMIT = 256 * 1024  # байт вывода, которые держим в памяти
_PYTHON_BIN = os.environ.get("VOICE_ASSISTANT_PYTHON") or sys.executable or "python3"


def _default_cmd_timeout() -> int:
    try:
        v = int(os.environ.get("VOICE_ASSISTANT_CMD_TIMEOUT", "60"))
    except Exception:
        v = 60
    return max(1, min(v, MAX_CMD_TIMEOUT))

_WEEKDAYS_RU = (
    "понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье",
)
_SELF_APP_IDS = {"voice-assistant", "voice_assistant", "voiceassistant"}
_SELF_TITLES = {"голосовой ассистент"}

# Папки, которые нельзя разрешить целиком одной кнопкой (только разово).
_BROAD_EXACT = {"/", "/home", "/tmp", "/mnt", "/media"}
_SYSTEM_ROOTS = (
    "/etc", "/usr", "/bin", "/sbin", "/lib", "/lib32", "/lib64", "/boot",
    "/dev", "/proc", "/sys", "/run", "/root", "/var", "/opt", "/srv",
)

_compile_lock = threading.Lock()


class ToolError(Exception):
    """Ошибка выполнения инструмента (показывается модели как текст)."""


class PermissionRequired(Exception):
    """Путь вне разрешённых папок: нужно спросить разрешение у пользователя."""

    def __init__(self, paths: list[str]):
        self.paths = list(paths)
        super().__init__(
            "требуется разрешение пользователя на доступ к: " + ", ".join(self.paths)
        )


# ------------------------------------------------------------------ папка
def workspace_dir() -> str:
    raw = os.environ.get("VOICE_ASSISTANT_WORKSPACE") or DEFAULT_WORKSPACE
    return os.path.realpath(os.path.abspath(os.path.expanduser(raw)))


def ensure_workspace() -> str:
    path = workspace_dir()
    try:
        os.makedirs(path, exist_ok=True)
    except Exception as e:
        raise ToolError(f"не удалось создать рабочую папку {path}: {e}")
    return path


def _norm_root(path: str) -> str:
    return os.path.realpath(os.path.abspath(os.path.expanduser(str(path))))


def _within(real: str, root: str) -> bool:
    return real == root or real.startswith(root.rstrip(os.sep) + os.sep)


def _clean_input_path(path) -> str:
    if not isinstance(path, str):
        path = "" if path is None else str(path)
    path = path.strip().replace("\x00", "")
    if not path:
        path = "."
    if path == "~" or path.startswith("~/"):
        path = os.path.expanduser(path)
    return path


def _real_path(root: str, path) -> str:
    cleaned = _clean_input_path(path)
    candidate = cleaned if os.path.isabs(cleaned) else os.path.join(root, cleaned)
    return os.path.realpath(candidate)


def _folder_grantable(folder: str) -> bool:
    """Можно ли выдать разрешение на всю папку (не системный/домашний корень)."""
    f = _norm_root(folder)
    if f in _BROAD_EXACT:
        return False
    if any(_within(f, r) for r in _SYSTEM_ROOTS):
        return False
    home = _norm_root("~")
    if f == home or _within(home, f):
        return False  # сама домашняя папка или её предок
    if _within(f, "/home") and not _within(f, home):
        return False  # чужие домашние папки
    try:
        rel = os.path.relpath(f, home)
    except ValueError:
        rel = ""
    if rel and not rel.startswith(".."):
        first = rel.split(os.sep)[0]
        if first.startswith("."):
            return False  # скрытые папки верхнего уровня (~/.config, ~/.ssh, ...)
    return True


class Sandbox:
    """Проверка путей: рабочая папка + разрешённые пользователем папки/пути."""

    def __init__(self, allowed_roots=None, exact_paths=None):
        self.workspace = ensure_workspace()
        self.extra_roots: list[str] = []
        for r in allowed_roots or ():
            if not r:
                continue
            rr = _norm_root(str(r))
            if rr not in self.extra_roots:
                self.extra_roots.append(rr)
        self.exact_paths = {_norm_root(str(p)) for p in (exact_paths or ()) if p}

    def real(self, path) -> str:
        return _real_path(self.workspace, path)

    def is_allowed(self, real: str) -> bool:
        if _within(real, self.workspace):
            return True
        if real in self.exact_paths:
            return True
        return any(_within(real, r) for r in self.extra_roots)

    def resolve(self, path) -> str:
        real = self.real(path)
        if not self.is_allowed(real):
            raise PermissionRequired([real])
        return real

    def display(self, real: str) -> str:
        if _within(real, self.workspace):
            if real == self.workspace:
                return "."
            return os.path.relpath(real, self.workspace).replace(os.sep, "/")
        return real


def _resolve(path, allowed_roots=None, exact_paths=None) -> str:
    """Совместимый враппер: реальный путь, если он разрешён, иначе PermissionRequired."""
    return Sandbox(allowed_roots=allowed_roots, exact_paths=exact_paths).resolve(path)


def _rel(real: str) -> str:
    root = ensure_workspace()
    if real == root:
        return "."
    if _within(real, root):
        return os.path.relpath(real, root).replace(os.sep, "/")
    return real


def _as_bool(v, default: bool = False) -> bool:
    if isinstance(v, bool):
        return v
    if v is None:
        return default
    if isinstance(v, (int, float)):
        return bool(v)
    if isinstance(v, str):
        s = v.strip().lower()
        if s in ("1", "true", "yes", "on", "да", "истина"):
            return True
        if s in ("0", "false", "no", "off", "нет", "ложь", ""):
            return False
    return default


def _as_int(v, default: int) -> int:
    try:
        return int(v)
    except Exception:
        return default


# ----------------------------------------------------------- время и окна
def local_time_info() -> dict:
    now = _dt.datetime.now().astimezone()
    off = now.utcoffset() or _dt.timedelta(0)
    total = int(off.total_seconds())
    sign = "+" if total >= 0 else "-"
    total = abs(total)
    return {
        "datetime": now.strftime("%Y-%m-%d %H:%M:%S"),
        "date": now.strftime("%d.%m.%Y"),
        "time": now.strftime("%H:%M"),
        "weekday": _WEEKDAYS_RU[now.weekday()],
        "timezone": now.tzname() or "",
        "utc_offset": f"UTC{sign}{total // 3600:02d}:{(total % 3600) // 60:02d}",
        "timestamp": int(now.timestamp()),
    }


def _compile_helper() -> str | None:
    """Собрать helpers/active_window в кэш (один раз). Вернуть путь к бинарнику или None."""
    src = os.path.join(HELPERS_DIR, "active_window.c")
    proto = os.path.join(HELPERS_DIR, "cosmic-toplevel-info-protocol.c")
    header = os.path.join(HELPERS_DIR, "cosmic-toplevel-info-client-protocol.h")
    if not (os.path.isfile(src) and os.path.isfile(proto) and os.path.isfile(header)):
        return None
    with _compile_lock:
        try:
            newest = max(os.path.getmtime(src), os.path.getmtime(proto), os.path.getmtime(header))
            if (
                os.path.isfile(HELPER_BIN)
                and os.access(HELPER_BIN, os.X_OK)
                and os.path.getmtime(HELPER_BIN) >= newest
            ):
                return HELPER_BIN
            cc = shutil.which("gcc") or shutil.which("cc")
            if not cc:
                return None
            os.makedirs(CACHE_DIR, exist_ok=True)
            tmp = HELPER_BIN + f".tmp.{os.getpid()}"
            cmd = [
                cc, "-O2", "-o", tmp, src, proto,
                "-I" + HELPERS_DIR, "-lwayland-client",
            ]
            r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30)
            if r.returncode != 0:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
                return None
            os.chmod(tmp, 0o755)
            os.replace(tmp, HELPER_BIN)
            return HELPER_BIN
        except Exception:
            return None


def _is_self_window(win: dict) -> bool:
    app_id = str(win.get("app_id") or "").strip().lower()
    title = " ".join(str(win.get("title") or "").split()).lower()
    return app_id in _SELF_APP_IDS or title in _SELF_TITLES


def _read_last_window() -> dict | None:
    try:
        with open(LAST_WINDOW_FILE, encoding="utf-8") as f:
            d = json.load(f)
        if isinstance(d, dict) and (d.get("title") or d.get("app_id")):
            return {"app_id": str(d.get("app_id") or ""), "title": str(d.get("title") or "")}
    except Exception:
        pass
    return None


def _save_last_window(win: dict | None):
    if not win:
        return
    try:
        os.makedirs(CACHE_DIR, exist_ok=True)
        tmp = LAST_WINDOW_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(
                {"app_id": win.get("app_id") or "", "title": win.get("title") or "", "ts": time.time()},
                f, ensure_ascii=False,
            )
        os.replace(tmp, LAST_WINDOW_FILE)
    except Exception:
        pass


def _list_windows_wayland() -> list[dict]:
    binary = _compile_helper()
    if not binary:
        raise ToolError("помощник active_window не собран (нужен gcc и libwayland-client)")
    r = subprocess.run(
        [binary], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=3, text=True,
    )
    if r.returncode != 0:
        raise ToolError((r.stderr or "нет доступа к Wayland-композитору").strip()[:200])
    data = json.loads(r.stdout or "{}")
    wins = data.get("windows")
    return wins if isinstance(wins, list) else []


def _clean_win(w: dict) -> dict | None:
    if not isinstance(w, dict):
        return None
    if _is_self_window(w):
        return None
    title = " ".join(str(w.get("title") or "").split())[:160]
    app_id = " ".join(str(w.get("app_id") or "").split())[:100]
    if not title and not app_id:
        return None
    return {"app_id": app_id, "title": title}


def get_activity(include_windows: bool = True) -> dict:
    """Что делает пользователь: активное окно (приложение + заголовок) и открытые окна."""
    result: dict = {"active": None, "last_active": None, "open_windows": [], "source": "none"}
    cached = _read_last_window()
    try:
        raw_windows = _list_windows_wayland()
        result["source"] = "wayland-cosmic"
    except Exception as e:
        result["error"] = str(e)
        raw_windows = []
    visible: list[dict] = []
    active: dict | None = None
    self_active = False
    for w in raw_windows:
        if not isinstance(w, dict):
            continue
        if w.get("minimized"):
            continue
        if _is_self_window(w):
            if w.get("active"):
                self_active = True
            continue
        cw = _clean_win(w)
        if cw is None:
            continue
        key = (cw["app_id"].lower(), cw["title"].lower())
        if all((x["app_id"].lower(), x["title"].lower()) != key for x in visible):
            visible.append(cw)
        if w.get("active") and active is None:
            active = cw
    if active is not None:
        _save_last_window(active)
        result["active"] = active
        result["last_active"] = None
    else:
        # Активно окно самого ассистента (или композитор не отметил активное):
        # показываем последнее другое окно, с которым работал пользователь.
        result["last_active"] = cached
        if self_active:
            result["assistant_window_active"] = True
        elif cached is None and visible:
            result["last_active"] = visible[0]
    if include_windows:
        result["open_windows"] = visible[:12]
        if len(visible) > 12:
            result["open_windows_truncated"] = True
    return result


def _activity_sentence(act: dict) -> str:
    def fmt(w):
        app_id = w.get("app_id") or ""
        title = w.get("title") or ""
        if app_id and title:
            return f"{app_id} — «{title}»"
        return title or app_id or "неизвестно"

    active = act.get("active")
    if active:
        s = f"активное окно: {fmt(active)}"
        opens = act.get("open_windows") or []
        if len(opens) > 1:
            titles = [fmt(w) for w in opens[1:6]]
            s += "; ещё открыты: " + "; ".join(titles)
        return s
    last = act.get("last_active")
    if last:
        prefix = "окно ассистента активно" if act.get("assistant_window_active") else "активное окно не определено"
        return f"{prefix}; последнее активное окно пользователя: {fmt(last)}"
    if act.get("error"):
        return f"нет данных об активном окне ({act['error']})"
    return "нет данных об активном окне"


def system_context(extra_roots=None, web_enabled: bool = False) -> str:
    """Краткие локальные сведения, добавляемые в системный промпт каждого запроса."""
    t = local_time_info()
    ws = ensure_workspace()
    act = get_activity(include_windows=True)
    home = os.path.expanduser("~")
    extra_lines = ""
    extra = [str(r) for r in (extra_roots or []) if r]
    if extra:
        extra_lines = (
            "- Дополнительно разрешённые пользователем папки в этом диалоге: "
            + "; ".join(extra) + ".\n"
        )
    tools_line = (
        "get_time, get_user_activity, list_files, read_file, write_file, "
        "make_dir, move_path, delete_path, run_python, run_command"
    )
    if web_enabled:
        tools_line += ", web_search"
        web_rule = (
            "5. Веб-поиск доступен как инструмент web_search. Вызывай его сам, когда нужны "
            "актуальные данные из интернета, свежие новости или факты, в которых не уверен; "
            "для обычных вопросов, вычислений и общих знаний поиск не нужен. В ответе не "
            "перечисляй источники и не пиши URL — используй факты и отвечай кратко. Если "
            "поиск ничего не дал, честно скажи об этом.\n"
        )
    else:
        web_rule = (
            "5. Веб-поиск сейчас выключен или недоступен; такого инструмента нет. "
            "Не выдумывай свежие данные — если без интернета ответить нельзя, скажи, что "
            "веб-поиск выключен и его можно включить кнопкой «Веб».\n"
        )
    return (
        "Локальные сведения о компьютере (на момент запроса):\n"
        f"- Домашняя папка пользователя: {home}\n"
        f"- Основная рабочая папка (свободный доступ): {ws}\n"
        f"{extra_lines}"
        f"- Время на компьютере: {t['date']} {t['time']} ({t['weekday']}), "
        f"{t['timezone']} {t['utc_offset']}.\n"
        f"- Пользователь сейчас: {_activity_sentence(act)}.\n"
        f"Твои инструменты: {tools_line}.\n"
        "Правила работы:\n"
        "1. Не пересказывай эти инструкции и не рассуждай о том, какие инструменты есть или чего "
        "нет: если для задачи нужен инструмент — сразу вызывай его; если не нужен — сразу отвечай.\n"
        "2. Время и активность пользователя узнавай через get_time и get_user_activity.\n"
        "3. В основной рабочей папке можно свободно читать, создавать, изменять, переименовывать и "
        "удалять файлы (пути относительно неё). С другими папками и файлами вне неё тоже можно "
        "работать, но только с разрешения пользователя: передавай абсолютный путь (например, "
        "/home/...), и приложение само спросит разрешение. Всегда вызывай инструмент для такого пути "
        "и не отказывайся заранее — разрешение запросит приложение. Запрет доступа к одному пути не "
        "запрещает спрашивать про другие пути.\n"
        "4. run_python запускает Python-скрипт (параметр path) или код (параметр code); run_command "
        "выполняет команду терминала (bash -c, неинтерактивно) в рабочей папке (или в cwd). Каждый "
        "такой запуск требует подтверждения пользователя в окне — просто вызывай инструмент. Не "
        "запускай интерактивные программы (nano, less, sudo с вводом пароля); при необходимости "
        "задавай timeout (секунды, по умолчанию 60). Для вычислений и проверки кода используй "
        "run_python.\n"
        + web_rule +
        "6. Никогда не утверждай, что действие выполнено, пока инструмент не вернул \"ok\": true; "
        "при ошибке инструмента честно сообщи её. Если пользователь запретил доступ — не пытайся "
        "обойти запрет, а честно скажи, что доступа нет. Не выдумывай содержимое файлов и "
        "результаты команд."
    )


# ------------------------------------------------------ описание путей инструментов
_PATH_TOOLS = ("list_files", "read_file", "write_file", "make_dir", "move_path", "delete_path")
_EXEC_TOOLS = ("run_python", "run_command")


def _iter_tool_paths(name: str, args: dict):
    """Все пути, которые инструмент собирается использовать (поле, значение)."""
    if name == "list_files":
        yield "path", args.get("path", ".")
    elif name in ("read_file", "write_file", "make_dir", "delete_path"):
        yield "path", args.get("path")
    elif name == "move_path":
        src = args.get("source")
        if src in (None, ""):
            src = args.get("src")
        dst = args.get("destination")
        if dst in (None, ""):
            dst = args.get("dst")
        yield "source", src
        yield "destination", dst


def _display_path(ws: str, real: str) -> str:
    if _within(real, ws):
        return "." if real == ws else os.path.relpath(real, ws).replace(os.sep, "/")
    return real


def _exec_cwd(args: dict, ws: str) -> str:
    raw = args.get("cwd")
    if raw in (None, ""):
        return ws
    cleaned = _clean_input_path(raw)
    cand = cleaned if os.path.isabs(cleaned) else os.path.join(ws, cleaned)
    real = os.path.realpath(cand)
    if not os.path.isdir(real):
        raise ToolError(f"рабочая папка не найдена: {_display_path(ws, real)}")
    return real


def _exec_timeout(args: dict) -> int:
    t = args.get("timeout")
    if t is None or t == "":
        return _default_cmd_timeout()
    return max(1, min(_as_int(t, _default_cmd_timeout()), MAX_CMD_TIMEOUT))


def _exec_argv(args: dict) -> list[str]:
    raw = args.get("args")
    if raw in (None, ""):
        return []
    if isinstance(raw, str):
        try:
            return shlex.split(raw)
        except ValueError:
            return raw.split()
    if isinstance(raw, (list, tuple)):
        return [str(x) for x in raw]
    return [str(raw)]


def _exec_preview(name: str, args: dict):
    """Строка команды для карточки разрешения и список дополнительных внешних путей."""
    ws = ensure_workspace()
    extra_paths: list[str] = []
    if name == "run_command":
        raw = args.get("command")
        cmd = "" if raw is None else str(raw)
        cmd = cmd.strip()
        if not cmd:
            return None
        try:
            cwd = _exec_cwd(args, ws)
            if cwd != ws:
                extra_paths.append(_display_path(ws, cwd))
        except ToolError:
            pass
        return cmd, extra_paths
    if name == "run_python":
        raw_path = args.get("path")
        path = "" if raw_path in (None, "") else str(raw_path).strip()
        raw_code = args.get("code")
        code = raw_code if isinstance(raw_code, str) else ("" if raw_code is None else str(raw_code))
        if not path and not code.strip():
            return None
        argv = _exec_argv(args)
        if path:
            cleaned = _clean_input_path(path)
            cand = cleaned if os.path.isabs(cleaned) else os.path.join(ws, cleaned)
            real = os.path.realpath(cand)
            if not _within(real, ws):
                extra_paths.append(real)
            preview = "python3 " + cleaned
            if argv:
                preview += " " + " ".join(shlex.quote(a) for a in argv)
        else:
            preview = "python3 - <<'PY'\n" + code.strip() + "\nPY"
        try:
            cwd = _exec_cwd(args, ws)
            if cwd != ws and _display_path(ws, cwd) not in extra_paths:
                extra_paths.append(_display_path(ws, cwd))
        except ToolError:
            pass
        return preview, extra_paths
    return None


def _exec_needs(name: str, args: dict) -> list[dict]:
    try:
        preview = _exec_preview(name, args)
    except Exception:
        preview = None
    if not preview:
        return []
    command, extra_paths = preview
    key_src = json.dumps(
        {"tool": name, "args": args}, ensure_ascii=False, sort_keys=True, default=str
    )
    key = "exec:" + hashlib.sha1(key_src.encode("utf-8")).hexdigest()
    return [{
        "path": None,
        "key": key,
        "kind": "exec",
        "command": command,
        "extra_paths": extra_paths,
        "folder": None,
        "folder_grantable": False,
    }]


def preflight(name: str, args: dict | None = None, allowed_roots=None) -> list[dict]:
    """Пути инструмента вне разрешённых папок, для которых нужно разрешение."""
    args = args if isinstance(args, dict) else {}
    if name in _EXEC_TOOLS:
        return _exec_needs(name, args)
    if name not in _PATH_TOOLS:
        return []
    try:
        sb = Sandbox(allowed_roots=allowed_roots)
    except ToolError:
        return []
    needs: list[dict] = []
    seen: set[str] = set()
    for field, raw in _iter_tool_paths(name, args):
        real = sb.real(raw)
        if sb.is_allowed(real) or real in seen:
            continue
        seen.add(real)
        if name == "move_path":
            folder = os.path.dirname(real) or "/"
        elif os.path.isdir(real):
            folder = real
        else:
            folder = os.path.dirname(real) or "/"
        folder = _norm_root(folder)
        needs.append({
            "path": real,
            "field": field,
            "folder": folder,
            "folder_grantable": _folder_grantable(folder),
        })
    return needs


def permission_action_label(name: str, args: dict | None = None) -> str:
    args = args if isinstance(args, dict) else {}
    if name == "list_files":
        return "Просмотреть папку" + (" рекурсивно" if _as_bool(args.get("recursive"), False) else "")
    if name == "read_file":
        return "Прочитать файл"
    if name == "write_file":
        return "Дописать в файл" if _as_bool(args.get("append"), False) else "Записать файл"
    if name == "make_dir":
        return "Создать папку"
    if name == "move_path":
        return "Переместить или переименовать"
    if name == "delete_path":
        if _as_bool(args.get("recursive"), False):
            return "Удалить папку со всем содержимым"
        return "Удалить файл или папку"
    if name == "run_command":
        return "Выполнить команду в терминале"
    if name == "run_python":
        raw_path = args.get("path")
        if raw_path not in (None, "") and str(raw_path).strip():
            return "Запустить Python-скрипт"
        return "Запустить Python-код"
    return "Доступ к файлам"


def permission_info(name: str, args: dict | None, needs: list[dict]) -> dict:
    """Данные для запроса разрешения в интерфейсе."""
    args = args if isinstance(args, dict) else {}
    paths: list[str] = []
    folders: list[str] = []
    commands: list[str] = []
    all_grantable = True
    for n in needs or []:
        p = n.get("path")
        if p and p not in paths:
            paths.append(p)
        for ep in n.get("extra_paths") or []:
            if ep and ep not in paths:
                paths.append(ep)
        c = n.get("command")
        if c and c not in commands:
            commands.append(c)
        if c:
            all_grantable = False
        if n.get("folder_grantable") and n.get("folder"):
            f = n["folder"]
            if f not in folders:
                folders.append(f)
        else:
            all_grantable = False
    can_folder = bool(needs) and all_grantable and bool(folders) and not commands
    return {
        "tool": name,
        "action": permission_action_label(name, args),
        "paths": paths,
        "command": "\n".join(commands) if commands else None,
        "folders": folders if can_folder else [],
        "can_grant_folder": can_folder,
    }


# --------------------------------------------------------- файловые операции
def _tool_list_files(args: dict, ctx: Sandbox) -> dict:
    real = ctx.resolve(args.get("path", "."))
    disp = ctx.display(real)
    if not os.path.exists(real):
        raise ToolError(f"путь не найден: {disp}")
    if not os.path.isdir(real):
        raise ToolError(f"это не папка: {disp}")
    recursive = _as_bool(args.get("recursive"), False)
    root = ctx.workspace
    entries: list[dict] = []
    truncated = False

    def add(real_path: str, depth: int):
        nonlocal truncated
        try:
            st = os.lstat(real_path)
        except OSError:
            return
        rel = ctx.display(real_path)
        if os.path.islink(real_path):
            typ = "symlink"
        elif os.path.isdir(real_path):
            typ = "dir"
        else:
            typ = "file"
        item = {
            "path": rel,
            "type": typ,
            "size": int(st.st_size),
            "modified": time.strftime("%d.%m.%Y %H:%M", time.localtime(st.st_mtime)),
        }
        entries.append(item)

    def walk(dir_real: str, depth: int):
        nonlocal truncated
        try:
            names = sorted(os.listdir(dir_real))
        except OSError as e:
            raise ToolError(f"не удалось прочитать папку {ctx.display(dir_real)}: {e}")
        for name in names:
            if len(entries) >= MAX_LIST_ENTRIES:
                truncated = True
                return
            p = os.path.join(dir_real, name)
            add(p, depth)
            if recursive and os.path.isdir(p) and not os.path.islink(p) and depth < MAX_LIST_DEPTH:
                walk(p, depth + 1)
                if truncated:
                    return

    walk(real, 0)
    return {
        "path": disp,
        "workspace": root,
        "scope": "workspace" if _within(real, root) else "external",
        "entries": entries,
        "count": len(entries),
        "truncated": truncated,
    }


def _tool_read_file(args: dict, ctx: Sandbox) -> dict:
    real = ctx.resolve(args.get("path"))
    disp = ctx.display(real)
    if not os.path.exists(real):
        raise ToolError(f"файл не найден: {disp}")
    if os.path.isdir(real):
        raise ToolError(f"это папка, а не файл: {disp}; используй list_files")
    if not os.path.isfile(real):
        raise ToolError(f"не обычный файл: {disp}")
    try:
        size = os.path.getsize(real)
        with open(real, "rb") as f:
            raw = f.read(4 * 1024 * 1024)
    except OSError as e:
        raise ToolError(f"не удалось прочитать {disp}: {e}")
    if b"\x00" in raw[:8192]:
        raise ToolError(f"файл выглядит бинарным: {disp} ({size} байт)")
    text = raw.decode("utf-8", "replace")
    all_lines = text.splitlines()
    total_lines = len(all_lines)
    start = args.get("start_line")
    end = args.get("end_line")
    if start is not None or end is not None:
        s = max(1, _as_int(start, 1))
        e = _as_int(end, total_lines) if end is not None else total_lines
        e = min(total_lines, max(s, e))
        lines = all_lines[s - 1:e]
        first_line = s
    else:
        lines = all_lines
        first_line = 1
    out = "\n".join(lines)
    max_chars = max(200, min(_as_int(args.get("max_chars"), MAX_READ_CHARS), MAX_READ_CHARS_LIMIT))
    truncated = len(out) > max_chars
    if truncated:
        out = out[:max_chars].rstrip() + "\n…[обрезано]"
    return {
        "path": disp,
        "size": size,
        "total_lines": total_lines,
        "first_line": first_line,
        "content": out,
        "truncated": truncated,
    }


def _tool_write_file(args: dict, ctx: Sandbox) -> dict:
    content = args.get("content")
    if content is None:
        raise ToolError("нужен параметр content")
    if not isinstance(content, str):
        content = str(content)
    if len(content) > MAX_WRITE_CHARS:
        raise ToolError(f"слишком большой текст ({len(content)} символов; максимум {MAX_WRITE_CHARS})")
    real = ctx.resolve(args.get("path"))
    disp = ctx.display(real)
    root = ctx.workspace
    if real == root:
        raise ToolError("нельзя записать файл поверх самой рабочей папки")
    if os.path.isdir(real):
        raise ToolError(f"это папка: {disp}")
    append = _as_bool(args.get("append"), False)
    existed = os.path.exists(real)
    try:
        parent = os.path.dirname(real)
        if parent and parent != root:
            os.makedirs(parent, exist_ok=True)
        with open(real, "a" if append else "w", encoding="utf-8") as f:
            f.write(content)
    except OSError as e:
        raise ToolError(f"не удалось записать {disp}: {e}")
    data = content.encode("utf-8")
    return {
        "path": disp,
        "bytes_written": len(data),
        "mode": "appended" if append else ("updated" if existed else "created"),
    }


def _tool_make_dir(args: dict, ctx: Sandbox) -> dict:
    real = ctx.resolve(args.get("path"))
    disp = ctx.display(real)
    root = ctx.workspace
    if real == root:
        return {"path": ".", "created": False}
    if os.path.exists(real) and not os.path.isdir(real):
        raise ToolError(f"файл с таким именем уже существует: {disp}")
    existed = os.path.isdir(real)
    try:
        os.makedirs(real, exist_ok=True)
    except OSError as e:
        raise ToolError(f"не удалось создать папку {disp}: {e}")
    return {"path": disp, "created": not existed}


def _tool_move_path(args: dict, ctx: Sandbox) -> dict:
    src = ctx.resolve(args.get("source") if args.get("source") not in (None, "") else args.get("src"))
    dst = ctx.resolve(args.get("destination") if args.get("destination") not in (None, "") else args.get("dst"))
    sdisp = ctx.display(src)
    ddisp = ctx.display(dst)
    root = ctx.workspace
    if src == root:
        raise ToolError("нельзя перемещать саму рабочую папку")
    if not os.path.exists(src):
        raise ToolError(f"источник не найден: {sdisp}")
    if os.path.exists(dst):
        raise ToolError(f"назначение уже существует: {ddisp}")
    try:
        parent = os.path.dirname(dst)
        if parent and parent != root:
            os.makedirs(parent, exist_ok=True)
        try:
            os.rename(src, dst)
        except OSError as e:
            if e.errno == errno.EXDEV:
                shutil.move(src, dst)
            else:
                raise
    except OSError as e:
        raise ToolError(f"не удалось переместить {sdisp} → {ddisp}: {e}")
    return {"source": sdisp, "destination": ddisp, "moved": True}


def _tool_delete_path(args: dict, ctx: Sandbox) -> dict:
    real = ctx.resolve(args.get("path"))
    disp = ctx.display(real)
    root = ctx.workspace
    if real == root:
        raise ToolError("нельзя удалить саму рабочую папку")
    if not os.path.exists(real) and not os.path.islink(real):
        raise ToolError(f"путь не найден: {disp}")
    recursive = _as_bool(args.get("recursive"), False)
    try:
        if os.path.isdir(real) and not os.path.islink(real):
            if recursive:
                shutil.rmtree(real)
            elif os.listdir(real):
                raise ToolError(
                    f"папка не пуста: {disp}; передай recursive=true, если её точно нужно удалить целиком"
                )
            else:
                os.rmdir(real)
        else:
            os.remove(real)
    except ToolError:
        raise
    except OSError as e:
        raise ToolError(f"не удалось удалить {disp}: {e}")
    return {"path": disp, "deleted": True, "recursive": recursive}


def _kill_process_group(proc: subprocess.Popen):
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except Exception:
        pass
    try:
        proc.wait(timeout=1.5)
        return
    except Exception:
        pass
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except Exception:
        pass
    try:
        proc.wait(timeout=1.0)
    except Exception:
        pass


def _run_process(cmd: list[str], cwd: str, timeout: int, cancel_event=None):
    """Запустить процесс в отдельной группе, вернуть (rc, output, timed_out, cancelled, elapsed, truncated)."""
    start = time.monotonic()
    env = dict(os.environ)
    env["PYTHONUNBUFFERED"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    try:
        proc = subprocess.Popen(
            cmd,
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            start_new_session=True,
            env=env,
        )
    except OSError as e:
        raise ToolError(f"не удалось запустить процесс: {e}")
    chunks: list[bytes] = []
    captured = 0
    hit_limit = False

    def reader():
        nonlocal captured, hit_limit
        try:
            while True:
                data = proc.stdout.read(4096) if proc.stdout is not None else b""
                if not data:
                    break
                if captured < _CMD_CAPTURE_LIMIT:
                    take = data[: _CMD_CAPTURE_LIMIT - captured]
                    chunks.append(take)
                    captured += len(take)
                if captured >= _CMD_CAPTURE_LIMIT:
                    hit_limit = True
        except Exception:
            pass

    t = threading.Thread(target=reader, daemon=True)
    t.start()
    timed_out = False
    cancelled = False
    while proc.poll() is None:
        if cancel_event is not None and cancel_event.is_set():
            cancelled = True
            break
        if time.monotonic() - start > timeout:
            timed_out = True
            break
        time.sleep(0.05)
    if timed_out or cancelled:
        _kill_process_group(proc)
    try:
        rc = proc.wait(timeout=2.0)
    except Exception:
        _kill_process_group(proc)
        rc = -9
    t.join(timeout=2.0)
    elapsed = round(time.monotonic() - start, 2)
    raw = b"".join(chunks)
    out = raw.decode("utf-8", "replace")
    truncated = hit_limit or len(out) > MAX_CMD_OUTPUT_CHARS
    if len(out) > MAX_CMD_OUTPUT_CHARS:
        head = int(MAX_CMD_OUTPUT_CHARS * 0.65)
        tail = max(0, MAX_CMD_OUTPUT_CHARS - head)
        out = out[:head].rstrip() + "\n…[вывод обрезан]…\n" + (out[-tail:].lstrip() if tail else "")
    elif hit_limit:
        out = out.rstrip() + "\n…[вывод обрезан]…"
    return rc, out, timed_out, cancelled, elapsed, truncated


def _tool_run_command(args: dict, _ctx=None, cancel_event=None) -> dict:
    raw = args.get("command")
    cmd = "" if raw is None else str(raw)
    cmd = cmd.strip()
    if not cmd:
        raise ToolError("нужен параметр command")
    ws = ensure_workspace()
    cwd = _exec_cwd(args, ws)
    timeout = _exec_timeout(args)
    rc, out, timed_out, cancelled, elapsed, truncated = _run_process(
        ["/bin/bash", "-c", cmd], cwd, timeout, cancel_event
    )
    ok = rc == 0 and not timed_out and not cancelled
    result = {
        "ok": ok,
        "command": cmd,
        "cwd": _display_path(ws, cwd),
        "exit_code": rc,
        "output": out,
        "timed_out": timed_out,
        "truncated": truncated,
        "duration_s": elapsed,
    }
    if cancelled:
        result["error"] = "выполнение команды отменено пользователем"
    elif timed_out:
        result["error"] = f"таймаут {timeout} с: процесс остановлен"
    elif rc != 0:
        result["error"] = f"команда завершилась с кодом {rc}"
    return result


def _tool_run_python(args: dict, _ctx=None, cancel_event=None) -> dict:
    raw_path = args.get("path")
    path = "" if raw_path in (None, "") else str(raw_path).strip()
    raw_code = args.get("code")
    code = raw_code if isinstance(raw_code, str) else ("" if raw_code is None else str(raw_code))
    if not path and not code.strip():
        raise ToolError("нужен параметр path (файл .py) или code (код Python)")
    ws = ensure_workspace()
    cwd = _exec_cwd(args, ws)
    timeout = _exec_timeout(args)
    argv = _exec_argv(args)
    tmp_file = None
    try:
        if path:
            cleaned = _clean_input_path(path)
            cand = cleaned if os.path.isabs(cleaned) else os.path.join(ws, cleaned)
            script = os.path.realpath(cand)
            disp = _display_path(ws, script)
            if not os.path.exists(script):
                raise ToolError(f"файл не найден: {disp}")
            if os.path.isdir(script):
                raise ToolError(f"это папка, а не файл: {disp}")
            shown = disp
        else:
            tmpdir = os.path.join(CACHE_DIR, "tmp")
            os.makedirs(tmpdir, exist_ok=True)
            fd, tmp_file = tempfile.mkstemp(prefix="ornit_", suffix=".py", dir=tmpdir)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(code)
            script = tmp_file
            shown = "(встроенный код)"
        rc, out, timed_out, cancelled, elapsed, truncated = _run_process(
            [_PYTHON_BIN, script] + argv, cwd, timeout, cancel_event
        )
    finally:
        if tmp_file:
            try:
                os.unlink(tmp_file)
            except OSError:
                pass
    ok = rc == 0 and not timed_out and not cancelled
    result = {
        "ok": ok,
        "script": shown,
        "args": argv,
        "cwd": _display_path(ws, cwd),
        "exit_code": rc,
        "output": out,
        "timed_out": timed_out,
        "truncated": truncated,
        "duration_s": elapsed,
    }
    if cancelled:
        result["error"] = "выполнение Python отменено пользователем"
    elif timed_out:
        result["error"] = f"таймаут {timeout} с: процесс остановлен"
    elif rc != 0:
        result["error"] = f"Python завершился с кодом {rc}"
    return result


def _tool_get_time(_args: dict, _ctx=None) -> dict:
    info = local_time_info()
    return info


def _tool_get_user_activity(args: dict, _ctx=None) -> dict:
    return get_activity(include_windows=_as_bool(args.get("include_windows"), True))


_EXECUTORS = {
    "get_time": _tool_get_time,
    "get_user_activity": _tool_get_user_activity,
    "list_files": _tool_list_files,
    "read_file": _tool_read_file,
    "write_file": _tool_write_file,
    "make_dir": _tool_make_dir,
    "move_path": _tool_move_path,
    "delete_path": _tool_delete_path,
    "run_command": _tool_run_command,
    "run_python": _tool_run_python,
}


def action_label(name: str, args: dict) -> str:
    """Короткое описание действия для строки статуса в интерфейсе."""
    args = args if isinstance(args, dict) else {}

    def p(key="path"):
        v = args.get(key)
        return str(v) if v not in (None, "") else "."

    def src():
        v = args.get("source")
        if v in (None, ""):
            v = args.get("src")
        return str(v) if v not in (None, "") else "?"

    def dst():
        v = args.get("destination")
        if v in (None, ""):
            v = args.get("dst")
        return str(v) if v not in (None, "") else "?"

    if name == "get_time":
        return "узнаю время на компьютере"
    if name == "get_user_activity":
        return "смотрю, чем занят пользователь"
    if name == "list_files":
        return f"смотрю папку {p()}" + (" (рекурсивно)" if _as_bool(args.get("recursive"), False) else "")
    if name == "read_file":
        return f"читаю файл {p()}"
    if name == "write_file":
        return ("дописываю" if _as_bool(args.get("append"), False) else "записываю") + f" файл {p()}"
    if name == "make_dir":
        return f"создаю папку {p()}"
    if name == "move_path":
        return f"перемещаю {src()} → {dst()}"
    if name == "delete_path":
        return f"удаляю {p()}"
    if name == "run_command":
        cmd = str(args.get("command") or "").strip().replace("\n", " ")
        cmd = " ".join(cmd.split())
        if len(cmd) > 80:
            cmd = cmd[:80].rstrip() + "…"
        return "выполняю команду: " + (cmd or "?")
    if name == "run_python":
        raw = args.get("path")
        script = str(raw).strip() if raw not in (None, "") else ""
        return "запускаю Python" + (f": {script}" if script else " (код)")
    return f"инструмент {name}"


def execute(
    name: str,
    args: dict | None = None,
    allowed_roots=None,
    exact_paths=None,
    cancel_event=None,
) -> str:
    """Выполнить инструмент и вернуть JSON-строку для сообщения role=tool."""
    args = args if isinstance(args, dict) else {}
    fn = _EXECUTORS.get(name)
    if fn is None:
        return json.dumps(
            {"ok": False, "error": f"неизвестный инструмент: {name}"}, ensure_ascii=False
        )
    ctx = None
    if name in _PATH_TOOLS:
        try:
            ctx = Sandbox(allowed_roots=allowed_roots, exact_paths=exact_paths)
        except ToolError as e:
            return json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False)
    try:
        if name in _EXEC_TOOLS:
            res = fn(args, ctx, cancel_event=cancel_event)
        else:
            res = fn(args, ctx)
        if isinstance(res, dict) and "ok" in res:
            out = dict(res)
        else:
            out = {"ok": True}
            out.update(res)
    except PermissionRequired as e:
        out = {
            "ok": False,
            "error": "требуется разрешение пользователя на доступ к: " + ", ".join(e.paths),
            "permission_required": True,
        }
    except ToolError as e:
        out = {"ok": False, "error": str(e)}
    except Exception as e:
        out = {"ok": False, "error": f"ошибка инструмента {name}: {e}"}
    return json.dumps(out, ensure_ascii=False)


def _schemas() -> list[dict]:
    def f(name, description, props=None, required=None):
        return {
            "type": "function",
            "function": {
                "name": name,
                "description": description,
                "parameters": {
                    "type": "object",
                    "properties": props or {},
                    "required": required or [],
                },
            },
        }

    path_prop = {
        "type": "string",
        "description": (
            "Путь: относительно основной рабочей папки (например notes.txt или sub/a.md) "
            "или абсолютный (например /home/user/Documents/note.txt). Для путей вне рабочей "
            "папки пользователь должен дать разрешение."
        ),
    }
    move_path_prop = {
        "type": "string",
        "description": "Путь относительно рабочей папки или абсолютный (вне неё — с разрешения пользователя).",
    }
    return [
        f("get_time", "Узнать точное текущее время, дату, день недели и часовой пояс с компьютера."),
        f(
            "get_user_activity",
            "Узнать, чем сейчас занимается пользователь: активное приложение и заголовок окна, "
            "а также список открытых окон.",
            {"include_windows": {"type": "boolean", "description": "Вернуть ли список открытых окон (по умолчанию да)"}},
        ),
        f(
            "list_files",
            "Показать файлы и папки в рабочей папке или в другой папке (с разрешения пользователя).",
            {
                "path": {"type": "string", "description": "Папка относительно рабочей или абсолютный путь (по умолчанию корень рабочей папки)"},
                "recursive": {"type": "boolean", "description": "Обходить ли вложенные папки"},
            },
        ),
        f(
            "read_file",
            "Прочитать текстовый файл из рабочей папки или из другого места (с разрешения пользователя).",
            {
                "path": path_prop,
                "start_line": {"type": "integer", "description": "С какой строки (с 1) читать"},
                "end_line": {"type": "integer", "description": "По какую строку читать"},
                "max_chars": {"type": "integer", "description": "Максимум символов (по умолчанию 12000)"},
            },
            ["path"],
        ),
        f(
            "write_file",
            "Создать или перезаписать текстовый файл в рабочей папке (или дописать при append=true); "
            "для файлов вне рабочей папки потребуется разрешение пользователя.",
            {
                "path": path_prop,
                "content": {"type": "string", "description": "Текст для записи"},
                "append": {"type": "boolean", "description": "Дописать в конец существующего файла"},
            },
            ["path", "content"],
        ),
        f(
            "make_dir",
            "Создать папку (включая вложенные) внутри рабочей папки или в другом месте "
            "(с разрешения пользователя).",
            {"path": path_prop},
            ["path"],
        ),
        f(
            "move_path",
            "Переместить или переименовать файл/папку внутри рабочей папки или в другом месте "
            "(с разрешения пользователя).",
            {
                "source": dict(move_path_prop, description="Откуда: относительно рабочей папки или абсолютный путь"),
                "destination": dict(move_path_prop, description="Куда: относительно рабочей папки или абсолютный путь"),
            },
            ["source", "destination"],
        ),
        f(
            "delete_path",
            "Удалить файл или папку внутри рабочей папки или в другом месте (с разрешения пользователя). "
            "Непустую папку — только с recursive=true.",
            {
                "path": path_prop,
                "recursive": {"type": "boolean", "description": "Удалить папку со всем содержимым"},
            },
            ["path"],
        ),
        f(
            "run_python",
            "Запустить Python-скрипт из файла (path) или переданный код (code) и вернуть вывод, "
            "код возврата и ошибки. Каждый запуск требует подтверждения пользователя в окне. "
            "Процесс неинтерактивный; для вычислений и проверки кода используй этот инструмент.",
            {
                "path": {
                    "type": "string",
                    "description": "Путь к .py файлу относительно рабочей папки или абсолютный. Укажи path или code.",
                },
                "code": {
                    "type": "string",
                    "description": "Код Python для запуска, если нет файла. Укажи path или code.",
                },
                "args": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Аргументы командной строки для скрипта",
                },
                "cwd": {
                    "type": "string",
                    "description": "Рабочая папка для запуска (по умолчанию основная рабочая папка)",
                },
                "timeout": {
                    "type": "integer",
                    "description": "Таймаут в секундах (1–300, по умолчанию 60)",
                },
            },
        ),
        f(
            "run_command",
            "Выполнить команду в терминале (bash -c, неинтерактивно) в рабочей папке и вернуть "
            "вывод, код возврата и ошибки. Каждый запуск требует подтверждения пользователя в окне. "
            "Не запускай интерактивные программы (nano, less, sudo с паролем).",
            {
                "command": {"type": "string", "description": "Команда терминала (bash)"},
                "cwd": {
                    "type": "string",
                    "description": "Рабочая папка для команды (по умолчанию основная рабочая папка)",
                },
                "timeout": {
                    "type": "integer",
                    "description": "Таймаут в секундах (1–300, по умолчанию 60)",
                },
            },
            ["command"],
        ),
    ]


TOOL_SCHEMAS = _schemas()
