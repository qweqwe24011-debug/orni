"""34. Браузер: открыть страницу, найти, кликнуть, заполнить форму, скачать файл (Playwright)."""
from __future__ import annotations

import datetime as _dt
import json
import os
import queue
import re
import subprocess
import threading
import time

from ._common import CommToolError, clean_text, valid_url
from system_tools import MAX_TEXT, _as_int, _resolve_path, _trim, _truthy, _which, _workspace_dir

_HERE = os.path.dirname(os.path.abspath(__file__))
_RUNNER = os.path.join(_HERE, "browser_runner.js")


def _node_module_paths() -> str:
    parts = []
    for p in ("/usr/share/nodejs", "/usr/local/lib/node_modules", os.path.expanduser("~/.npm-global/lib/node_modules")):
        if os.path.isdir(p):
            parts.append(p)
    cur = os.environ.get("NODE_PATH", "")
    if cur:
        parts.extend(x for x in cur.split(os.pathsep) if x and x not in parts)
    return os.pathsep.join(parts)


def _find_chromium() -> str | None:
    env = os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE")
    if env and os.path.isfile(env):
        return env
    base = os.path.expanduser("~/.cache/ms-playwright")
    if os.path.isdir(base):
        try:
            dirs = sorted((d for d in os.listdir(base) if d.startswith("chromium-")), reverse=True)
            for d in dirs:
                for rel in ("chrome-linux64/chrome", "chrome-linux/chrome"):
                    p = os.path.join(base, d, rel)
                    if os.path.isfile(p):
                        return p
            hs = sorted((d for d in os.listdir(base) if d.startswith("chromium_headless_shell-")), reverse=True)
            for d in hs:
                for rel in ("chrome-headless-shell-linux64/chrome-headless-shell", "chrome-linux/headless_shell"):
                    p = os.path.join(base, d, rel)
                    if os.path.isfile(p):
                        return p
        except Exception:
            pass
    return None


def _node_playwright_available() -> bool:
    node = _which("node")
    if not node or not os.path.isfile(_RUNNER):
        return False
    try:
        env = dict(os.environ)
        env["NODE_PATH"] = _node_module_paths()
        r = subprocess.run(
            [node, "-e", "require('playwright'); console.log('ok')"],
            capture_output=True, text=True, timeout=10, env=env,
        )
        return r.returncode == 0 and "ok" in (r.stdout or "")
    except Exception:
        return False


class _BrowserSession:
    def __init__(self):
        self._lock = threading.RLock()
        self.proc: subprocess.Popen | None = None
        self._reader: threading.Thread | None = None
        self._stderr: list[str] = []
        self._pending: dict[int, queue.Queue] = {}
        self._id = 0

    def alive(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def _start(self) -> None:
        node = _which("node")
        if not node:
            raise CommToolError("Node.js не найден (нужен для Playwright)")
        if not os.path.isfile(_RUNNER):
            raise CommToolError("не найден browser_runner.js для Playwright")
        env = dict(os.environ)
        env["NODE_PATH"] = _node_module_paths()
        try:
            proc = subprocess.Popen(
                [node, _RUNNER],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, bufsize=1, env=env,
            )
        except Exception as e:
            raise CommToolError(f"не удалось запустить Playwright: {e}")
        self.proc = proc
        self._stderr = []
        self._pending = {}

        def read_out():
            try:
                for line in proc.stdout:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        msg = json.loads(line)
                    except Exception:
                        self._stderr.append("stdout: " + line[:300])
                        continue
                    mid = msg.get("id")
                    q = self._pending.get(mid)
                    if q is not None:
                        q.put(msg)
            except Exception:
                pass
            finally:
                for q in list(self._pending.values()):
                    try:
                        q.put_nowait({"ok": False, "error": "процесс Playwright завершился"})
                    except Exception:
                        pass

        def read_err():
            try:
                for line in proc.stderr:
                    s = line.strip()
                    if s:
                        self._stderr.append(s[:400])
                        if len(self._stderr) > 20:
                            del self._stderr[:-20]
            except Exception:
                pass

        threading.Thread(target=read_out, daemon=True).start()
        threading.Thread(target=read_err, daemon=True).start()

    def _stderr_tail(self) -> str:
        return " | ".join(self._stderr[-4:])[:600]

    def call(self, cmd: str, payload: dict | None = None, timeout: float = 45.0) -> dict:
        with self._lock:
            if not self.alive():
                self._start()
            self._id += 1
            mid = self._id
            q: queue.Queue = queue.Queue()
            self._pending[mid] = q
            msg = {"id": mid, "cmd": cmd}
            if payload:
                msg.update(payload)
            try:
                assert self.proc is not None and self.proc.stdin is not None
                self.proc.stdin.write(json.dumps(msg, ensure_ascii=False) + "\n")
                self.proc.stdin.flush()
            except Exception as e:
                self._pending.pop(mid, None)
                self.stop()
                raise CommToolError(f"не удалось передать команду в Playwright: {e}")
            try:
                resp = q.get(timeout=max(1.0, float(timeout)))
            except queue.Empty:
                self._pending.pop(mid, None)
                tail = self._stderr_tail()
                self.stop()
                raise CommToolError(f"браузер не ответил за {int(timeout)} с" + (f" ({tail})" if tail else ""))
            finally:
                self._pending.pop(mid, None)
            if not resp.get("ok"):
                err = clean_text(resp.get("error"), 1200)
                tail = self._stderr_tail()
                if tail and "playwright" not in err.lower():
                    err = err + (f" [{tail}]" if tail else "")
                raise CommToolError("браузер: " + (err or "неизвестная ошибка"))
            return resp.get("result") or {}

    def stop(self) -> None:
        proc = self.proc
        self.proc = None
        if proc is None:
            return
        try:
            if proc.stdin:
                proc.stdin.close()
        except Exception:
            pass
        try:
            proc.terminate()
            proc.wait(timeout=2)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass


_SESSION = _BrowserSession()
_SESSION_LOCK = threading.RLock()


def _session_status() -> dict:
    node = _which("node")
    chromium = _find_chromium()
    mod_ok = _node_playwright_available()
    return {"node": bool(node), "node_path": node, "playwright_node_module": mod_ok,
            "chromium": chromium, "session_alive": _SESSION.alive(),
            "runner": os.path.isfile(_RUNNER)}


def _out_path(raw, default_dir: str, default_name: str) -> str:
    if raw in (None, "", True):
        return os.path.join(default_dir, default_name)
    if raw is False:
        return ""
    return _resolve_path(str(raw), default_dir=default_dir)


def _safe_filename(raw: str, default: str = "download.bin") -> str:
    base = os.path.basename(str(raw or default)).replace("\x00", "")
    base = re.sub(r"[^A-Za-z0-9А-Яа-яЁё._ -]", "_", base).strip(" .")[:150]
    return base or default


def _public_result(res: dict, *, max_text: int = MAX_TEXT) -> dict:
    out = dict(res or {})
    if isinstance(out.get("text"), str) and len(out["text"]) > max_text:
        out["text"] = out["text"][:max_text]
        out["text_truncated"] = True
    return out


def _browser_call(cmd: str, payload: dict | None = None, timeout: float = 45.0) -> dict:
    with _SESSION_LOCK:
        return _SESSION.call(cmd, payload, timeout=timeout)


def _clean_fields(raw) -> list[dict]:
    if raw in (None, ""):
        return []
    fields: list[dict] = []
    if isinstance(raw, dict):
        for k, v in raw.items():
            fields.append({"selector": str(k), "value": "" if v is None else str(v)})
    elif isinstance(raw, (list, tuple)):
        for item in raw:
            if not isinstance(item, dict):
                raise CommToolError("каждое поле формы должно быть объектом {selector|name|label|placeholder, value}")
            f = {}
            for key in ("selector", "name", "label", "placeholder"):
                if item.get(key) not in (None, ""):
                    val = clean_text(item.get(key), 300)
                    if key == "selector" and any(c in val for c in "\r\n\x00"):
                        raise CommToolError("некорректный selector поля формы")
                    f[key] = val
            if not any(k in f for k in ("selector", "name", "label", "placeholder")):
                raise CommToolError("у поля формы не указан selector/name/label/placeholder")
            f["value"] = "" if item.get("value") is None else str(item.get("value"))[:10000]
            fields.append(f)
    else:
        raise CommToolError("fields должен быть списком полей или объектом selector->value")
    if not fields:
        raise CommToolError("не указаны поля формы (fields)")
    if len(fields) > 50:
        raise CommToolError("слишком много полей формы (максимум 50)")
    return fields


def tool_browser(args: dict) -> dict:
    raw_action = str(args.get("action") or "status").strip().lower()
    aliases = {
        "status": "status", "info": "status", "статус": "status",
        "open": "open", "goto": "open", "navigate": "open", "visit": "open", "открыть": "open",
        "page": "page", "text": "page", "content": "page", "read": "page", "прочитать": "page",
        "find": "find", "search": "find", "locate": "find", "найти": "find",
        "click": "click", "press": "click", "кликнуть": "click",
        "fill": "fill", "form": "fill", "submit": "fill", "заполнить": "fill",
        "download": "download", "fetch": "download", "скачать": "download",
        "links": "links", "ссылки": "links",
        "screenshot": "screenshot", "shot": "screenshot", "скриншот": "screenshot",
        "back": "back", "назад": "back",
        "forward": "forward", "вперёд": "forward", "вперед": "forward",
        "reload": "reload", "refresh": "reload", "обновить": "reload",
        "close": "close", "stop": "close", "закрыть": "close",
    }
    action = aliases.get(raw_action, raw_action)
    workspace = _workspace_dir()
    browser_dir = os.path.join(workspace, "browser")

    if action == "status":
        st = _session_status()
        st["ready"] = bool(st["node"] and st["playwright_node_module"] and st["chromium"])
        st["message"] = None if st["ready"] else (
            "Playwright/Chromium не готов: нужен Node.js с модулем playwright и браузер Chromium "
            "(установите: npm i -g playwright && npx playwright install chromium)"
        )
        return {"ok": True, "action": "status", **st}

    if action == "open":
        url = valid_url(args.get("url") or args.get("link") or args.get("target"))
        wait_until = str(args.get("wait_until") or "domcontentloaded").strip().lower()
        if wait_until not in ("load", "domcontentloaded", "networkidle", "commit"):
            wait_until = "domcontentloaded"
        timeout = _as_int(args.get("timeout") or 20, 20, 1, 120) * 1000
        shot_raw = args.get("screenshot")
        shot = ""
        if shot_raw not in (None, "", False):
            default_name = "shot-" + _dt.datetime.now().strftime("%Y%m%d-%H%M%S") + ".png"
            shot = _out_path(shot_raw, os.path.join(browser_dir, "screenshots"), default_name)
        payload = {
            "url": url, "wait_until": wait_until, "timeout": timeout,
            "wait_ms": _as_int(args.get("wait_ms") or 300, 300, 0, 10000),
            "links": _truthy(args.get("links"), True),
            "links_limit": _as_int(args.get("links_limit") or 40, 40, 0, 120),
        }
        res = _browser_call("open", payload, timeout=timeout / 1000 + 20)
        res = _public_result(res)
        if shot:
            try:
                sres = _browser_call("screenshot", {"path": shot, "full_page": _truthy(args.get("full_page"), False)}, timeout=30)
                res["screenshot"] = sres.get("path")
                res["screenshot_size"] = sres.get("size")
            except CommToolError as e:
                res["screenshot_error"] = str(e)
        return {"ok": True, "action": "open", **res}

    if action == "page":
        res = _browser_call("text", {"links": _truthy(args.get("links"), False),
                                     "links_limit": _as_int(args.get("links_limit") or 60, 60, 0, 120)},
                            timeout=30)
        return {"ok": True, "action": "page", **_public_result(res)}

    if action == "links":
        res = _browser_call("links", {"limit": _as_int(args.get("limit") or 80, 80, 1, 200)}, timeout=30)
        return {"ok": True, "action": "links", **res}

    if action == "find":
        text = clean_text(args.get("text") or args.get("query") or args.get("q") or args.get("что"), 300)
        selector = clean_text(args.get("selector"), 500)
        if not text and not selector:
            raise CommToolError("укажите text (что искать) или selector")
        payload = {"text": text, "selector": selector or None,
                   "case_sensitive": _truthy(args.get("case_sensitive"), False)}
        res = _browser_call("find", payload, timeout=30)
        return {"ok": True, "action": "find", **res}

    if action == "click":
        selector = clean_text(args.get("selector"), 600)
        text = clean_text(args.get("text") or args.get("link_text") or args.get("label"), 300)
        if not selector and not text:
            raise CommToolError("укажите selector или text (текст ссылки/кнопки) для клика")
        timeout = _as_int(args.get("timeout") or 15, 15, 1, 120)
        payload = {"selector": selector or None, "text": text or None, "timeout": timeout * 1000,
                   "wait_ms": _as_int(args.get("wait_ms") or 400, 400, 0, 10000)}
        res = _browser_call("click", payload, timeout=timeout + 20)
        return {"ok": True, "action": "click", **_public_result(res)}

    if action == "fill":
        fields = _clean_fields(args.get("fields") if "fields" in args else args.get("form"))
        if not fields:
            sel = clean_text(args.get("selector"), 500)
            val = args.get("value") if "value" in args else args.get("text")
            if sel and val is not None:
                fields = [{"selector": sel, "value": str(val)}]
        if not fields:
            raise CommToolError("укажите fields (список полей или объект selector->value)")
        submit = args.get("submit")
        if submit is None:
            submit_raw = args.get("click_submit") or args.get("button")
            submit = submit_raw if submit_raw not in (None, "") else False
        if isinstance(submit, str) and submit.strip().lower() in ("false", "0", "no", "нет"):
            submit = False
        timeout = _as_int(args.get("timeout") or 10, 10, 1, 120)
        payload = {"fields": fields, "submit": submit, "timeout": timeout * 1000,
                   "wait_ms": _as_int(args.get("wait_ms") or 500, 500, 0, 10000)}
        res = _browser_call("fill", payload, timeout=timeout + 25)
        return {"ok": True, "action": "fill", **_public_result(res)}

    if action == "download":
        save_dir_raw = args.get("save_dir") or args.get("dir")
        save_dir = _resolve_path(save_dir_raw, default_dir=os.path.join(browser_dir, "downloads")) if save_dir_raw not in (None, "") else os.path.join(browser_dir, "downloads")
        os.makedirs(save_dir, exist_ok=True)
        filename = _safe_filename(args.get("filename") or args.get("name") or "download.bin") if (args.get("filename") or args.get("name")) else ""
        selector = clean_text(args.get("selector"), 600)
        url = clean_text(args.get("url") or args.get("link"), 2000)
        if url:
            url = valid_url(url)
        timeout = _as_int(args.get("timeout") or 30, 30, 1, 300)
        payload = {"save_dir": save_dir, "filename": filename or None, "selector": selector or None,
                   "url": url or None, "timeout": timeout * 1000}
        res = _browser_call("download", payload, timeout=timeout + 20)
        return {"ok": True, "action": "download", **res}

    if action == "screenshot":
        raw = args.get("path") or args.get("output")
        default_name = "shot-" + _dt.datetime.now().strftime("%Y%m%d-%H%M%S") + ".png"
        path = _out_path(raw, os.path.join(browser_dir, "screenshots"), default_name)
        res = _browser_call("screenshot", {"path": path, "full_page": _truthy(args.get("full_page"), True)}, timeout=30)
        return {"ok": True, "action": "screenshot", **res}

    if action in ("back", "forward", "reload"):
        timeout = _as_int(args.get("timeout") or 15, 15, 1, 120)
        res = _browser_call(action, {"timeout": timeout * 1000}, timeout=timeout + 15)
        return {"ok": True, "action": action, **_public_result(res)}

    if action == "close":
        with _SESSION_LOCK:
            was_alive = _SESSION.alive()
            _SESSION.stop()
        return {"ok": True, "action": "close", "closed": True, "was_open": was_alive,
                "message": "браузер закрыт"}

    raise CommToolError(
        "неизвестное действие browser: " + raw_action
        + " (status, open, page, find, click, fill, download, links, screenshot, back, forward, reload, close)"
    )
