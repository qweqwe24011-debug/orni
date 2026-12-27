"""Общие утилиты инструментов коммуникаций (функции 31–36)."""
from __future__ import annotations

import json
import os
import re
import tempfile
import threading
import time
from html import unescape as _html_unescape
from html.parser import HTMLParser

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

MAX_TEXT = 12000
_CONFIG_LOCK = threading.RLock()


class CommToolError(SystemToolError):
    """Ошибка инструмента коммуникаций."""


# ------------------------------------------------------------------ конфиг
def config_path() -> str:
    raw = os.environ.get("VOICE_ASSISTANT_COMM")
    if raw:
        return os.path.realpath(os.path.abspath(os.path.expanduser(raw)))
    return os.path.join(os.path.expanduser("~"), ".config", "voice-assistant", "comm.json")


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
    fd, tmp = tempfile.mkstemp(prefix=".comm-", suffix=".tmp", dir=parent)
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


# ------------------------------------------------------------------ базовые проверки
def clean_text(v, limit: int = 256) -> str:
    return str(v if v is not None else "").strip()[:limit]


def valid_alias(raw, what: str = "имя") -> str:
    s = clean_text(raw, 64)
    if not s:
        raise CommToolError(f"не указано {what}")
    if not re.match(r"^[A-Za-z0-9А-Яа-яЁё_.@ -]+$", s):
        raise CommToolError(f"некорректное {what}: {raw!r}")
    return s


def redact(text, secrets: list[str] | None = None) -> str:
    out = str(text or "")
    for s in secrets or []:
        if s and len(str(s)) >= 2:
            out = out.replace(str(s), "***")
    return out


def clean_email(raw, what: str = "email") -> str:
    s = clean_text(raw, 254)
    if not s or any(c in s for c in "\r\n\x00<>"):
        raise CommToolError(f"некорректный {what}")
    if not re.match(r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+$", s):
        raise CommToolError(f"некорректный {what}: {raw!r}")
    return s


def split_emails(raw, what: str = "адреса") -> list[str]:
    if raw in (None, ""):
        return []
    if isinstance(raw, (list, tuple)):
        items = []
        for x in raw:
            items.extend(split_emails(str(x), what))
        return items
    parts = [p.strip() for p in re.split(r"[,;\n]+", str(raw)) if p.strip()]
    out = []
    for p in parts:
        # допускаем формат "Имя <user@example.com>"
        m = re.match(r"^(.*?)<([^>]+)>$", p)
        if m:
            addr = clean_email(m.group(2).strip(), what)
            name = clean_text(m.group(1), 80).strip().strip('"')
            out.append(f"{name} <{addr}>" if name else addr)
        else:
            out.append(clean_email(p, what))
    return out


def email_addr(raw) -> str:
    """Вытащить чистый адрес из 'Имя <a@b>'."""
    s = str(raw or "")
    m = re.search(r"<([^>]+)>", s)
    return (m.group(1) if m else s).strip()


def valid_url(raw, default_scheme: str = "https") -> str:
    s = clean_text(raw, 2000)
    if not s:
        raise CommToolError("не указан URL")
    if not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", s):
        s = default_scheme + "://" + s
    if not re.match(r"^https?://", s, re.I):
        raise CommToolError("поддерживаются только http/https URL")
    if any(c in s for c in "\r\n\x00 "):
        raise CommToolError("некорректный URL (пробелы и переводы строк запрещены)")
    return s


def clean_phone(raw, what: str = "номер телефона") -> str:
    s = clean_text(raw, 64)
    if not s:
        raise CommToolError(f"не указан {what}")
    if not re.match(r"^\+?[0-9][0-9()\-. ]{1,30}$", s):
        raise CommToolError(f"некорректный {what}: {raw!r}")
    digits = re.sub(r"[^0-9+]", "", s)
    if len(re.sub(r"\D", "", digits)) < 2:
        raise CommToolError(f"некорректный {what}: {raw!r}")
    return digits


def is_phone_like(raw) -> bool:
    s = str(raw or "").strip()
    return bool(s) and bool(re.fullmatch(r"\+?[0-9][0-9()\-. ]{1,30}", s))


def find_secret_values(obj, keys=("password", "token", "access_token", "cloud_token", "secret", "api_key", "key")) -> list[str]:
    out: list[str] = []

    def walk(x):
        if isinstance(x, dict):
            for k, v in x.items():
                lk = str(k).lower()
                if any(sk in lk for sk in keys) and isinstance(v, str) and v:
                    out.append(v)
                else:
                    walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)

    walk(obj)
    return out


# ------------------------------------------------------------------ HTTP
try:
    import requests as _requests
except Exception:  # pragma: no cover
    _requests = None

import urllib.error
import urllib.parse
import urllib.request

try:
    import urllib3 as _urllib3
    _urllib3.disable_warnings(_urllib3.exceptions.InsecureRequestWarning)
except Exception:  # pragma: no cover
    _urllib3 = None


_UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
MAX_HTTP_BYTES = 4 * 1024 * 1024


def http_request(url: str, *, method: str = "GET", params: dict | None = None,
                 headers: dict | None = None, json_body=None, data=None,
                 timeout: float = 15, verify: bool = True,
                 max_bytes: int = MAX_HTTP_BYTES, allow_redirects: bool = True,
                 secrets: list[str] | None = None) -> dict:
    """HTTP-запрос (requests, запасной путь urllib). Возвращает status/headers/content/text/url."""
    method = method.upper()
    hdrs = {"User-Agent": _UA}
    if headers:
        hdrs.update({str(k): str(v) for k, v in headers.items()})
    try:
        if _requests is not None:
            resp = _requests.request(
                method, url, params=params, headers=hdrs, json=json_body, data=data,
                timeout=max(1.0, float(timeout)), verify=verify, allow_redirects=allow_redirects,
                stream=True,
            )
            content = b""
            try:
                for chunk in resp.iter_content(65536):
                    if not chunk:
                        continue
                    content += chunk
                    if len(content) > max_bytes:
                        content = content[:max_bytes]
                        break
            finally:
                resp.close()
            rh = {str(k).lower(): str(v) for k, v in resp.headers.items()}
            enc = rh.get("content-encoding", "").lower()
            if enc in ("gzip", "deflate", "br") and content:
                # requests распаковывает автоматически при iter_content, но на всякий случай
                pass
            charset = None
            ct = rh.get("content-type", "")
            m = re.search(r"charset=([\w.-]+)", ct, re.I)
            if m:
                charset = m.group(1)
            try:
                text = content.decode(charset or "utf-8", "replace")
            except Exception:
                text = content.decode("utf-8", "replace")
            return {"status": resp.status_code, "headers": rh, "content": content,
                    "text": text, "url": str(resp.url or url)}
        # ---- urllib fallback
        full = url
        if params:
            sep = "&" if "?" in url else "?"
            full = url + sep + urllib.parse.urlencode(params)
        raw_data = None
        if json_body is not None:
            raw_data = json.dumps(json_body).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json")
        elif data is not None:
            raw_data = data if isinstance(data, bytes) else str(data).encode("utf-8")
        req = urllib.request.Request(full, data=raw_data, headers=hdrs, method=method)
        import ssl as _ssl
        ctx = None
        if not verify:
            ctx = _ssl._create_unverified_context()
        with urllib.request.urlopen(req, timeout=max(1.0, float(timeout)), context=ctx) as resp:
            content = resp.read(max_bytes + 1)[:max_bytes]
            rh = {str(k).lower(): str(v) for k, v in resp.headers.items()}
            return {"status": resp.status, "headers": rh, "content": content,
                    "text": content.decode("utf-8", "replace"), "url": resp.geturl()}
    except Exception as e:
        msg = redact(str(e), secrets or [])
        if isinstance(e, urllib.error.HTTPError):
            raise CommToolError(f"HTTP {e.code} от {url}: {msg}")
        raise CommToolError(f"ошибка запроса к {url}: {msg}")


def http_json(url: str, *, method: str = "GET", params: dict | None = None,
              headers: dict | None = None, json_body=None, data=None,
              timeout: float = 15, verify: bool = True, secrets: list[str] | None = None):
    r = http_request(url, method=method, params=params, headers=headers, json_body=json_body,
                     data=data, timeout=timeout, verify=verify, secrets=secrets)
    txt = r["text"].strip()
    if not txt:
        return None, r
    try:
        return json.loads(txt), r
    except Exception as e:
        raise CommToolError(f"некорректный JSON от {url}: {redact(str(e), secrets or [])}")


# ------------------------------------------------------------------ HTML
class _TextExtractor(HTMLParser):
    SKIP = {"script", "style", "noscript", "svg", "template", "head"}
    BLOCK = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6",
             "section", "article", "header", "footer", "blockquote", "pre", "table"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.title = ""
        self._in_title = False
        self._skip = 0
        self.links: list[tuple[str, str]] = []
        self._href: str | None = None
        self._link_text: list[str] = []
        self.meta: dict[str, str] = {}
        self.inputs: list[dict] = []

    def handle_starttag(self, tag, attrs):
        t = tag.lower()
        a = {str(k).lower(): (v or "") for k, v in attrs}
        if t == "title":
            self._in_title = True
        if t in self.SKIP:
            self._skip += 1
        if t in self.BLOCK:
            self.parts.append("\n")
        if t == "a":
            self._href = a.get("href") or ""
            self._link_text = []
        if t == "meta":
            key = (a.get("property") or a.get("name") or "").lower()
            if key and a.get("content"):
                self.meta[key] = a["content"]
        if t in ("input", "textarea", "select"):
            self.inputs.append({"tag": t, "type": a.get("type", "text"), "name": a.get("name", ""),
                                "id": a.get("id", ""), "placeholder": a.get("placeholder", "")})
        if t == "img" and a.get("alt"):
            self.parts.append(" " + a["alt"] + " ")

    def handle_endtag(self, tag):
        t = tag.lower()
        if t == "title":
            self._in_title = False
        if t in self.SKIP and self._skip > 0:
            self._skip -= 1
        if t in self.BLOCK:
            self.parts.append("\n")
        if t == "a" and self._href is not None:
            txt = " ".join("".join(self._link_text).split())
            if txt and self._href.strip():
                self.links.append((txt, self._href.strip()))
            self._href = None
            self._link_text = []

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        if self._skip:
            return
        if self._href is not None:
            self._link_text.append(data)
        self.parts.append(data)

    def text(self) -> str:
        raw = "".join(self.parts)
        lines = [" ".join(ln.split()) for ln in raw.splitlines()]
        out = []
        for ln in lines:
            if ln:
                out.append(ln)
            elif out and out[-1] != "":
                out.append("")
        return "\n".join(out).strip()


def strip_html(raw: str) -> str:
    if not raw:
        return ""
    p = _TextExtractor()
    try:
        p.feed(str(raw))
        p.close()
    except Exception:
        pass
    return p.text() or " ".join(_html_unescape(re.sub(r"<[^>]+>", " ", str(raw))).split())


def parse_html_page(html_text: str, base_url: str = "") -> dict:
    p = _TextExtractor()
    try:
        p.feed(html_text or "")
        p.close()
    except Exception:
        pass
    links = []
    seen = set()
    for text, href in p.links:
        if href.startswith(("javascript:", "mailto:", "#")):
            continue
        full = urllib.parse.urljoin(base_url, href) if base_url else href
        if full in seen:
            continue
        seen.add(full)
        links.append({"text": text[:160], "url": full[:600]})
        if len(links) >= 60:
            break
    desc = p.meta.get("description") or p.meta.get("og:description") or ""
    return {
        "title": " ".join(p.title.split())[:300],
        "description": " ".join(desc.split())[:600],
        "text": p.text(),
        "links": links,
        "inputs": p.inputs[:60],
        "meta": p.meta,
    }
