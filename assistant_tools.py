#!/usr/bin/env python3
"""Локальные инструменты голосового ассистента.

* одна рабочая папка (по умолчанию ~/ornit-workspace) — чтение/запись/список/удаление;
* время компьютера;
* активное окно пользователя (COSMIC Wayland: zcosmic_toplevel_info_v1 через
  маленький C-помощник helpers/active_window.c).

Доступ к файлам ограничен рабочей папкой: пути вне неё отклоняются.
"""
from __future__ import annotations

import datetime as _dt
import json
import os
import shutil
import subprocess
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

_WEEKDAYS_RU = (
    "понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье",
)
_SELF_APP_IDS = {"voice-assistant", "voice_assistant", "voiceassistant"}
_SELF_TITLES = {"голосовой ассистент"}
_compile_lock = threading.Lock()


class ToolError(Exception):
    """Ошибка выполнения инструмента (показывается модели как текст)."""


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


def _resolve(path) -> str:
    """Превратить путь (относительный или абсолютный) в реальный путь внутри рабочей папки."""
    root = ensure_workspace()
    if not isinstance(path, str):
        path = "" if path is None else str(path)
    path = path.strip().replace("\x00", "")
    if not path:
        path = "."
    candidate = path if os.path.isabs(path) else os.path.join(root, path)
    real = os.path.realpath(candidate)
    if real != root and not real.startswith(root + os.sep):
        raise ToolError(
            f"доступ запрещён: путь вне рабочей папки ({root}). "
            "Можно работать только с файлами внутри неё."
        )
    return real


def _rel(real: str) -> str:
    root = ensure_workspace()
    if real == root:
        return "."
    rel = os.path.relpath(real, root)
    return rel.replace(os.sep, "/")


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


def system_context() -> str:
    """Краткие локальные сведения, добавляемые в системный промпт каждого запроса."""
    t = local_time_info()
    ws = ensure_workspace()
    act = get_activity(include_windows=True)
    return (
        "Локальные сведения о компьютере (на момент запроса):\n"
        f"- Рабочая папка (единственная доступная для файлов): {ws}\n"
        f"- Время на компьютере: {t['date']} {t['time']} ({t['weekday']}), "
        f"{t['timezone']} {t['utc_offset']}.\n"
        f"- Пользователь сейчас: {_activity_sentence(act)}.\n"
        "У тебя есть инструменты (get_time, get_user_activity, list_files, read_file, "
        "write_file, make_dir, move_path, delete_path). Обязательно вызывай их, когда нужно точно "
        "узнать время/активность или прочитать, создать, изменить, переименовать или удалить файлы "
        "в рабочей папке. Никогда не утверждай, что действие с файлом выполнено, пока инструмент не "
        "вернул \"ok\": true; при ошибке инструмента честно сообщи её. Не выдумывай содержимое "
        "файлов и не обращайся к путям вне рабочей папки."
    )


# --------------------------------------------------------- файловые операции
def _tool_list_files(args: dict) -> dict:
    real = _resolve(args.get("path", "."))
    if not os.path.exists(real):
        raise ToolError(f"путь не найден: {_rel(real)}")
    if not os.path.isdir(real):
        raise ToolError(f"это не папка: {_rel(real)}")
    recursive = _as_bool(args.get("recursive"), False)
    root = ensure_workspace()
    entries: list[dict] = []
    truncated = False

    def add(real_path: str, depth: int):
        nonlocal truncated
        try:
            st = os.lstat(real_path)
        except OSError:
            return
        rel = _rel(real_path)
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
            raise ToolError(f"не удалось прочитать папку {_rel(dir_real)}: {e}")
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
        "path": _rel(real),
        "workspace": root,
        "entries": entries,
        "count": len(entries),
        "truncated": truncated,
    }


def _tool_read_file(args: dict) -> dict:
    real = _resolve(args.get("path"))
    if not os.path.exists(real):
        raise ToolError(f"файл не найден: {_rel(real)}")
    if os.path.isdir(real):
        raise ToolError(f"это папка, а не файл: {_rel(real)}; используй list_files")
    if not os.path.isfile(real):
        raise ToolError(f"не обычный файл: {_rel(real)}")
    try:
        size = os.path.getsize(real)
        with open(real, "rb") as f:
            raw = f.read(4 * 1024 * 1024)
    except OSError as e:
        raise ToolError(f"не удалось прочитать {_rel(real)}: {e}")
    if b"\x00" in raw[:8192]:
        raise ToolError(f"файл выглядит бинарным: {_rel(real)} ({size} байт)")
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
        "path": _rel(real),
        "size": size,
        "total_lines": total_lines,
        "first_line": first_line,
        "content": out,
        "truncated": truncated,
    }


def _tool_write_file(args: dict) -> dict:
    content = args.get("content")
    if content is None:
        raise ToolError("нужен параметр content")
    if not isinstance(content, str):
        content = str(content)
    if len(content) > MAX_WRITE_CHARS:
        raise ToolError(f"слишком большой текст ({len(content)} символов; максимум {MAX_WRITE_CHARS})")
    real = _resolve(args.get("path"))
    root = ensure_workspace()
    if real == root:
        raise ToolError("нельзя записать файл поверх самой рабочей папки")
    if os.path.isdir(real):
        raise ToolError(f"это папка: {_rel(real)}")
    append = _as_bool(args.get("append"), False)
    existed = os.path.exists(real)
    try:
        parent = os.path.dirname(real)
        if parent and parent != root:
            os.makedirs(parent, exist_ok=True)
        with open(real, "a" if append else "w", encoding="utf-8") as f:
            f.write(content)
    except OSError as e:
        raise ToolError(f"не удалось записать {_rel(real)}: {e}")
    data = content.encode("utf-8")
    return {
        "path": _rel(real),
        "bytes_written": len(data),
        "mode": "appended" if append else ("updated" if existed else "created"),
    }


def _tool_make_dir(args: dict) -> dict:
    real = _resolve(args.get("path"))
    root = ensure_workspace()
    if real == root:
        return {"path": ".", "created": False}
    if os.path.exists(real) and not os.path.isdir(real):
        raise ToolError(f"файл с таким именем уже существует: {_rel(real)}")
    existed = os.path.isdir(real)
    try:
        os.makedirs(real, exist_ok=True)
    except OSError as e:
        raise ToolError(f"не удалось создать папку {_rel(real)}: {e}")
    return {"path": _rel(real), "created": not existed}


def _tool_move_path(args: dict) -> dict:
    src = _resolve(args.get("source") or args.get("src"))
    dst = _resolve(args.get("destination") or args.get("dst"))
    root = ensure_workspace()
    if src == root:
        raise ToolError("нельзя перемещать саму рабочую папку")
    if not os.path.exists(src):
        raise ToolError(f"источник не найден: {_rel(src)}")
    if os.path.exists(dst):
        raise ToolError(f"назначение уже существует: {_rel(dst)}")
    try:
        parent = os.path.dirname(dst)
        if parent and parent != root:
            os.makedirs(parent, exist_ok=True)
        os.rename(src, dst)
    except OSError as e:
        raise ToolError(f"не удалось переместить {_rel(src)} → {_rel(dst)}: {e}")
    return {"source": _rel(src), "destination": _rel(dst), "moved": True}


def _tool_delete_path(args: dict) -> dict:
    real = _resolve(args.get("path"))
    root = ensure_workspace()
    if real == root:
        raise ToolError("нельзя удалить саму рабочую папку")
    if not os.path.exists(real) and not os.path.islink(real):
        raise ToolError(f"путь не найден: {_rel(real)}")
    recursive = _as_bool(args.get("recursive"), False)
    try:
        if os.path.isdir(real) and not os.path.islink(real):
            if recursive:
                shutil.rmtree(real)
            elif os.listdir(real):
                raise ToolError(
                    f"папка не пуста: {_rel(real)}; передай recursive=true, если её точно нужно удалить целиком"
                )
            else:
                os.rmdir(real)
        else:
            os.remove(real)
    except ToolError:
        raise
    except OSError as e:
        raise ToolError(f"не удалось удалить {_rel(real)}: {e}")
    return {"path": _rel(real), "deleted": True, "recursive": recursive}


def _tool_get_time(_args: dict) -> dict:
    info = local_time_info()
    return info


def _tool_get_user_activity(args: dict) -> dict:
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
}


def action_label(name: str, args: dict) -> str:
    """Короткое описание действия для строки статуса в интерфейсе."""
    args = args if isinstance(args, dict) else {}

    def p(key="path"):
        v = args.get(key)
        return str(v) if v not in (None, "") else "."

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
        return f"перемещаю {args.get('source') or args.get('src') or '?'} → {args.get('destination') or args.get('dst') or '?'}"
    if name == "delete_path":
        return f"удаляю {p()}"
    return f"инструмент {name}"


def execute(name: str, args: dict | None = None) -> str:
    """Выполнить инструмент и вернуть JSON-строку для сообщения role=tool."""
    args = args if isinstance(args, dict) else {}
    fn = _EXECUTORS.get(name)
    if fn is None:
        return json.dumps(
            {"ok": False, "error": f"неизвестный инструмент: {name}"}, ensure_ascii=False
        )
    try:
        res = fn(args)
        out = {"ok": True}
        out.update(res)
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

    path_prop = {"type": "string", "description": "Путь относительно рабочей папки (например notes.txt или sub/a.md)"}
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
            "Показать файлы и папки в рабочей папке.",
            {
                "path": {"type": "string", "description": "Папка относительно рабочей (по умолчанию корень)"},
                "recursive": {"type": "boolean", "description": "Обходить ли вложенные папки"},
            },
        ),
        f(
            "read_file",
            "Прочитать текстовый файл из рабочей папки.",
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
            "Создать или перезаписать текстовый файл в рабочей папке (или дописать в конец при append=true).",
            {
                "path": path_prop,
                "content": {"type": "string", "description": "Текст для записи"},
                "append": {"type": "boolean", "description": "Дописать в конец существующего файла"},
            },
            ["path", "content"],
        ),
        f(
            "make_dir",
            "Создать папку (включая вложенные) внутри рабочей папки.",
            {"path": path_prop},
            ["path"],
        ),
        f(
            "move_path",
            "Переместить или переименовать файл/папку внутри рабочей папки.",
            {
                "source": {"type": "string", "description": "Откуда (относительно рабочей папки)"},
                "destination": {"type": "string", "description": "Куда (относительно рабочей папки)"},
            },
            ["source", "destination"],
        ),
        f(
            "delete_path",
            "Удалить файл или папку внутри рабочей папки. Непустую папку — только с recursive=true.",
            {
                "path": path_prop,
                "recursive": {"type": "boolean", "description": "Удалить папку со всем содержимым"},
            },
            ["path"],
        ),
    ]


TOOL_SCHEMAS = _schemas()
