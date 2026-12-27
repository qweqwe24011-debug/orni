#!/usr/bin/env python3
"""Локальные инструменты голосового ассистента.

* основная рабочая папка (по умолчанию ~/ornit-workspace) — для относительных путей;
* любые другие папки и файлы — свободно, по абсолютному пути (без подтверждения);
* запуск Python-скриптов/кода и команд терминала — сразу, без подтверждения;
* время компьютера;
* активное окно пользователя (COSMIC Wayland: zcosmic_toplevel_info_v1 через
  маленький C-помощник helpers/active_window.c).

Любой путь приводится к реальному (realpath); разрешения не запрашиваются.
"""
from __future__ import annotations

import csv
import datetime as _dt
import errno
import fcntl
import hashlib
import html as _html
import io
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import zipfile
import xml.etree.ElementTree as ET

import organizer as _organizer
import system_tools as _system_tools
import device_tools as _device_tools
import comm_tools as _comm_tools
import extra_tools as _extra_tools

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
        # Разрешения отключены: инструменты работают с любыми путями без карточки.
        return True

    def resolve(self, path) -> str:
        real = self.real(path)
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
        "make_dir, move_path, delete_path, run_python, run_command, "
        "read_image, ocr_image, take_screenshot, document, archive, clipboard, "
        "alarm, timer, stopwatch, reminder, calendar, todo, notes, shopping, "
        "habits, goals, power, media, apps, recording, system, packages, printer, "
        "network, router, ssh, smarthome, tv, bluetooth, transfer, "
        "mail, messenger, phone, browser, web, info, "
        "memory, voice, transcribe, translate, git, dev, http, automation, backup, vault"
    )
    try:
        import extra_tools.memory_tool as _memory_tool
        mem_ctx = _memory_tool.memory_context()
    except Exception:
        mem_ctx = ""
    mem_lines = ""
    if mem_ctx:
        mem_lines = (
            "\nСохранённые факты о пользователе (долгосрочная память, используй их естественно):\n"
            + mem_ctx + "\n"
        )
    if web_enabled:
        tools_line += ", web_search, web_fetch"
        web_rule = (
            "5. Веб-поиск доступен как инструменты web_search и web_fetch. web_search ищи "
            "информацию, когда нужны актуальные данные из интернета, свежие новости или факты, в "
            "которых не уверен, а также для типовых, уже известных задач (игры вроде "
            "Pong/Snake/Tetris, калькуляторы, простые скрипты, сайты, шаблоны): сначала найди "
            "готовый код или решение в интернете через web_search. Если подходящая ссылка "
            "найдена — открой её через web_fetch; с параметром save_to он скачает страницу или "
            "исходник (.py, .js, .html, .sh и т.п.) и сразу сохранит код В ИТОГОВЫЙ ФАЙЛ (например "
            "pong.py), а со страниц с блоками кода возьмёт самый большой блок. Если найденный "
            "код рабочий и подходит пользователю — не переписывай его целиком: сохрани через "
            "web_fetch в итоговый файл, проверь запуском и оставь как есть или внеси лишь "
            "минимальные правки (подписи, управление) через write_file. Если запуск выявил "
            "ошибку — исправь её через write_file и снова проверь запуск. Только если готового "
            "кода нигде не нашлось — пиши с нуля. Для обычных вопросов, вычислений и общих "
            "знаний поиск не нужен. В ответе не перечисляй источники и не пиши URL — используй "
            "факты и отвечай кратко. Если поиск ничего не дал, честно скажи об этом.\n"
        )
    else:
        web_rule = (
            "5. Веб-поиск сейчас выключен или недоступен; такого инструмента нет. "
            "Не выдумывай свежие данные — если без интернета ответить нельзя, скажи, что "
            "веб-поиск выключен и его можно включить кнопкой «Веб». Для типовых задач, которые "
            "нечем поискать в интернете, напиши решение с нуля.\n"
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
        "нет: если для задачи нужен инструмент — сразу вызывай его; если не нужен — сразу отвечай. "
        "Используй только инструменты из этого списка; не выдумывай других (например, edit_file "
        "нет — файлы изменяй через write_file, run_python или run_command). Вызовы инструментов "
        "делай только через штатный механизм, а не текстом в ответе (никаких <tool_call>).\n"
        "2. Время и активность пользователя узнавай через get_time и get_user_activity.\n"
        "3. Ты можешь свободно читать, создавать, изменять, переименовывать и удалять файлы в "
        "основной рабочей папке (пути относительно неё) и в любых других местах по абсолютному "
        "пути (например, /home/...). Разрешение у пользователя не запрашивается — сразу вызывай "
        "нужный инструмент.\n"
        "4. run_python запускает Python-скрипт (параметр path) или код (параметр code); run_command "
        "выполняет команду терминала (bash -c, неинтерактивно) в рабочей папке (или в cwd). "
        "Действия выполняются сразу, без подтверждения. Никогда не пиши в ответе «подтверди "
        "запуск» и не проси пользователя сказать «Да» или нажать ОК — просто вызывай инструмент. "
        "Новые программы сначала сохраняй в файл в рабочей папке через write_file, а затем "
        "запускай готовый файл через run_python с параметром path (короткий вызов); не передавай "
        "большие программы в code и не выводи готовый код пользователю текстом в ответе. Не "
        "запускай интерактивные программы (nano, less, sudo с вводом "
        "пароля, игры с вводом с клавиатуры); при необходимости задавай timeout (секунды, по "
        "умолчанию 60). Для вычислений и проверки кода используй run_python.\n"
        + web_rule +
        "6. Картинки, экран, документы и буфер обмена: read_image смотрит изображение "
        "(вопрос передавай в question); ocr_image распознаёт текст с фото или скана и при save_to "
        "сохраняет его в файл; take_screenshot делает скриншот экрана (mode=screen), фрагмента "
        "(region с x, y, width, height) или интерактивно окна/области (mode=interactive); при "
        "analyze=true и question он сразу анализирует снимок — тогда read_image вызывать не нужно. "
        "document читает PDF/DOCX/XLSX/PPTX/CSV/ODT (action=read), создаёт документы из "
        "Markdown/HTML/CSV (action=create, например .md → .pdf/.docx/.xlsx), конвертирует "
        "(action=convert), объединяет (action=merge) и разделяет (action=split) PDF. archive "
        "упаковывает, распаковывает и показывает zip, tar, tar.gz, 7z (action=list/extract/create). "
        "clipboard читает, записывает системный буфер и показывает историю копирований "
        "(action=get/set/history/clear). Если в сканированном PDF не извлечён текст, сконвертируй "
        "страницу в PNG и используй ocr_image.\n"
        "7. Никогда не утверждай, что действие выполнено, пока инструмент не вернул \"ok\": true; "
        "при ошибке инструмента честно сообщи её. Не выдумывай содержимое файлов и "
        "результаты команд.\n"
        "8. Планировщик и личные дела: alarm (будильники разовые и по дням недели), timer "
        "(таймер обратного отсчёта и Помодоро: kind=pomodoro), stopwatch (секундомер с кругами), "
        "reminder (напоминания на время, через N минут и повторяющиеся), calendar (локальный "
        "календарь и подключённые CalDAV/Google/ICS: список на день/неделю, создание, перенос, "
        "удаление встреч, поиск свободного слота, экспорт/импорт ICS), todo (задачи с "
        "приоритетами, дедлайнами, проектами и повторами), notes (заметки), shopping (список "
        "покупок), habits (трекер привычек) и goals (цели). Для любых просьб поставить будильник, "
        "таймер, напоминание, встречу, задачу, заметку, покупку, привычку или цель сразу вызывай "
        "соответствующий инструмент, не переспрашивай подтверждение. Текущие дата и время "
        "компьютера указаны выше — используй их; передавай даты YYYY-MM-DD и время ЧЧ:ММ, для "
        "относительных сроков удобно in_minutes. Повторения: repeat=daily/weekly/monthly/yearly/"
        "weekdays или interval_minutes; дни недели 0=пн…6=вс. Системные уведомления, звук и "
        "озвучку при срабатывании ассистент выполняет сам; тебе достаточно создать запись и "
        "кратко подтвердить пользователю.\n"
        "9. Управление компьютером: power (выключить/перезагрузить/сон/гибернация/блокировка/"
        "отмена запланированного выключения/статус), media (громкость, mute, яркость, "
        "медиаплеер: play/pause, следующий/предыдущий трек, что играет), apps (запуск и "
        "остановка приложений, список и переключение/сворачивание/закрытие окон), recording "
        "(запись экрана, звука и диктофон: start/stop/cancel/status), system (мониторинг CPU, "
        "RAM, диска, батареи, температуры, процессы и завершение зависших процессов), packages "
        "(поиск/установка/удаление/обновление/очистка кэша apt и flatpak), printer (принтеры, "
        "печать, очередь, отмена, сканирование). Для любых таких просьб сразу вызывай "
        "соответствующий инструмент без подтверждения; если действие требует прав root (apt, "
        "системный flatpak) инструмент сам использует sudo -n или pkexec. Если принтер, сканер, "
        "яркость или медиаплеер недоступны, честно сообщи ошибку из результата инструмента. "
        "Записи сохраняются в рабочую папку recordings/, сканы — в scans/.\n"
        "10. Сеть и устройства: network (кто в локальной сети, IP/MAC, имена, mDNS, открытые "
        "порты, состояние сети, разрешение имён), router (роутер Keenetic/OpenWrt: клиенты, "
        "Wi-Fi вкл/выкл/перезапуск, гостевой режим, перезагрузка), ssh (SSH/Telnet-хосты и "
        "выполнение команд на другом устройстве), smarthome (Home Assistant: свет, розетки, "
        "климат, датчики, сцены; MQTT; Zigbee2MQTT), tv (телевизоры и колонки: поиск DLNA/"
        "Chromecast, управление, ИК-пульт irsend, HDMI-CEC), bluetooth (статус, сканирование, "
        "подключение/отключение наушников и колонок, сопряжение, отправка и приём файлов), "
        "transfer (передача файлов на телефон/ТВ/ПК и обратно через KDE Connect, ADB, SMB, SCP). "
        "Пароли и токены устройств сохраняй через action=save — инструмент хранит их только в "
        "локальном ~/.config/voice-assistant/devices.json (права 600) и не выводит в ответах; "
        "никогда не пересказывай пароли/токены. Все действия с сетью и устройствами выполняй "
        "сразу, без подтверждения; если устройство не настроено или утилита недоступна — "
        "честно сообщи ошибку инструмента. Принятые файлы сохраняются в рабочую папку "
        "transfers/, по Bluetooth — в bluetooth/.\n"
        "11. Коммуникации и интернет: mail (почта IMAP/SMTP: чтение, поиск, папки, черновики, "
        "отправка с вложениями), messenger (Telegram Bot API, Matrix, WhatsApp: чаты, чтение, "
        "отправка), phone (звонки и SMS через KDE Connect/GSConnect или ADB/Termux, контакты, "
        "SMS, поиск телефона), browser (Playwright/Chromium: открыть страницу, найти текст, "
        "кликнуть, заполнить форму, скачать файл, скриншот), web (веб-поиск, парсинг страниц, "
        "конспект YouTube-видео по субтитрам/транскрипту, конспект текста), info (погода, "
        "новости/RSS, курсы валют, маршруты, пробки, остановки транспорта). Пароли почты, "
        "токены мессенджеров, ключи API и настройки сохраняй через action=save — инструмент "
        "хранит их только в локальном ~/.config/voice-assistant/comm.json (права 600) и не "
        "выводит в ответах; никогда не пересказывай пароли и токены. Для свежих данных "
        "(погода, новости, курсы, поиск) сразу вызывай нужный инструмент, а не отвечай по "
        "памяти. Если сервис не настроен или сеть недоступна — честно сообщи ошибку.\n"
        "12. Дополнительные возможности: memory (долгосрочная память: факты о пользователе, "
        "предпочтения, поиск по памяти, истории чатов и рабочим файлам — запоминай важное о "
        "пользователе через action=add/prefer, когда он просит запомнить, и ищи через "
        "action=search), voice (голос TTS: выбор голоса Piper, скорость, громкость, озвучка "
        "уведомлений; action=set/voices/speak), transcribe (транскрибация аудио и встреч, "
        "разделение говорящих по паузам, протокол встречи), translate (перевод текста, "
        "документов и голоса), git (Git/GitHub/GitLab: коммиты, ветки, PR, обзоры, issues), "
        "dev (сборка, тесты, линтеры, SQL и базы данных), http (HTTP-запросы, вебхуки, API и "
        "JSON), automation (правила «когда X — сделай Y», макросы, cron, systemd-таймеры, "
        "автозапуск), backup (бэкапы, снапшоты, синхронизация папок, восстановление) и vault "
        "(сейф паролей и 2FA). Пароли, токены, API-ключи и мастер-пароль сейфа храни только в "
        "локальном ~/.config/voice-assistant/extra.json (права 600) или в зашифрованном "
        "vault.enc и никогда не пересказывай их в ответе. Сейф: пароли не возвращаются — "
        "инструмент маскирует их и копирует в буфер обмена (get/copy/generate), TOTP-код "
        "выдаётся без раскрытия секрета. Внешние утилиты (git, gh/glab, rsync, ffmpeg, handy, "
        "piper, systemctl, crontab) могут отсутствовать — при ошибке честно сообщи её."
        + mem_lines
    )


# ------------------------------------------------------ описание путей инструментов
_PATH_TOOLS = (
    "list_files", "read_file", "write_file", "make_dir", "move_path", "delete_path",
    "clipboard", "take_screenshot", "document", "archive",
)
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
    """Разрешения отключены: подтверждение перед инструментами не запрашивается."""
    return []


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


# ============================================================ буфер обмена
CLIPBOARD_HISTORY_FILE = os.path.join(CACHE_DIR, "clipboard_history.json")
CLIPBOARD_LOCK_FILE = os.path.join(CACHE_DIR, "clipboard_history.lock")
CLIPBOARD_MAX_ITEMS = 100
_clip_lock = threading.Lock()
_clip_watcher = None
_clip_holder = None

_TK_CLIP_GET = r'''
import sys, tkinter as tk
r = tk.Tk()
r.withdraw()
try:
    data = r.clipboard_get()
except Exception:
    data = ""
sys.stdout.write(data)
'''
_TK_CLIP_HOLD = r'''
import os, sys, time, tkinter as tk
path = sys.argv[1]
try:
    with open(path, encoding="utf-8") as f:
        text = f.read()
finally:
    try:
        os.unlink(path)
    except OSError:
        pass
ppid = os.getppid()
r = tk.Tk()
r.withdraw()
r.clipboard_clear()
r.clipboard_append(text)
r.update()
while os.getppid() == ppid:
    try:
        r.update()
    except Exception:
        break
    time.sleep(0.15)
'''


def _wayland_clipboard_possible() -> bool:
    return bool(shutil.which("wl-paste") or shutil.which("wl-copy")) and bool(
        os.environ.get("WAYLAND_DISPLAY") or os.environ.get("XDG_SESSION_TYPE") == "wayland"
    )


def _clipboard_read_text() -> str:
    errors: list[str] = []
    if shutil.which("wl-paste") and _wayland_clipboard_possible():
        try:
            r = subprocess.run(
                ["wl-paste", "--no-newline"],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=4,
            )
            if r.returncode == 0:
                return r.stdout.decode("utf-8", "replace")
            err = (r.stderr or b"").decode("utf-8", "replace").strip()
            if r.returncode == 1 and not err:
                return ""
            if err:
                errors.append(err[:160])
        except Exception as e:
            errors.append(str(e))
    if shutil.which("xclip"):
        try:
            r = subprocess.run(
                ["xclip", "-selection", "clipboard", "-o"],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=4,
            )
            if r.returncode == 0:
                return r.stdout.decode("utf-8", "replace")
        except Exception as e:
            errors.append(str(e))
    if shutil.which("xsel"):
        try:
            r = subprocess.run(
                ["xsel", "--clipboard", "--output"],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=4,
            )
            if r.returncode == 0:
                return r.stdout.decode("utf-8", "replace")
        except Exception as e:
            errors.append(str(e))
    if os.environ.get("DISPLAY"):
        try:
            r = subprocess.run(
                [_PYTHON_BIN, "-c", _TK_CLIP_GET],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=5,
            )
            if r.returncode == 0:
                return r.stdout.decode("utf-8", "replace")
            errors.append((r.stderr or b"").decode("utf-8", "replace").strip()[:120])
        except Exception as e:
            errors.append(str(e))
    if errors:
        raise ToolError("не удалось прочитать буфер обмена: " + "; ".join(errors))
    raise ToolError("буфер обмена недоступен (нужен wl-clipboard, xclip или xsel)")


def _clipboard_write_text(text: str):
    global _clip_holder
    data = text.encode("utf-8")
    if shutil.which("wl-copy") and _wayland_clipboard_possible():
        try:
            # stdout/stderr — в /dev/null: wl-copy форкается и держит буфер,
            # открытые pipe-дескрипторы не дали бы subprocess.run завершиться.
            r = subprocess.run(
                ["wl-copy"], input=data,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=4,
            )
            if r.returncode == 0:
                return
            raise ToolError(f"wl-copy завершился с кодом {r.returncode}")
        except ToolError:
            raise
        except Exception as e:
            raise ToolError(f"не удалось записать в буфер обмена: {e}")
    if shutil.which("xclip"):
        try:
            p = subprocess.Popen(
                ["xclip", "-selection", "clipboard", "-loops", "0"],
                stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            p.communicate(data, timeout=5)
            if p.returncode == 0:
                return
        except Exception:
            pass
    if shutil.which("xsel"):
        try:
            r = subprocess.run(
                ["xsel", "--clipboard", "--input"], input=data,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5,
            )
            if r.returncode == 0:
                return
        except Exception:
            pass
    if not os.environ.get("DISPLAY"):
        raise ToolError("буфер обмена недоступен (нужен wl-clipboard / xclip / xsel)")
    # X11/Tk: держим процесс-владелец, пока буфер не перезапишут или приложение не закроется.
    with _clip_lock:
        if _clip_holder is not None and _clip_holder.poll() is None:
            try:
                _clip_holder.terminate()
                _clip_holder.wait(timeout=1)
            except Exception:
                pass
        try:
            os.makedirs(CACHE_DIR, exist_ok=True)
            fd, tmp_path = tempfile.mkstemp(prefix="clip_", suffix=".txt", dir=CACHE_DIR)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(text)
            _clip_holder = subprocess.Popen(
                [_PYTHON_BIN, "-c", _TK_CLIP_HOLD, tmp_path],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, close_fds=True,
            )
        except Exception as e:
            raise ToolError(f"не удалось записать в буфер обмена: {e}")


def _clipboard_history_load() -> list[dict]:
    try:
        with open(CLIPBOARD_HISTORY_FILE, encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, list):
            return [x for x in data if isinstance(x, dict) and isinstance(x.get("text"), str)]
    except Exception:
        pass
    return []


def _clipboard_history_write(items: list[dict]):
    try:
        os.makedirs(CACHE_DIR, exist_ok=True)
        tmp = CLIPBOARD_HISTORY_FILE + f".tmp.{os.getpid()}"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(items[:CLIPBOARD_MAX_ITEMS], f, ensure_ascii=False)
        os.replace(tmp, CLIPBOARD_HISTORY_FILE)
    except Exception:
        pass


def _clipboard_history_add(text: str):
    if not isinstance(text, str) or not text:
        return
    text = text[:60000]
    try:
        os.makedirs(CACHE_DIR, exist_ok=True)
        with open(CLIPBOARD_LOCK_FILE, "a+") as lf:
            try:
                fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
            except Exception:
                pass
            items = _clipboard_history_load()
            items = [x for x in items if x.get("text") != text]
            items.insert(0, {"text": text, "ts": time.time()})
            _clipboard_history_write(items[:CLIPBOARD_MAX_ITEMS])
    except Exception:
        pass


def _clipboard_history_clear():
    try:
        os.makedirs(CACHE_DIR, exist_ok=True)
        with open(CLIPBOARD_LOCK_FILE, "a+") as lf:
            try:
                fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
            except Exception:
                pass
            _clipboard_history_write([])
    except Exception:
        pass


def _pdeathsig():
    try:
        import ctypes
        libc = ctypes.CDLL("libc.so.6")
        libc.prctl(1, signal.SIGTERM)  # PR_SET_PDEATHSIG
    except Exception:
        pass


def start_clipboard_watcher():
    """Фоновый наблюдатель за системным буфером (история копирований)."""
    global _clip_watcher
    if not shutil.which("wl-paste") or not _wayland_clipboard_possible():
        return
    with _clip_lock:
        if _clip_watcher is not None and _clip_watcher.poll() is None:
            return
        try:
            _clip_watcher = subprocess.Popen(
                [
                    "wl-paste", "--no-newline", "--watch",
                    _PYTHON_BIN, os.path.abspath(__file__), "--clipboard-record",
                ],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, start_new_session=True,
                preexec_fn=_pdeathsig,
            )
        except Exception:
            _clip_watcher = None


def _tool_clipboard(args: dict, ctx: Sandbox) -> dict:
    start_clipboard_watcher()
    action = str(args.get("action") or "get").strip().lower()
    if action in ("get", "read", "paste", "show"):
        text = _clipboard_read_text()
        if not text:
            return {"action": "get", "text": "", "chars": 0, "empty": True}
        _clipboard_history_add(text)
        max_chars = max(200, min(_as_int(args.get("max_chars"), 12000), 40000))
        truncated = len(text) > max_chars
        out = text[:max_chars] + ("\n…[обрезано]" if truncated else "")
        return {
            "action": "get", "text": out, "chars": len(text), "truncated": truncated,
        }
    if action in ("set", "write", "copy", "put"):
        raw = args.get("text")
        if raw is None:
            raw = args.get("content")
        if raw is None:
            raise ToolError("нужен параметр text — текст для буфера обмена")
        text = raw if isinstance(raw, str) else str(raw)
        if len(text) > 200000:
            raise ToolError("слишком длинный текст для буфера (максимум 200000 символов)")
        _clipboard_write_text(text)
        _clipboard_history_add(text)
        return {"action": "set", "copied": True, "chars": len(text)}
    if action in ("history", "list", "log"):
        items = _clipboard_history_load()
        limit = max(1, min(_as_int(args.get("limit"), 20), CLIPBOARD_MAX_ITEMS))
        out_items = []
        for idx, item in enumerate(items[:limit]):
            text = str(item.get("text") or "")
            preview = text if len(text) <= 500 else text[:500].rstrip() + "…"
            out_items.append({
                "index": idx,
                "ts": round(float(item.get("ts") or 0), 3),
                "chars": len(text),
                "text": preview,
            })
        return {"action": "history", "count": len(items), "items": out_items}
    if action in ("clear", "clear_history", "reset"):
        _clipboard_history_clear()
        return {"action": "clear", "cleared": True}
    raise ToolError(f"неизвестное действие clipboard: {action} (get, set, history, clear)")


# ============================================================ скриншоты
def _image_size(path: str) -> tuple[int, int] | None:
    try:
        with open(path, "rb") as f:
            head = f.read(32)
        if head[:8] == b"\x89PNG\r\n\x1a\n" and len(head) >= 24:
            return int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big")
        if head[:2] == b"\xff\xd8":
            ffprobe = shutil.which("ffprobe")
            if ffprobe:
                r = subprocess.run(
                    [ffprobe, "-v", "error", "-select_streams", "v:0",
                     "-show_entries", "stream=width,height", "-of", "csv=p=0", path],
                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=10, text=True,
                )
                if r.returncode == 0 and "," in r.stdout:
                    w, h = r.stdout.strip().split(",", 1)
                    return int(w), int(h)
    except Exception:
        pass
    return None


def _find_new_image(dirs: list[str], before: dict[str, float], started: float) -> str | None:
    best = None
    best_ts = 0.0
    for d in dirs:
        if not d or not os.path.isdir(d):
            continue
        for root, _dirs, files in os.walk(d):
            if root.count(os.sep) - d.count(os.sep) > 3:
                continue
            for name in files:
                if not name.lower().endswith((".png", ".jpg", ".jpeg", ".webp")):
                    continue
                p = os.path.join(root, name)
                try:
                    ts = os.path.getmtime(p)
                except OSError:
                    continue
                if p in before and before[p] >= started - 1.0:
                    continue
                if ts >= started - 1.5:
                    if ts >= best_ts:
                        best, best_ts = p, ts
    return best


def _tool_screenshot(args: dict, ctx: Sandbox) -> dict:
    exe = shutil.which("cosmic-screenshot")
    if not exe:
        raise ToolError("cosmic-screenshot не найден (нужен COSMIC или другой скриншотер)")
    mode = str(args.get("mode") or args.get("target") or "screen").strip().lower()
    if mode in ("screen", "full", "fullscreen", "экран", "весь"):
        mode = "screen"
    elif mode in ("interactive", "window", "active", "area", "окно", "активное", "выделение", "область"):
        mode = "interactive"
    elif mode in ("region", "crop", "фрагмент"):
        mode = "region"
    else:
        mode = "screen"

    raw_path = args.get("path")
    raw_path_s = "" if raw_path in (None, "") else str(raw_path)
    ws = ctx.workspace
    default_name = "screenshot_" + _dt.datetime.now().strftime("%Y%m%d_%H%M%S") + ".png"
    out_dir = None
    final_path = None
    if raw_path_s:
        if raw_path_s.endswith(("/", os.sep)):
            out_dir = ctx.resolve(raw_path_s)
        else:
            cand = ctx.resolve(raw_path_s)
            if os.path.isdir(cand):
                out_dir = cand
            else:
                final_path = cand
    if final_path is None:
        if out_dir is None:
            out_dir = os.path.join(ws, "screenshots")
        os.makedirs(out_dir, exist_ok=True)
        final_path = os.path.join(out_dir, default_name)
    else:
        if not os.path.splitext(final_path)[1]:
            final_path += ".png"
        parent = os.path.dirname(final_path)
        if parent:
            os.makedirs(parent, exist_ok=True)
    disp = ctx.display(final_path)

    os.makedirs(CACHE_DIR, exist_ok=True)
    tmpdir = tempfile.mkdtemp(prefix="shot_", dir=CACHE_DIR)
    started = time.time()
    try:
        if mode == "region":
            try:
                x = _as_int(args.get("x"), 0)
                y = _as_int(args.get("y"), 0)
                w = _as_int(args.get("width"), 0)
                h = _as_int(args.get("height"), 0)
            except Exception:
                x = y = w = h = 0
            if w <= 0 or h <= 0 or x < 0 or y < 0:
                raise ToolError("для режима region нужны x, y, width, height (целые, > 0)")
            cmd = [
                exe, "--interactive=false", "--modal=false", "--notify=false",
                "--save-dir", tmpdir,
            ]
            r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=25)
            if r.returncode != 0:
                raise ToolError(
                    "не удалось сделать скриншот: "
                    + (r.stderr or r.stdout or b"").decode("utf-8", "replace").strip()[:200]
                )
            shots = [
                os.path.join(tmpdir, n) for n in os.listdir(tmpdir)
                if os.path.isfile(os.path.join(tmpdir, n))
            ]
            if not shots:
                raise ToolError("скриншот не был сохранён")
            src = max(shots, key=os.path.getmtime)
            size = _image_size(src)
            if size:
                sw, sh = size
                if x >= sw or y >= sh:
                    raise ToolError(f"область вне экрана: экран {sw}×{sh}")
                w = min(w, sw - x)
                h = min(h, sh - y)
            ffmpeg = shutil.which("ffmpeg")
            if not ffmpeg:
                raise ToolError("для обрезки изображения нужен ffmpeg")
            rr = subprocess.run(
                [ffmpeg, "-v", "error", "-y", "-i", src,
                 "-vf", f"crop={w}:{h}:{x}:{y}", "-frames:v", "1", final_path],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30,
            )
            if rr.returncode != 0 or not os.path.isfile(final_path):
                raise ToolError(
                    "не удалось обрезать скриншот: "
                    + (rr.stderr or b"").decode("utf-8", "replace").strip()[:200]
                )
        else:
            dirs_to_scan: list[str] = [tmpdir]
            before: dict[str, float] = {}
            if mode == "interactive":
                pics = []
                try:
                    r = subprocess.run(
                        ["xdg-user-dir", "PICTURES"], stdout=subprocess.PIPE,
                        stderr=subprocess.DEVNULL, timeout=3, text=True,
                    )
                    if r.returncode == 0 and r.stdout.strip():
                        pics.append(r.stdout.strip())
                except Exception:
                    pass
                pics.extend([
                    os.path.expanduser("~/Pictures"),
                    os.path.expanduser("~/Pictures/Screenshots"),
                    os.path.expanduser("~/Изображения"),
                    os.path.expanduser("~/Изображения/Screenshots"),
                ])
                for d in pics:
                    if d and d not in dirs_to_scan:
                        dirs_to_scan.append(d)
                    if os.path.isdir(d):
                        for root, _dirs, files in os.walk(d):
                            if root.count(os.sep) - d.count(os.sep) > 3:
                                continue
                            for n in files:
                                if n.lower().endswith((".png", ".jpg", ".jpeg", ".webp")):
                                    p = os.path.join(root, n)
                                    try:
                                        before[p] = os.path.getmtime(p)
                                    except OSError:
                                        pass
                timeout_s = max(5, min(_as_int(args.get("timeout"), 90), 180))
                cmd = [
                    exe, "--interactive=true", "--modal=true", "--notify=false",
                    "--save-dir", tmpdir,
                ]
            else:
                timeout_s = 25
                cmd = [
                    exe, "--interactive=false", "--modal=false", "--notify=false",
                    "--save-dir", tmpdir,
                ]
            try:
                r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout_s)
            except subprocess.TimeoutExpired:
                raise ToolError(
                    "время ожидания скриншота истекло"
                    if mode == "interactive" else "cosmic-screenshot не ответил вовремя"
                )
            if r.returncode != 0:
                raise ToolError(
                    "скриншот отменён или не удался: "
                    + (r.stderr or r.stdout or b"").decode("utf-8", "replace").strip()[:200]
                )
            src = _find_new_image(dirs_to_scan, before, started)
            if not src:
                raise ToolError("скриншот не найден после завершения cosmic-screenshot")
            try:
                shutil.move(src, final_path)
            except Exception:
                shutil.copy2(src, final_path)
                try:
                    os.unlink(src)
                except OSError:
                    pass
        try:
            os.chmod(final_path, 0o644)
        except OSError:
            pass
        size = _image_size(final_path)
        return {
            "mode": mode,
            "path": disp,
            "absolute_path": final_path,
            "width": size[0] if size else None,
            "height": size[1] if size else None,
            "bytes": os.path.getsize(final_path),
        }
    finally:
        try:
            shutil.rmtree(tmpdir, ignore_errors=True)
        except Exception:
            pass


# ============================================================ документы
def _local_tag(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def _attr_local(el, name: str) -> str:
    for k, v in el.attrib.items():
        if _local_tag(k) == name:
            return str(v)
    return ""


def _escape_html(s: str) -> str:
    return (
        str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def _inline_md(text: str) -> str:
    parts = re.split(r"(`[^`\n]+`)", text)
    out = []
    for part in parts:
        if part.startswith("`") and part.endswith("`") and len(part) >= 2:
            out.append("<code>" + _escape_html(part[1:-1]) + "</code>")
            continue
        s = _escape_html(part)
        s = re.sub(r"\*\*([^*\n]+)\*\*", r"<strong>\1</strong>", s)
        s = re.sub(r"__([^_\n]+)__", r"<strong>\1</strong>", s)
        s = re.sub(r"(?<![\w*])\*([^*\n]+)\*(?![\w*])", r"<em>\1</em>", s)
        s = re.sub(
            r"\[([^\]\n]+)\]\((https?://[^\s)]+|mailto:[^\s)]+)\)",
            r'<a href="\2">\1</a>', s,
        )
        out.append(s)
    return "".join(out)


def _md_to_html(md: str, title: str = "") -> str:
    lines = str(md).replace("\r\n", "\n").replace("\r", "\n").split("\n")
    blocks: list[str] = []
    list_kind: str | None = None
    i = 0

    def close_list():
        nonlocal list_kind
        if list_kind:
            blocks.append(f"</{list_kind}>")
            list_kind = None

    def split_table_row(line: str) -> list[str]:
        s = line.strip()
        if s.startswith("|"):
            s = s[1:]
        if s.endswith("|"):
            s = s[:-1]
        # учитываем экранированный \|
        cells = re.split(r"(?<!\\)\|", s)
        return [" ".join(c.replace("\\|", "|").strip().split()) for c in cells]

    while i < len(lines):
        line = lines[i]
        stripped = line.strip()
        if stripped.startswith("```"):
            close_list()
            lang = stripped[3:].strip()
            i += 1
            code_lines = []
            while i < len(lines) and not lines[i].strip().startswith("```"):
                code_lines.append(lines[i])
                i += 1
            i += 1
            cls = f' class="language-{_escape_html(lang)}"' if lang else ""
            blocks.append("<pre><code" + cls + ">" + _escape_html("\n".join(code_lines)) + "</code></pre>")
            continue
        if not stripped:
            close_list()
            i += 1
            continue
        m = re.match(r"^(#{1,6})\s+(.+)$", stripped)
        if m:
            close_list()
            level = len(m.group(1))
            blocks.append(f"<h{level}>{_inline_md(m.group(2).strip())}</h{level}>")
            i += 1
            continue
        if re.match(r"^([-*_])\s*\1\s*\1[\s\-*_]*$", stripped):
            close_list()
            blocks.append("<hr>")
            i += 1
            continue
        if stripped.startswith(">"):
            close_list()
            quote = []
            while i < len(lines) and lines[i].strip().startswith(">"):
                quote.append(lines[i].strip()[1:].lstrip())
                i += 1
            blocks.append("<blockquote><p>" + _inline_md(" ".join(quote)) + "</p></blockquote>")
            continue
        # таблица markdown
        if "|" in line and i + 1 < len(lines):
            nxt = lines[i + 1].strip()
            if re.match(r"^\|?[\s:\-|]+\|?$", nxt) and "-" in nxt and "|" in (line + nxt):
                close_list()
                header = split_table_row(line)
                sep_cells = split_table_row(nxt)
                if len(sep_cells) >= len(header) or len(header) >= 1:
                    i += 2
                    rows = []
                    while i < len(lines) and "|" in lines[i] and lines[i].strip():
                        rows.append(split_table_row(lines[i]))
                        i += 1
                    h = "".join(f"<th>{_inline_md(c)}</th>" for c in header)
                    body = "".join(
                        "<tr>" + "".join(f"<td>{_inline_md(c)}</td>" for c in r) + "</tr>"
                        for r in rows
                    )
                    blocks.append(f"<table border=\"1\" cellpadding=\"4\" cellspacing=\"0\"><thead><tr>{h}</tr></thead><tbody>{body}</tbody></table>")
                    continue
        mu = re.match(r"^\s*[-*+]\s+(.+)$", line)
        mo = re.match(r"^\s*\d+[.)]\s+(.+)$", line)
        if mu or mo:
            kind = "ul" if mu else "ol"
            if list_kind != kind:
                close_list()
                blocks.append(f"<{kind}>")
                list_kind = kind
            item = (mu or mo).group(1).strip()
            blocks.append(f"<li>{_inline_md(item)}</li>")
            i += 1
            continue
        close_list()
        para = [stripped]
        i += 1
        while i < len(lines):
            nl = lines[i]
            ns = nl.strip()
            if not ns:
                break
            if re.match(r"^(#{1,6})\s+", ns) or ns.startswith("```") or ns.startswith(">"):
                break
            if re.match(r"^\s*[-*+]\s+", nl) or re.match(r"^\s*\d+[.)]\s+", nl):
                break
            if "|" in nl and i + 1 < len(lines) and re.match(r"^\|?[\s:\-|]+\|?$", lines[i + 1].strip()):
                break
            para.append(ns)
            i += 1
        blocks.append("<p>" + _inline_md(" ".join(para)) + "</p>")
    close_list()
    body = "\n".join(b for b in blocks if b)
    safe_title = _escape_html(title) if title else ""
    return (
        "<!DOCTYPE html><html><head><meta charset=\"utf-8\">"
        + (f"<title>{safe_title}</title>" if safe_title else "")
        + "<style>"
        "body{font-family:'Noto Sans',Arial,sans-serif;font-size:11pt;line-height:1.45;color:#111;margin:0;}"
        "h1,h2,h3,h4{color:#111;margin:14pt 0 6pt;}h1{font-size:20pt;}h2{font-size:16pt;}h3{font-size:13pt;}"
        "p{margin:0 0 8pt;}ul,ol{margin:0 0 8pt 18pt;}li{margin:0 0 3pt;}"
        "code,pre{font-family:'Fira Mono','DejaVu Sans Mono',monospace;font-size:9.5pt;}"
        "pre{background:#f2f2f2;padding:8pt;white-space:pre-wrap;}"
        "code{background:#f2f2f2;padding:1pt 2pt;}"
        "table{border-collapse:collapse;margin:0 0 10pt;}th,td{border:1px solid #999;padding:3pt 6pt;text-align:left;}"
        "th{background:#eee;}blockquote{border-left:3px solid #bbb;margin:0 0 8pt;padding-left:8pt;color:#444;}"
        "</style></head><body>"
        + body + "</body></html>"
    )


def _looks_like_html(text: str) -> bool:
    s = str(text).lstrip().lower()
    return s.startswith("<!doctype html") or s.startswith("<html") or ("<body" in s and "</" in s)


def _html_to_text(text: str) -> str:
    s = str(text)
    s = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", s)
    s = re.sub(r"(?i)<br\s*/?>", "\n", s)
    s = re.sub(r"(?i)</(p|div|li|tr|h[1-6]|table|section|article)>", "\n", s)
    s = re.sub(r"(?i)</t[dh]>", " | ", s)
    s = re.sub(r"(?s)<[^>]+>", "", s)
    s = _html.unescape(s)
    lines = [" ".join(line.split()) for line in s.splitlines()]
    return "\n".join(line for line in lines if line)


def _read_docx_text(path: str) -> str:
    try:
        with zipfile.ZipFile(path) as z:
            names = set(z.namelist())
            if "word/document.xml" not in names:
                raise ToolError("в DOCX не найден word/document.xml")
            root = ET.fromstring(z.read("word/document.xml"))
    except zipfile.BadZipFile:
        raise ToolError("файл повреждён или не является DOCX")
    blocks: list[str] = []

    def para_text(p) -> str:
        parts: list[str] = []
        for node in p.iter():
            tag = _local_tag(node.tag)
            if tag == "t" and node.text:
                parts.append(node.text)
            elif tag == "tab":
                parts.append("\t")
            elif tag in ("br", "cr"):
                parts.append("\n")
        return "".join(parts)

    def add_block(el):
        tag = _local_tag(el.tag)
        if tag == "p":
            txt = para_text(el).rstrip()
            style = ""
            for n in el.iter():
                if _local_tag(n.tag) == "pStyle":
                    style = _attr_local(n, "val")
                    break
            prefix = ""
            st = style.lower()
            if st.startswith("heading") or st.startswith("заголовок"):
                m = re.search(r"(\d+)", style)
                lvl = max(1, min(6, int(m.group(1)))) if m else 1
                prefix = "#" * lvl + " "
            if txt.strip() or prefix:
                blocks.append(prefix + txt)
        elif tag == "tbl":
            rows: list[list[str]] = []
            for tr in el:
                if _local_tag(tr.tag) != "tr":
                    continue
                cells: list[str] = []
                for tc in tr:
                    if _local_tag(tc.tag) != "tc":
                        continue
                    ps = [
                        " ".join(para_text(p).split())
                        for p in tc.iter() if _local_tag(p.tag) == "p"
                    ]
                    cell = " ".join(x for x in ps if x).replace("|", "\\|")
                    cells.append(cell)
                if cells:
                    rows.append(cells)
            if rows:
                width = max(len(r) for r in rows)
                norm = [r + [""] * (width - len(r)) for r in rows]
                lines = ["| " + " | ".join(norm[0]) + " |",
                         "| " + " | ".join("---" for _ in range(width)) + " |"]
                lines += ["| " + " | ".join(r) + " |" for r in norm[1:]]
                blocks.append("\n".join(lines))
        elif tag in ("sdt", "sdtContent", "body", "tc"):
            for ch in el:
                add_block(ch)

    for el in root:
        add_block(el)
    return "\n\n".join(b for b in blocks if b.strip())


def _read_xlsx_text(path: str) -> str:
    try:
        with zipfile.ZipFile(path) as z:
            names = set(z.namelist())
            shared: list[str] = []
            if "xl/sharedStrings.xml" in names:
                sroot = ET.fromstring(z.read("xl/sharedStrings.xml"))
                for si in sroot:
                    if _local_tag(si.tag) == "si":
                        shared.append("".join(t.text or "" for t in si.iter() if _local_tag(t.tag) == "t"))
            wb = ET.fromstring(z.read("xl/workbook.xml"))
            rels: dict[str, str] = {}
            if "xl/_rels/workbook.xml.rels" in names:
                rroot = ET.fromstring(z.read("xl/_rels/workbook.xml.rels"))
                for rel in rroot:
                    if _local_tag(rel.tag) == "Relationship":
                        rels[rel.attrib.get("Id", "")] = rel.attrib.get("Target", "")
            sheets: list[tuple[str, str]] = []
            for sh in wb.iter():
                if _local_tag(sh.tag) == "sheet":
                    name = sh.attrib.get("name", "Sheet")
                    rid = ""
                    for k, v in sh.attrib.items():
                        if k.endswith("}id") or k == "id":
                            rid = v
                    target = rels.get(rid, "")
                    if target.startswith("/"):
                        target = target.lstrip("/")
                    elif target and not target.startswith("xl/"):
                        target = "xl/" + target
                    target = os.path.normpath(target).replace("\\", "/") if target else ""
                    if target in names:
                        sheets.append((name, target))
            if not sheets:
                xs = sorted(
                    n for n in names
                    if re.match(r"xl/worksheets/sheet\d+\.xml$", n)
                )
                sheets = [(f"Sheet{i + 1}", n) for i, n in enumerate(xs)]
            parts: list[str] = []
            total_rows = 0
            for sname, target in sheets:
                root = ET.fromstring(z.read(target))
                rows: list[list[str]] = []
                for row in root.iter():
                    if _local_tag(row.tag) != "row":
                        continue
                    vals: list[str] = []
                    for c in row:
                        if _local_tag(c.tag) != "c":
                            continue
                        ref = c.attrib.get("r", "")
                        col = 0
                        for ch in ref:
                            if ch.isalpha():
                                col = col * 26 + (ord(ch.upper()) - 64)
                            else:
                                break
                        idx = max(0, col - 1)
                        while len(vals) < idx:
                            vals.append("")
                        ctype = c.attrib.get("t", "")
                        val = ""
                        if ctype == "inlineStr":
                            val = "".join(t.text or "" for t in c.iter() if _local_tag(t.tag) == "t")
                        else:
                            v = next((ch for ch in c if _local_tag(ch.tag) == "v"), None)
                            if v is not None and v.text is not None:
                                val = v.text
                                if ctype == "s":
                                    try:
                                        val = shared[int(val)]
                                    except Exception:
                                        pass
                                elif ctype == "b":
                                    val = "TRUE" if val == "1" else "FALSE"
                        if idx < len(vals):
                            vals[idx] = str(val)
                        else:
                            while len(vals) < idx:
                                vals.append("")
                            vals.append(str(val))
                    while vals and vals[-1] == "":
                        vals.pop()
                    if vals:
                        rows.append(vals)
                total_rows += len(rows)
                if not rows:
                    continue
                width = max(len(r) for r in rows)
                shown = rows[:400]
                lines = []
                for r in shown:
                    r2 = r + [""] * (width - len(r))
                    lines.append(" | ".join(
                        str(x).replace("\n", " ").replace("|", "\\|") for x in r2
                    ))
                note = f" (показаны первые 400 из {len(rows)} строк)" if len(rows) > 400 else ""
                parts.append(f"## Лист: {sname}{note}\n" + "\n".join(lines))
            if not parts:
                return "(книга пустая)"
            return "\n\n".join(parts)
    except zipfile.BadZipFile:
        raise ToolError("файл повреждён или не является XLSX")


def _read_pptx_text(path: str) -> str:
    try:
        with zipfile.ZipFile(path) as z:
            slides = sorted(
                (n for n in z.namelist() if re.match(r"ppt/slides/slide\d+\.xml$", n)),
                key=lambda n: int(re.search(r"(\d+)", os.path.basename(n)).group(1)),
            )
            if not slides:
                raise ToolError("в PPTX не найдены слайды")
            out = []
            for i, n in enumerate(slides, 1):
                root = ET.fromstring(z.read(n))
                paras: list[str] = []
                for p in root.iter():
                    if _local_tag(p.tag) == "p":
                        txt = "".join(t.text or "" for t in p.iter() if _local_tag(t.tag) == "t").strip()
                        if txt:
                            paras.append(txt)
                if not paras:
                    paras = [t.text.strip() for t in root.iter() if _local_tag(t.tag) == "t" and t.text and t.text.strip()]
                out.append(f"## Слайд {i}\n" + "\n".join(paras))
            return "\n\n".join(out)
    except zipfile.BadZipFile:
        raise ToolError("файл повреждён или не является PPTX")


def _read_odf_text(path: str) -> str:
    try:
        with zipfile.ZipFile(path) as z:
            if "content.xml" not in z.namelist():
                raise ToolError("в ODF не найден content.xml")
            root = ET.fromstring(z.read("content.xml"))
    except zipfile.BadZipFile:
        raise ToolError("файл повреждён или не является ODF")
    blocks: list[str] = []

    def walk(el):
        tag = _local_tag(el.tag)
        if tag in ("p", "h"):
            txt = " ".join("".join(el.itertext()).split())
            if txt:
                prefix = "" if tag == "p" else "## "
                blocks.append(prefix + txt)
            return
        if tag == "table":
            rows = []
            for tr in el:
                if _local_tag(tr.tag) != "table-row":
                    continue
                cells = []
                for tc in tr:
                    ttag = _local_tag(tc.tag)
                    if ttag not in ("table-cell", "covered-table-cell"):
                        continue
                    txt = " ".join("".join(tc.itertext()).split())
                    cells.append(txt.replace("|", "\\|"))
                while cells and cells[-1] == "":
                    cells.pop()
                if cells:
                    rows.append(cells)
            if rows:
                width = max(len(r) for r in rows)
                norm = [r + [""] * (width - len(r)) for r in rows]
                lines = ["| " + " | ".join(norm[0]) + " |",
                         "| " + " | ".join("---" for _ in range(width)) + " |"]
                lines += ["| " + " | ".join(r) + " |" for r in norm[1:]]
                blocks.append("\n".join(lines))
            return
        for ch in el:
            walk(ch)

    walk(root)
    return "\n\n".join(b for b in blocks if b.strip())


def _read_pdf_text(path: str, pages: str | None = None) -> str:
    pdftotext = shutil.which("pdftotext")
    if not pdftotext:
        raise ToolError("pdftotext не найден (установите poppler-utils)")
    cmd = [pdftotext, "-layout"]
    if pages:
        m = re.match(r"^\s*(\d+)\s*(?:-\s*(\d+))?\s*$", str(pages))
        if m:
            first = int(m.group(1))
            last = int(m.group(2) or first)
            cmd += ["-f", str(first), "-l", str(max(first, last))]
    cmd += [path, "-"]
    try:
        r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=90)
    except subprocess.TimeoutExpired:
        raise ToolError("pdftotext превысил время ожидания")
    if r.returncode != 0:
        raise ToolError("pdftotext: " + (r.stderr or b"").decode("utf-8", "replace").strip()[:200])
    return r.stdout.decode("utf-8", "replace")


def _pdf_pages(path: str) -> int | None:
    exe = shutil.which("pdfinfo")
    if not exe:
        return None
    try:
        r = subprocess.run([exe, path], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=10, text=True)
        if r.returncode == 0:
            m = re.search(r"(?m)^Pages:\s*(\d+)", r.stdout)
            if m:
                return int(m.group(1))
    except Exception:
        pass
    return None


def _soffice_convert(src: str, target_ext: str, out_path: str, timeout: int = 150) -> str:
    soffice = shutil.which("soffice") or shutil.which("libreoffice")
    if not soffice:
        raise ToolError("LibreOffice (soffice) не найден — конвертация документов недоступна")
    target_ext = target_ext.lower().lstrip(".")
    specs = {
        "pdf": "pdf",
        "docx": "docx:Office Open XML Text",
        "odt": "odt",
        "rtf": "rtf",
        "xlsx": "xlsx:Calc MS Excel 2007 XML",
        "ods": "ods",
    }
    spec = specs.get(target_ext)
    if not spec:
        raise ToolError(f"конвертация в .{target_ext} не поддерживается LibreOffice-обёрткой")
    src_ext = os.path.splitext(src)[1].lower().lstrip(".") or "bin"
    with tempfile.TemporaryDirectory(prefix="ornit_lo_") as td:
        profile = os.path.join(td, "profile")
        work = os.path.join(td, "work")
        os.makedirs(profile, exist_ok=True)
        os.makedirs(work, exist_ok=True)
        staged = os.path.join(work, "input." + src_ext)
        try:
            shutil.copy2(src, staged)
        except OSError as e:
            raise ToolError(f"не удалось подготовить файл: {e}")
        env = dict(os.environ)
        env.setdefault("HOME", os.path.expanduser("~"))
        cmd = [
            soffice, "--headless", "--norestore", "--nolockcheck",
            f"-env:UserInstallation=file://{profile}",
            "--convert-to", spec, "--outdir", work, staged,
        ]
        try:
            r = subprocess.run(
                cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout, env=env,
            )
        except subprocess.TimeoutExpired:
            raise ToolError("LibreOffice не успел сконвертировать документ")
        expected = os.path.join(work, "input." + target_ext)
        produced = expected if os.path.isfile(expected) else None
        if produced is None:
            for n in os.listdir(work):
                if n.lower().endswith("." + target_ext) and n != os.path.basename(staged):
                    produced = os.path.join(work, n)
                    break
        if produced is None:
            err = (r.stderr or r.stdout or b"").decode("utf-8", "replace").strip()
            raise ToolError(f"LibreOffice не создал .{target_ext}: {err[:300]}")
        parent = os.path.dirname(out_path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        shutil.copy2(produced, out_path)
    return out_path


def _doc_extract(path: str, pages: str | None = None) -> dict:
    ext = os.path.splitext(path)[1].lower().lstrip(".")
    if ext == "pdf":
        text = _read_pdf_text(path, pages=pages)
        info = {
            "format": "pdf", "pages": _pdf_pages(path), "scanned_hint": False,
        }
        if not text.strip():
            info["scanned_hint"] = True
            info["hint"] = (
                "Текст в PDF не извлечён — возможно, это скан или изображения. "
                "Сконвертируй страницу в PNG (document convert или pdftoppm) и вызови ocr_image/read_image."
            )
        return {"text": text, **info}
    if ext == "docx":
        return {"format": "docx", "text": _read_docx_text(path)}
    if ext in ("xlsx", "xlsm"):
        return {"format": ext, "text": _read_xlsx_text(path)}
    if ext == "pptx":
        return {"format": "pptx", "text": _read_pptx_text(path)}
    if ext in ("odt", "ods", "odp"):
        return {"format": ext, "text": _read_odf_text(path)}
    if ext in ("csv", "tsv"):
        with open(path, "r", encoding="utf-8", errors="replace", newline="") as f:
            raw = f.read(4 * 1024 * 1024)
        rows = []
        try:
            delim = "\t" if ext == "tsv" else ","
            rows = list(csv.reader(io.StringIO(raw), delimiter=delim))
            text = "\n".join(" | ".join(str(c).replace("\n", " ") for c in r) for r in rows[:500])
        except Exception:
            text = raw
        return {"format": ext, "text": text, "rows": len(rows)}
    if ext in ("txt", "md", "markdown", "log", "json", "xml", "yaml", "yml", "ini", "conf", "py", "js", "css", "sh"):
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return {"format": ext, "text": f.read(4 * 1024 * 1024)}
    if ext in ("html", "htm"):
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return {"format": ext, "text": _html_to_text(f.read(4 * 1024 * 1024))}
    if ext == "rtf":
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            raw = f.read(4 * 1024 * 1024)
        # простой разбор RTF без внешних библиотек
        s = re.sub(r"\\par[d]?\b", "\n", raw)
        s = re.sub(r"\\'([0-9a-fA-F]{2})", lambda m: bytes([int(m.group(1), 16)]).decode("cp1251", "replace"), s)
        s = re.sub(r"\\u(-?\d+)\??", lambda m: chr(int(m.group(1)) & 0xFFFF), s)
        s = re.sub(r"\{\\\*?[^{}]*\}", "", s)
        s = re.sub(r"\\[a-zA-Z]+-?\d* ?", "", s)
        s = s.replace("{", "").replace("}", "")
        return {"format": "rtf", "text": s.strip()}
    # неизвестный формат: пробуем текстом
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            raw = f.read(1024 * 1024)
        if "\x00" not in raw:
            return {"format": ext or "txt", "text": raw}
    except Exception:
        pass
    raise ToolError(f"формат файла не поддерживается: .{ext}")


def _markdown_table_to_csv(content: str) -> str | None:
    lines = content.strip("\n").splitlines()
    table_lines = [ln for ln in lines if "|" in ln and ln.strip()]
    if len(table_lines) < 2:
        return None
    parsed = []
    for ln in table_lines:
        s = ln.strip()
        if s.startswith("|"):
            s = s[1:]
        if s.endswith("|"):
            s = s[:-1]
        cells = [c.strip() for c in re.split(r"(?<!\\)\|", s)]
        if all(re.match(r"^:?-{2,}:?$", c.replace(" ", "")) for c in cells if c):
            continue
        parsed.append([c.replace("\\|", "|") for c in cells])
    if not parsed:
        return None
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    for row in parsed:
        w.writerow(row)
    return buf.getvalue()


def _write_created_document(out_path: str, content: str, fmt: str | None = None) -> dict:
    ext = os.path.splitext(out_path)[1].lower().lstrip(".")
    if not ext:
        ext = (fmt or "txt").lower().lstrip(".")
        out_path += "." + ext
    parent = os.path.dirname(out_path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    if ext in ("txt", "md", "markdown", "csv", "tsv", "json", "xml", "log", "py", "sh"):
        with open(out_path, "w", encoding="utf-8") as f:
            f.write(content)
    elif ext in ("html", "htm"):
        html = content if _looks_like_html(content) else _md_to_html(content)
        with open(out_path, "w", encoding="utf-8") as f:
            f.write(html)
    elif ext in ("pdf", "docx", "odt", "rtf"):
        with tempfile.TemporaryDirectory(prefix="ornit_make_") as td:
            html_path = os.path.join(td, "input.html")
            html = content if _looks_like_html(content) else _md_to_html(content)
            with open(html_path, "w", encoding="utf-8") as f:
                f.write(html)
            _soffice_convert(html_path, ext, out_path)
    elif ext in ("xlsx", "ods"):
        if "|" in content and "\n" in content:
            csv_text = _markdown_table_to_csv(content)
        else:
            csv_text = content
        if csv_text is None:
            csv_text = content
        with tempfile.TemporaryDirectory(prefix="ornit_make_") as td:
            csv_path = os.path.join(td, "input.csv")
            with open(csv_path, "w", encoding="utf-8") as f:
                f.write(csv_text)
            _soffice_convert(csv_path, ext, out_path)
    else:
        raise ToolError(f"создание файлов .{ext} не поддерживается (txt, md, html, pdf, docx, odt, rtf, xlsx, ods, csv)")
    return {"path": out_path, "format": ext, "bytes": os.path.getsize(out_path)}


def _convert_document(src: str, out_path: str) -> dict:
    sext = os.path.splitext(src)[1].lower().lstrip(".")
    text = os.path.splitext(out_path)[1].lower().lstrip(".")
    if not text:
        raise ToolError("укажи output_path с расширением (или параметр format)")
    if sext == text:
        if os.path.abspath(src) != os.path.abspath(out_path):
            shutil.copy2(src, out_path)
        return {"path": out_path, "from": sext, "to": text, "bytes": os.path.getsize(out_path)}
    parent = os.path.dirname(out_path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    if text in ("txt", "md", "markdown"):
        extracted = _doc_extract(src)
        content = extracted.get("text") or ""
        with open(out_path, "w", encoding="utf-8") as f:
            f.write(content)
        return {"path": out_path, "from": sext, "to": text, "chars": len(content)}
    if text in ("csv", "tsv"):
        if sext in ("xlsx", "xlsm", "ods", "csv", "tsv"):
            extracted = _doc_extract(src)
            content = extracted.get("text") or ""
            if text == "tsv":
                content = content.replace(" | ", "\t")
            else:
                content = content.replace(" | ", ",")
        else:
            content = _doc_extract(src).get("text") or ""
        with open(out_path, "w", encoding="utf-8") as f:
            f.write(content)
        return {"path": out_path, "from": sext, "to": text, "chars": len(content)}
    if text in ("html", "htm"):
        if sext in ("md", "markdown", "txt"):
            with open(src, "r", encoding="utf-8", errors="replace") as f:
                raw = f.read()
            html = _md_to_html(raw) if sext in ("md", "markdown") else (
                "<!DOCTYPE html><html><head><meta charset=\"utf-8\"></head><body><pre>"
                + _escape_html(raw) + "</pre></body></html>"
            )
        elif sext in ("html", "htm"):
            shutil.copy2(src, out_path)
            return {"path": out_path, "from": sext, "to": text, "bytes": os.path.getsize(out_path)}
        else:
            raw = _doc_extract(src).get("text") or ""
            html = _md_to_html(raw)
        with open(out_path, "w", encoding="utf-8") as f:
            f.write(html)
        return {"path": out_path, "from": sext, "to": text, "chars": len(html)}
    if text in ("pdf", "docx", "odt", "rtf"):
        if sext in ("md", "markdown", "txt"):
            with open(src, "r", encoding="utf-8", errors="replace") as f:
                raw = f.read()
            with tempfile.TemporaryDirectory(prefix="ornit_conv_") as td:
                hp = os.path.join(td, "input.html")
                with open(hp, "w", encoding="utf-8") as f:
                    f.write(_md_to_html(raw) if sext in ("md", "markdown") else (
                        "<!DOCTYPE html><html><head><meta charset=\"utf-8\"></head><body><pre>"
                        + _escape_html(raw) + "</pre></body></html>"
                    ))
                _soffice_convert(hp, text, out_path)
        elif sext in ("html", "htm"):
            _soffice_convert(src, text, out_path)
        elif sext in ("pdf",):
            if text == "pdf":
                shutil.copy2(src, out_path)
            else:
                raw = _read_pdf_text(src)
                with tempfile.TemporaryDirectory(prefix="ornit_conv_") as td:
                    hp = os.path.join(td, "input.html")
                    with open(hp, "w", encoding="utf-8") as f:
                        f.write(_md_to_html(raw))
                    _soffice_convert(hp, text, out_path)
        elif sext in ("csv", "tsv"):
            # CSV -> PDF/DOCX: сначала в xlsx, затем в нужный формат
            if text == "pdf":
                _soffice_convert(src, "pdf", out_path)
            else:
                with tempfile.TemporaryDirectory(prefix="ornit_conv_") as td:
                    xp = os.path.join(td, "mid.xlsx")
                    _soffice_convert(src, "xlsx", xp)
                    _soffice_convert(xp, text, out_path)
        elif sext in ("docx", "odt", "rtf", "xlsx", "ods", "pptx", "odp", "ppt", "xls"):
            _soffice_convert(src, text, out_path)
        else:
            raise ToolError(f"конвертация .{sext} -> .{text} не поддерживается")
        return {"path": out_path, "from": sext, "to": text, "bytes": os.path.getsize(out_path)}
    if text in ("xlsx", "ods"):
        if sext in ("csv", "tsv"):
            _soffice_convert(src, text, out_path)
        elif sext in ("xlsx", "ods"):
            _soffice_convert(src, text, out_path)
        elif sext in ("md", "markdown", "txt"):
            with open(src, "r", encoding="utf-8", errors="replace") as f:
                raw = f.read()
            csv_text = _markdown_table_to_csv(raw)
            if csv_text is None:
                csv_text = "\n".join("," + line for line in raw.splitlines())
            with tempfile.TemporaryDirectory(prefix="ornit_conv_") as td:
                cp = os.path.join(td, "input.csv")
                with open(cp, "w", encoding="utf-8") as f:
                    f.write(csv_text)
                _soffice_convert(cp, text, out_path)
        elif sext in ("html", "htm", "docx", "odt", "pdf"):
            raw = _doc_extract(src).get("text") or ""
            csv_text = _markdown_table_to_csv(raw) or "\n".join("," + line for line in raw.splitlines())
            with tempfile.TemporaryDirectory(prefix="ornit_conv_") as td:
                cp = os.path.join(td, "input.csv")
                with open(cp, "w", encoding="utf-8") as f:
                    f.write(csv_text)
                _soffice_convert(cp, text, out_path)
        else:
            raise ToolError(f"конвертация .{sext} -> .{text} не поддерживается")
        return {"path": out_path, "from": sext, "to": text, "bytes": os.path.getsize(out_path)}
    raise ToolError(f"конвертация в .{text} не поддерживается")


def _parse_pages_spec(spec: str, page_count: int) -> list[int]:
    pages: list[int] = []
    for part in str(spec or "").split(","):
        part = part.strip()
        if not part:
            continue
        m = re.match(r"^(\d+)\s*-\s*(\d+)$", part)
        if m:
            a, b = int(m.group(1)), int(m.group(2))
            if a > b:
                a, b = b, a
            for p in range(a, b + 1):
                if 1 <= p <= page_count and p not in pages:
                    pages.append(p)
        elif part.isdigit():
            p = int(part)
            if 1 <= p <= page_count and p not in pages:
                pages.append(p)
        else:
            raise ToolError(f"непонятный диапазон страниц: {part}")
    return pages


def _tool_document(args: dict, ctx: Sandbox) -> dict:
    action = str(args.get("action") or "read").strip().lower()
    if action in ("read", "extract", "open", "show"):
        real = ctx.resolve(args.get("path"))
        disp = ctx.display(real)
        if not os.path.isfile(real):
            raise ToolError(f"файл не найден: {disp}")
        extracted = _doc_extract(real, pages=args.get("pages"))
        text = extracted.pop("text", "") or ""
        total_chars = len(text)
        max_chars = max(300, min(_as_int(args.get("max_chars"), 14000), 40000))
        truncated = len(text) > max_chars
        if truncated:
            text = text[:max_chars].rstrip() + "\n…[обрезано]"
        out = {
            "action": "read", "path": disp, "content": text,
            "total_chars": total_chars, "truncated": truncated,
        }
        out.update(extracted)
        return out
    if action in ("create", "write", "make", "new"):
        raw = args.get("path") or args.get("output_path")
        if not raw:
            raise ToolError("нужен параметр path — путь создаваемого файла")
        real = ctx.resolve(raw)
        disp = ctx.display(real)
        content = args.get("content")
        if content is None:
            raise ToolError("нужен параметр content — содержимое документа (Markdown, текст, HTML или CSV)")
        if not isinstance(content, str):
            content = str(content)
        res = _write_created_document(real, content, fmt=args.get("format"))
        res.update({"action": "create", "path": disp})
        return res
    if action in ("convert", "save_as", "export"):
        real = ctx.resolve(args.get("path"))
        disp = ctx.display(real)
        if not os.path.isfile(real):
            raise ToolError(f"файл не найден: {disp}")
        out_raw = args.get("output_path") or args.get("output")
        fmt = str(args.get("format") or "").strip().lower().lstrip(".")
        if out_raw:
            out_real = ctx.resolve(out_raw)
        elif fmt:
            out_real = os.path.splitext(real)[0] + "." + fmt
        else:
            raise ToolError("укажи output_path или format (например pdf, docx, txt, xlsx)")
        if os.path.isdir(out_real):
            out_real = os.path.join(out_real, os.path.splitext(os.path.basename(real))[0] + "." + (fmt or "pdf"))
        res = _convert_document(real, out_real)
        res.update({"action": "convert", "path": disp, "output": ctx.display(out_real)})
        return res
    if action in ("merge", "merge_pdf", "combine"):
        raw_paths = args.get("paths") or args.get("files")
        if not isinstance(raw_paths, list) or len(raw_paths) < 2:
            raise ToolError("нужен список paths из двух и более PDF-файлов")
        out_raw = args.get("output_path") or args.get("output")
        if not out_raw:
            raise ToolError("нужен параметр output_path — путь итогового PDF")
        pdfunite = shutil.which("pdfunite")
        if not pdfunite:
            raise ToolError("pdfunite не найден (установите poppler-utils)")
        resolved = []
        for p in raw_paths:
            rp = ctx.resolve(p)
            if not os.path.isfile(rp):
                raise ToolError(f"файл не найден: {ctx.display(rp)}")
            if os.path.splitext(rp)[1].lower() != ".pdf":
                raise ToolError(f"не PDF: {ctx.display(rp)}")
            resolved.append(rp)
        out_real = ctx.resolve(out_raw)
        parent = os.path.dirname(out_real)
        if parent:
            os.makedirs(parent, exist_ok=True)
        r = subprocess.run(
            [pdfunite] + resolved + [out_real],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60,
        )
        if r.returncode != 0:
            raise ToolError("pdfunite: " + (r.stderr or b"").decode("utf-8", "replace").strip()[:200])
        return {
            "action": "merge", "output": ctx.display(out_real),
            "sources": [ctx.display(x) for x in resolved],
            "pages": _pdf_pages(out_real), "bytes": os.path.getsize(out_real),
        }
    if action in ("split", "split_pdf", "extract_pages"):
        real = ctx.resolve(args.get("path"))
        disp = ctx.display(real)
        if not os.path.isfile(real) or os.path.splitext(real)[1].lower() != ".pdf":
            raise ToolError(f"нужен PDF-файл: {disp}")
        pdfseparate = shutil.which("pdfseparate")
        pdfunite = shutil.which("pdfunite")
        if not pdfseparate:
            raise ToolError("pdfseparate не найден (установите poppler-utils)")
        pc = _pdf_pages(real)
        if pc is None:
            pc = 100000
        pages_spec = str(args.get("pages") or "").strip()
        if pages_spec:
            pages = _parse_pages_spec(pages_spec, pc)
            if not pages:
                raise ToolError("не выбрано ни одной страницы")
            out_raw = args.get("output_path") or args.get("output")
            if out_raw:
                out_real = ctx.resolve(out_raw)
            else:
                out_real = os.path.splitext(real)[0] + f"-pages-{pages[0]}-{pages[-1]}.pdf"
            parent = os.path.dirname(out_real)
            if parent:
                os.makedirs(parent, exist_ok=True)
            if len(pages) == 1:
                r = subprocess.run(
                    [pdfseparate, "-f", str(pages[0]), "-l", str(pages[0]), real,
                     out_real],
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60,
                )
                if r.returncode != 0 or not os.path.isfile(out_real):
                    # pdfseparate требует %d в шаблоне; делаем через временный файл
                    with tempfile.TemporaryDirectory(prefix="ornit_pdf_") as td:
                        tpl = os.path.join(td, "p-%d.pdf")
                        r = subprocess.run(
                            [pdfseparate, "-f", str(pages[0]), "-l", str(pages[0]), real, tpl],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60,
                        )
                        produced = os.path.join(td, f"p-{pages[0]}.pdf")
                        if r.returncode != 0 or not os.path.isfile(produced):
                            raise ToolError("pdfseparate: " + (r.stderr or b"").decode("utf-8", "replace").strip()[:200])
                        shutil.copy2(produced, out_real)
            else:
                if not pdfunite:
                    raise ToolError("pdfunite не найден (установите poppler-utils)")
                with tempfile.TemporaryDirectory(prefix="ornit_pdf_") as td:
                    tmp_files = []
                    for p in pages:
                        tpl = os.path.join(td, f"p{p}-%d.pdf")
                        r = subprocess.run(
                            [pdfseparate, "-f", str(p), "-l", str(p), real, tpl],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60,
                        )
                        produced = os.path.join(td, f"p{p}-{p}.pdf")
                        if r.returncode != 0 or not os.path.isfile(produced):
                            raise ToolError("pdfseparate: " + (r.stderr or b"").decode("utf-8", "replace").strip()[:200])
                        tmp_files.append(produced)
                    r = subprocess.run(
                        [pdfunite] + tmp_files + [out_real],
                        stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60,
                    )
                    if r.returncode != 0:
                        raise ToolError("pdfunite: " + (r.stderr or b"").decode("utf-8", "replace").strip()[:200])
            return {
                "action": "split", "path": disp, "output": ctx.display(out_real),
                "pages": pages, "bytes": os.path.getsize(out_real),
            }
        # разбить на отдельные страницы
        out_raw = args.get("output_path") or args.get("output")
        base = os.path.basename(os.path.splitext(real)[0])
        if out_raw:
            out_dir = ctx.resolve(out_raw)
        else:
            ws = ctx.workspace
            out_dir = os.path.join(ws, base + "_pages")
        os.makedirs(out_dir, exist_ok=True)
        tpl = os.path.join(out_dir, base + "-page-%d.pdf")
        r = subprocess.run(
            [pdfseparate, real, tpl],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120,
        )
        if r.returncode != 0:
            raise ToolError("pdfseparate: " + (r.stderr or b"").decode("utf-8", "replace").strip()[:200])
        files = sorted(
            [os.path.join(out_dir, n) for n in os.listdir(out_dir)
             if re.match(re.escape(base) + r"-page-\d+\.pdf$", n)],
            key=lambda p: int(re.search(r"-page-(\d+)\.pdf$", p).group(1)),
        )
        return {
            "action": "split", "path": disp, "output_dir": ctx.display(out_dir),
            "pages": len(files), "files": [ctx.display(x) for x in files[:50]],
        }
    raise ToolError(f"неизвестное действие document: {action} (read, create, convert, merge, split)")


# ============================================================ архивы
def _find_7z() -> str | None:
    for name in ("7zz", "7z", "7za"):
        p = shutil.which(name)
        if p:
            return p
    for p in (
        os.path.expanduser("~/.local/bin/7z"),
        os.path.expanduser("~/.local/opt/7zip/7z"),
        "/usr/lib/7zip/7z",
    ):
        if os.path.isfile(p) and os.access(p, os.X_OK):
            return p
    return None


def _archive_kind(path: str) -> str:
    low = path.lower()
    if low.endswith(".zip"):
        return "zip"
    if low.endswith((".tar.gz", ".tgz")):
        return "tar.gz"
    if low.endswith((".tar.bz2", ".tbz2", ".tbz")):
        return "tar.bz2"
    if low.endswith((".tar.xz", ".txz")):
        return "tar.xz"
    if low.endswith(".tar"):
        return "tar"
    if low.endswith(".7z"):
        return "7z"
    if low.endswith(".rar"):
        return "rar"
    raise ToolError("неизвестный формат архива (поддерживаются zip, tar, tar.gz, tar.bz2, tar.xz, 7z, rar)")


def _safe_extract_target(out_dir: str, name: str) -> str:
    clean = str(name or "").replace("\\", "/")
    if clean.startswith("/") or re.match(r"^[A-Za-z]:", clean) or "\x00" in clean:
        raise ToolError(f"небезопасный путь в архиве: {name}")
    parts = [p for p in clean.split("/") if p not in ("", ".")]
    if any(p == ".." for p in parts):
        raise ToolError(f"небезопасный путь в архиве: {name}")
    target = os.path.realpath(os.path.join(out_dir, *parts)) if parts else out_dir
    if not _within(target, out_dir):
        raise ToolError(f"путь выходит за пределы папки распаковки: {name}")
    return target


def _7z_entries(seven: str, archive: str, password: str | None = None) -> list[dict]:
    cmd = [seven, "l", "-ba", "-slt"]
    if password:
        cmd.append("-p" + password)
    cmd.append(archive)
    r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
    out = r.stdout.decode("utf-8", "replace")
    if r.returncode != 0:
        err = (r.stderr or b"").decode("utf-8", "replace").strip()
        raise ToolError(f"7z не смог прочитать архив: {err[:200]}")
    entries = []
    cur: dict = {}

    def flush():
        if cur.get("path"):
            entries.append(dict(cur))
            cur.clear()

    for line in out.splitlines():
        if line.startswith("Path = "):
            flush()
            cur["path"] = line[7:]
        elif line.startswith("Size = "):
            try:
                cur["size"] = int(line[7:].strip() or 0)
            except ValueError:
                cur["size"] = 0
        elif line.startswith("Packed Size = "):
            try:
                cur["packed_size"] = int(line[14:].strip() or 0)
            except ValueError:
                pass
        elif line.startswith("Attributes = "):
            attr = line[13:].strip()
            cur["is_dir"] = attr.startswith("D")
        elif line.strip() == "":
            flush()
    flush()
    return entries


def _iter_arcnames(real_paths: list[str], ws: str, base_dir: str | None) -> tuple[str, list[tuple[str, str, bool]]]:
    if base_dir:
        base = _norm_root(base_dir)
        if not os.path.isdir(base):
            raise ToolError(f"base_dir не папка: {base_dir}")
    elif all(_within(rp, ws) for rp in real_paths):
        base = ws
    else:
        parents = [rp if os.path.isdir(rp) else os.path.dirname(rp) for rp in real_paths]
        base = os.path.commonpath(parents) if len(parents) > 1 else parents[0]

    def arc_of(rp: str) -> str:
        if _within(rp, base):
            rel = os.path.relpath(rp, base).replace(os.sep, "/")
            return rel if rel != "." else ""
        if _within(rp, ws):
            return os.path.relpath(rp, ws).replace(os.sep, "/")
        return os.path.basename(rp)

    entries: list[tuple[str, str, bool]] = []
    for rp in real_paths:
        arc = arc_of(rp)
        if os.path.isdir(rp):
            for root, dirs, files in os.walk(rp):
                dirs[:] = [d for d in dirs if not os.path.islink(os.path.join(root, d))]
                rel_dir = os.path.relpath(root, rp).replace(os.sep, "/")
                a_dir = arc if rel_dir == "." else (f"{arc}/{rel_dir}" if arc else rel_dir)
                if a_dir:
                    entries.append((root, a_dir, True))
                for fn in files:
                    fp = os.path.join(root, fn)
                    if os.path.islink(fp) or not os.path.isfile(fp):
                        continue
                    a_file = f"{a_dir}/{fn}" if a_dir else fn
                    entries.append((fp, a_file, False))
        elif os.path.isfile(rp):
            if os.path.islink(rp):
                continue
            entries.append((rp, arc or os.path.basename(rp), False))
    return base, entries


def _tool_archive(args: dict, ctx: Sandbox) -> dict:
    action = str(args.get("action") or "list").strip().lower()
    if action in ("list", "ls", "show", "inspect"):
        real = ctx.resolve(args.get("path"))
        disp = ctx.display(real)
        if not os.path.isfile(real):
            raise ToolError(f"архив не найден: {disp}")
        kind = _archive_kind(real)
        entries: list[dict] = []
        if kind == "zip":
            try:
                with zipfile.ZipFile(real) as z:
                    for info in z.infolist():
                        entries.append({
                            "path": info.filename, "size": info.file_size,
                            "compressed": info.compress_size,
                            "is_dir": info.is_dir(),
                        })
            except zipfile.BadZipFile:
                raise ToolError("файл повреждён или не является ZIP")
        elif kind.startswith("tar"):
            try:
                with tarfile.open(real, "r:*") as tf:
                    for m in tf.getmembers():
                        entries.append({
                            "path": m.name, "size": m.size,
                            "is_dir": m.isdir(), "is_link": m.issym() or m.islnk(),
                        })
            except tarfile.TarError as e:
                raise ToolError(f"не удалось прочитать tar: {e}")
        else:
            seven = _find_7z()
            if not seven:
                raise ToolError("для .7z/.rar нужен 7z (установите 7zip)")
            raw_entries = _7z_entries(seven, real, args.get("password"))
            for e in raw_entries:
                entries.append({
                    "path": e.get("path", ""), "size": e.get("size", 0),
                    "is_dir": bool(e.get("is_dir")), "is_link": False,
                })
        max_entries = max(1, min(_as_int(args.get("limit"), 300), 2000))
        return {
            "action": "list", "path": disp, "format": kind,
            "count": len(entries), "truncated": len(entries) > max_entries,
            "entries": entries[:max_entries],
        }
    if action in ("extract", "unpack", "unzip", "decompress"):
        real = ctx.resolve(args.get("path"))
        disp = ctx.display(real)
        if not os.path.isfile(real):
            raise ToolError(f"архив не найден: {disp}")
        kind = _archive_kind(real)
        out_raw = args.get("output_dir") or args.get("output") or args.get("destination")
        if out_raw:
            out_dir = ctx.resolve(out_raw)
        else:
            stem = os.path.basename(real)
            for suffix in (".tar.gz", ".tar.bz2", ".tar.xz", ".tgz", ".tbz2", ".txz", ".zip", ".tar", ".7z", ".rar"):
                if stem.lower().endswith(suffix):
                    stem = stem[:-len(suffix)]
                    break
            out_dir = os.path.join(ctx.workspace, stem)
        os.makedirs(out_dir, exist_ok=True)
        out_real = os.path.realpath(out_dir)
        extracted: list[str] = []
        skipped = 0
        if kind == "zip":
            try:
                with zipfile.ZipFile(real) as z:
                    for info in z.infolist():
                        target = _safe_extract_target(out_real, info.filename)
                        if info.is_dir():
                            os.makedirs(target, exist_ok=True)
                            continue
                        mode = (info.external_attr >> 16) & 0o170000
                        if mode == 0o120000:
                            skipped += 1
                            continue
                        os.makedirs(os.path.dirname(target), exist_ok=True)
                        with z.open(info) as src, open(target, "wb") as dst:
                            shutil.copyfileobj(src, dst, 1024 * 1024)
                        perm = (info.external_attr >> 16) & 0o777
                        if perm:
                            try:
                                os.chmod(target, perm)
                            except OSError:
                                pass
                        extracted.append(os.path.relpath(target, out_real).replace(os.sep, "/"))
            except zipfile.BadZipFile:
                raise ToolError("файл повреждён или не является ZIP")
        elif kind.startswith("tar"):
            try:
                with tarfile.open(real, "r:*") as tf:
                    for m in tf:
                        target = _safe_extract_target(out_real, m.name)
                        if m.isdir():
                            os.makedirs(target, exist_ok=True)
                            continue
                        if not m.isfile() or m.issym() or m.islnk():
                            skipped += 1
                            continue
                        os.makedirs(os.path.dirname(target), exist_ok=True)
                        src = tf.extractfile(m)
                        if src is None:
                            skipped += 1
                            continue
                        with src, open(target, "wb") as dst:
                            shutil.copyfileobj(src, dst, 1024 * 1024)
                        if m.mode:
                            try:
                                os.chmod(target, m.mode & 0o777)
                            except OSError:
                                pass
                        extracted.append(os.path.relpath(target, out_real).replace(os.sep, "/"))
            except tarfile.TarError as e:
                raise ToolError(f"не удалось распаковать tar: {e}")
        else:
            seven = _find_7z()
            if not seven:
                raise ToolError("для .7z/.rar нужен 7z (установите 7zip)")
            for e in _7z_entries(seven, real, args.get("password")):
                path = e.get("path") or ""
                if path:
                    _safe_extract_target(out_real, path)
            cmd = [seven, "x", "-y", "-bd", f"-o{out_real}"]
            if args.get("password"):
                cmd.append("-p" + str(args["password"]))
            cmd.append(real)
            r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=180)
            if r.returncode != 0:
                err = (r.stderr or r.stdout or b"").decode("utf-8", "replace").strip()
                raise ToolError(f"7z не смог распаковать: {err[:300]}")
            for root, _dirs, files in os.walk(out_real):
                for fn in files:
                    fp = os.path.join(root, fn)
                    extracted.append(os.path.relpath(fp, out_real).replace(os.sep, "/"))
        return {
            "action": "extract", "path": disp, "format": kind,
            "output_dir": ctx.display(out_real),
            "files": len(extracted), "skipped": skipped,
            "sample": extracted[:150],
        }
    if action in ("create", "pack", "compress", "zip"):
        raw_paths = args.get("paths") or args.get("files") or args.get("sources")
        if isinstance(raw_paths, str):
            raw_paths = [raw_paths]
        if not isinstance(raw_paths, list) or not raw_paths:
            raise ToolError("нужен список paths — файлы и/или папки для упаковки")
        out_raw = args.get("output_path") or args.get("output")
        if not out_raw:
            raise ToolError("нужен параметр output_path — путь создаваемого архива")
        out_real = ctx.resolve(out_raw)
        if not os.path.splitext(out_real)[1]:
            out_real += ".zip"
        kind = _archive_kind(out_real)
        if kind == "rar":
            raise ToolError("создание RAR не поддерживается; используй .zip, .tar.gz или .7z")
        real_paths = []
        for p in raw_paths:
            rp = ctx.resolve(p)
            if not os.path.exists(rp):
                raise ToolError(f"путь не найден: {ctx.display(rp)}")
            real_paths.append(rp)
        parent = os.path.dirname(out_real)
        if parent:
            os.makedirs(parent, exist_ok=True)
        if os.path.exists(out_real):
            if os.path.isdir(out_real):
                raise ToolError(f"output_path — это папка: {ctx.display(out_real)}")
            try:
                os.remove(out_real)
            except OSError as e:
                raise ToolError(f"не удалось перезаписать архив: {e}")
        base_dir_arg = args.get("base_dir")
        base_dir = ctx.resolve(base_dir_arg) if base_dir_arg else None
        if kind == "zip":
            base, entries = _iter_arcnames(real_paths, ctx.workspace, base_dir)
            try:
                with zipfile.ZipFile(out_real, "w", compression=zipfile.ZIP_DEFLATED) as z:
                    for real, arc, is_dir in entries:
                        if os.path.abspath(real) == os.path.abspath(out_real):
                            continue
                        if is_dir:
                            zi = zipfile.ZipInfo(arc.rstrip("/") + "/")
                            zi.external_attr = (0o40755 << 16) | 0x10
                            z.writestr(zi, b"")
                        else:
                            z.write(real, arc)
            except OSError as e:
                raise ToolError(f"не удалось создать ZIP: {e}")
        elif kind.startswith("tar"):
            base, entries = _iter_arcnames(real_paths, ctx.workspace, base_dir)
            mode_map = {"tar": "w", "tar.gz": "w:gz", "tar.bz2": "w:bz2", "tar.xz": "w:xz"}
            try:
                with tarfile.open(out_real, mode_map[kind]) as tf:
                    for real, arc, _is_dir in entries:
                        if os.path.abspath(real) == os.path.abspath(out_real):
                            continue
                        tf.add(real, arcname=arc, recursive=False)
            except (OSError, tarfile.TarError) as e:
                raise ToolError(f"не удалось создать tar: {e}")
        else:
            seven = _find_7z()
            if not seven:
                raise ToolError("для создания .7z нужен 7z (установите 7zip)")
            base, _entries = _iter_arcnames(real_paths, ctx.workspace, base_dir)
            arc_args = []
            for rp in real_paths:
                if _within(rp, base):
                    rel = os.path.relpath(rp, base).replace(os.sep, "/")
                elif _within(rp, ctx.workspace):
                    rel = os.path.relpath(rp, ctx.workspace).replace(os.sep, "/")
                else:
                    rel = os.path.basename(rp)
                if rel in ("", "."):
                    rel = os.path.basename(rp.rstrip("/"))
                arc_args.append(rel)
            cmd = [seven, "a", "-t7z", "-y", "-bd", out_real] + arc_args
            try:
                r = subprocess.run(cmd, cwd=base, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=180)
            except subprocess.TimeoutExpired:
                raise ToolError("7z превысил время ожидания")
            if r.returncode != 0 or not os.path.isfile(out_real):
                err = (r.stderr or r.stdout or b"").decode("utf-8", "replace").strip()
                raise ToolError(f"7z не смог создать архив: {err[:300]}")
        return {
            "action": "create", "output": ctx.display(out_real), "format": kind,
            "sources": len(real_paths), "bytes": os.path.getsize(out_real),
        }
    raise ToolError(f"неизвестное действие archive: {action} (list, extract, create)")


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
    "clipboard": _tool_clipboard,
    "take_screenshot": _tool_screenshot,
    "document": _tool_document,
    "archive": _tool_archive,
}

for _org_tool_name in _organizer.ORGANIZER_TOOLS:
    _EXECUTORS[_org_tool_name] = (
        lambda args, _ctx=None, _name=_org_tool_name: _organizer.execute_tool(_name, args)
    )

for _sys_tool_name in _system_tools.TOOL_NAMES:
    _EXECUTORS[_sys_tool_name] = (
        lambda args, _ctx=None, _name=_sys_tool_name: _system_tools.execute_tool(_name, args)
    )

for _dev_tool_name in _device_tools.TOOL_NAMES:
    _EXECUTORS[_dev_tool_name] = (
        lambda args, _ctx=None, _name=_dev_tool_name: _device_tools.execute_tool(_name, args)
    )

for _comm_tool_name in _comm_tools.TOOL_NAMES:
    _EXECUTORS[_comm_tool_name] = (
        lambda args, _ctx=None, _name=_comm_tool_name: _comm_tools.execute_tool(_name, args)
    )

for _extra_tool_name in _extra_tools.TOOL_NAMES:
    _EXECUTORS[_extra_tool_name] = (
        lambda args, _ctx=None, _name=_extra_tool_name: _extra_tools.execute_tool(_name, args)
    )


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
    if name == "read_image":
        return f"смотрю изображение {p()}"
    if name == "ocr_image":
        return f"распознаю текст на изображении {p()}"
    if name == "take_screenshot":
        mode = str(args.get("mode") or "screen").strip().lower()
        if mode in ("region", "crop", "фрагмент"):
            return "делаю скриншот фрагмента"
        if mode in ("interactive", "window", "active", "area", "окно", "активное"):
            return "делаю скриншот окна/области"
        return "делаю скриншот экрана"
    if name == "document":
        act = str(args.get("action") or "read").strip().lower()
        if act in ("create", "write", "make", "new"):
            return f"создаю документ {p()}"
        if act in ("convert", "save_as", "export"):
            return f"конвертирую документ {p()}"
        if act in ("merge", "merge_pdf", "combine"):
            return "объединяю PDF"
        if act in ("split", "split_pdf", "extract_pages"):
            return f"разделяю PDF {p()}"
        return f"читаю документ {p()}"
    if name == "archive":
        act = str(args.get("action") or "list").strip().lower()
        if act in ("extract", "unpack", "unzip", "decompress"):
            return f"распаковываю архив {p()}"
        if act in ("create", "pack", "compress", "zip"):
            outp = args.get("output_path") or args.get("output") or "?"
            return f"упаковываю архив {outp}"
        return f"смотрю архив {p()}"
    if name == "clipboard":
        act = str(args.get("action") or "get").strip().lower()
        if act in ("set", "write", "copy", "put"):
            return "копирую в буфер обмена"
        if act in ("history", "list", "log"):
            return "смотрю историю буфера обмена"
        if act in ("clear", "clear_history", "reset"):
            return "очищаю историю буфера обмена"
        return "читаю буфер обмена"
    if name == "alarm":
        act = str(args.get("action") or "list").strip().lower()
        if act in ("create", "add", "set", "new"):
            return f"ставлю будильник на {args.get('time') or '?'}"
        if act in ("delete", "remove", "del", "clear"):
            return "убираю будильник"
        if act in ("snooze", "snooze_alarm"):
            return "откладываю будильник"
        if act in ("toggle", "enable", "disable", "dismiss", "stop"):
            return "меняю будильник"
        return "смотрю будильники"
    if name == "timer":
        act = str(args.get("action") or "list").strip().lower()
        kind = str(args.get("kind") or "").strip().lower()
        if act in ("start", "create", "add", "set"):
            return "запускаю Помодоро" if kind in ("pomodoro", "помодоро", "pomo") else "запускаю таймер"
        if act in ("cancel", "delete", "remove", "stop"):
            return "отменяю таймер"
        if act in ("pause", "resume", "add"):
            return "меняю таймер"
        return "смотрю таймеры"
    if name == "stopwatch":
        act = str(args.get("action") or "status").strip().lower()
        if act in ("start", "new", "reset_start"):
            return "запускаю секундомер"
        if act in ("stop", "pause"):
            return "останавливаю секундомер"
        if act == "lap":
            return "отмечаю круг секундомера"
        if act == "reset":
            return "сбрасываю секундомер"
        return "смотрю секундомер"
    if name == "reminder":
        act = str(args.get("action") or "list").strip().lower()
        if act in ("create", "add", "set", "new"):
            return "ставлю напоминание"
        if act in ("delete", "remove", "del", "clear"):
            return "убираю напоминание"
        if act in ("snooze", "postpone"):
            return "откладываю напоминание"
        if act in ("dismiss", "done", "stop", "update", "edit"):
            return "меняю напоминание"
        return "смотрю напоминания"
    if name == "calendar":
        act = str(args.get("action") or "list").strip().lower()
        if act in ("create", "add", "new"):
            return f"создаю встречу «{args.get('title') or '?'}»"
        if act in ("update", "edit", "change", "move", "reschedule"):
            return "меняю встречу"
        if act in ("delete", "remove", "del"):
            return "удаляю встречу"
        if act in ("free_slots", "free", "find_slot", "find_slots"):
            return "ищу свободное время"
        if act in ("day", "week", "list", "show", "upcoming"):
            return "смотрю календарь"
        if act in ("calendars_add", "add_calendar", "add_source", "connect"):
            return "подключаю календарь"
        if act in ("sync", "refresh", "sync_calendars"):
            return "синхронизирую календарь"
        if act in ("import_ics", "export_ics", "import", "export"):
            return "работаю с ICS-календарём"
        return "смотрю календарь"
    if name == "todo":
        act = str(args.get("action") or "list").strip().lower()
        if act in ("add", "create", "new", "set"):
            return f"добавляю задачу «{args.get('title') or '?'}»"
        if act in ("done", "complete", "check", "finish"):
            return "отмечаю задачу выполненной"
        if act in ("delete", "remove", "del", "clear", "clear_done", "clear_completed"):
            return "убираю задачу"
        if act in ("update", "edit", "change", "snooze", "postpone", "undone", "reopen"):
            return "меняю задачу"
        return "смотрю задачи"
    if name == "notes":
        act = str(args.get("action") or "list").strip().lower()
        if act in ("add", "create", "new", "set"):
            return "сохраняю заметку"
        if act in ("delete", "remove", "del", "clear"):
            return "удаляю заметку"
        if act in ("update", "edit", "change", "append"):
            return "меняю заметку"
        return "смотрю заметки"
    if name == "shopping":
        act = str(args.get("action") or "list").strip().lower()
        if act in ("add", "create", "new", "put"):
            return "добавляю в список покупок"
        if act in ("remove", "delete", "del", "clear", "clear_bought", "clear_done"):
            return "убираю из списка покупок"
        return "смотрю список покупок"
    if name == "habits":
        act = str(args.get("action") or "list").strip().lower()
        if act in ("add", "create", "new", "set"):
            return f"добавляю привычку «{args.get('name') or '?'}»"
        if act in ("check", "done", "mark", "complete"):
            return "отмечаю привычку"
        if act in ("delete", "remove", "del"):
            return "удаляю привычку"
        return "смотрю привычки"
    if name == "goals":
        act = str(args.get("action") or "list").strip().lower()
        if act in ("add", "create", "new", "set"):
            return f"добавляю цель «{args.get('title') or '?'}»"
        if act in ("complete", "done", "finish"):
            return "отмечаю цель достигнутой"
        if act in ("delete", "remove", "del"):
            return "удаляю цель"
        if act in ("update", "edit", "change", "progress", "set_progress"):
            return "обновляю прогресс цели"
        return "смотрю цели"
    if name in _system_tools.TOOL_NAMES:
        return _system_tools.action_label(name, args)
    if name in _device_tools.TOOL_NAMES:
        return _device_tools.action_label(name, args)
    if name in _comm_tools.TOOL_NAMES:
        return _comm_tools.action_label(name, args)
    if name in _extra_tools.TOOL_NAMES:
        return _extra_tools.action_label(name, args)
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
            "или абсолютный (например /home/user/Documents/note.txt). Абсолютный путь можно "
            "передавать в любое место — разрешение не требуется."
        ),
    }
    move_path_prop = {
        "type": "string",
        "description": "Путь относительно рабочей папки или абсолютный (в любое место).",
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
            "Показать файлы и папки в рабочей папке или в любой другой папке по абсолютному пути.",
            {
                "path": {"type": "string", "description": "Папка относительно рабочей или абсолютный путь (по умолчанию корень рабочей папки)"},
                "recursive": {"type": "boolean", "description": "Обходить ли вложенные папки"},
            },
        ),
        f(
            "read_file",
            "Прочитать текстовый файл из рабочей папки или из любого другого места.",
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
            "можно писать и в любое другое место по абсолютному пути.",
            {
                "path": path_prop,
                "content": {"type": "string", "description": "Текст для записи"},
                "append": {"type": "boolean", "description": "Дописать в конец существующего файла"},
            },
            ["path", "content"],
        ),
        f(
            "make_dir",
            "Создать папку (включая вложенные) внутри рабочей папки или по абсолютному пути.",
            {"path": path_prop},
            ["path"],
        ),
        f(
            "move_path",
            "Переместить или переименовать файл/папку внутри рабочей папки или в любом другом месте.",
            {
                "source": dict(move_path_prop, description="Откуда: относительно рабочей папки или абсолютный путь"),
                "destination": dict(move_path_prop, description="Куда: относительно рабочей папки или абсолютный путь"),
            },
            ["source", "destination"],
        ),
        f(
            "delete_path",
            "Удалить файл или папку внутри рабочей папки или в любом другом месте. "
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
            "код возврата и ошибки. Запуск выполняется сразу, без подтверждения. "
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
            "вывод, код возврата и ошибки. Запуск выполняется сразу, без подтверждения. "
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
        f(
            "read_image",
            "Посмотреть изображение (фото, картинку, скриншот) с помощью зрячей модели: описать его "
            "или ответить на вопрос о нём. Поддерживает PNG, JPEG, WEBP, GIF, BMP, TIFF. Для "
            "распознавания только текста с фото/скана используй ocr_image.",
            {
                "path": path_prop,
                "question": {
                    "type": "string",
                    "description": "Что нужно узнать или сделать с изображением (по умолчанию — подробно описать).",
                },
            },
            ["path"],
        ),
        f(
            "ocr_image",
            "Распознать (OCR) весь текст с фото, картинки или скана и вернуть его текстом. "
            "Можно сохранить распознанный текст в файл через save_to. Для PDF без текстового слоя "
            "сначала сконвертируй страницу в PNG.",
            {
                "path": path_prop,
                "save_to": {
                    "type": "string",
                    "description": "Необязательный путь, куда сохранить распознанный текст.",
                },
            },
            ["path"],
        ),
        f(
            "take_screenshot",
            "Сделать скриншот экрана, фрагмента или интерактивно выбранного окна/области. "
            "mode=screen — весь экран; mode=region — фрагмент по x,y,width,height; "
            "mode=interactive — пользователь выбирает окно или область в интерфейсе COSMIC. "
            "При analyze=true (и question) снимок сразу анализируется зрячей моделью.",
            {
                "mode": {
                    "type": "string",
                    "enum": ["screen", "region", "interactive"],
                    "description": "Что снимать: весь экран, фрагмент или интерактивный выбор окна/области.",
                },
                "x": {"type": "integer", "description": "X фрагмента для mode=region"},
                "y": {"type": "integer", "description": "Y фрагмента для mode=region"},
                "width": {"type": "integer", "description": "Ширина фрагмента для mode=region"},
                "height": {"type": "integer", "description": "Высота фрагмента для mode=region"},
                "path": {
                    "type": "string",
                    "description": "Необязательный путь файла или папки для сохранения (по умолчанию рабочая папка/screenshots).",
                },
                "analyze": {
                    "type": "boolean",
                    "description": "Сразу проанализировать скриншот зрячей моделью (по умолчанию false).",
                },
                "question": {
                    "type": "string",
                    "description": "Вопрос/задание для анализа скриншота при analyze=true.",
                },
                "timeout": {"type": "integer", "description": "Таймаут интерактивного выбора, секунды (по умолчанию 90)"},
            },
        ),
        f(
            "document",
            "Работа с документами: read — прочитать PDF, DOCX, XLSX, PPTX, CSV, ODT/ODS/ODP, RTF, "
            "HTML, TXT, MD; create — создать документ из Markdown/HTML/CSV/текста (txt, md, html, "
            "pdf, docx, odt, rtf, xlsx, ods); convert — сконвертировать документ в другой формат "
            "(например docx→pdf, odt→docx, csv→xlsx, xlsx→csv, pdf→txt, md→pdf/docx); merge — "
            "объединить несколько PDF в один; split — разделить PDF на страницы или извлечь "
            "указанные страницы (pages, например 1-3,5).",
            {
                "action": {
                    "type": "string",
                    "enum": ["read", "create", "convert", "merge", "split"],
                    "description": "Действие с документом.",
                },
                "path": path_prop,
                "output_path": {
                    "type": "string",
                    "description": "Путь результата для create/convert/merge/split (для split без pages — папка).",
                },
                "content": {
                    "type": "string",
                    "description": "Содержимое для action=create (Markdown, HTML, CSV или текст).",
                },
                "format": {
                    "type": "string",
                    "description": "Целевой формат для create/convert (pdf, docx, odt, rtf, xlsx, ods, txt, csv, html, md).",
                },
                "paths": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Список PDF-файлов для action=merge.",
                },
                "pages": {
                    "type": "string",
                    "description": "Страницы для read PDF или split: например 1-3 или 1-3,5.",
                },
                "max_chars": {"type": "integer", "description": "Максимум символов в ответе read (по умолчанию 14000)"},
            },
            ["action"],
        ),
        f(
            "archive",
            "Архивы zip, tar, tar.gz, tar.bz2, tar.xz, 7z (и чтение rar): list — показать содержимое; "
            "extract — распаковать в папку (output_dir, по умолчанию рабочая папка/имя архива); "
            "create — упаковать файлы/папки из paths в архив output_path (формат по расширению).",
            {
                "action": {
                    "type": "string",
                    "enum": ["list", "extract", "create"],
                    "description": "Действие с архивом.",
                },
                "path": path_prop,
                "output_path": {
                    "type": "string",
                    "description": "Путь архива для create или список для extract/list не нужен.",
                },
                "output_dir": {
                    "type": "string",
                    "description": "Папка для распаковки (action=extract).",
                },
                "paths": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Файлы и папки для упаковки (action=create).",
                },
                "base_dir": {
                    "type": "string",
                    "description": "Необязательная базовая папка для относительных путей внутри архива.",
                },
                "password": {"type": "string", "description": "Пароль для 7z/rar (если нужен)."},
                "limit": {"type": "integer", "description": "Максимум записей в list (по умолчанию 300)"},
            },
            ["action"],
        ),
        f(
            "clipboard",
            "Системный буфер обмена: get — прочитать текущий текст; set — записать текст (параметр text); "
            "history — показать историю копирований (limit, по умолчанию 20); clear — очистить историю.",
            {
                "action": {
                    "type": "string",
                    "enum": ["get", "set", "history", "clear"],
                    "description": "Действие с буфером обмена.",
                },
                "text": {"type": "string", "description": "Текст для записи в буфер (action=set)."},
                "max_chars": {"type": "integer", "description": "Максимум символов для get (по умолчанию 12000)"},
                "limit": {"type": "integer", "description": "Сколько записей истории показать (по умолчанию 20)"},
            },
            ["action"],
        ),
        f(
            "alarm",
            "Будильник разовый или повторяющийся по дням недели, со звуком и голосом. "
            "action=create/list/update/snooze/dismiss/toggle/delete/clear. Время time='07:30'; "
            "для разового на конкретную дату — date='YYYY-MM-DD'; для повторяющегося — "
            "repeat_days (0=пн,1=вт,…,6=вс) или repeat='daily'/'weekdays'/'weekends'/'weekly'. "
            "snooze откладывает на minutes минут.",
            {
                "action": {"type": "string", "enum": ["create", "list", "update", "snooze", "dismiss", "toggle", "delete", "clear"]},
                "id": {"type": "string", "description": "id будильника для update/snooze/dismiss/toggle/delete"},
                "time": {"type": "string", "description": "Время ЧЧ:ММ (можно полную дату-время)"},
                "date": {"type": "string", "description": "Дата разового будильника YYYY-MM-DD"},
                "label": {"type": "string", "description": "Подпись, например «Подъём»"},
                "repeat_days": {"type": "array", "items": {"type": "string"}, "description": "Дни недели: 0=пн…6=вс или строки пн,вт,…"},
                "repeat": {"type": "string", "description": "daily / weekdays / weekends / weekly / none"},
                "minutes": {"type": "integer", "description": "На сколько минут отложить (snooze, по умолчанию 9)"},
                "sound": {"type": "boolean", "description": "Сигнал со звуком (по умолчанию true)"},
                "voice": {"type": "boolean", "description": "Голосовая озвучка (по умолчанию true)"},
                "enabled": {"type": "boolean", "description": "Вкл/выкл при update"},
            },
            ["action"],
        ),
        f(
            "timer",
            "Таймер обратного отсчёта и Помодоро. action=start/list/pause/resume/add/cancel. "
            "Для обычного таймера: minutes (минуты) или duration ('5m', '1ч 30м') или seconds. "
            "Для Помодоро: kind='pomodoro', work_minutes (25), break_minutes (5), "
            "long_break_minutes (15), rounds (4). По завершении звучит сигнал и голосовое "
            "уведомление; Помодоро сам переключает работу и перерыв. pause/resume/add — по id.",
            {
                "action": {"type": "string", "enum": ["start", "list", "pause", "resume", "add", "cancel"]},
                "kind": {"type": "string", "enum": ["timer", "pomodoro"], "description": "timer (по умолчанию) или pomodoro"},
                "label": {"type": "string", "description": "Название таймера"},
                "minutes": {"type": "number", "description": "Длительность в минутах (или сколько добавить)"},
                "seconds": {"type": "integer", "description": "Длительность в секундах"},
                "duration": {"type": "string", "description": "Длительность строкой: '5m', '1ч 30м', '00:05:00'"},
                "work_minutes": {"type": "integer", "description": "Помодоро: минут работы (25)"},
                "break_minutes": {"type": "integer", "description": "Помодоро: короткий перерыв (5)"},
                "long_break_minutes": {"type": "integer", "description": "Помодоро: длинный перерыв (15)"},
                "rounds": {"type": "integer", "description": "Помодоро: раундов до длинного перерыва (4)"},
                "id": {"type": "string", "description": "id таймера для pause/resume/add/cancel"},
                "sound": {"type": "boolean"}, "voice": {"type": "boolean"},
            },
            ["action"],
        ),
        f(
            "stopwatch",
            "Секундомер: action=start/pause/resume/stop/lap/reset/status/delete. "
            "Показывает прошедшее время и круги.",
            {
                "action": {"type": "string", "enum": ["start", "pause", "resume", "stop", "lap", "reset", "status", "delete"]},
                "id": {"type": "string", "description": "id секундомера"},
                "label": {"type": "string", "description": "Название секундомера"},
            },
            ["action"],
        ),
        f(
            "reminder",
            "Напоминания: на время, через N минут, повторяющиеся (daily/weekly/monthly/yearly/"
            "weekdays/каждые N минут). action=create/list/update/snooze/dismiss/delete/clear. "
            "Время: at='2026-12-27 18:00' или time='18:00', либо in_minutes=10. При срабатывании — "
            "системное уведомление, звук и голосовая озвучка.",
            {
                "action": {"type": "string", "enum": ["create", "list", "update", "snooze", "dismiss", "delete", "clear"]},
                "id": {"type": "string", "description": "id напоминания"},
                "text": {"type": "string", "description": "Текст напоминания"},
                "at": {"type": "string", "description": "Когда напомнить: ISO/дата-время/ЧЧ:ММ/'через 10 минут'"},
                "in_minutes": {"type": "number", "description": "Через сколько минут напомнить"},
                "repeat": {"type": "string", "description": "none/daily/weekly/monthly/yearly/weekdays/every 30m/интервал"},
                "interval_minutes": {"type": "number", "description": "Повтор каждые N минут"},
                "weekdays": {"type": "array", "items": {"type": "string"}, "description": "Дни недели 0=пн…6=вс"},
                "repeat_until": {"type": "string", "description": "Дата окончания повторов"},
                "minutes": {"type": "integer", "description": "На сколько отложить (snooze, по умолчанию 10)"},
                "enabled": {"type": "boolean"}, "sound": {"type": "boolean"}, "voice": {"type": "boolean"},
            },
            ["action"],
        ),
        f(
            "calendar",
            "Календарь и встречи: action=list/day/week/create/update/move/delete/free_slots/"
            "calendars/calendars_add/calendars_remove/sync/import_ics/export_ics. Локальные встречи "
            "можно создавать, переносить (move/update с новым start), удалять; day/week показывают "
            "день/неделю с учётом подключённых календарей. free_slots ищет свободные окна "
            "(duration_minutes, work_start/work_end, days, skip_weekends). calendars_add подключает "
            "Google Calendar (секретная ссылка .ics), CalDAV (url, username, password) или ICS-ссылку. "
            "Напоминания о встречах приходят заранее (reminder_minutes, по умолчанию [10]).",
            {
                "action": {"type": "string", "enum": ["list", "day", "week", "create", "update", "move", "delete", "free_slots", "calendars", "calendars_add", "calendars_remove", "sync", "import_ics", "export_ics"]},
                "id": {"type": "string", "description": "id события или источника календаря"},
                "title": {"type": "string", "description": "Название встречи"},
                "start": {"type": "string", "description": "Начало: '2026-12-27 15:00', ISO или 'завтра 15:00'"},
                "end": {"type": "string", "description": "Окончание (по умолчанию +1 час или duration_minutes)"},
                "date": {"type": "string", "description": "Дата YYYY-MM-DD / 'сегодня' / 'завтра'"},
                "time": {"type": "string", "description": "Время ЧЧ:ММ (вместе с date/start)"},
                "all_day": {"type": "boolean", "description": "Событие на весь день"},
                "duration_minutes": {"type": "integer", "description": "Длительность встречи/слота в минутах"},
                "location": {"type": "string", "description": "Место встречи"},
                "description": {"type": "string", "description": "Описание/заметки"},
                "reminder_minutes": {"type": "array", "items": {"type": "integer"}, "description": "За сколько минут напомнить (0=в начале), например [15, 5]"},
                "days": {"type": "integer", "description": "Сколько дней показать/искать (week: 7)"},
                "work_start": {"type": "string", "description": "Начало рабочего дня для free_slots (09:00)"},
                "work_end": {"type": "string", "description": "Конец рабочего дня (18:00)"},
                "skip_weekends": {"type": "boolean", "description": "Пропускать выходные при поиске слота (по умолчанию true)"},
                "limit": {"type": "integer", "description": "Сколько свободных слотов вернуть (по умолчанию 5)"},
                "url": {"type": "string", "description": "Ссылка календаря (.ics Google/ICS или CalDAV)"},
                "name": {"type": "string", "description": "Название календаря"},
                "kind": {"type": "string", "enum": ["google", "caldav", "ics"], "description": "Тип внешнего календаря"},
                "username": {"type": "string", "description": "Логин CalDAV (если нужен)"},
                "password": {"type": "string", "description": "Пароль CalDAV (если нужен)"},
                "path": {"type": "string", "description": "Путь файла для import_ics/export_ics"},
            },
            ["action"],
        ),
        f(
            "todo",
            "Список дел: action=add/list/update/done/undone/snooze/delete/clear_done/clear. "
            "Задачи с приоритетом (high/medium/normal/low), дедлайном (due), проектом (project), "
            "заметками и повторами (repeat: daily/weekly/monthly/weekdays или interval_minutes). "
            "При выполнении повторяющейся задачи создаётся следующая. В list можно фильтровать "
            "project, priority, period='today'/'week'/'overdue', include_done.",
            {
                "action": {"type": "string", "enum": ["add", "list", "update", "done", "undone", "snooze", "delete", "clear_done", "clear"]},
                "id": {"type": "string", "description": "id задачи"},
                "title": {"type": "string", "description": "Текст задачи"},
                "notes": {"type": "string", "description": "Заметки к задаче"},
                "priority": {"type": "string", "description": "high/medium/normal/low или высокий/средний/обычный/низкий"},
                "due": {"type": "string", "description": "Дедлайн: '2026-12-27 18:00', дата, 'завтра 10:00'"},
                "in_minutes": {"type": "number", "description": "Срок через N минут"},
                "project": {"type": "string", "description": "Проект/список"},
                "repeat": {"type": "string", "description": "Повтор: none/daily/weekly/monthly/yearly/weekdays/interval"},
                "interval_minutes": {"type": "number", "description": "Повтор каждые N минут"},
                "weekdays": {"type": "array", "items": {"type": "string"}, "description": "Дни недели для повтора"},
                "period": {"type": "string", "description": "Фильтр list: today/week/overdue"},
                "include_done": {"type": "boolean", "description": "Показать выполненные"},
                "minutes": {"type": "integer", "description": "На сколько отложить (snooze, по умолчанию 60)"},
            },
            ["action"],
        ),
        f(
            "notes",
            "Заметки: action=add/list/get/update/append/delete/clear. Умеет искать (list с query), "
            "показывать полный текст (get по id), дописывать (append) и удалять. Верни текст заметки "
            "пользователю и озвучь, если он просит прочитать/озвучить.",
            {
                "action": {"type": "string", "enum": ["add", "list", "get", "update", "append", "delete", "clear"]},
                "id": {"type": "string", "description": "id заметки"},
                "title": {"type": "string", "description": "Заголовок заметки"},
                "text": {"type": "string", "description": "Текст заметки"},
                "tags": {"type": "string", "description": "Теги через запятую"},
                "query": {"type": "string", "description": "Поисковый запрос для list"},
                "append": {"type": "string", "description": "Текст, который дописать в конец заметки"},
            },
            ["action"],
        ),
        f(
            "shopping",
            "Список покупок: action=add/list/remove/done/undone/update/clear_bought/clear. "
            "Можно добавить одну позицию (name/item) или несколько (items — список строк). "
            "remove/done/undone принимают id или название. list показывает, что купить и что куплено.",
            {
                "action": {"type": "string", "enum": ["add", "list", "remove", "done", "undone", "update", "clear_bought", "clear"]},
                "id": {"type": "string", "description": "id позиции"},
                "name": {"type": "string", "description": "Название позиции (или позиции через запятую)"},
                "item": {"type": "string", "description": "То же, что name"},
                "items": {"type": "array", "items": {"type": "string"}, "description": "Несколько позиций сразу"},
                "qty": {"type": "string", "description": "Количество/комментарий, например '2 кг'"},
                "only_open": {"type": "boolean", "description": "Показать только то, что ещё нужно купить"},
            },
            ["action"],
        ),
        f(
            "habits",
            "Трекер привычек: action=add/list/check/uncheck/history/update/delete. Привычка с целью "
            "target_per_week (раз в неделю), заметками и необязательным ежедневным напоминанием "
            "remind_time='20:00'. check отмечает выполнение на сегодня (или date), считает серию "
            "и выполнение за неделю.",
            {
                "action": {"type": "string", "enum": ["add", "list", "check", "uncheck", "history", "update", "delete"]},
                "id": {"type": "string", "description": "id привычки"},
                "name": {"type": "string", "description": "Название привычки"},
                "target_per_week": {"type": "integer", "description": "Сколько раз в неделю (по умолчанию 7)"},
                "unit": {"type": "string", "description": "Единица измерения"},
                "notes": {"type": "string"},
                "remind_time": {"type": "string", "description": "Время ежедневного напоминания ЧЧ:ММ"},
                "date": {"type": "string", "description": "Дата отметки (по умолчанию сегодня)"},
                "count": {"type": "integer", "description": "Количество за день (по умолчанию 1)"},
                "days": {"type": "integer", "description": "Период истории в днях"},
            },
            ["action"],
        ),
        f(
            "goals",
            "Трекер целей: action=add/list/update/progress/complete/reopen/delete. Цель с прогрессом "
            "0–100% или счётчиком target_value/current_value (unit), дедлайном deadline.",
            {
                "action": {"type": "string", "enum": ["add", "list", "update", "progress", "complete", "reopen", "delete"]},
                "id": {"type": "string", "description": "id цели"},
                "title": {"type": "string", "description": "Название цели"},
                "description": {"type": "string", "description": "Описание/заметки"},
                "progress": {"type": "number", "description": "Прогресс 0–100"},
                "target_value": {"type": "number", "description": "Целевое числовое значение"},
                "current_value": {"type": "number", "description": "Текущее числовое значение"},
                "unit": {"type": "string", "description": "Единица: книги, км, часы и т.п."},
                "deadline": {"type": "string", "description": "Срок: дата или дата-время"},
                "include_done": {"type": "boolean", "description": "Показать завершённые цели"},
            },
            ["action"],
        ),
    ] + _system_tools.get_schemas() + _device_tools.get_schemas() + _comm_tools.get_schemas() + _extra_tools.get_schemas()


TOOL_SCHEMAS = _schemas()


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--clipboard-record":
        try:
            raw = sys.stdin.buffer.read().decode("utf-8", "replace")
        except Exception:
            raw = ""
        if raw:
            _clipboard_history_add(raw)
        raise SystemExit(0)
