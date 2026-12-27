"""43. HTTP-запросы, вебхуки, API-пресеты и работа с JSON.

Отправка запросов — через общий HTTP-клиент comm_tools (requests/urllib),
приём вебхуков — локальный сервер только на 127.0.0.1. Токены API-пресетов
хранятся в ~/.config/voice-assistant/extra.json (права 600) и не выводятся.
"""
from __future__ import annotations

import base64
import copy
import datetime as _dt
import hashlib
import hmac
import json
import os
import re
import threading
import time
import urllib.parse
import uuid
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from ._common import (
    ExtraToolError, MAX_HTTP_BYTES, _CONFIG_LOCK, all_secrets, atomic_write,
    clean_text, config_path, http_request, load_config, redact, redact_all,
    save_config, valid_url,
)
from system_tools import _as_int, _resolve_path, _trim, _truthy, _workspace_dir

_WEBHOOK_LOCK = threading.RLock()
_WEBHOOK: dict = {
    "server": None, "thread": None, "port": None, "path": "/hook",
    "secret": "", "events": deque(maxlen=200), "started_at": None,
}


def _headers_dict(raw) -> dict:
    if raw in (None, ""):
        return {}
    if isinstance(raw, str):
        s = raw.strip()
        if not s:
            return {}
        try:
            raw = json.loads(s)
        except Exception:
            raise ExtraToolError("headers должны быть объектом JSON, например {\"Authorization\": \"Bearer ...\"}")
    if not isinstance(raw, dict):
        raise ExtraToolError("headers должны быть объектом")
    out = {}
    for k, v in raw.items():
        name = clean_text(k, 200)
        if not name or any(c in name for c in "\r\n: ") or not re.match(r"^[A-Za-z0-9!#$%&'*+.^_`|~-]+$", name):
            raise ExtraToolError(f"некорректное имя HTTP-заголовка: {k!r}")
        val = str(v if v is not None else "")
        if any(c in val for c in "\r\n"):
            raise ExtraToolError(f"некорректное значение заголовка {name}")
        out[name] = val
    return out


def _apis_cfg(cfg: dict) -> dict:
    v = cfg.get("http_apis")
    return v if isinstance(v, dict) else {}


def _public_api(name: str, v: dict) -> dict:
    return {
        "name": name,
        "base_url": v.get("base_url") or "",
        "has_token": bool(v.get("token")),
        "auth_type": v.get("auth_type") or "bearer",
        "header_names": sorted((v.get("headers") or {}).keys()) if isinstance(v.get("headers"), dict) else [],
    }


def _apply_params(url: str, params) -> tuple[str, dict | None]:
    if params in (None, ""):
        return url, None
    if isinstance(params, str):
        s = params.strip()
        if not s:
            return url, None
        try:
            obj = json.loads(s)
            if isinstance(obj, dict):
                params = obj
            else:
                raise ValueError
        except Exception:
            pairs = urllib.parse.parse_qsl(s.lstrip("?"), keep_blank_values=True)
            params = dict(pairs)
    if not isinstance(params, dict):
        raise ExtraToolError("params должны быть объектом или строкой query")
    return url, {str(k): v for k, v in params.items()}


def _do_request(args: dict, *, default_method: str = "GET",
                extra_secrets: list[str] | None = None) -> dict:
    cfg = load_config()
    secrets = list(all_secrets()) + list(extra_secrets or [])
    api_name = clean_text(args.get("api"), 80)
    api: dict = {}
    if api_name:
        apis = _apis_cfg(cfg)
        if api_name not in apis or not isinstance(apis.get(api_name), dict):
            raise ExtraToolError(f"API-пресет не найден: {api_name}")
        api = dict(apis[api_name])
    method = str(args.get("method") or default_method or "GET").strip().upper()
    if method not in ("GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"):
        raise ExtraToolError(f"неподдерживаемый HTTP-метод: {method}")
    raw_url = clean_text(args.get("url"), 4000)
    if not raw_url and api.get("base_url"):
        raw_url = str(api["base_url"])
        method = str(args.get("method") or "GET").upper()
    elif raw_url and api.get("base_url") and not re.match(r"^https?://", raw_url, re.I):
        raw_url = str(api["base_url"]).rstrip("/") + "/" + raw_url.lstrip("/")
    if not raw_url:
        raise ExtraToolError("укажите URL (url)")
    url = valid_url(raw_url, "https")
    url, params = _apply_params(url, args.get("params") or args.get("query"))
    headers = {}
    if api.get("headers") and isinstance(api["headers"], dict):
        headers.update({str(k): str(v) for k, v in api["headers"].items()})
    headers.update(_headers_dict(args.get("headers")))
    token = str(api.get("token") or "").strip()
    if token:
        auth_type = str(api.get("auth_type") or "bearer").lower()
        if auth_type == "basic":
            headers.setdefault("Authorization", "Basic " + base64.b64encode(token.encode()).decode())
        else:
            headers.setdefault("Authorization", f"Bearer {token}")
    bearer = clean_text(args.get("bearer") or args.get("token"), 4000)
    if bearer:
        headers["Authorization"] = f"Bearer {bearer}"
        secrets.append(bearer)
    username = clean_text(args.get("username"), 300)
    password = str(args.get("password") or "")
    if username or password:
        if not username:
            raise ExtraToolError("для Basic-авторизации нужен username")
        headers["Authorization"] = "Basic " + base64.b64encode(f"{username}:{password}".encode()).decode()
        if password:
            secrets.append(password)
    data = None
    json_body = None
    if "json" in args or "json_body" in args or "json_data" in args:
        raw_json = args.get("json") if "json" in args else (
            args.get("json_body") if "json_body" in args else args.get("json_data")
        )
        if isinstance(raw_json, str):
            try:
                json_body = json.loads(raw_json)
            except Exception as e:
                raise ExtraToolError(f"некорректный JSON в теле запроса: {e}")
        else:
            json_body = raw_json
    elif args.get("form") not in (None, ""):
        form = args.get("form")
        if isinstance(form, str):
            try:
                form = json.loads(form)
            except Exception:
                raise ExtraToolError("form должен быть объектом")
        if not isinstance(form, dict):
            raise ExtraToolError("form должен быть объектом")
        data = urllib.parse.urlencode({str(k): v for k, v in form.items()})
        headers.setdefault("Content-Type", "application/x-www-form-urlencoded")
    elif args.get("body") is not None or args.get("data") is not None:
        d = args.get("body") if args.get("body") is not None else args.get("data")
        if isinstance(d, (dict, list)):
            json_body = d
        else:
            data = str(d)
    timeout = _as_int(args.get("timeout") or 20, 20, 1, 300)
    verify = not _truthy(args.get("insecure") or args.get("no_verify"), False)
    if args.get("verify") is not None or args.get("verify_tls") is not None:
        v = args.get("verify") if args.get("verify") is not None else args.get("verify_tls")
        verify = _truthy(v, True)
    follow = _truthy(args.get("follow_redirects"), True)
    if args.get("allow_redirects") is not None:
        follow = _truthy(args.get("allow_redirects"), True)
    max_bytes = _as_int(args.get("max_bytes") or MAX_HTTP_BYTES, MAX_HTTP_BYTES, 1024, 16 * 1024 * 1024)
    started = time.time()
    try:
        resp = http_request(
            url, method=method, params=params, headers=headers, json_body=json_body,
            data=data, timeout=timeout, verify=verify, max_bytes=max_bytes,
            allow_redirects=follow, secrets=secrets,
        )
    except Exception as e:
        raise ExtraToolError(redact(str(e), secrets))
    elapsed = round(time.time() - started, 3)
    status = int(resp.get("status") or 0)
    raw_bytes = resp.get("content") if isinstance(resp.get("content"), (bytes, bytearray)) else b""
    full_text = resp.get("text")
    if not isinstance(full_text, str):
        full_text = bytes(raw_bytes).decode("utf-8", "replace")
    parsed_json = None
    is_json = False
    ctype = str((resp.get("headers") or {}).get("content-type") or "").lower()
    if "json" in ctype or full_text.lstrip().startswith(("{", "[")):
        try:
            parsed_json = json.loads(full_text)
            is_json = True
        except Exception:
            parsed_json = None
    max_chars = _as_int(args.get("max_chars") or 12000, 12000, 200, 100000)
    text_out = full_text
    truncated = len(full_text) > max_chars
    if truncated:
        text_out = full_text[:max_chars].rstrip() + "\n…[обрезано]"
    resp_headers = {}
    for k, v in (resp.get("headers") or {}).items():
        resp_headers[str(k).lower()] = redact(str(v), secrets)
    out = {
        "ok": True, "action": "request", "method": method, "url": redact(str(resp.get("url") or url), secrets),
        "status": status, "success": 200 <= status < 400,
        "headers": resp_headers, "bytes": len(raw_bytes), "elapsed_s": elapsed,
        "text": redact(text_out, secrets), "truncated": truncated,
        "json": parsed_json if is_json else None,
        "content_type": resp_headers.get("content-type", ""),
    }
    if api_name:
        out["api"] = api_name
    save_to = args.get("save_to") or args.get("output")
    if save_to not in (None, ""):
        dest = _resolve_path(str(save_to), default_dir=os.path.join(_workspace_dir(), "downloads"))
        if os.path.isdir(dest):
            basename = os.path.basename(urllib.parse.urlparse(str(resp.get("url") or url)).path) or "response.bin"
            dest = os.path.join(dest, basename)
        os.makedirs(os.path.dirname(dest) or ".", exist_ok=True)
        tmp = dest + ".tmp-" + uuid.uuid4().hex[:6]
        with open(tmp, "wb") as f:
            f.write(bytes(raw_bytes))
        os.replace(tmp, dest)
        try:
            os.chmod(dest, 0o600)
        except Exception:
            pass
        out["saved_to"] = dest
        out["saved_bytes"] = len(raw_bytes)
    return out


# ------------------------------------------------------------------ JSON
def _tokens(pointer) -> list:
    s = str(pointer or "").strip()
    if not s or s == ".":
        return []
    if s.startswith("/"):
        parts = s[1:].split("/")
        return [p.replace("~1", "/").replace("~0", "~") for p in parts]
    out: list = []
    i = 0
    while i < len(s):
        ch = s[i]
        if ch == ".":
            i += 1
            continue
        if ch == "[":
            j = s.find("]", i)
            if j < 0:
                raise ExtraToolError(f"некорректный путь JSON: {pointer}")
            inner = s[i + 1:j].strip()
            if (inner.startswith('"') and inner.endswith('"')) or (inner.startswith("'") and inner.endswith("'")):
                out.append(inner[1:-1])
            elif inner == "*":
                out.append("*")
            else:
                try:
                    out.append(int(inner))
                except Exception:
                    raise ExtraToolError(f"некорректный индекс в пути JSON: {inner}")
            i = j + 1
            continue
        m = re.match(r"[^.\[]+", s[i:])
        if not m:
            raise ExtraToolError(f"некорректный путь JSON: {pointer}")
        out.append(m.group(0))
        i += len(m.group(0))
    return out


def _file_or_inline(args: dict, keys=("file", "source", "path")) -> tuple[object, str]:
    for k in keys:
        if args.get(k) not in (None, ""):
            p = _resolve_path(str(args[k]), default_dir=_workspace_dir())
            if not os.path.isfile(p):
                raise ExtraToolError(f"файл не найден: {p}")
            try:
                with open(p, encoding="utf-8") as f:
                    return json.load(f), p
            except Exception as e:
                raise ExtraToolError(f"некорректный JSON в файле {p}: {e}")
    for k in ("json", "data", "text", "value"):
        if k in args and args[k] is not None:
            v = args[k]
            if isinstance(v, str):
                try:
                    return json.loads(v), "inline"
                except Exception as e:
                    raise ExtraToolError(f"некорректный JSON: {e}")
            return v, "inline"
    raise ExtraToolError("укажите JSON (json/text) или файл (file)")


def _json_get(value, tokens):
    cur = value
    for t in tokens:
        if t == "*":
            if isinstance(cur, dict):
                cur = list(cur.values())
            elif isinstance(cur, list):
                cur = list(cur)
            else:
                raise ExtraToolError("'*' применим только к объекту или массиву")
        elif isinstance(cur, dict):
            if t not in cur:
                raise ExtraToolError(f"ключ не найден: {t}")
            cur = cur[t]
        elif isinstance(cur, list):
            if not isinstance(t, int) or t < 0 or t >= len(cur):
                raise ExtraToolError(f"индекс вне массива: {t}")
            cur = cur[t]
        else:
            raise ExtraToolError(f"нельзя перейти по '{t}': значение не объект и не массив")
    return cur


def _json_set(value, tokens, new_value):
    if not tokens:
        return new_value
    root = copy.deepcopy(value)
    cur = root
    for idx, t in enumerate(tokens[:-1]):
        nxt = tokens[idx + 1]
        if isinstance(cur, dict):
            if t not in cur or not isinstance(cur[t], (dict, list)):
                cur[t] = [] if isinstance(nxt, int) else {}
            cur = cur[t]
        elif isinstance(cur, list):
            if not isinstance(t, int) or t < 0 or t >= len(cur):
                raise ExtraToolError(f"индекс вне массива: {t}")
            cur = cur[t]
        else:
            raise ExtraToolError(f"нельзя изменить путь: '{t}' не в объекте/массиве")
    last = tokens[-1]
    if isinstance(cur, dict):
        cur[last] = new_value
    elif isinstance(cur, list):
        if not isinstance(last, int) or last < 0:
            raise ExtraToolError("для массива нужен числовой индекс")
        if last == len(cur):
            cur.append(new_value)
        elif last < len(cur):
            cur[last] = new_value
        else:
            raise ExtraToolError(f"индекс вне массива: {last}")
    else:
        raise ExtraToolError("нельзя установить значение в не-контейнер")
    return root


def _coerce_value(raw, force_raw: bool = False):
    if force_raw:
        return "" if raw is None else str(raw)
    if not isinstance(raw, str):
        return raw
    s = raw.strip()
    try:
        return json.loads(s)
    except Exception:
        return raw


def _deep_merge(a, b, merge_arrays: bool = False):
    if isinstance(a, dict) and isinstance(b, dict):
        out = copy.deepcopy(a)
        for k, v in b.items():
            if k in out:
                out[k] = _deep_merge(out[k], v, merge_arrays)
            else:
                out[k] = copy.deepcopy(v)
        return out
    if merge_arrays and isinstance(a, list) and isinstance(b, list):
        out = list(a)
        for v in b:
            if v not in out:
                out.append(copy.deepcopy(v))
        return out
    return copy.deepcopy(b)


def _coerce_json_arg(val, what: str):
    if isinstance(val, str):
        s = val.strip()
        p = os.path.expanduser(s)
        if ("\n" not in s and len(s) < 500 and os.path.isfile(p)):
            try:
                with open(p, encoding="utf-8") as f:
                    return json.load(f)
            except Exception as e:
                raise ExtraToolError(f"некорректный JSON в файле {p}: {e}")
        try:
            return json.loads(s)
        except Exception as e:
            raise ExtraToolError(f"{what}: некорректный JSON: {e}")
    return val


# ------------------------------------------------------------------ webhook receiver
def _make_handler():
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):  # noqa: A003
            return

        def _send_json(self, code: int, obj: dict):
            body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _handle(self):
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except Exception:
                length = 0
            if length < 0 or length > 1024 * 1024:
                self._send_json(413, {"ok": False, "error": "body too large"})
                return
            raw = self.rfile.read(length) if length else b""
            with _WEBHOOK_LOCK:
                cfg_path = _WEBHOOK.get("path") or "/hook"
                secret = _WEBHOOK.get("secret") or ""
                max_events = int(_WEBHOOK.get("max_events") or 200)
            parsed = urllib.parse.urlparse(self.path)
            req_path = parsed.path.rstrip("/") or "/"
            want_path = cfg_path.rstrip("/") or "/"
            if want_path != "*" and req_path != want_path:
                self._send_json(404, {"ok": False, "error": "not found"})
                return
            if secret:
                tok = self.headers.get("X-Webhook-Token") or ""
                sig = self.headers.get("X-Ornit-Signature") or ""
                want_sig = "sha256=" + hmac.new(secret.encode("utf-8"), raw, hashlib.sha256).hexdigest()
                if not (hmac.compare_digest(tok, secret) or hmac.compare_digest(sig, want_sig)):
                    self._send_json(401, {"ok": False, "error": "unauthorized"})
                    return
            body_text = raw.decode("utf-8", "replace")
            body_json = None
            if body_text.strip().startswith(("{", "[")):
                try:
                    body_json = json.loads(body_text)
                except Exception:
                    body_json = None
            ev = {
                "id": "w-" + uuid.uuid4().hex[:10],
                "time": _dt.datetime.now().astimezone().isoformat(timespec="seconds"),
                "method": self.command,
                "path": parsed.path,
                "query": {k: v[-1] if v else "" for k, v in urllib.parse.parse_qs(parsed.query).items()},
                "headers": {str(k).lower(): redact_all(str(v)) for k, v in self.headers.items()},
                "body": redact_all(_trim(body_text, 20000)),
                "json": body_json,
                "remote": self.client_address[0] if self.client_address else "",
            }
            with _WEBHOOK_LOCK:
                events = _WEBHOOK["events"]
                events.append(ev)
                if len(events) > max_events:
                    while len(events) > max_events:
                        events.popleft()
            self._send_json(200, {"ok": True, "received": ev["id"]})

        do_GET = _handle
        do_POST = _handle
        do_PUT = _handle
        do_PATCH = _handle
        do_DELETE = _handle

    return Handler


def _webhook_start(args: dict) -> dict:
    port = _as_int(args.get("port") if args.get("port") is not None else 8790, 8790, 0, 65535)
    path = clean_text(args.get("path") or "/hook", 200) or "/hook"
    if not path.startswith("/"):
        path = "/" + path
    if any(c in path for c in " \r\n\x00"):
        raise ExtraToolError("некорректный путь вебхука")
    secret = clean_text(args.get("secret"), 500)
    max_events = _as_int(args.get("max_events") or 200, 200, 1, 2000)
    with _WEBHOOK_LOCK:
        if _WEBHOOK.get("server") is not None:
            raise ExtraToolError(
                f"приём вебхуков уже запущен на порту {_WEBHOOK.get('port')}; сначала выполните webhook_stop"
            )
    try:
        srv = ThreadingHTTPServer(("127.0.0.1", port), _make_handler())
    except OSError as e:
        raise ExtraToolError(f"не удалось занять порт {port}: {e}")
    srv.daemon_threads = True
    actual_port = srv.server_address[1]
    with _WEBHOOK_LOCK:
        _WEBHOOK.update({
            "server": srv, "port": actual_port, "path": path,
            "secret": secret, "max_events": max_events,
            "events": deque(maxlen=max_events),
            "started_at": _dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        })
        t = threading.Thread(target=srv.serve_forever, name="ornit-webhook", daemon=True)
        _WEBHOOK["thread"] = t
        t.start()
    return {
        "ok": True, "action": "webhook_start", "running": True,
        "url": f"http://127.0.0.1:{actual_port}{path}",
        "port": actual_port, "path": path, "host": "127.0.0.1",
        "auth": bool(secret), "max_events": max_events,
    }


def _webhook_stop() -> dict:
    with _WEBHOOK_LOCK:
        srv = _WEBHOOK.get("server")
        th = _WEBHOOK.get("thread")
        port = _WEBHOOK.get("port")
        _WEBHOOK["server"] = None
        _WEBHOOK["thread"] = None
        _WEBHOOK["port"] = None
        _WEBHOOK["secret"] = ""
    if srv is not None:
        try:
            srv.shutdown()
        except Exception:
            pass
        try:
            srv.server_close()
        except Exception:
            pass
    if th is not None and th.is_alive():
        th.join(timeout=2.0)
    return {"ok": True, "action": "webhook_stop", "stopped": srv is not None, "port": port}


def tool_http(args: dict | None = None) -> dict:
    args = args if isinstance(args, dict) else {}
    action = str(args.get("action") or "request").strip().lower()

    if action in ("get", "post", "put", "patch", "delete", "head", "options"):
        a = dict(args)
        a.setdefault("method", action.upper())
        return _do_request(a, default_method=action.upper())
    if action in ("request", "fetch", "api_call", "http"):
        return _do_request(args, default_method="GET")

    # ---- API-пресеты
    if action in ("api_save", "save", "api_add"):
        name = clean_text(args.get("name") or args.get("api"), 80)
        if not name or not re.match(r"^[A-Za-z0-9_.\-]+$", name):
            raise ExtraToolError("укажите корректное имя API-пресета (name)")
        base_url = valid_url(args.get("base_url") or args.get("url"), "https").rstrip("/")
        token = clean_text(args.get("token") or args.get("api_key") or args.get("bearer"), 4000)
        if token and (" " in token or "\n" in token):
            raise ExtraToolError("некорректный токен")
        headers = _headers_dict(args.get("headers"))
        auth_type = str(args.get("auth_type") or "bearer").lower()
        if auth_type not in ("bearer", "basic"):
            raise ExtraToolError("auth_type должен быть bearer или basic")
        with _CONFIG_LOCK:
            cfg = load_config()
            apis = _apis_cfg(cfg)
            cur = dict(apis.get(name) or {}) if isinstance(apis.get(name), dict) else {}
            cur["base_url"] = base_url
            if token:
                cur["token"] = token
            elif not cur.get("token") and "token" in args:
                cur.pop("token", None)
            if headers or "headers" in args:
                cur["headers"] = headers
            cur["auth_type"] = auth_type
            apis[name] = cur
            cfg["http_apis"] = apis
            save_config(cfg)
        return {
            "ok": True, "action": "api_save",
            "api": _public_api(name, cur), "path": config_path(),
            "message": "API-пресет сохранён (токен не выводится)",
        }
    if action in ("api_remove", "remove"):
        name = clean_text(args.get("name") or args.get("api"), 80)
        if not name:
            raise ExtraToolError("укажите имя API-пресета (name)")
        with _CONFIG_LOCK:
            cfg = load_config()
            apis = _apis_cfg(cfg)
            existed = name in apis
            apis.pop(name, None)
            cfg["http_apis"] = apis
            save_config(cfg)
        return {"ok": True, "action": "api_remove", "name": name, "removed": existed,
                "path": config_path()}
    if action in ("api_list", "apis"):
        cfg = load_config()
        apis = _apis_cfg(cfg)
        items = [_public_api(n, v) for n, v in sorted(apis.items()) if isinstance(v, dict)]
        return {"ok": True, "action": "api_list", "count": len(items), "apis": items,
                "config_path": config_path()}

    # ---- отправка вебхука
    if action in ("webhook", "webhook_send", "hook_send"):
        url = valid_url(args.get("url"), "https")
        secret = str(args.get("secret") or "")
        payload = args.get("payload")
        if payload is None:
            payload = args.get("json") if "json" in args else args.get("data")
        if payload is None:
            payload = {"event": clean_text(args.get("event"), 120)} if args.get("event") else {}
        if isinstance(payload, str):
            try:
                payload = json.loads(payload)
            except Exception:
                payload = {"text": payload}
        raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        headers = _headers_dict(args.get("headers"))
        headers.setdefault("Content-Type", "application/json")
        event = clean_text(args.get("event"), 120)
        if event:
            headers["X-Ornit-Event"] = event
        if secret:
            headers["X-Ornit-Signature"] = "sha256=" + hmac.new(
                secret.encode("utf-8"), raw, hashlib.sha256
            ).hexdigest()
        req_args = {
            "url": url, "method": str(args.get("method") or "POST").upper(),
            "headers": headers, "data": raw.decode("utf-8"),
            "timeout": args.get("timeout"), "max_chars": args.get("max_chars") or 4000,
        }
        res = _do_request(req_args, default_method="POST", extra_secrets=[secret] if secret else None)
        res["action"] = "webhook"
        res["event"] = event
        res["signed"] = bool(secret)
        return res

    # ---- приём вебхуков
    if action in ("webhook_start", "webhook_listen", "listen"):
        return _webhook_start(args)
    if action in ("webhook_stop", "listen_stop"):
        return _webhook_stop()
    if action in ("webhook_events", "events", "webhook_inbox"):
        with _WEBHOOK_LOCK:
            events = list(_WEBHOOK["events"])
        limit = _as_int(args.get("limit") or 50, 50, 1, 200)
        event_filter = clean_text(args.get("event"), 120).lower()
        if event_filter:
            events = [e for e in events if str((e.get("headers") or {}).get("x-ornit-event") or "").lower() == event_filter]
        out = events[-limit:]
        if _truthy(args.get("clear"), False):
            with _WEBHOOK_LOCK:
                _WEBHOOK["events"].clear()
        return {"ok": True, "action": "webhook_events", "count": len(out),
                "total": len(events), "events": out}
    if action in ("webhook_status",):
        with _WEBHOOK_LOCK:
            run = _WEBHOOK.get("server") is not None
            port = _WEBHOOK.get("port")
            path = _WEBHOOK.get("path")
            cnt = len(_WEBHOOK.get("events") or [])
            started = _WEBHOOK.get("started_at")
        return {
            "ok": True, "action": "webhook_status", "running": run, "port": port,
            "path": path, "url": f"http://127.0.0.1:{port}{path}" if run else "",
            "events": cnt, "started_at": started,
        }

    # ---- JSON
    if action in ("json_get", "json_extract"):
        data, src = _file_or_inline(args)
        pointer = args.get("pointer") if args.get("pointer") is not None else args.get("key")
        tokens = _tokens(pointer)
        val = _json_get(data, tokens)
        out_val = val
        if isinstance(val, str):
            out_val = redact_all(val)
        return {
            "ok": True, "action": "json_get", "source": src, "pointer": pointer or "",
            "value": out_val, "type": type(val).__name__,
        }
    if action in ("json_set", "json_update"):
        data, src = _file_or_inline(args)
        pointer = args.get("pointer") if args.get("pointer") is not None else args.get("key")
        tokens = _tokens(pointer)
        if not tokens:
            raise ExtraToolError("укажите путь (pointer), например user.name или items[0]")
        if "value" not in args:
            raise ExtraToolError("укажите новое значение (value)")
        new_val = _coerce_value(args.get("value"), _truthy(args.get("raw"), False))
        updated = _json_set(data, tokens, new_val)
        text = json.dumps(updated, ensure_ascii=False, indent=2)
        out = {"ok": True, "action": "json_set", "source": src, "pointer": pointer,
               "value_type": type(new_val).__name__, "text": _trim(text, 20000),
               "chars": len(text)}
        save_to = args.get("save_to") or args.get("output")
        if save_to in (None, "") and _truthy(args.get("overwrite"), False) and src not in ("inline", ""):
            save_to = src
        if save_to not in (None, ""):
            dest = _resolve_path(str(save_to), default_dir=_workspace_dir())
            atomic_write(dest, text + "\n", 0o600)
            out["saved_to"] = dest
        return out
    if action in ("json_validate", "json_parse"):
        raw = args.get("text")
        if raw is not None:
            if not isinstance(raw, str):
                val = raw
                return {"ok": True, "action": "json_validate", "valid": True,
                        "type": type(val).__name__, "keys": len(val) if isinstance(val, (dict, list)) else 0}
            try:
                val = json.loads(raw)
            except Exception as e:
                return {"ok": True, "action": "json_validate", "valid": False, "error": str(e)}
            return {"ok": True, "action": "json_validate", "valid": True,
                    "type": type(val).__name__,
                    "keys": len(val) if isinstance(val, (dict, list)) else 0,
                    "value": val if isinstance(val, (dict, list)) and len(json.dumps(val)) < 4000 else None}
        p = args.get("file") or args.get("source") or args.get("path")
        if p in (None, ""):
            raise ExtraToolError("укажите JSON-текст (text) или файл (file)")
        real = _resolve_path(str(p), default_dir=_workspace_dir())
        if not os.path.isfile(real):
            raise ExtraToolError(f"файл не найден: {real}")
        try:
            with open(real, encoding="utf-8") as f:
                val = json.load(f)
            return {"ok": True, "action": "json_validate", "valid": True, "path": real,
                    "type": type(val).__name__,
                    "keys": len(val) if isinstance(val, (dict, list)) else 0}
        except Exception as e:
            return {"ok": True, "action": "json_validate", "valid": False, "path": real,
                    "error": str(e)}
    if action in ("json_format", "json_pretty", "json_fmt"):
        data, src = _file_or_inline(args)
        compact = _truthy(args.get("compact"), False)
        indent = None if compact else _as_int(args.get("indent") or 2, 2, 1, 8)
        sort_keys = _truthy(args.get("sort_keys"), False)
        if compact:
            text = json.dumps(data, ensure_ascii=False, separators=(",", ":"), sort_keys=sort_keys)
        else:
            text = json.dumps(data, ensure_ascii=False, indent=indent, sort_keys=sort_keys)
        out = {"ok": True, "action": "json_format", "source": src,
               "text": _trim(text, 30000), "chars": len(text)}
        save_to = args.get("save_to") or args.get("output")
        if save_to not in (None, ""):
            dest = _resolve_path(str(save_to), default_dir=_workspace_dir())
            atomic_write(dest, text + "\n", 0o600)
            out["saved_to"] = dest
        return out
    if action in ("json_merge", "json_patch"):
        if "json" not in args and "text" not in args and "file" not in args and "source" not in args:
            raise ExtraToolError("укажите первый объект (json/file) и второй (other)")
        first, src1 = _file_or_inline(args)
        other_raw = args.get("other")
        if other_raw is None and "with" in args:
            other_raw = args.get("with")
        if other_raw is None:
            raise ExtraToolError("укажите второй объект (other)")
        second = _coerce_json_arg(other_raw, "other")
        merge_arrays = _truthy(args.get("merge_arrays"), False)
        merged = _deep_merge(first, second, merge_arrays)
        text = json.dumps(merged, ensure_ascii=False, indent=2)
        out = {"ok": True, "action": "json_merge", "source": src1,
               "text": _trim(text, 30000), "chars": len(text),
               "type": type(merged).__name__,
               "keys": len(merged) if isinstance(merged, (dict, list)) else 0}
        save_to = args.get("save_to") or args.get("output")
        if save_to not in (None, ""):
            dest = _resolve_path(str(save_to), default_dir=_workspace_dir())
            atomic_write(dest, text + "\n", 0o600)
            out["saved_to"] = dest
        return out

    if action in ("status", "info"):
        with _WEBHOOK_LOCK:
            running = _WEBHOOK.get("server") is not None
            port = _WEBHOOK.get("port")
            cnt = len(_WEBHOOK.get("events") or [])
        cfg = load_config()
        apis = _apis_cfg(cfg)
        return {
            "ok": True, "action": "status", "config_path": config_path(),
            "apis": [_public_api(n, v) for n, v in sorted(apis.items()) if isinstance(v, dict)],
            "webhook_server": {"running": running, "port": port, "events": cnt},
            "capabilities": ["request", "webhook_send", "webhook_listen", "json"],
        }
    raise ExtraToolError(
        f"неизвестное действие http: {action} (request/get/post/put/patch/delete, webhook_send, "
        "webhook_start, webhook_events, webhook_stop, webhook_status, api_save, api_remove, api_list, "
        "json_get, json_set, json_validate, json_format, json_merge, status)"
    )
