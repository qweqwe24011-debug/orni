#!/usr/bin/env python3
"""Клиент MCP-сервера web-search-plus-mcp (JSON-RPC по stdio).

Сервер запускается отдельным процессом на один запрос: initialize ->
web_search / web_extract -> завершение. Без API-ключей работает через
публичный провайдер Keenable (KEENABLE_ALLOW_PUBLIC=1); если в окружении
заданы ключи других провайдеров (SERPER_API_KEY, TAVILY_API_KEY и т.п.),
web-search-plus-mcp использует их сам.
"""
from __future__ import annotations

import collections
import itertools
import json
import os
import queue
import shutil
import subprocess
import threading
import time


class WebSearchError(RuntimeError):
    """Ошибка веб-поиска (сеть, провайдер, таймаут)."""


class WebSearchCancelled(WebSearchError):
    """Поиск отменён (новый вопрос, Esc, сброс)."""


def _command() -> list[str]:
    explicit = os.environ.get("VOICE_ASSISTANT_WEB_MCP", "").strip()
    if explicit:
        return explicit.split()
    local = os.path.expanduser("~/.local/bin/web-search-plus-mcp")
    if os.path.isfile(local) and os.access(local, os.X_OK):
        return [local]
    found = shutil.which("web-search-plus-mcp")
    if found:
        return [found]
    uvx = os.path.expanduser("~/.local/bin/uvx")
    if not (os.path.isfile(uvx) and os.access(uvx, os.X_OK)):
        uvx = shutil.which("uvx")
    if uvx:
        return [uvx, "web-search-plus-mcp"]
    raise WebSearchError(
        "web-search-plus-mcp не установлен (нужен ~/.local/bin/web-search-plus-mcp или uvx)"
    )


def available() -> bool:
    try:
        _command()
        return True
    except WebSearchError:
        return False


def _env() -> dict:
    env = os.environ.copy()
    env.setdefault("KEENABLE_ALLOW_PUBLIC", "1")
    local_bin = os.path.expanduser("~/.local/bin")
    path = env.get("PATH") or ""
    parts = path.split(os.pathsep) if path else []
    if local_bin not in parts:
        env["PATH"] = local_bin + (os.pathsep + path if path else "")
    return env


def _call_tool(tool: str, arguments: dict, timeout: float, cancel_event) -> dict:
    """Вызвать инструмент MCP-сервера и вернуть разобранный JSON-ответ."""
    if cancel_event is not None and cancel_event.is_set():
        raise WebSearchCancelled()
    cmd = _command()
    deadline = time.monotonic() + max(1.0, timeout)
    try:
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
            env=_env(),
        )
    except Exception as e:
        raise WebSearchError(f"не удалось запустить web-search-plus-mcp: {e}")

    lines: queue.Queue = queue.Queue()
    err_tail: collections.deque = collections.deque(maxlen=8)

    def _read_stdout():
        try:
            for line in proc.stdout:
                lines.put(line)
        except Exception:
            pass
        finally:
            lines.put(None)

    def _read_stderr():
        try:
            for line in proc.stderr:
                s = line.strip()
                if s:
                    err_tail.append(s[:300])
        except Exception:
            pass

    threading.Thread(target=_read_stdout, daemon=True).start()
    threading.Thread(target=_read_stderr, daemon=True).start()

    ids = itertools.count(1)

    def _send(method: str, params: dict, notify: bool = False):
        rid = next(ids)
        obj = {"jsonrpc": "2.0", "method": method}
        if not notify:
            obj["id"] = rid
        if params is not None:
            obj["params"] = params
        try:
            proc.stdin.write(json.dumps(obj, ensure_ascii=False) + "\n")
            proc.stdin.flush()
        except Exception as e:
            raise WebSearchError(f"канал до web-search-plus-mcp закрыт: {e}")
        return rid

    def _wait(rid: int) -> dict:
        while True:
            if cancel_event is not None and cancel_event.is_set():
                raise WebSearchCancelled()
            left = deadline - time.monotonic()
            if left <= 0:
                raise WebSearchError("веб-поиск не ответил вовремя")
            try:
                line = lines.get(timeout=min(0.2, left))
            except queue.Empty:
                if proc.poll() is not None and lines.empty():
                    tail = " | ".join(list(err_tail)[-3:])
                    raise WebSearchError("сервер веб-поиска завершился" + (f": {tail}" if tail else ""))
                continue
            if line is None:
                tail = " | ".join(list(err_tail)[-3:])
                raise WebSearchError("сервер веб-поиска закрыл соединение" + (f": {tail}" if tail else ""))
            try:
                obj = json.loads(line)
            except Exception:
                continue
            if not isinstance(obj, dict) or obj.get("id") != rid:
                continue
            if obj.get("error"):
                err = obj["error"]
                msg = err.get("message") if isinstance(err, dict) else str(err)
                raise WebSearchError(str(msg or "ошибка MCP"))
            return obj.get("result") or {}

    try:
        rid = _send(
            "initialize",
            {
                "protocolVersion": "2025-11-25",
                "capabilities": {},
                "clientInfo": {"name": "voice-assistant", "version": "1.0"},
            },
        )
        _wait(rid)
        _send("notifications/initialized", {}, notify=True)
        rid = _send("tools/call", {"name": tool, "arguments": arguments})
        result = _wait(rid)
        content = result.get("content") or []
        text = "".join(
            str(c.get("text") or "")
            for c in content
            if isinstance(c, dict) and c.get("type") == "text"
        )
        if result.get("isError"):
            raise WebSearchError(text.strip()[:300] or f"{tool}: ошибка инструмента")
        if not text.strip():
            return {}
        try:
            data = json.loads(text)
        except Exception:
            return {"text": text}
        return data if isinstance(data, dict) else {"data": data}
    finally:
        try:
            proc.terminate()
        except Exception:
            pass
        try:
            proc.wait(timeout=1.5)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
        try:
            if proc.stdin:
                proc.stdin.close()
        except Exception:
            pass
        for stream in (proc.stdout, proc.stderr):
            try:
                if stream:
                    stream.close()
            except Exception:
                pass


def raw_search(query: str, count: int = 5, timeout: float = 25.0, cancel_event=None) -> dict:
    query = " ".join((query or "").split())[:400]
    if not query:
        raise WebSearchError("пустой поисковый запрос")
    data = _call_tool(
        "web_search",
        {"query": query, "count": max(1, min(int(count), 10))},
        timeout,
        cancel_event,
    )
    return data


def search(query: str, count: int = 5, timeout: float = 25.0, cancel_event=None) -> dict:
    """Веб-поиск: возвращает {'provider': str, 'results': [{title, url, snippet}]}."""
    data = raw_search(query, count=count, timeout=timeout, cancel_event=cancel_event)
    results = []
    for r in data.get("results") or []:
        if not isinstance(r, dict):
            continue
        url = str(r.get("url") or "").strip()
        if not url:
            continue
        results.append(
            {
                "title": " ".join(str(r.get("title") or "").split()),
                "url": url,
                "snippet": " ".join(str(r.get("snippet") or r.get("content") or "").split()),
            }
        )
    if not results and data.get("error"):
        err = data["error"]
        msg = err.get("message") if isinstance(err, dict) else str(err)
        raise WebSearchError(str(msg or "поиск не дал результатов"))
    return {"provider": str(data.get("provider") or ""), "results": results}


def extract(urls: list[str], timeout: float = 30.0, cancel_event=None) -> list[dict]:
    """Прочитать страницы: возвращает [{url, title, content}]."""
    urls = [u for u in urls if isinstance(u, str) and u.startswith(("http://", "https://"))][:3]
    if not urls:
        return []
    data = _call_tool(
        "web_extract",
        {"urls": urls, "format": "markdown"},
        timeout,
        cancel_event,
    )
    pages = []
    for r in data.get("results") or []:
        if not isinstance(r, dict):
            continue
        content = str(r.get("content") or r.get("text") or "").strip()
        if not content:
            continue
        pages.append(
            {
                "url": str(r.get("url") or r.get("requested_url") or "").strip(),
                "title": " ".join(str(r.get("title") or "").split()),
                "content": content,
            }
        )
    return pages
