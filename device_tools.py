#!/usr/bin/env python3
"""Инструменты работы с сетью и устройствами (функции 24–30).

* network — локальная сеть: интерфейсы, сканирование устройств (arp/ping/mDNS),
  открытые порты, разрешение имён;
* router — управление роутером: Keenetic RCI и OpenWrt (ubus/SSH): статус, клиенты,
  Wi-Fi список/переключение/перезапуск, гостевой режим, перезагрузка;
* ssh — подключение к устройствам по SSH/Telnet и выполнение команд, сохранённые хосты;
* smarthome — умный дом: Home Assistant (REST API), MQTT и Zigbee2MQTT (свет, розетки,
  климат, датчики, сцены/сервисы);
* tv — телевизоры и колонки: обнаружение и управление DLNA/UPnP-рендерерами,
  Chromecast (Cast v2), HDMI-CEC (cec-client) и ИК-пульты (irsend);
* bluetooth — Bluetooth через bluetoothctl: статус, сканирование, подключение/отключение
  наушников и колонок, сопряжение, передача файлов (OBEX);
* transfer — передача файлов на телефон/ТВ/другой ПК и обратно: KDE Connect, ADB, SMB, SCP.

Пароли и токены хранятся локально в ~/.config/voice-assistant/devices.json (права 600;
путь меняется переменной VOICE_ASSISTANT_DEVICES) и никогда не возвращаются в ответах.
Все действия выполняются сразу, без подтверждения в приложении.
"""
from __future__ import annotations

import concurrent.futures
import hashlib
import http.cookiejar
import ipaddress
import json
import os
import re
import shlex
import socket
import ssl
import struct
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape as _xml_escape

from system_tools import (
    SystemToolError,
    _as_float,
    _as_int,
    _cache_dir,
    _cmd_env,
    _resolve_path,
    _run,
    _trim,
    _truthy,
    _which,
    _workspace_dir,
)

TOOL_NAMES = ("network", "router", "ssh", "smarthome", "tv", "bluetooth", "transfer")
MAX_TEXT = 12000
_CONFIG_LOCK = threading.RLock()
_TELNET_IAC = 255
_TELNET_DONT = 254
_TELNET_DO = 253
_TELNET_WONT = 252
_TELNET_WILL = 251
_TELNET_SB = 250
_TELNET_SE = 240


class DeviceToolError(SystemToolError):
    """Ошибка инструмента устройств."""


# ------------------------------------------------------------------ общие утилиты
def _config_path() -> str:
    raw = os.environ.get("VOICE_ASSISTANT_DEVICES")
    if raw:
        return os.path.realpath(os.path.abspath(os.path.expanduser(raw)))
    return os.path.join(os.path.expanduser("~"), ".config", "voice-assistant", "devices.json")


def _load_config() -> dict:
    path = _config_path()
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


def _save_config(cfg: dict) -> None:
    path = _config_path()
    parent = os.path.dirname(path) or "."
    os.makedirs(parent, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".devices-", suffix=".tmp", dir=parent)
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


def _redact(text: str, secrets: list[str]) -> str:
    out = str(text or "")
    for s in secrets:
        if s and len(s) >= 2:
            out = out.replace(s, "***")
    return out


def _clean_text(v, limit: int = 256) -> str:
    return str(v if v is not None else "").strip()[:limit]


def _valid_alias(raw, what: str = "имя") -> str:
    s = _clean_text(raw, 64)
    if not s:
        raise DeviceToolError(f"не указано {what}")
    if not re.match(r"^[\w .@+-]{1,64}$", s, re.UNICODE):
        raise DeviceToolError(f"некорректное {what}: {raw!r}")
    return s


def _clean_user(raw, what: str = "имя пользователя") -> str:
    s = _clean_text(raw, 128)
    if not s:
        return ""
    if s.startswith("-") or not re.match(r"^[A-Za-z0-9_.+-]+$", s):
        raise DeviceToolError(f"некорректное {what}: {raw!r}")
    return s


def _clean_ssid(raw, what: str = "SSID") -> str:
    s = _clean_text(raw, 128)
    if any(ord(c) < 32 for c in s):
        raise DeviceToolError(f"некорректный {what}: управляющие символы запрещены")
    return s


def _clean_host(raw, what: str = "адрес") -> str:
    s = _clean_text(raw, 253)
    if not s:
        raise DeviceToolError(f"не указан {what}")
    if s.startswith("-") or any(c in s for c in "\r\n\t\x00 \"'<>|;&$`\\"):
        raise DeviceToolError(f"некорректный {what}: {raw!r}")
    if not re.match(r"^[A-Za-z0-9_.:%\[\]-]+$", s):
        raise DeviceToolError(f"некорректный {what}: {raw!r}")
    return s


def _valid_url(raw, default_scheme: str = "http") -> str:
    s = _clean_text(raw, 500)
    if not s:
        raise DeviceToolError("не указан URL")
    if not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", s):
        s = default_scheme + "://" + s
    u = urllib.parse.urlsplit(s)
    if u.scheme not in ("http", "https"):
        raise DeviceToolError(f"поддерживаются только http/https URL: {raw!r}")
    if not u.hostname:
        raise DeviceToolError(f"некорректный URL: {raw!r}")
    if u.username or u.password:
        raise DeviceToolError("не указывайте логин/пароль в URL — используйте поля username/password")
    # нормализуем без хвостового слэша
    path = u.path.rstrip("/")
    return urllib.parse.urlunsplit((u.scheme, u.netloc, path, "", ""))


def _normalize_mac(raw, what: str = "MAC-адрес") -> str:
    s = _clean_text(raw, 32).replace("-", ":").replace(".", "")
    if re.match(r"^[0-9A-Fa-f]{12}$", s):
        s = ":".join(s[i:i + 2] for i in range(0, 12, 2))
    if not re.match(r"^([0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}$", s):
        raise DeviceToolError(f"некорректный {what}: {raw!r}")
    return s.upper()


def _is_mac(raw: str) -> bool:
    try:
        _normalize_mac(raw)
        return True
    except Exception:
        return False


def _resolve_host_ip(host: str, timeout: float = 4.0) -> str:
    """Разрешить имя/IP в IPv4 (с поддержкой .local через avahi)."""
    h = _clean_host(host)
    try:
        return str(ipaddress.ip_address(h))
    except ValueError:
        pass
    if h.lower().endswith(".local") and _which("avahi-resolve"):
        try:
            r = _run(["avahi-resolve", "-n", h], timeout=max(1, int(timeout)))
            if r.returncode == 0:
                parts = (r.stdout or "").strip().split()
                if len(parts) >= 2 and parts[1]:
                    return str(ipaddress.ip_address(parts[1]))
        except Exception:
            pass
    try:
        infos = socket.getaddrinfo(h, None, socket.AF_INET, socket.SOCK_STREAM)
        if infos:
            return str(ipaddress.ip_address(infos[0][4][0]))
    except Exception as e:
        raise DeviceToolError(f"не удалось разрешить адрес {h}: {e}")
    raise DeviceToolError(f"не удалось разрешить адрес {h}")


def _json_loads_safe(text: str, what: str = "ответ"):
    if not (text or "").strip():
        return None
    try:
        return json.loads(text)
    except Exception as e:
        raise DeviceToolError(f"не удалось разобрать JSON ({what}): {e}: {_trim(text, 300)}")


# ------------------------------------------------------------------ HTTP-клиент
class _HttpClient:
    def __init__(self, base_url: str, *, timeout: int = 15, insecure: bool = False,
                 headers: dict | None = None, cookies: bool = True):
        self.base = base_url.rstrip("/")
        self.timeout = max(1, int(timeout))
        self.headers = dict(headers or {})
        self.insecure = bool(insecure)
        handlers = []
        if cookies:
            self.cookies = http.cookiejar.CookieJar()
            handlers.append(urllib.request.HTTPCookieProcessor(self.cookies))
        else:
            self.cookies = None
        if insecure:
            ctx = ssl._create_unverified_context()
        else:
            ctx = ssl.create_default_context()
        handlers.append(urllib.request.HTTPSHandler(context=ctx))
        self.opener = urllib.request.build_opener(*handlers)

    def _url(self, path_or_url: str) -> str:
        if re.match(r"^https?://", path_or_url):
            return path_or_url
        if not path_or_url.startswith("/"):
            path_or_url = "/" + path_or_url
        return self.base + path_or_url

    def request(self, path_or_url: str, *, method: str = "GET", json_body=None,
                data: bytes | str | None = None, headers: dict | None = None,
                timeout: int | None = None) -> tuple[int, dict, str]:
        url = self._url(path_or_url)
        hdrs = dict(self.headers)
        if headers:
            hdrs.update(headers)
        body = None
        if json_body is not None:
            body = json.dumps(json_body).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json")
        elif data is not None:
            body = data.encode("utf-8") if isinstance(data, str) else data
        req = urllib.request.Request(url, data=body, headers=hdrs, method=method.upper())
        try:
            with self.opener.open(req, timeout=timeout or self.timeout) as resp:
                raw = resp.read(4 * 1024 * 1024)
                text = raw.decode("utf-8", "replace")
                return resp.status, {k.lower(): v for k, v in resp.headers.items()}, text
        except urllib.error.HTTPError as e:
            try:
                raw = e.read(1024 * 1024)
                text = raw.decode("utf-8", "replace")
            except Exception:
                text = ""
            return e.code, {k.lower(): v for k, v in (e.headers or {}).items()}, text
        except urllib.error.URLError as e:
            reason = getattr(e, "reason", e)
            raise DeviceToolError(f"не удалось подключиться к {url}: {reason}")
        except socket.timeout:
            raise DeviceToolError(f"таймаут подключения к {url}")
        except Exception as e:
            raise DeviceToolError(f"ошибка запроса к {url}: {e}")

    def json(self, path_or_url: str, *, method: str = "GET", json_body=None,
             headers: dict | None = None, timeout: int | None = None):
        status, hdrs, text = self.request(path_or_url, method=method, json_body=json_body,
                                          headers=headers, timeout=timeout)
        return status, hdrs, _json_loads_safe(text, f"{method} {path_or_url}")


# ------------------------------------------------------------------ SSH / Telnet
def _ssh_host_public(name: str, cfg: dict) -> dict:
    out = {
        "name": name,
        "host": cfg.get("host"),
        "port": cfg.get("port", 22 if cfg.get("protocol", "ssh") == "ssh" else 23),
        "user": cfg.get("user") or cfg.get("username"),
        "protocol": cfg.get("protocol") or "ssh",
        "has_password": bool(cfg.get("password")),
        "key": cfg.get("key"),
    }
    return out


def _resolve_ssh_config(cfg: dict, args: dict, *, require_host: bool = True) -> dict:
    """Собрать параметры SSH/Telnet из сохранённого хоста или аргументов."""
    ref = args.get("host") or args.get("alias") or args.get("host_id") or args.get("name")
    hosts = cfg.get("ssh_hosts") if isinstance(cfg.get("ssh_hosts"), dict) else {}
    base: dict = {}
    alias = None
    if ref not in (None, ""):
        rs = str(ref).strip()
        if rs in hosts:
            alias = rs
            base = dict(hosts[rs])
        else:
            for k, v in hosts.items():
                if str(k).lower() == rs.lower():
                    alias = k
                    base = dict(v)
                    break
    elif require_host and len(hosts) == 1:
        alias, base = next(iter(hosts.items()))
        base = dict(base)
    # явные параметры переопределяют сохранённые
    explicit: dict = {}
    raw_host = None
    hv = args.get("host")
    if hv not in (None, ""):
        hv_s = str(hv).strip()
        if not (alias and hv_s.lower() == str(alias).lower()):
            raw_host = hv
    if raw_host is None and not (alias and "host" not in base):
        for k in ("address", "ip", "hostname"):
            if args.get(k) not in (None, ""):
                raw_host = args.get(k)
                break
    for k_dst, keys in (("user", ("username",)), ("password", ()),
                        ("key", ("identity_file", "key_file")), ("port", ()),
                        ("protocol", ()), ("timeout", ())):
        for k in (k_dst,) + keys:
            if k in args and args[k] not in (None, ""):
                explicit[k_dst] = args[k]
                break
    if raw_host not in (None, ""):
        rh = _clean_text(raw_host, 253)
        if "@" in rh:
            u, h = rh.rsplit("@", 1)
            if u:
                explicit["user"] = u
            raw_host = h
        explicit["host"] = raw_host
    merged = dict(base)
    merged.update(explicit)
    if alias and not merged.get("host"):
        merged["host"] = alias
    if require_host and not merged.get("host"):
        raise DeviceToolError("не указан хост (host) или сохранённый SSH-хост")
    if "host" in merged and merged["host"]:
        merged["host"] = _clean_host(merged["host"], "хост")
    proto = str(merged.get("protocol") or "ssh").strip().lower()
    if proto in ("telnet", "тelnet"):
        proto = "telnet"
    if proto not in ("ssh", "telnet"):
        raise DeviceToolError("протокол должен быть ssh или telnet")
    merged["protocol"] = proto
    if merged.get("user") not in (None, ""):
        merged["user"] = _clean_user(merged.get("user"))
    default_port = 23 if proto == "telnet" else 22
    port = _as_int(merged.get("port") or default_port, default_port, 1, 65535)
    merged["port"] = port
    if merged.get("key"):
        merged["key"] = os.path.expanduser(str(merged["key"]))
    merged["timeout"] = _as_int(merged.get("timeout") or 30, 30, 1, 300)
    if alias:
        merged["_alias"] = alias
    return merged


def _make_askpass() -> tuple[str, str]:
    """Создать временный SSH_ASKPASS-скрипт; возвращает (путь, env-переменная)."""
    cache = _cache_dir()
    os.makedirs(cache, exist_ok=True)
    fd, path = tempfile.mkstemp(prefix="ornit-askpass-", suffix=".sh", dir=cache)
    env_var = "ORNIT_SSH_ASKPASS_PASSWORD_" + uuid.uuid4().hex[:8]
    script = "#!/bin/sh\nprintf '%s\\n' \"$" + env_var + "\"\n"
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(script)
    os.chmod(path, 0o700)
    return path, env_var


def _run_ssh_command(cfg: dict, command: str, *, timeout: int = 30,
                     stdin_text: str | None = None) -> dict:
    if not isinstance(command, str) or not command.strip():
        raise DeviceToolError("не указана команда для выполнения")
    if "\x00" in command:
        raise DeviceToolError("команда содержит недопустимый символ NUL")
    proto = cfg.get("protocol") or "ssh"
    if proto == "telnet":
        return _telnet_run(cfg, command, timeout=timeout, stdin_text=stdin_text)
    ssh = _which("ssh")
    if not ssh:
        raise DeviceToolError("ssh не найден (установите openssh-client)")
    host = cfg["host"]
    user = _clean_user(cfg.get("user")) if cfg.get("user") else ""
    port = _as_int(cfg.get("port") or 22, 22, 1, 65535)
    password = str(cfg.get("password") or "")
    key = cfg.get("key")
    cmd = [ssh, "-o", "StrictHostKeyChecking=accept-new",
           "-o", f"ConnectTimeout={max(3, min(timeout, 15))}",
           "-o", "NumberOfPasswordPrompts=1"]
    if key:
        if not os.path.isfile(os.path.expanduser(str(key))):
            raise DeviceToolError(f"SSH-ключ не найден: {key}")
        cmd += ["-i", os.path.expanduser(str(key)), "-o", "IdentitiesOnly=yes"]
    if not password:
        cmd += ["-o", "BatchMode=yes"]
    cmd += ["-p", str(port)]
    dest = f"{user}@{host}" if user else host
    cmd.append(dest)
    cmd.append(command)
    env_extra: dict = {}
    askpass_path = None
    input_data = stdin_text if stdin_text is not None else ""
    try:
        if password:
            askpass_path, env_var = _make_askpass()
            env_extra = {
                "SSH_ASKPASS": askpass_path,
                "SSH_ASKPASS_REQUIRE": "force",
                "DISPLAY": os.environ.get("DISPLAY") or ":0",
                env_var: password,
            }
        try:
            r = _run(cmd, timeout=timeout, env=env_extra or None, input_text=input_data)
        except SystemToolError as e:
            raise DeviceToolError(_redact(str(e), [password]))
        stdout = _redact(r.stdout or "", [password])
        stderr = _redact(r.stderr or "", [password])
        out_text = "\n".join(x.strip() for x in (stdout, stderr) if x and x.strip())
        return {
            "exit_code": r.returncode,
            "stdout": _trim(stdout, MAX_TEXT),
            "stderr": _trim(stderr, MAX_TEXT),
            "output": _trim(out_text, MAX_TEXT),
            "truncated": len(r.stdout or "") > MAX_TEXT or len(r.stderr or "") > MAX_TEXT,
        }
    finally:
        if askpass_path:
            try:
                os.unlink(askpass_path)
            except Exception:
                pass


def _telnet_clean(data: bytes) -> bytes:
    """Убрать IAC-последовательности Telnet и ответить согласием на минимум."""
    out = bytearray()
    i = 0
    n = len(data)
    while i < n:
        b = data[i]
        if b != _TELNET_IAC:
            out.append(b)
            i += 1
            continue
        if i + 1 >= n:
            break
        cmd = data[i + 1]
        if cmd == _TELNET_IAC:
            out.append(_TELNET_IAC)
            i += 2
        elif cmd in (_TELNET_DO, _TELNET_DONT, _TELNET_WILL, _TELNET_WONT) and i + 2 < n:
            # отказываемся от всех опций (WONT/DONT), чтобы не зависеть от negotiated режима
            i += 3
        elif cmd == _TELNET_SB:
            j = i + 2
            while j + 1 < n and not (data[j] == _TELNET_IAC and data[j + 1] == _TELNET_SE):
                j += 1
            i = min(n, j + 2)
        else:
            i += 2
    return bytes(out)


def _telnet_run(cfg: dict, command: str, *, timeout: int = 30,
                stdin_text: str | None = None) -> dict:
    host = cfg["host"]
    port = _as_int(cfg.get("port") or 23, 23, 1, 65535)
    user = _clean_user(cfg.get("user")) if cfg.get("user") else ""
    password = str(cfg.get("password") or "")
    if any(c in password for c in "\r\n\x00"):
        raise DeviceToolError("некорректный пароль Telnet")
    deadline = time.time() + max(2, timeout)
    buf = bytearray()

    def recv_some(wait: float) -> bytes:
        remaining = deadline - time.time()
        if remaining <= 0:
            return b""
        s.settimeout(max(0.1, min(wait, remaining)))
        try:
            return s.recv(4096)
        except socket.timeout:
            return b""

    def text() -> str:
        return _telnet_clean(bytes(buf)).decode("utf-8", "replace")

    try:
        s = socket.create_connection((host, port), timeout=min(max(timeout, 2), 15))
    except Exception as e:
        raise DeviceToolError(f"не удалось подключиться к {host}:{port} по Telnet: {e}")
    try:
        s.settimeout(1.5)
        # приветствие / приглашение логина
        started = time.time()
        while time.time() < deadline and time.time() - started < 3:
            chunk = recv_some(0.6)
            if chunk:
                buf.extend(chunk)
                low = text().lower()
                if any(x in low for x in ("login:", "username:", "логин:")):
                    break
            else:
                break
        low = text().lower()
        if user and any(x in low for x in ("login:", "username:", "логин:")):
            s.sendall((user + "\r\n").encode("utf-8", "replace"))
            buf.clear()
            started = time.time()
            while time.time() < deadline and time.time() - started < 4:
                chunk = recv_some(0.6)
                if chunk:
                    buf.extend(chunk)
                    low = text().lower()
                    if "password:" in low or "пароль:" in low:
                        break
                else:
                    break
        if password and ("password:" in text().lower() or "пароль:" in text().lower()):
            s.sendall((password + "\r\n").encode("utf-8", "replace"))
            buf.clear()
            # ждём приглашение после входа
            started = time.time()
            while time.time() < deadline and time.time() - started < 4:
                chunk = recv_some(0.6)
                if chunk:
                    buf.extend(chunk)
                    if re.search(r"[$#>]\s*$", text()):
                        break
                else:
                    break
        if stdin_text:
            s.sendall((stdin_text.rstrip("\n") + "\r\n").encode("utf-8", "replace"))
        s.sendall((command + "\r\n").encode("utf-8", "replace"))
        # читаем результат до приглашения/тишины/конца таймаута
        quiet_after = time.time() + 1.2
        while time.time() < deadline:
            chunk = recv_some(0.5)
            if chunk:
                buf.extend(chunk)
                quiet_after = time.time() + 1.2
            elif time.time() >= quiet_after:
                break
        try:
            s.sendall(b"exit\r\n")
        except Exception:
            pass
        out = _redact(text(), [password])
        if re.search(r"login incorrect|incorrect password|authentication failed|access denied", out, re.I):
            raise DeviceToolError("Telnet: не удалось войти (неверный логин или пароль)")
        return {
            "exit_code": 0,
            "stdout": _trim(out, MAX_TEXT),
            "stderr": "",
            "output": _trim(out, MAX_TEXT),
            "truncated": len(out) > MAX_TEXT,
        }
    except DeviceToolError:
        raise
    except Exception as e:
        raise DeviceToolError(_redact(f"ошибка Telnet: {e}", [password]))
    finally:
        try:
            s.close()
        except Exception:
            pass


# ------------------------------------------------------------------ 24. Сеть
_COMMON_SERVICES = {
    21: "ftp", 22: "ssh", 23: "telnet", 25: "smtp", 53: "dns", 80: "http",
    110: "pop3", 111: "rpcbind", 135: "msrpc", 139: "netbios-ssn", 143: "imap",
    161: "snmp", 389: "ldap", 443: "https", 445: "smb", 465: "smtps", 514: "syslog",
    554: "rtsp", 587: "submission", 631: "ipp", 993: "imaps", 995: "pop3s",
    1080: "socks", 1433: "mssql", 1883: "mqtt", 1900: "upnp", 2049: "nfs",
    3306: "mysql", 3389: "rdp", 5353: "mdns", 5432: "postgresql", 5900: "vnc",
    6379: "redis", 8008: "chromecast-http", 8009: "chromecast", 8080: "http-alt",
    8443: "https-alt", 8883: "mqtt-tls", 9100: "printer", 9090: "prometheus",
    32400: "plex", 49152: "upnp", 51820: "wireguard", 27017: "mongodb",
}
_DEFAULT_PORTS = sorted(_COMMON_SERVICES)


def _parse_ports(raw) -> list[int]:
    if raw in (None, ""):
        return list(_DEFAULT_PORTS)
    if isinstance(raw, (list, tuple)):
        tokens = [str(x) for x in raw]
    else:
        tokens = [x for x in re.split(r"[\s,;]+", str(raw).strip()) if x]
    ports: set[int] = set()
    name_to_port = {v: k for k, v in _COMMON_SERVICES.items()}
    for tok in tokens:
        t = tok.strip().lower()
        if not t:
            continue
        if t in name_to_port:
            ports.add(name_to_port[t])
            continue
        if re.match(r"^\d+$", t):
            p = int(t)
            if not (1 <= p <= 65535):
                raise DeviceToolError(f"некорректный порт: {tok}")
            ports.add(p)
            continue
        m = re.match(r"^(\d+)-(\d+)$", t)
        if m:
            a, b = int(m.group(1)), int(m.group(2))
            if not (1 <= a <= 65535 and 1 <= b <= 65535) or b < a:
                raise DeviceToolError(f"некорректный диапазон портов: {tok}")
            if b - a > 2047:
                raise DeviceToolError("диапазон портов слишком большой (максимум 2048 портов)")
            ports.update(range(a, b + 1))
            continue
        raise DeviceToolError(f"некорректный порт/сервис: {tok!r}")
    if not ports:
        raise DeviceToolError("не указаны порты")
    if len(ports) > 2048:
        raise DeviceToolError("слишком много портов (максимум 2048)")
    return sorted(ports)


def _default_route() -> tuple[str | None, str | None]:
    """Вернуть (шлюз, интерфейс) маршрута по умолчанию."""
    try:
        with open("/proc/net/route", encoding="utf-8") as f:
            lines = f.read().splitlines()[1:]
        for line in lines:
            parts = line.split()
            if len(parts) < 8:
                continue
            iface, dest, gw, flags = parts[0], parts[1], parts[2], int(parts[3], 16)
            if dest == "00000000" and (flags & 0x2):
                try:
                    gateway = socket.inet_ntoa(struct.pack("<L", int(gw, 16)))
                except Exception:
                    gateway = None
                return gateway, iface
    except Exception:
        pass
    if _which("ip"):
        try:
            r = _run(["ip", "route", "show", "default"], timeout=5)
            for line in (r.stdout or "").splitlines():
                m = re.search(r"\bdefault\s+via\s+(\S+)\s+dev\s+(\S+)", line)
                if m:
                    return m.group(1), m.group(2)
        except Exception:
            pass
    return None, None


def _iface_ipv4s() -> list[dict]:
    out: list[dict] = []
    try:
        import psutil  # type: ignore
        addrs = psutil.net_if_addrs()
        stats = psutil.net_if_stats()
    except Exception:
        addrs, stats = {}, {}
    for name in sorted(addrs):
        ips = []
        mac = None
        for sn in addrs[name]:
            if sn.family == socket.AF_INET:
                try:
                    net = ipaddress.IPv4Network(f"{sn.address}/{sn.netmask}", strict=False)
                except Exception:
                    net = None
                ips.append({
                    "ipv4": sn.address,
                    "netmask": sn.netmask,
                    "cidr": str(net) if net else None,
                    "broadcast": getattr(sn, "broadcast", None),
                })
            elif sn.family == getattr(socket, "AF_PACKET", 17) or (
                    sn.family not in (socket.AF_INET, socket.AF_INET6) and sn.address):
                if re.match(r"^([0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}$", str(sn.address or "")):
                    mac = str(sn.address)
        st = stats.get(name) if stats else None
        if not ips and not mac:
            continue
        out.append({
            "name": name,
            "up": bool(getattr(st, "isup", True)) if st is not None else True,
            "speed_mbps": getattr(st, "speed", None) if st is not None else None,
            "mac": mac,
            "ipv4": ips,
        })
    if not out and _which("ip"):
        try:
            r = _run(["ip", "-brief", "-4", "addr"], timeout=5)
            for line in (r.stdout or "").splitlines():
                parts = line.split()
                if len(parts) < 3:
                    continue
                ifname, state = parts[0], parts[1]
                ips = []
                for tok in parts[2:]:
                    if "/" in tok and "." in tok:
                        try:
                            itf = ipaddress.ip_interface(tok)
                            ips.append({
                                "ipv4": str(itf.ip), "netmask": str(itf.netmask),
                                "cidr": str(itf.network), "broadcast": str(itf.network.broadcast_address),
                            })
                        except Exception:
                            pass
                if ips:
                    out.append({"name": ifname, "up": state.upper() != "DOWN", "speed_mbps": None,
                                "mac": None, "ipv4": ips})
        except Exception:
            pass
    return out


def _default_subnet() -> str | None:
    gw, iface = _default_route()
    ifaces = _iface_ipv4s()
    preferences = []
    for it in ifaces:
        if not it.get("up") or it["name"] == "lo":
            continue
        for ip in it["ipv4"]:
            if not ip.get("cidr"):
                continue
            try:
                net = ipaddress.ip_network(ip["cidr"], strict=False)
            except Exception:
                continue
            if net.prefixlen >= 31:
                continue
            score = 0
            if iface and it["name"] == iface:
                score -= 100
            if it["name"].startswith(("en", "wl", "eth")):
                score -= 10
            if it["name"].startswith(("docker", "br-", "veth", "virbr", "tun", "tap", "wg")):
                score += 50
            preferences.append((score, str(net), ip["ipv4"]))
    if preferences:
        preferences.sort(key=lambda x: x[0])
        return preferences[0][1]
    # запасной путь — из ip route default
    if _which("ip"):
        try:
            r = _run(["ip", "route", "show", "default"], timeout=5)
            m = re.search(r"dev\s+(\S+)", r.stdout or "")
            if m:
                dev = m.group(1)
                for it in ifaces:
                    if it["name"] == dev:
                        for ip in it["ipv4"]:
                            if ip.get("cidr"):
                                return ip["cidr"]
        except Exception:
            pass
    return None


def _network_target(raw) -> ipaddress.IPv4Network | None:
    if raw in (None, ""):
        cidr = _default_subnet()
        if not cidr:
            raise DeviceToolError("не удалось определить локальную подсеть — укажите subnet (например 192.168.1.0/24)")
        return ipaddress.IPv4Network(cidr, strict=False)
    s = str(raw).strip()
    try:
        if "/" in s:
            net = ipaddress.ip_network(s, strict=False)
        else:
            addr = ipaddress.ip_address(s)
            if addr.version != 4:
                raise DeviceToolError("поддерживаются только IPv4-сети")
            # если это адрес одного из локальных интерфейсов, берём его подсеть
            net = None
            for it in _iface_ipv4s():
                for ip in it["ipv4"]:
                    if ip["ipv4"] == str(addr) and ip.get("cidr"):
                        net = ipaddress.ip_network(ip["cidr"], strict=False)
                        break
                if net:
                    break
            if net is None:
                net = ipaddress.ip_network(f"{addr}/24", strict=False)
    except ValueError as e:
        raise DeviceToolError(f"некорректная подсеть {raw!r}: {e}")
    if not isinstance(net, ipaddress.IPv4Network):
        raise DeviceToolError("поддерживаются только IPv4-сети")
    return net


def _neighbor_table() -> list[dict]:
    rows: list[dict] = []
    try:
        with open("/proc/net/arp", encoding="utf-8") as f:
            lines = f.read().splitlines()[1:]
        for line in lines:
            parts = line.split()
            if len(parts) < 4:
                continue
            ip, flags, mac = parts[0], parts[2], parts[3]
            if flags == "0x0" or mac.lower() == "00:00:00:00:00:00":
                continue
            try:
                ipaddress.IPv4Address(ip)
            except Exception:
                continue
            rows.append({"ip": ip, "mac": mac.lower(), "device": parts[5] if len(parts) > 5 else None,
                         "state": "reachable"})
    except Exception:
        pass
    if _which("ip"):
        try:
            r = _run(["ip", "neigh", "show"], timeout=5)
            seen = {x["ip"] for x in rows}
            for line in (r.stdout or "").splitlines():
                parts = line.split()
                if not parts:
                    continue
                ip = parts[0].rstrip(":")
                try:
                    ipaddress.IPv4Address(ip)
                except Exception:
                    continue
                mac = None
                state = None
                dev = None
                if "lladdr" in parts:
                    idx = parts.index("lladdr")
                    if idx + 1 < len(parts):
                        mac = parts[idx + 1].lower()
                if "dev" in parts:
                    idx = parts.index("dev")
                    if idx + 1 < len(parts):
                        dev = parts[idx + 1]
                for tok in ("REACHABLE", "STALE", "DELAY", "PROBE", "PERMANENT", "NOARP", "FAILED", "INCOMPLETE"):
                    if tok in parts:
                        state = tok.lower()
                        break
                if state in ("failed", "incomplete") or not mac:
                    continue
                if ip in seen:
                    for row in rows:
                        if row["ip"] == ip:
                            row["mac"] = mac
                            row["state"] = state or row.get("state")
                            row["device"] = dev or row.get("device")
                    continue
                rows.append({"ip": ip, "mac": mac, "device": dev, "state": state or "reachable"})
                seen.add(ip)
        except Exception:
            pass
    return rows


def _avahi_unescape(text: str | None) -> str:
    """Раскодировать avahi-escapes (\\032, \\208\\156...) в UTF-8 строку."""
    if not text:
        return ""
    s = str(text)
    out = bytearray()
    i = 0
    n = len(s)
    while i < n:
        ch = s[i]
        if ch == "\\":
            if i + 3 < n and s[i + 1:i + 4].isdigit():
                val = int(s[i + 1:i + 4])
                if 0 <= val <= 255:
                    out.append(val)
                    i += 4
                    continue
            if i + 1 < n and s[i + 1] in (" ", "\\"):
                out.append(ord(s[i + 1]))
                i += 2
                continue
        out.extend(ch.encode("utf-8"))
        i += 1
    return out.decode("utf-8", "replace")


def _mdns_services(timeout: int = 8) -> list[dict]:
    if not _which("avahi-browse"):
        return []
    try:
        r = _run(["avahi-browse", "-artp"], timeout=max(2, min(int(timeout), 15)))
    except Exception:
        return []
    out: list[dict] = []
    seen = set()
    for line in (r.stdout or "").splitlines():
        if not line.startswith("=;"):
            continue
        parts = line.split(";")
        if len(parts) < 10:
            continue
        proto, name, typ, domain, hostname, address, port = (
            parts[2], parts[3], parts[4], parts[5], parts[6], parts[7], parts[8])
        name = _avahi_unescape(name)
        hostname = _avahi_unescape(hostname)
        if proto != "IPv4" or not address:
            continue
        try:
            ipaddress.IPv4Address(address)
        except Exception:
            continue
        try:
            pnum = int(port) if port else None
        except Exception:
            pnum = None
        host = hostname[:-6] if hostname.lower().endswith(".local") else hostname
        key = (address, typ, name, pnum)
        if key in seen:
            continue
        seen.add(key)
        out.append({"ip": address, "hostname": host or None, "service": typ,
                    "name": name, "port": pnum, "domain": domain})
    return out


def _ping_sweep(net: ipaddress.IPv4Network, timeout: int = 15) -> list[str]:
    hosts = [str(h) for h in net.hosts()]
    if len(hosts) > 1024:
        raise DeviceToolError("подсеть слишком большая (максимум 1024 адреса) — укажите подсеть /22 или меньше")
    if not _which("ping"):
        return []
    def ping_one(ip: str):
        try:
            r = _run(["ping", "-c", "1", "-W", "1", ip], timeout=3)
            return ip if r.returncode == 0 else None
        except Exception:
            return None
    alive: list[str] = []
    workers = min(64, max(4, len(hosts)))
    ex = concurrent.futures.ThreadPoolExecutor(max_workers=workers)
    try:
        futs = [ex.submit(ping_one, ip) for ip in hosts]
        deadline = time.time() + max(3, timeout)
        for fut in concurrent.futures.as_completed(futs, timeout=max(3, timeout)):
            try:
                ip = fut.result()
                if ip:
                    alive.append(ip)
            except Exception:
                pass
            if time.time() >= deadline:
                break
    except concurrent.futures.TimeoutError:
        pass
    finally:
        ex.shutdown(wait=False, cancel_futures=True)
    return alive


def _network_scan_devices(args: dict) -> dict:
    net = _network_target(args.get("subnet") or args.get("cidr") or args.get("network"))
    assert net is not None
    timeout = _as_int(args.get("timeout") or 15, 15, 2, 60)
    limit = _as_int(args.get("limit") or 200, 200, 1, 500)
    explicit_subnet = bool(args.get("subnet") or args.get("cidr") or args.get("network"))
    devices: dict[str, dict] = {}
    local_ips = {ip["ipv4"] for it in _iface_ipv4s() for ip in it["ipv4"]}

    def add(ip: str, **kw):
        try:
            addr = ipaddress.IPv4Address(ip)
        except Exception:
            return
        if addr not in net or ip in local_ips:
            return
        d = devices.setdefault(ip, {"ip": ip, "mac": None, "hostname": None,
                                    "alive": False, "services": []})
        if kw.get("mac"):
            d["mac"] = kw["mac"].lower()
        if kw.get("hostname"):
            d["hostname"] = kw["hostname"]
        if kw.get("alive"):
            d["alive"] = True
        if kw.get("service"):
            if kw["service"] not in d["services"]:
                d["services"].append(kw["service"])

    method = "ping"
    nmap = _which("nmap")
    arp_scan = _which("arp-scan")
    if nmap and not _truthy(args.get("no_nmap"), False):
        method = "nmap"
        try:
            r = _run(["nmap", "-sn", "-n", "-T4", "--max-retries", "1",
                      "--host-timeout", f"{min(5, timeout)}s", str(net)],
                     timeout=timeout + 10)
            last_ip = None
            for line in (r.stdout or "").splitlines():
                m = re.search(r"Nmap scan report for .*?\((\d+\.\d+\.\d+\.\d+)\)", line)
                if not m:
                    m = re.search(r"Nmap scan report for (\d+\.\d+\.\d+\.\d+)", line)
                if m:
                    last_ip = m.group(1)
                    add(last_ip, alive=True)
                    continue
                m = re.search(r"MAC Address:\s*([0-9A-Fa-f:]{17})(?:\s*\(([^)]*)\))?", line)
                if m and last_ip:
                    add(last_ip, mac=m.group(1))
        except Exception:
            pass
    elif arp_scan:
        method = "arp-scan"
        try:
            r = _run(["arp-scan", "--retry=2", "--timeout=500", str(net)],
                     timeout=timeout + 10)
            for line in (r.stdout or "").splitlines():
                m = re.match(r"^(\d+\.\d+\.\d+\.\d+)\s+([0-9A-Fa-f:]{17})\s*(.*)$", line.strip())
                if m:
                    add(m.group(1), mac=m.group(2), alive=True)
        except Exception:
            pass
    else:
        for ip in _ping_sweep(net, timeout=timeout):
            add(ip, alive=True)

    for row in _neighbor_table():
        try:
            if ipaddress.ip_address(str(row.get("ip") or "")) in net:
                add(row["ip"], mac=row.get("mac"), alive=True)
        except ValueError:
            continue

    for svc in _mdns_services(timeout=min(8, max(2, timeout))):
        try:
            if ipaddress.ip_address(str(svc.get("ip") or "")) in net:
                add(svc["ip"], hostname=svc.get("hostname"), alive=True,
                    service={"type": svc.get("service"), "name": svc.get("name"),
                             "port": svc.get("port")})
        except ValueError:
            continue

    result = sorted(devices.values(), key=lambda d: ipaddress.IPv4Address(d["ip"]))
    total = len(result)
    truncated = total > limit
    result = result[:limit]
    return {
        "ok": True, "action": "scan", "subnet": str(net), "method": method,
        "gateway": _default_route()[0], "devices": result, "count": len(result),
        "total": total, "truncated": truncated,
        "message": "устройства не найдены" if not result else None,
    }


def _network_ports(args: dict) -> dict:
    target = args.get("target") or args.get("host") or args.get("ip") or args.get("device")
    if not target:
        raise DeviceToolError("не указан target (IP или имя устройства)")
    ip = _resolve_host_ip(str(target))
    ports = _parse_ports(args.get("ports") or args.get("port"))
    timeout = float(args.get("timeout") or 0.4)
    timeout = max(0.1, min(timeout, 5.0))
    open_ports: list[dict] = []
    method = "tcp"
    nmap = _which("nmap")
    if nmap and not _truthy(args.get("no_nmap"), False):
        method = "nmap"
        try:
            port_spec = ",".join(str(p) for p in ports)
            r = _run(["nmap", "-Pn", "-n", "-T4", "--max-retries", "1", "-p", port_spec, ip],
                     timeout=max(20, min(120, len(ports) // 10 + 15)))
            for line in (r.stdout or "").splitlines():
                m = re.match(r"^(\d+)/(tcp|udp)\s+open\s*(\S*)", line.strip())
                if m:
                    p = int(m.group(1))
                    svc = m.group(3) or _COMMON_SERVICES.get(p) or "unknown"
                    open_ports.append({"port": p, "service": svc})
        except Exception:
            open_ports = []
            method = "tcp"
    if method == "tcp":
        def probe(port: int):
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s.settimeout(timeout)
            try:
                if s.connect_ex((ip, port)) == 0:
                    return port
            except Exception:
                pass
            finally:
                try:
                    s.close()
                except Exception:
                    pass
            return None
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(128, max(4, len(ports)))) as ex:
            futs = [ex.submit(probe, p) for p in ports]
            for fut in concurrent.futures.as_completed(futs):
                try:
                    p = fut.result()
                except Exception:
                    p = None
                if p is not None:
                    open_ports.append({"port": p, "service": _COMMON_SERVICES.get(p, "unknown")})
        open_ports.sort(key=lambda x: x["port"])
    return {
        "ok": True, "action": "ports", "target": str(target), "ip": ip,
        "ports_checked": len(ports), "open": open_ports, "count": len(open_ports),
        "method": method,
        "message": "открытых портов не найдено" if not open_ports else None,
    }


def _wifi_current() -> dict | None:
    if _which("iwgetid"):
        try:
            r = _run(["iwgetid", "-r"], timeout=4)
            ssid = (r.stdout or "").strip()
            if r.returncode == 0 and ssid:
                r2 = _run(["iwgetid", "-w"], timeout=4)
                iface = (r2.stdout or "").strip() or None
                return {"ssid": ssid, "interface": iface}
        except Exception:
            pass
    if _which("nmcli"):
        try:
            r = _run(["nmcli", "-t", "-f", "active,ssid,signal", "device", "wifi"], timeout=6)
            for line in (r.stdout or "").splitlines():
                parts = line.split(":")
                if len(parts) >= 3 and parts[0].strip().lower() == "yes":
                    ssid = ":".join(parts[1:-1]).replace("\\:", ":")
                    try:
                        sig = int(parts[-1])
                    except Exception:
                        sig = None
                    return {"ssid": ssid, "signal": sig}
        except Exception:
            pass
    return None


def _network_status() -> dict:
    ifaces = _iface_ipv4s()
    gw, gw_iface = _default_route()
    dns: list[str] = []
    try:
        with open("/etc/resolv.conf", encoding="utf-8") as f:
            for line in f:
                m = re.match(r"^\s*nameserver\s+(\S+)", line)
                if m and m.group(1) not in dns:
                    dns.append(m.group(1))
    except Exception:
        pass
    networks = []
    for it in ifaces:
        for ip in it["ipv4"]:
            if ip.get("cidr") and ip["cidr"] not in networks:
                networks.append(ip["cidr"])
    wifi = _wifi_current()
    return {
        "ok": True, "action": "status", "hostname": socket.gethostname(),
        "interfaces": ifaces, "gateway": gw, "gateway_interface": gw_iface,
        "subnets": networks, "dns": dns, "wifi": wifi,
        "default_subnet": _default_subnet(),
    }


def _network_resolve(args: dict) -> dict:
    q = args.get("host") or args.get("query") or args.get("name") or args.get("ip") or args.get("target")
    if not q:
        raise DeviceToolError("не указано имя или IP")
    s = _clean_text(q, 253)
    addrs: list[str] = []
    hostnames: list[str] = []
    try:
        ipaddress.ip_address(s)
        try:
            h, aliases, ips = socket.gethostbyaddr(s)
            hostnames.append(h)
            hostnames.extend(aliases)
            addrs.extend(ips)
        except Exception:
            pass
        if _which("avahi-resolve"):
            flag = "-a" if _is_ip(s) else "-n"
            try:
                r = _run(["avahi-resolve", flag, s], timeout=5)
                if r.returncode == 0 and r.stdout:
                    parts = (r.stdout or "").strip().split()
                    if len(parts) >= 2:
                        if flag == "-a":
                            addrs.append(parts[0])
                            hostnames.append(parts[1])
                        else:
                            hostnames.append(parts[0])
                            addrs.append(parts[1])
                    elif parts:
                        addrs.append(parts[0])
            except Exception:
                pass
        return {"ok": True, "action": "resolve", "query": s, "addresses": sorted(set(addrs)),
                "hostnames": sorted(set(x for x in hostnames if x))}
    except ValueError:
        pass
    try:
        h, aliases, ips = socket.gethostbyname_ex(s)
        hostnames.extend([h] + list(aliases))
        addrs.extend(ips)
    except Exception:
        pass
    if not addrs and _which("avahi-resolve"):
        try:
            r = _run(["avahi-resolve", "-n", s], timeout=5)
            if r.returncode == 0 and r.stdout:
                parts = (r.stdout or "").strip().split()
                if len(parts) >= 2:
                    hostnames.append(parts[0])
                    addrs.append(parts[1])
        except Exception:
            pass
    if not addrs:
        raise DeviceToolError(f"не удалось разрешить {s}")
    return {"ok": True, "action": "resolve", "query": s,
            "addresses": sorted(set(addrs)), "hostnames": sorted(set(hostnames))}


def _is_ip(raw: str) -> bool:
    try:
        ipaddress.ip_address(str(raw).strip())
        return True
    except Exception:
        return False


def _tool_network(args: dict) -> dict:
    raw_action = str(args.get("action") or "status").strip().lower()
    aliases = {
        "status": "status", "info": "status", "info_network": "status", "статус": "status",
        "интерфейсы": "status", "network_info": "status",
        "scan": "scan", "discover": "scan", "devices": "scan", "scan_network": "scan",
        "кто_в_сети": "scan", "скан": "scan", "сканировать": "scan", "scan_devices": "scan",
        "neighbors": "neighbors", "arp": "neighbors", "neighbour": "neighbors", "соседи": "neighbors",
        "ports": "ports", "port_scan": "ports", "scan_ports": "ports", "порты": "ports",
        "resolve": "resolve", "lookup": "resolve", "dns": "resolve", "найти": "resolve",
    }
    action = aliases.get(raw_action, raw_action)
    if action == "status":
        return _network_status()
    if action == "scan":
        return _network_scan_devices(args)
    if action == "neighbors":
        net = _network_target(args.get("subnet") or args.get("cidr") or args.get("network"))
        assert net is not None
        rows = [r for r in _neighbor_table() if ipaddress.IPv4Address(r["ip"]) in net]
        m = {}
        for svc in _mdns_services(timeout=3):
            if ipaddress.IPv4Address(svc["ip"]) in net:
                ent = m.setdefault(svc["ip"], {"hostname": None, "services": []})
                if svc.get("hostname"):
                    ent["hostname"] = svc["hostname"]
                ent["services"].append(svc.get("service"))
        for r in rows:
            if r["ip"] in m:
                r["hostname"] = m[r["ip"]].get("hostname")
                r["services"] = sorted(set(m[r["ip"]]["services"]))
        return {"ok": True, "action": "neighbors", "subnet": str(net),
                "neighbors": rows, "count": len(rows)}
    if action == "ports":
        return _network_ports(args)
    if action == "resolve":
        return _network_resolve(args)
    raise DeviceToolError(
        "неизвестное действие network: " + raw_action
        + " (status, scan, neighbors, ports, resolve)"
    )


# ------------------------------------------------------------------ 25. Роутер
def _router_public(rcfg: dict | None) -> dict | None:
    if not isinstance(rcfg, dict) or not rcfg:
        return None
    out = {
        "type": rcfg.get("type"),
        "url": rcfg.get("url"),
        "host": rcfg.get("host"),
        "username": rcfg.get("username"),
        "has_password": bool(rcfg.get("password")),
        "insecure": bool(rcfg.get("insecure")),
        "transport": rcfg.get("transport") or "auto",
        "ssh_host": rcfg.get("ssh_host"),
        "ssh_user": rcfg.get("ssh_user"),
        "has_ssh_password": bool(rcfg.get("ssh_password")),
        "ssh_key": rcfg.get("ssh_key"),
        "guest_ssid": rcfg.get("guest_ssid"),
        "guest_interface": rcfg.get("guest_interface"),
    }
    return {k: v for k, v in out.items() if v is not None}


def _router_save(cfg: dict, args: dict) -> dict:
    existing = cfg.get("router") if isinstance(cfg.get("router"), dict) else {}
    typ = str(args.get("type") or args.get("kind") or args.get("adapter") or existing.get("type") or "").strip().lower()
    alias_map = {"keenetic": "keenetic", "keenetic_rci": "keenetic", "rci": "keenetic",
                 "openwrt": "openwrt", "open_wrt": "openwrt", "ubus": "openwrt"}
    typ = alias_map.get(typ, typ)
    if typ not in ("keenetic", "openwrt"):
        raise DeviceToolError("укажите type=keenetic или type=openwrt")
    url_raw = args.get("url") or args.get("address_url") or existing.get("url")
    host_raw = args.get("host") or args.get("ip") or args.get("address") or existing.get("host")
    port_raw = args.get("port")
    scheme = str(args.get("scheme") or existing.get("scheme") or "http").strip().lower()
    if scheme not in ("http", "https"):
        raise DeviceToolError("scheme должен быть http или https")
    if url_raw:
        url = _valid_url(url_raw, scheme)
    elif host_raw:
        host = _clean_host(host_raw)
        if not port_raw:
            if existing.get("url") and existing.get("host") == host:
                port_raw = existing.get("port")
            elif typ == "keenetic":
                port_raw = 81
            else:
                port_raw = 80
        port = _as_int(port_raw, 81 if typ == "keenetic" else 80, 1, 65535)
        netloc = f"[{host}]:{port}" if ":" in host and not host.startswith("[") else f"{host}:{port}"
        url = f"{scheme}://{netloc}"
    else:
        url = existing.get("url")
    if not url:
        raise DeviceToolError("укажите url или host роутера")
    u = urllib.parse.urlsplit(url)
    host_out = u.hostname or host_raw
    port_out = u.port or (443 if u.scheme == "https" else 80)
    username = args.get("username") or args.get("user") or args.get("login") or existing.get("username")
    if not username:
        username = "admin" if typ == "keenetic" else "root"
    username = _clean_text(username, 128)
    if not username or any(c in username for c in "\r\n\x00"):
        raise DeviceToolError("некорректный логин роутера")
    password = existing.get("password")
    if "password" in args:
        password = str(args.get("password") or "")
    if password is None:
        password = ""
    if any(c in password for c in "\r\n\x00"):
        raise DeviceToolError("некорректный пароль (управляющие символы запрещены)")
    rcfg = {
        "type": typ, "url": url, "host": host_out, "port": port_out,
        "username": username, "password": password,
        "insecure": _truthy(args.get("insecure"), bool(existing.get("insecure"))) if "insecure" in args else bool(existing.get("insecure")),
        "transport": str(args.get("transport") or existing.get("transport") or "auto").strip().lower(),
    }
    if rcfg["transport"] not in ("auto", "ubus", "ssh", "rci"):
        raise DeviceToolError("transport должен быть auto, ubus или ssh")
    for k_args, k_out in (("ssh_host", "ssh_host"), ("ssh_user", "ssh_user"),
                          ("ssh_password", "ssh_password"), ("ssh_key", "ssh_key"),
                          ("guest_ssid", "guest_ssid"), ("guest_interface", "guest_interface")):
        val = args.get(k_args) if k_args in args else existing.get(k_out)
        if val not in (None, ""):
            if k_args == "ssh_user":
                val = _clean_user(val, "ssh_user")
            elif k_args == "guest_ssid":
                val = _clean_ssid(val, "guest_ssid")
            elif k_args in ("guest_interface", "ssh_key"):
                val = _clean_text(val, 128)
            elif k_args == "ssh_host":
                val = _clean_text(val, 128)
            elif k_args == "ssh_password" and any(c in str(val) for c in "\r\n\x00"):
                raise DeviceToolError("некорректный ssh_password")
            rcfg[k_out] = val
    if "ssh_port" in args or existing.get("ssh_port"):
        rcfg["ssh_port"] = _as_int(args.get("ssh_port") or existing.get("ssh_port") or 22, 22, 1, 65535)
    cfg["router"] = rcfg
    return {"ok": True, "action": "save", "router": _router_public(rcfg),
            "path": _config_path(),
            "message": "настройки роутера сохранены (пароль не выводится)"}


def _router_effective(cfg: dict, args: dict) -> dict:
    saved = cfg.get("router") if isinstance(cfg.get("router"), dict) else {}
    if not saved:
        raise DeviceToolError(
            "роутер не настроен: сначала сохраните параметры действием router action=save "
            "type=keenetic|openwrt url=http://192.168.1.1 username=... password=..."
        )
    rcfg = dict(saved)
    # разовые переопределения (без сохранения)
    for k in ("url", "host", "username", "password", "insecure", "transport", "ssh_host",
              "ssh_user", "ssh_password", "ssh_key", "ssh_port", "guest_ssid", "guest_interface"):
        if k in args and args[k] not in (None, ""):
            rcfg[k] = args[k]
    if args.get("user") and "username" not in args:
        rcfg["username"] = args["user"]
    if not rcfg.get("url") and rcfg.get("host"):
        port = 81 if rcfg.get("type") == "keenetic" else 80
        rcfg["url"] = f"http://{rcfg['host']}:{port}"
    if not rcfg.get("url"):
        raise DeviceToolError("в настройках роутера не указан url")
    rcfg["url"] = _valid_url(rcfg["url"])
    rcfg["insecure"] = _truthy(rcfg.get("insecure"), False)
    rcfg["type"] = str(rcfg.get("type") or "").strip().lower()
    return rcfg


class _Keenetic:
    def __init__(self, rcfg: dict):
        self.rcfg = rcfg
        self.user = str(rcfg.get("username") or "admin")
        self.password = str(rcfg.get("password") or "")
        self.client = _HttpClient(rcfg["url"], timeout=15, insecure=rcfg.get("insecure", False))
        self._logged_in = False

    def login(self) -> None:
        if self._logged_in:
            return
        if not self.password:
            raise DeviceToolError("не указан пароль Keenetic (router action=save password=...)")
        status, hdrs, body = self.client.request("/auth", method="GET")
        if status == 200:
            self._logged_in = True
            return
        realm = hdrs.get("x-ndm-realm")
        challenge = hdrs.get("x-ndm-challenge")
        password_field = self.password
        if realm and challenge:
            inner = hashlib.md5(f"{self.user}:{realm}:{self.password}".encode("utf-8")).hexdigest()
            password_field = hashlib.md5((challenge + inner).encode("utf-8")).hexdigest()
        status, hdrs, body = self.client.request("/auth", method="POST",
                                                 json_body={"login": self.user, "password": password_field})
        if status != 200:
            raise DeviceToolError(f"не удалось войти на роутер Keenetic (HTTP {status}); проверьте логин/пароль")
        self._logged_in = True

    def get(self, path: str):
        self.login()
        status, hdrs, text = self.client.request("/rci/" + path.lstrip("/"))
        if status == 401:
            self._logged_in = False
            self.login()
            status, hdrs, text = self.client.request("/rci/" + path.lstrip("/"))
        if status != 200:
            raise DeviceToolError(f"Keenetic RCI {path}: HTTP {status}: {_trim(text, 400)}")
        return _json_loads_safe(text, f"Keenetic {path}")

    def cmd(self, commands: list[str]):
        self.login()
        status, hdrs, text = self.client.request("/rci", method="POST", json_body=commands)
        if status == 401:
            self._logged_in = False
            self.login()
            status, hdrs, text = self.client.request("/rci", method="POST", json_body=commands)
        if status != 200:
            raise DeviceToolError(f"Keenetic RCI: HTTP {status}: {_trim(text, 400)}")
        data = _json_loads_safe(text, "Keenetic RCI")
        items = data if isinstance(data, list) else ([data] if isinstance(data, dict) else [])
        for item in items:
            if isinstance(item, dict):
                st = str(item.get("status") or "").lower()
                if st and st not in ("ok", "done"):
                    msg = item.get("message") or item.get("error") or item.get("status")
                    raise DeviceToolError(f"Keenetic отклонил команду: {msg}")
        return data


def _extract_host_list(data) -> list[dict]:
    if isinstance(data, list):
        return [x for x in data if isinstance(x, dict)]
    if isinstance(data, dict):
        for key in ("host", "hosts", "list", "items"):
            val = data.get(key)
            if isinstance(val, list):
                return [x for x in val if isinstance(x, dict)]
            if isinstance(val, dict):
                return [x for x in val.values() if isinstance(x, dict)]
        # словарь mac/ip -> запись
        if any(k in data for k in ("mac", "mac-address", "ip", "address", "name")):
            return [data]
        vals = [v for v in data.values() if isinstance(v, dict)]
        if vals:
            return vals
    return []


def _normalize_keenetic_client(h: dict) -> dict:
    mac = h.get("mac") or h.get("mac-address") or h.get("macaddr") or h.get("mac_address")
    try:
        if mac:
            mac = _normalize_mac(mac).lower()
    except Exception:
        mac = str(mac)
    ip = h.get("ip") or h.get("address") or h.get("ipv4") or h.get("ip_address")
    name = h.get("name") or h.get("hostname") or h.get("fqdn") or h.get("description") or h.get("host")
    active_raw = h.get("active")
    if active_raw is None:
        access = str(h.get("access") or h.get("link") or h.get("state") or "up").lower()
        active = access not in ("down", "off", "0", "false", "no", "deny")
    else:
        active = _truthy(active_raw, True)
    out = {"ip": ip, "mac": mac, "name": name, "active": active}
    for src, dst in (("interface", "interface"), ("ssid", "ssid"), ("rssi", "rssi"),
                     ("link", "link"), ("access", "access"), ("speed", "speed"),
                     ("txrate", "tx_rate"), ("rxrate", "rx_rate"), ("uptime", "uptime")):
        if h.get(src) not in (None, ""):
            out[dst] = h[src]
    return out


def _keenetic_wifi_interfaces(k: _Keenetic) -> list[dict]:
    data = k.get("show/interface")
    items: list[tuple[str, dict]] = []
    if isinstance(data, dict):
        for name, val in data.items():
            if isinstance(val, dict):
                items.append((str(name), val))
    result: list[dict] = []
    for name, val in items:
        low = name.lower()
        if not any(x in low for x in ("wifi", "accesspoint", "guestwifi", "meshwifi")):
            continue
        state = str(val.get("state") or "").lower()
        link = str(val.get("link") or "").lower()
        up = state == "up" or link == "up"
        if "up" in val and isinstance(val["up"], bool):
            up = val["up"]
        entry = {
            "interface": name,
            "up": up,
            "state": state or None,
            "link": link or None,
            "ssid": val.get("ssid") or val.get("essid") or val.get("description"),
            "description": val.get("description"),
            "frequency": val.get("frequency") or val.get("channel"),
            "band": val.get("band"),
            "clients": val.get("clients"),
            "enabled": val.get("enabled"),
        }
        clean_entry = {k2: v for k2, v in entry.items() if v is not None}
        clean_entry["interface"] = name
        clean_entry["up"] = up
        result.append(clean_entry)
    return result


def _keenetic_aps(k: _Keenetic) -> list[dict]:
    return _keenetic_wifi_interfaces(k)


def _keenetic_clients(k: _Keenetic, include_all: bool = False) -> list[dict]:
    last_err = None
    hosts: list[dict] = []
    for path in ("show/ip/hotspot", "show/known/hosts", "show/ip/arp"):
        try:
            data = k.get(path)
            hosts = _extract_host_list(data)
            if hosts:
                break
        except DeviceToolError as e:
            last_err = e
            continue
    clients = []
    for h in hosts:
        c = _normalize_keenetic_client(h)
        if not c.get("ip") and not c.get("mac"):
            continue
        if not include_all and not c.get("active", True):
            continue
        clients.append(c)
    if not clients and last_err and not hosts:
        raise last_err
    return clients


def _openwrt_ssh_config(cfg: dict, rcfg: dict) -> dict | None:
    alias = rcfg.get("ssh_host")
    hosts = cfg.get("ssh_hosts") if isinstance(cfg.get("ssh_hosts"), dict) else {}
    base: dict = {}
    if alias and alias in hosts:
        base = dict(hosts[alias])
    elif alias:
        for k, v in hosts.items():
            if str(k).lower() == str(alias).lower():
                base = dict(v)
                break
    use_ssh = bool(alias) or str(rcfg.get("transport") or "").lower() == "ssh" or bool(rcfg.get("ssh_password") or rcfg.get("ssh_key"))
    if not use_ssh:
        return None
    if not base:
        host = rcfg.get("host")
        if not host and rcfg.get("url"):
            host = urllib.parse.urlsplit(rcfg["url"]).hostname
        base = {"host": host, "port": _as_int(rcfg.get("ssh_port") or 22, 22, 1, 65535)}
    base.setdefault("protocol", "ssh")
    if rcfg.get("ssh_user"):
        base["user"] = _clean_user(rcfg["ssh_user"], "ssh_user")
    elif not base.get("user"):
        base["user"] = "root"
    elif base.get("user"):
        base["user"] = _clean_user(base.get("user"))
    if rcfg.get("ssh_password"):
        base["password"] = rcfg["ssh_password"]
    if rcfg.get("ssh_key"):
        base["key"] = rcfg["ssh_key"]
    if rcfg.get("ssh_port") and not base.get("port"):
        base["port"] = rcfg["ssh_port"]
    base.setdefault("port", 22)
    base.setdefault("timeout", 30)
    # проверяем, что есть способ аутентификации
    if not base.get("password") and not base.get("key"):
        # возможно, доступ по ключу в ssh-agent — всё равно пробуем (BatchMode)
        pass
    return base


class _Ubus:
    def __init__(self, rcfg: dict):
        self.rcfg = rcfg
        self.base = rcfg["url"].rstrip("/")
        self.user = str(rcfg.get("username") or "root")
        self.password = str(rcfg.get("password") or "")
        self.client = _HttpClient(self.base, timeout=15, insecure=rcfg.get("insecure", False))
        self.sid: str | None = None
        self._id = 0

    def _rpc(self, sid: str, obj: str, method: str, params: dict | None):
        self._id += 1
        body = {"jsonrpc": "2.0", "id": self._id, "method": "call",
                "params": [sid, obj, method, params or {}]}
        status, hdrs, text = self.client.request("/ubus", method="POST", json_body=body)
        if status != 200:
            raise DeviceToolError(f"OpenWrt ubus: HTTP {status}: {_trim(text, 300)}")
        data = _json_loads_safe(text, "ubus")
        if not isinstance(data, dict):
            raise DeviceToolError("OpenWrt ubus вернул неожиданный ответ")
        if data.get("error"):
            err = data["error"]
            msg = err.get("message") if isinstance(err, dict) else str(err)
            raise DeviceToolError(f"OpenWrt ubus: {msg}")
        return data.get("result")

    def login(self) -> None:
        if self.sid:
            return
        if not self.password:
            raise DeviceToolError("не указан пароль OpenWrt (router action=save password=...)")
        if not _which("ubus"):
            # HTTP JSON-RPC не требует бинарника ubus
            pass
        result = self._rpc("00000000000000000000000000000000", "session", "login",
                           {"username": self.user, "password": self.password})
        if not isinstance(result, list) or not result or result[0] != 0:
            raise DeviceToolError("не удалось войти в ubus OpenWrt (проверьте логин/пароль)")
        payload = result[1] if len(result) > 1 and isinstance(result[1], dict) else {}
        sid = payload.get("ubus_rpc_session")
        if not sid:
            raise DeviceToolError("OpenWrt ubus не вернул сессию")
        self.sid = str(sid)

    def call(self, obj: str, method: str, params: dict | None = None):
        if not self.sid:
            self.login()
        result = self._rpc(self.sid or "", obj, method, params)
        if not isinstance(result, list) or not result:
            raise DeviceToolError(f"OpenWrt ubus {obj}.{method}: пустой ответ")
        code = result[0]
        if code != 0:
            detail = result[1] if len(result) > 1 else ""
            raise DeviceToolError(f"OpenWrt ubus {obj}.{method}: ошибка {code} {detail}")
        return result[1] if len(result) > 1 else None


def _openwrt_wifi_devices(u: _Ubus) -> list[str]:
    data = u.call("iwinfo", "devices")
    if isinstance(data, list):
        return [str(x) for x in data if x]
    if isinstance(data, dict):
        for key in ("devices", "radios"):
            if isinstance(data.get(key), list):
                return [str(x) for x in data[key] if x]
            if isinstance(data.get(key), dict):
                return [str(x) for x in data[key]]
        # может быть словарь имя->данные
        vals = list(data.keys())
        if vals:
            return vals
    return []


def _openwrt_clients(u: _Ubus, include_all: bool = False) -> list[dict]:
    by_mac: dict[str, dict] = {}
    errors: list[str] = []
    wireless_ok = False
    try:
        devs = _openwrt_wifi_devices(u)
        for dev in devs:
            info = {}
            try:
                info = u.call("iwinfo", "info", {"device": dev}) or {}
            except DeviceToolError:
                info = {}
            try:
                assoc = u.call("iwinfo", "assoclist", {"device": dev})
            except DeviceToolError as e:
                errors.append(str(e))
                continue
            wireless_ok = True
            if isinstance(assoc, dict):
                items = assoc.get("results") or assoc.get("assoclist") or assoc.get("clients") or []
            elif isinstance(assoc, list):
                items = assoc
            else:
                items = []
            if isinstance(items, dict):
                items = [{"mac": k, **(v if isinstance(v, dict) else {})} for k, v in items.items()]
            for a in items:
                if not isinstance(a, dict):
                    continue
                raw_mac = a.get("mac") or a.get("macaddr") or a.get("address")
                if not raw_mac:
                    continue
                try:
                    mac = _normalize_mac(raw_mac).lower()
                except Exception:
                    continue
                entry = by_mac.setdefault(mac, {"mac": mac, "ip": None, "name": None,
                                                "hostname": None, "active": True})
                entry["wireless"] = True
                entry["interface"] = dev
                if info.get("ssid") or info.get("essid"):
                    entry["ssid"] = info.get("ssid") or info.get("essid")
                if a.get("signal") is not None:
                    entry["signal"] = a.get("signal")
                if a.get("noise") is not None:
                    entry["noise"] = a.get("noise")
                if a.get("connected_time") is not None:
                    entry["connected_time"] = a.get("connected_time")
                if a.get("rx_bitrate") is not None:
                    entry["rx_rate"] = a.get("rx_bitrate")
                if a.get("tx_bitrate") is not None:
                    entry["tx_rate"] = a.get("tx_bitrate")
    except DeviceToolError as e:
        errors.append(str(e))

    def merge_lease(mac_raw, ip=None, hostname=None, name=None):
        try:
            mac = _normalize_mac(mac_raw).lower()
        except Exception:
            return
        entry = by_mac.setdefault(mac, {"mac": mac, "ip": None, "name": None,
                                        "hostname": None, "active": True})
        if ip:
            entry["ip"] = ip
        if hostname:
            entry["hostname"] = hostname
        if name:
            entry["name"] = name

    leases_ok = False
    for obj, method in (("luci-rpc", "getDHCPLeases"), ("luci-rpc", "getHostHints"), ("dhcp", "leases")):
        try:
            data = u.call(obj, method, {})
        except DeviceToolError as e:
            errors.append(str(e))
            continue
        leases_ok = True
        if isinstance(data, dict):
            leases = data.get("dhcp_leases") or data.get("leases") or data.get("hosthints") or data.get("hosts")
            if isinstance(leases, dict):
                for mac_k, val in leases.items():
                    if isinstance(val, dict):
                        ipaddrs = val.get("ipaddrs") if isinstance(val.get("ipaddrs"), list) else []
                        merge_lease(mac_k, ipaddrs[0] if ipaddrs else val.get("ip") or val.get("ipaddr") or val.get("ipaddr4"),
                                    val.get("hostname") or val.get("name"), val.get("name"))
                    else:
                        merge_lease(mac_k, None, str(val), str(val))
            elif isinstance(leases, list):
                for l in leases:
                    if not isinstance(l, dict):
                        continue
                    ip = l.get("ipaddr") or l.get("ip") or l.get("ipaddr4")
                    merge_lease(l.get("macaddr") or l.get("mac") or l.get("hwaddr"), ip,
                                l.get("hostname"), l.get("name"))
        elif isinstance(data, list):
            for l in data:
                if isinstance(l, dict):
                    merge_lease(l.get("macaddr") or l.get("mac"), l.get("ipaddr") or l.get("ip"),
                                l.get("hostname"), l.get("name"))

    if not wireless_ok and not leases_ok and errors:
        raise DeviceToolError("не удалось получить клиентов OpenWrt: " + "; ".join(errors[:3]))

    result = []
    for entry in by_mac.values():
        if not entry.get("active", True) and not include_all:
            continue
        result.append(entry)
    def sort_key(c):
        ip = c.get("ip") or ""
        try:
            return (0, int(ipaddress.IPv4Address(ip)))
        except Exception:
            return (1, ip)
    result.sort(key=sort_key)
    return result


def _openwrt_wifi_list(u: _Ubus) -> list[dict]:
    devs = _openwrt_wifi_devices(u)
    out = []
    for dev in devs:
        info = {}
        try:
            info = u.call("iwinfo", "info", {"device": dev}) or {}
        except DeviceToolError:
            info = {}
        if not isinstance(info, dict):
            info = {}
        entry = {
            "device": dev,
            "interface": dev,
            "ssid": info.get("ssid") or info.get("essid"),
            "mode": info.get("mode"),
            "channel": info.get("channel"),
            "frequency": info.get("frequency"),
            "up": True if str(info.get("up", "")).lower() in ("true", "1", "yes") else (
                False if str(info.get("up", "")).lower() in ("false", "0", "no") else None),
            "mac": info.get("mac"),
        }
        entry = {k: v for k, v in entry.items() if v is not None}
        entry["device"] = dev
        entry["interface"] = dev
        out.append(entry)
    return out


def _openwrt_ssh_run(ssh_cfg: dict | None, rcfg: dict, command: str, timeout: int = 30) -> dict:
    if not ssh_cfg:
        raise DeviceToolError(
            "управление Wi-Fi/гостевой сетью OpenWrt выполняется через SSH: сохраните "
            "router action=save ssh_user=root ssh_password=... (или ssh_host=<сохранённый SSH-хост>)"
        )
    return _run_ssh_command(ssh_cfg, command, timeout=timeout)


def _router_clients(rcfg: dict, include_all: bool = False) -> dict:
    typ = rcfg.get("type")
    if typ == "keenetic":
        k = _Keenetic(rcfg)
        clients = _keenetic_clients(k, include_all=include_all)
        return {"ok": True, "action": "clients", "adapter": "keenetic", "clients": clients,
                "count": len(clients), "message": "клиенты не найдены" if not clients else None}
    if typ == "openwrt":
        u = _Ubus(rcfg)
        clients = _openwrt_clients(u, include_all=include_all)
        return {"ok": True, "action": "clients", "adapter": "openwrt", "clients": clients,
                "count": len(clients), "message": "клиенты не найдены" if not clients else None}
    raise DeviceToolError("неизвестный тип роутера: " + str(typ))


def _router_status(rcfg: dict) -> dict:
    typ = rcfg.get("type")
    if typ == "keenetic":
        k = _Keenetic(rcfg)
        version = k.get("show/version")
        system = None
        try:
            system = k.get("show/system")
        except DeviceToolError:
            pass
        info = {}
        if isinstance(version, dict):
            for key in ("title", "device", "hw_version", "ndm", "release", "fw_version",
                        "architecture", "description", "model"):
                if version.get(key) not in (None, ""):
                    info[key] = version[key]
        if isinstance(system, dict):
            for key in ("uptime", "uptime_sec", "cpu", "memory", "mem_free", "mem_total",
                        "hostname", "temperature", "sensors"):
                if system.get(key) not in (None, ""):
                    info[key] = system[key]
        return {"ok": True, "action": "status", "adapter": "keenetic",
                "url": rcfg.get("url"), "info": info or (version if isinstance(version, dict) else {}),
                "uptime": info.get("uptime") or info.get("uptime_sec")}
    if typ == "openwrt":
        u = _Ubus(rcfg)
        board = u.call("system", "board", {}) or {}
        sysinfo = {}
        try:
            sysinfo = u.call("system", "info", {}) or {}
        except DeviceToolError:
            pass
        info = {}
        if isinstance(board, dict):
            info["model"] = board.get("model")
            info["board"] = board.get("board_name")
            info["system"] = board.get("system")
            rel = board.get("release")
            if isinstance(rel, dict):
                info["release"] = rel.get("description") or rel.get("version")
                info["version"] = rel.get("version")
            for k in ("hostname", "kernel", "architecture"):
                if board.get(k) not in (None, ""):
                    info[k] = board[k]
        if isinstance(sysinfo, dict):
            for key in ("uptime", "localtime", "load", "memory", "uptime_sec"):
                if sysinfo.get(key) not in (None, ""):
                    info[key] = sysinfo[key]
        info = {k: v for k, v in info.items() if v is not None}
        return {"ok": True, "action": "status", "adapter": "openwrt",
                "url": rcfg.get("url"), "info": info}
    raise DeviceToolError("неизвестный тип роутера: " + str(typ))


def _router_wifi_list(rcfg: dict) -> dict:
    typ = rcfg.get("type")
    if typ == "keenetic":
        aps = _keenetic_aps(_Keenetic(rcfg))
        return {"ok": True, "action": "wifi_list", "adapter": "keenetic",
                "wifi": aps, "count": len(aps),
                "message": "Wi-Fi интерфейсы не найдены" if not aps else None}
    if typ == "openwrt":
        u = _Ubus(rcfg)
        wl = _openwrt_wifi_list(u)
        return {"ok": True, "action": "wifi_list", "adapter": "openwrt",
                "wifi": wl, "count": len(wl),
                "message": "Wi-Fi интерфейсы не найдены" if not wl else None}
    raise DeviceToolError("неизвестный тип роутера: " + str(typ))


def _router_wifi_set(rcfg: dict, cfg: dict, action: str, args: dict) -> dict:
    typ = rcfg.get("type")
    target_iface = _clean_text(args.get("interface") or args.get("iface"), 128)
    if action == "wifi_toggle":
        cur = _router_wifi_list(rcfg)
        wl = cur.get("wifi") or []
        if not wl:
            raise DeviceToolError("Wi-Fi интерфейсы не найдены")
        enable = not any(bool(x.get("up")) for x in wl)
    elif action in ("wifi_on", "wifi_enable"):
        enable = True
    elif action in ("wifi_off", "wifi_disable"):
        enable = False
    elif action in ("wifi_restart", "wifi_reload"):
        enable = None
    else:
        raise DeviceToolError("неизвестное действие Wi-Fi")
    if typ == "keenetic":
        k = _Keenetic(rcfg)
        wl = _keenetic_aps(k)
        if target_iface:
            wl = [x for x in wl if x["interface"].lower() == target_iface.lower()
                  or x["interface"].lower().endswith("/" + target_iface.lower())]
        if not wl:
            raise DeviceToolError("Wi-Fi интерфейс не найден" + (f": {target_iface}" if target_iface else ""))
        cmds = []
        for it in wl:
            name = it["interface"]
            if action in ("wifi_restart", "wifi_reload"):
                cmds += [f"interface {name} down", f"interface {name} up"]
            elif enable:
                cmds.append(f"interface {name} up")
            else:
                cmds.append(f"interface {name} down")
        k.cmd(cmds)
        return {"ok": True, "action": action, "adapter": "keenetic",
                "interfaces": [x["interface"] for x in wl], "enabled": enable,
                "message": "команда Wi-Fi выполнена"}
    if typ == "openwrt":
        ssh_cfg = _openwrt_ssh_config(cfg, rcfg)
        if target_iface and not re.match(r"^[A-Za-z0-9_.-]+$", target_iface):
            raise DeviceToolError(f"некорректное имя Wi-Fi интерфейса: {target_iface!r}")
        if action in ("wifi_restart", "wifi_reload"):
            cmd = "wifi reload"
        elif enable:
            cmd = "wifi up" + (f" {target_iface}" if target_iface else "")
        else:
            cmd = "wifi down" + (f" {target_iface}" if target_iface else "")
        res = _openwrt_ssh_run(ssh_cfg, rcfg, cmd, timeout=40)
        if res.get("exit_code") not in (0, None):
            raise DeviceToolError("OpenWrt не выполнил команду Wi-Fi: " + str(res.get("output") or "")[:400])
        return {"ok": True, "action": action, "adapter": "openwrt", "method": "ssh",
                "interface": target_iface or None, "enabled": enable,
                "output": res.get("output") or res.get("stdout"),
                "message": "команда Wi-Fi выполнена"}
    raise DeviceToolError("неизвестный тип роутера: " + str(typ))


def _openwrt_guest_set(rcfg: dict, cfg: dict, action: str, args: dict) -> dict:
    ssh_cfg = _openwrt_ssh_config(cfg, rcfg)
    if not ssh_cfg:
        raise DeviceToolError(
            "гостевая сеть OpenWrt настраивается через SSH: сохраните ssh_user/ssh_password "
            "или ssh_host; укажите ssid гостевой сети"
        )
    ssid = _clean_ssid(args.get("ssid") or args.get("guest_ssid") or rcfg.get("guest_ssid"))
    section = _clean_text(args.get("section") or args.get("interface") or args.get("guest_interface"), 128)
    if not section and not ssid:
        raise DeviceToolError("укажите ssid или section гостевой Wi-Fi сети (или guest_ssid в настройках роутера)")
    if not section:
        r = _run_ssh_command(ssh_cfg, "uci show wireless", timeout=20)
        if r.get("exit_code") != 0:
            raise DeviceToolError("не удалось прочитать wireless-конфиг OpenWrt: " + str(r.get("output") or "")[:300])
        target = None
        fallback = None
        for line in str(r.get("stdout") or r.get("output") or "").splitlines():
            m = re.match(r"^wireless\.([^.]+)\.ssid=['\"]?(.*?)['\"]?$", line.strip())
            if not m:
                continue
            sec, val = m.group(1), m.group(2)
            if ssid and val.lower() == ssid.lower():
                target = sec
                break
            if ssid and ssid.lower() in val.lower() and fallback is None:
                fallback = sec
        section = target or fallback
        if not section:
            raise DeviceToolError(f"гостевая Wi-Fi сеть с ssid «{ssid}» не найдена в конфигурации OpenWrt")
    if not re.match(r"^[A-Za-z0-9_@\[\].-]+$", section):
        raise DeviceToolError(f"некорректное имя секции wireless: {section!r}")
    if action == "guest_toggle":
        cur = _run_ssh_command(ssh_cfg, f"uci -q get wireless.{section}.disabled", timeout=20)
        raw_state = str(cur.get("stdout") or cur.get("output") or "").strip().lower()
        currently_disabled = raw_state in ("1", "true", "yes")
        enable = currently_disabled
    else:
        enable = action == "guest_on"
    val = "0" if enable else "1"
    cmd = (f"uci set wireless.{section}.disabled='{val}' && uci commit wireless && wifi reload")
    res = _run_ssh_command(ssh_cfg, cmd, timeout=40)
    if res.get("exit_code") != 0:
        raise DeviceToolError("не удалось переключить гостевую сеть: " + str(res.get("output") or "")[:400])
    return {"ok": True, "action": action, "adapter": "openwrt", "method": "ssh",
            "section": section, "ssid": ssid or None, "enabled": enable,
            "message": "гостевая сеть включена" if enable else "гостевая сеть выключена"}


def _router_guest_set(rcfg: dict, cfg: dict, action: str, args: dict) -> dict:
    typ = rcfg.get("type")
    if typ == "keenetic":
        k = _Keenetic(rcfg)
        aps = _keenetic_aps(k)
        target = _clean_text(args.get("interface") or args.get("guest_interface") or rcfg.get("guest_interface"), 128)
        ssid = _clean_ssid(args.get("ssid") or args.get("guest_ssid") or rcfg.get("guest_ssid"))
        chosen = []
        for it in aps:
            nm = str(it.get("interface") or "")
            if target and (nm.lower() == target.lower() or nm.lower().endswith("/" + target.lower())):
                chosen.append(it)
            elif not target and ("guest" in nm.lower() or (ssid and ssid.lower() in str(it.get("ssid") or "").lower())):
                chosen.append(it)
        if not chosen:
            raise DeviceToolError(
                "гостевой Wi-Fi интерфейс Keenetic не найден — укажите interface/guest_interface "
                "или guest_ssid в настройках роутера"
            )
        if action == "guest_toggle":
            enable = not any(bool(it.get("up")) for it in chosen)
        else:
            enable = action == "guest_on"
        k.cmd([f"interface {it['interface']} {'up' if enable else 'down'}" for it in chosen])
        return {"ok": True, "action": action, "adapter": "keenetic",
                "interfaces": [it["interface"] for it in chosen], "enabled": enable,
                "message": "гостевая сеть включена" if enable else "гостевая сеть выключена"}
    if typ == "openwrt":
        return _openwrt_guest_set(rcfg, cfg, action, args)
    raise DeviceToolError("неизвестный тип роутера: " + str(typ))


def _router_reboot(rcfg: dict, cfg: dict, args: dict) -> dict:
    delay = _as_int(args.get("delay") or args.get("delay_seconds") or 1, 1, 0, 300)
    typ = rcfg.get("type")
    if typ == "keenetic":
        k = _Keenetic(rcfg)
        k.cmd(["system reboot"])
        return {"ok": True, "action": "reboot", "adapter": "keenetic",
                "message": "роутер Keenetic перезагружается"}
    if typ == "openwrt":
        u = _Ubus(rcfg)
        try:
            u.call("system", "reboot", {"delay": delay})
            return {"ok": True, "action": "reboot", "adapter": "openwrt",
                    "message": f"роутер OpenWrt перезагружается (задержка {delay} с)"}
        except DeviceToolError as e:
            ssh_cfg = _openwrt_ssh_config(cfg, rcfg)
            if not ssh_cfg:
                raise DeviceToolError(f"не удалось перезагрузить OpenWrt через ubus: {e}. "
                                      "Настройте SSH (ssh_user/ssh_password) для резервного пути")
            res = _run_ssh_command(ssh_cfg, f"sync && (sleep {delay}; reboot) >/dev/null 2>&1 &", timeout=20)
            if res.get("exit_code") != 0:
                raise DeviceToolError("не удалось перезагрузить OpenWrt по SSH: " + str(res.get("output") or "")[:300])
            return {"ok": True, "action": "reboot", "adapter": "openwrt", "method": "ssh",
                    "message": "роутер OpenWrt перезагружается"}
    raise DeviceToolError("неизвестный тип роутера: " + str(typ))


def _tool_router(args: dict) -> dict:
    raw_action = str(args.get("action") or "status").strip().lower()
    aliases = {
        "save": "save", "configure": "save", "setup": "save", "set": "save", "сохранить": "save",
        "status": "status", "info": "status", "статус": "status",
        "clients": "clients", "devices": "clients", "list_clients": "clients",
        "клиенты": "clients", "устройства": "clients",
        "wifi_list": "wifi_list", "wifi": "wifi_list", "wireless": "wifi_list", "wifi_status": "wifi_list",
        "wifi_on": "wifi_on", "wifi_enable": "wifi_on", "wifi_off": "wifi_off",
        "wifi_disable": "wifi_off", "wifi_toggle": "wifi_toggle",
        "wifi_restart": "wifi_restart", "wifi_reload": "wifi_restart",
        "guest_on": "guest_on", "guest_enable": "guest_on", "guest_off": "guest_off",
        "guest_disable": "guest_off", "guest_toggle": "guest_toggle",
        "reboot": "reboot", "restart": "reboot", "перезагрузить": "reboot",
        "remove": "remove", "forget": "remove", "delete": "remove",
    }
    action = aliases.get(raw_action, raw_action)
    with _CONFIG_LOCK:
        cfg = _load_config()
    if action == "save":
        with _CONFIG_LOCK:
            cfg = _load_config()
            res = _router_save(cfg, args)
            _save_config(cfg)
            return res
    if action == "remove":
        with _CONFIG_LOCK:
            cfg = _load_config()
            cfg.pop("router", None)
            _save_config(cfg)
        return {"ok": True, "action": "remove", "message": "настройки роутера удалены"}
    rcfg = _router_effective(cfg, args)
    if action == "status":
        return _router_status(rcfg)
    if action == "clients":
        include_all = _truthy(args.get("all") or args.get("include_all"), False)
        return _router_clients(rcfg, include_all=include_all)
    if action == "wifi_list":
        return _router_wifi_list(rcfg)
    if action in ("wifi_on", "wifi_off", "wifi_toggle", "wifi_restart"):
        return _router_wifi_set(rcfg, cfg, action, args)
    if action in ("guest_on", "guest_off", "guest_toggle"):
        return _router_guest_set(rcfg, cfg, action, args)
    if action == "reboot":
        return _router_reboot(rcfg, cfg, args)
    raise DeviceToolError(
        "неизвестное действие router: " + raw_action
        + " (save, status, clients, wifi_list, wifi_on, wifi_off, wifi_toggle, "
          "wifi_restart, guest_on, guest_off, reboot, remove)"
    )


# ------------------------------------------------------------------ 26. SSH / Telnet
def _ssh_save(cfg: dict, args: dict) -> dict:
    hosts = cfg.get("ssh_hosts") if isinstance(cfg.get("ssh_hosts"), dict) else {}
    raw_alias = args.get("name") or args.get("alias") or args.get("host_id") or args.get("id")
    if not raw_alias:
        raw_alias = args.get("host") or args.get("address") or args.get("ip")
    alias = _valid_alias(raw_alias, "имя хоста")
    existing = dict(hosts.get(alias) or {})
    # если передали имя в другом регистре — обновим существующую запись
    if not existing:
        for k in list(hosts):
            if str(k).lower() == alias.lower():
                alias = k
                existing = dict(hosts[k])
                break
    raw_host = args.get("host") or args.get("address") or args.get("ip")
    if isinstance(raw_host, str) and "@" in raw_host:
        u, h = raw_host.rsplit("@", 1)
        if u and not args.get("user") and not args.get("username"):
            args = dict(args)
            args["user"] = u
        raw_host = h
    if raw_host in (None, ""):
        raw_host = existing.get("host")
    if not raw_host:
        raise DeviceToolError("укажите host (IP или доменное имя) для SSH/Telnet")
    host = _clean_host(raw_host, "хост")
    proto_raw = str(args.get("protocol") or args.get("type") or existing.get("protocol") or "ssh").strip().lower()
    if proto_raw in ("telnet",):
        proto = "telnet"
    elif proto_raw in ("ssh", ""):
        proto = "ssh"
    else:
        raise DeviceToolError("protocol должен быть ssh или telnet")
    default_port = 23 if proto == "telnet" else 22
    port = _as_int(args.get("port") or existing.get("port") or default_port, default_port, 1, 65535)
    user = args.get("user") if args.get("user") not in (None, "") else (
        args.get("username") if args.get("username") not in (None, "") else existing.get("user"))
    if user not in (None, ""):
        user = _clean_user(user)
    else:
        user = None
    password = existing.get("password")
    if "password" in args:
        pw = args.get("password")
        password = str(pw) if pw not in (None, "") else ""
    if password and any(c in str(password) for c in "\r\n\x00"):
        raise DeviceToolError("некорректный пароль")
    key = existing.get("key")
    if "key" in args or "identity_file" in args:
        key = args.get("key") if "key" in args else args.get("identity_file")
    if key not in (None, ""):
        key = os.path.expanduser(_clean_text(key, 500))
    hcfg = {
        "host": host, "port": port, "protocol": proto,
        "user": user or None,
        "key": key or None,
        "timeout": _as_int(args.get("timeout") or existing.get("timeout") or 30, 30, 1, 300),
    }
    if password:
        hcfg["password"] = str(password)
    hcfg = {k: v for k, v in hcfg.items() if v is not None}
    hosts[alias] = hcfg
    cfg["ssh_hosts"] = hosts
    return {"ok": True, "action": "save", "host": _ssh_host_public(alias, hcfg),
            "path": _config_path(), "message": "SSH-хост сохранён (пароль не выводится)"}


def _ssh_remove(cfg: dict, args: dict) -> dict:
    hosts = cfg.get("ssh_hosts") if isinstance(cfg.get("ssh_hosts"), dict) else {}
    raw = args.get("name") or args.get("alias") or args.get("host_id") or args.get("host") or args.get("id")
    if not raw:
        raise DeviceToolError("укажите имя сохраняемого хоста (name/host)")
    key = None
    if str(raw) in hosts:
        key = str(raw)
    else:
        for k in hosts:
            if str(k).lower() == str(raw).lower():
                key = k
                break
    if not key:
        raise DeviceToolError(f"сохранённый хост не найден: {raw}")
    hosts.pop(key, None)
    cfg["ssh_hosts"] = hosts
    return {"ok": True, "action": "remove", "name": key, "message": "SSH-хост удалён"}


def _tool_ssh(args: dict) -> dict:
    raw_action = str(args.get("action") or "hosts").strip().lower()
    aliases = {
        "hosts": "hosts", "list": "hosts", "list_hosts": "hosts", "status": "hosts",
        "хосты": "hosts", "список": "hosts",
        "save": "save", "add": "save", "add_host": "save", "configure": "save",
        "сохранить": "save",
        "remove": "remove", "delete": "remove", "remove_host": "remove", "удалить": "remove",
        "run": "run", "exec": "run", "command": "run", "cmd": "run", "execute": "run",
        "выполнить": "run", "команда": "run",
        "test": "test", "check": "test", "ping": "test", "проверить": "test", "connect": "test",
    }
    action = aliases.get(raw_action, raw_action)
    with _CONFIG_LOCK:
        cfg = _load_config()
    if action == "hosts":
        hosts = cfg.get("ssh_hosts") if isinstance(cfg.get("ssh_hosts"), dict) else {}
        items = [_ssh_host_public(k, v) for k, v in hosts.items() if isinstance(v, dict)]
        return {"ok": True, "action": "hosts", "hosts": items, "count": len(items),
                "message": "сохранённых SSH/Telnet хостов нет" if not items else None}
    if action == "save":
        with _CONFIG_LOCK:
            cfg = _load_config()
            res = _ssh_save(cfg, args)
            _save_config(cfg)
            return res
    if action == "remove":
        with _CONFIG_LOCK:
            cfg = _load_config()
            res = _ssh_remove(cfg, args)
            _save_config(cfg)
            return res
    if action in ("run", "test"):
        if action == "test":
            command = str(args.get("command") or args.get("cmd") or "")
            if not command:
                command = "echo ornit-ok"
        else:
            command = str(args.get("command") or args.get("cmd") or args.get("exec_command") or "")
            if not command.strip():
                raise DeviceToolError("не указана команда (command)")
        if len(command) > 16000:
            raise DeviceToolError("слишком длинная команда (максимум 16000 символов)")
        hcfg = _resolve_ssh_config(cfg, args, require_host=True)
        timeout = _as_int(args.get("timeout") or hcfg.get("timeout") or 30, 30, 1, 300)
        stdin_text = args.get("stdin")
        if stdin_text is not None:
            stdin_text = str(stdin_text)
        t0 = time.time()
        res = _run_ssh_command(hcfg, command, timeout=timeout, stdin_text=stdin_text)
        elapsed_ms = int((time.time() - t0) * 1000)
        if action == "test":
            if res.get("exit_code") != 0:
                raise DeviceToolError("не удалось подключиться: " + (res.get("output") or "нет ответа")[:800])
            return {
                "ok": True, "action": "test", "reachable": True,
                "host": hcfg.get("host"), "name": hcfg.get("_alias"),
                "user": hcfg.get("user"), "port": hcfg.get("port"),
                "protocol": hcfg.get("protocol"), "latency_ms": elapsed_ms,
                "output": res.get("output"),
            }
        if hcfg.get("protocol") == "ssh" and res.get("exit_code") == 255:
            raise DeviceToolError("SSH-соединение не удалось: " + (res.get("output") or "код 255")[:1000])
        return {
            "ok": True, "action": "run", "host": hcfg.get("host"),
            "name": hcfg.get("_alias"), "user": hcfg.get("user"),
            "port": hcfg.get("port"), "protocol": hcfg.get("protocol"),
            "command": command, "exit_code": res.get("exit_code"),
            "stdout": res.get("stdout"), "stderr": res.get("stderr"),
            "output": res.get("output"), "truncated": res.get("truncated", False),
            "elapsed_ms": elapsed_ms,
        }
    raise DeviceToolError(
        "неизвестное действие ssh: " + raw_action + " (hosts, save, remove, run, test)"
    )


# ------------------------------------------------------------------ 27. Умный дом
_HA_ATTRS = (
    "friendly_name", "unit_of_measurement", "device_class", "brightness",
    "color_temp", "color_temp_kelvin", "rgb_color", "temperature",
    "current_temperature", "current_position", "hvac_action", "hvac_mode",
    "humidity", "battery", "media_title", "media_artist", "source",
    "volume_level", "is_volume_muted", "percentage", "state_class",
)


def _smarthome_public(sh: dict) -> dict:
    ha = sh.get("homeassistant") if isinstance(sh.get("homeassistant"), dict) else {}
    mqtt = sh.get("mqtt") if isinstance(sh.get("mqtt"), dict) else {}
    return {
        "homeassistant": {
            "configured": bool(ha.get("url") and ha.get("token")),
            "url": ha.get("url"),
            "has_token": bool(ha.get("token")),
            "insecure": bool(ha.get("insecure")),
        },
        "mqtt": {
            "configured": bool(mqtt.get("host")),
            "host": mqtt.get("host"),
            "port": mqtt.get("port") or (8883 if mqtt.get("tls") else 1883),
            "username": mqtt.get("username"),
            "has_password": bool(mqtt.get("password")),
            "tls": bool(mqtt.get("tls")),
            "insecure": bool(mqtt.get("insecure")),
            "zigbee_prefix": mqtt.get("zigbee_prefix") or "zigbee2mqtt",
        },
    }


def _ha_normalize_base(url: str) -> str:
    u = _valid_url(url)
    u = u.rstrip("/")
    if u.endswith("/api"):
        u = u[:-4]
    return u


def _smarthome_save(cfg: dict, args: dict) -> dict:
    sh = cfg.get("smarthome") if isinstance(cfg.get("smarthome"), dict) else {}
    old_ha = sh.get("homeassistant") if isinstance(sh.get("homeassistant"), dict) else {}
    old_mqtt = sh.get("mqtt") if isinstance(sh.get("mqtt"), dict) else {}
    backend = str(args.get("backend") or args.get("service") or "").strip().lower()
    if backend in ("ha", "home_assistant", "home-assistant", "homeassistant"):
        backend = "homeassistant"
    if backend in ("mqtt", "broker"):
        backend = "mqtt"
    if backend in ("zigbee", "zigbee2mqtt"):
        backend = "zigbee"
    ha_url = None
    for k in ("ha_url", "homeassistant_url", "home_assistant_url", "url"):
        if args.get(k) not in (None, ""):
            ha_url = args[k]
            break
    ha_token = None
    for k in ("ha_token", "homeassistant_token", "token"):
        if args.get(k) not in (None, ""):
            ha_token = args[k]
            break
    mqtt_host = None
    for k in ("mqtt_host", "broker_host", "host", "mqtt_broker"):
        if args.get(k) not in (None, ""):
            if k == "host" and backend == "homeassistant" and ha_url:
                continue
            mqtt_host = args[k]
            break
    mqtt_port = args.get("mqtt_port") if args.get("mqtt_port") not in (None, "") else (
        args.get("port") if backend in ("mqtt", "zigbee", "") else None)
    mqtt_user = args.get("mqtt_username") if args.get("mqtt_username") not in (None, "") else (
        args.get("username") if backend in ("mqtt", "zigbee", "") else args.get("user"))
    mqtt_pass = args.get("mqtt_password") if "mqtt_password" in args else (
        args.get("password") if "password" in args else None)
    mqtt_tls = args.get("mqtt_tls") if "mqtt_tls" in args else (args.get("tls") if "tls" in args else None)
    prefix = args.get("zigbee_prefix") or args.get("topic_prefix") or args.get("prefix")
    insecure = args.get("insecure")
    changed_ha = False
    changed_mqtt = False
    if ha_url is not None or ha_token is not None or backend == "homeassistant":
        ha = dict(old_ha)
        if ha_url is not None:
            ha["url"] = _ha_normalize_base(ha_url)
        if ha_token is not None:
            tok = str(ha_token).strip()
            if any(c in tok for c in "\r\n\x00"):
                raise DeviceToolError("некорректный токен Home Assistant")
            if tok:
                ha["token"] = tok
        if insecure is not None:
            ha["insecure"] = _truthy(insecure, False)
        if not ha.get("url") or not ha.get("token"):
            raise DeviceToolError("для Home Assistant нужны url (ha_url) и токен (ha_token/token)")
        sh["homeassistant"] = ha
        changed_ha = True
    if mqtt_host is not None or mqtt_port is not None or mqtt_user is not None or \
            mqtt_pass is not None or mqtt_tls is not None or prefix is not None or \
            backend in ("mqtt", "zigbee"):
        mqtt = dict(old_mqtt)
        if mqtt_host is not None:
            mqtt["host"] = _clean_host(mqtt_host, "MQTT-хост")
        if mqtt_port is not None:
            mqtt["port"] = _as_int(mqtt_port, 1883, 1, 65535)
        else:
            mqtt.setdefault("port", 8883 if mqtt.get("tls") else 1883)
        if mqtt_user is not None:
            u = _clean_text(mqtt_user, 128)
            if any(c in u for c in "\r\n\x00"):
                raise DeviceToolError("некорректное имя пользователя MQTT")
            mqtt["username"] = u or None
        if mqtt_pass is not None:
            pw = str(mqtt_pass) if mqtt_pass not in (None, "") else ""
            if any(c in pw for c in "\r\n\x00"):
                raise DeviceToolError("некорректный пароль MQTT")
            if pw:
                mqtt["password"] = pw
            else:
                mqtt.pop("password", None)
        if mqtt_tls is not None:
            mqtt["tls"] = _truthy(mqtt_tls, False)
        if insecure is not None:
            mqtt["insecure"] = _truthy(insecure, False)
        if prefix is not None:
            p = _clean_text(prefix, 128).strip("/")
            if not p or any(c in p for c in " \r\n\x00#+"):
                raise DeviceToolError(f"некорректный zigbee_prefix: {prefix!r}")
            mqtt["zigbee_prefix"] = p
        if not mqtt.get("host"):
            raise DeviceToolError("для MQTT нужен хост брокера (mqtt_host/host)")
        sh["mqtt"] = mqtt
        changed_mqtt = True
    if not changed_ha and not changed_mqtt:
        raise DeviceToolError(
            "нечего сохранять: укажите ha_url+ha_token (Home Assistant) или "
            "mqtt_host (+ mqtt_port/mqtt_username/mqtt_password) для MQTT"
        )
    cfg["smarthome"] = sh
    return {"ok": True, "action": "save", "smarthome": _smarthome_public(sh),
            "path": _config_path(),
            "message": "настройки умного дома сохранены (токены и пароли не выводятся)"}


def _ha_config(cfg: dict, args: dict) -> dict:
    sh = cfg.get("smarthome") if isinstance(cfg.get("smarthome"), dict) else {}
    ha = sh.get("homeassistant") if isinstance(sh.get("homeassistant"), dict) else {}
    if not ha.get("url") or not ha.get("token"):
        raise DeviceToolError(
            "Home Assistant не настроен: smarthome action=save ha_url=http://homeassistant:8123 ha_token=..."
        )
    # разовые override допустимы, если явно переданы
    out = dict(ha)
    if args.get("ha_url") or args.get("homeassistant_url"):
        out["url"] = _ha_normalize_base(args.get("ha_url") or args.get("homeassistant_url"))
    if args.get("ha_token") or args.get("homeassistant_token"):
        out["token"] = str(args.get("ha_token") or args.get("homeassistant_token"))
    return out


def _ha_request(ha: dict, path: str, *, method: str = "GET", payload=None) -> object:
    token = str(ha.get("token") or "")
    client = _HttpClient(str(ha["url"]), timeout=15, insecure=bool(ha.get("insecure")),
                         headers={"Authorization": f"Bearer {token}", "Accept": "application/json"})
    status, hdrs, text = client.request(path, method=method, json_body=payload)
    if status == 401 or status == 403:
        raise DeviceToolError(f"Home Assistant отклонил токен (HTTP {status})")
    if status >= 400:
        snippet = _redact(_trim(text, 400), [token])
        raise DeviceToolError(f"Home Assistant вернул ошибку HTTP {status}: {snippet}")
    if not (text or "").strip():
        return None
    try:
        return json.loads(text)
    except Exception:
        return text


def _norm_ha_state(st: dict) -> dict:
    if not isinstance(st, dict):
        return {"raw": st}
    eid = str(st.get("entity_id") or "")
    attrs = st.get("attributes") if isinstance(st.get("attributes"), dict) else {}
    out = {
        "entity_id": eid,
        "name": attrs.get("friendly_name") or eid,
        "state": st.get("state"),
        "domain": eid.split(".", 1)[0] if "." in eid else None,
    }
    for key in _HA_ATTRS:
        if key in attrs and attrs[key] not in (None, ""):
            dst = "unit" if key == "unit_of_measurement" else key
            out[dst] = attrs[key]
    if st.get("last_changed"):
        out["last_changed"] = st.get("last_changed")
    return out


def _ha_entities_arg(args: dict) -> list[str]:
    raw = args.get("entity_id") or args.get("entity") or args.get("entities") or args.get("entities_id")
    if raw in (None, ""):
        return []
    if isinstance(raw, (list, tuple)):
        items = [str(x).strip() for x in raw]
    else:
        s = str(raw).strip()
        if "," in s:
            items = [x.strip() for x in s.split(",")]
        else:
            items = [s]
    out = []
    for it in items:
        if not it:
            continue
        if not re.match(r"^[A-Za-z0-9_]+\.[A-Za-z0-9_]+$", it):
            raise DeviceToolError(f"некорректный entity_id: {it!r}")
        out.append(it)
    return out


def _ha_service_data(args: dict, domain: str, action: str) -> dict:
    data = {}
    if isinstance(args.get("data"), dict):
        data.update(args["data"])
    if args.get("brightness") is not None and (domain == "light" or action in ("turn_on", "set")):
        pct = _as_float(args.get("brightness"), 100, 0, 100)
        data.setdefault("brightness", int(round(pct * 255 / 100)))
    if args.get("brightness_pct") is not None:
        data.setdefault("brightness_pct", _as_float(args.get("brightness_pct"), 100, 0, 100))
    if args.get("color_temp_k") is not None:
        data.setdefault("color_temp_kelvin", _as_int(args.get("color_temp_k"), 3000, 1000, 20000))
    if args.get("color_temp") is not None:
        data.setdefault("color_temp", _as_int(args.get("color_temp"), 300, 100, 1000))
    if isinstance(args.get("rgb_color"), list):
        data.setdefault("rgb_color", args["rgb_color"])
    if args.get("transition") is not None:
        data.setdefault("transition", _as_float(args.get("transition"), 0, 0, 300))
    if args.get("effect"):
        data.setdefault("effect", _clean_text(args.get("effect"), 128))
    if args.get("temperature") is not None and domain in ("climate", "water_heater"):
        data.setdefault("temperature", _as_float(args.get("temperature"), 22, -50, 100))
    if args.get("position") is not None and domain == "cover":
        data.setdefault("position", _as_int(args.get("position"), 0, 0, 100))
    if args.get("volume") is not None and domain == "media_player":
        data.setdefault("volume_level", round(_as_float(args.get("volume"), 50, 0, 100) / 100.0, 3))
    if args.get("source") and domain == "media_player":
        data.setdefault("source", _clean_text(args.get("source"), 128))
    if args.get("percentage") is not None and domain == "fan":
        data.setdefault("percentage", _as_int(args.get("percentage"), 50, 0, 100))
    return data


def _ha_call_service(ha: dict, domain: str, service: str, entity_ids: list[str],
                     data: dict) -> dict:
    if not re.match(r"^[a-z0-9_]+$", domain) or not re.match(r"^[a-z0-9_]+$", service):
        raise DeviceToolError("некорректные domain/service для Home Assistant")
    payload = dict(data or {})
    if entity_ids:
        payload["entity_id"] = entity_ids if len(entity_ids) > 1 else entity_ids[0]
    resp = _ha_request(ha, f"/api/services/{domain}/{service}", method="POST", payload=payload)
    changed = []
    if isinstance(resp, list):
        for st in resp:
            if isinstance(st, dict) and st.get("entity_id"):
                changed.append(st.get("entity_id"))
    return {"service": f"{domain}.{service}", "changed": changed,
            "response": resp if isinstance(resp, (dict, list, str)) else None}


def _ha_devices(ha: dict, args: dict) -> dict:
    states = _ha_request(ha, "/api/states")
    if not isinstance(states, list):
        raise DeviceToolError("Home Assistant вернул неожиданный список состояний")
    domain_raw = args.get("domain") or args.get("domains") or ""
    if isinstance(domain_raw, (list, tuple)):
        domains = [str(x).strip().lower() for x in domain_raw if str(x).strip()]
    elif domain_raw:
        domains = [x.strip().lower() for x in re.split(r"[\s,]+", str(domain_raw)) if x.strip()]
    else:
        domains = []
    for d in domains:
        if not re.match(r"^[a-z0-9_]+$", d):
            raise DeviceToolError(f"некорректный domain: {d!r}")
    query = str(args.get("query") or args.get("search") or "").strip().lower()
    limit = _as_int(args.get("limit") or 50, 50, 1, 500)
    items = []
    for st in states:
        if not isinstance(st, dict):
            continue
        n = _norm_ha_state(st)
        if domains and n.get("domain") not in domains:
            continue
        if query:
            hay = " ".join(str(x or "") for x in (
                n.get("entity_id"), n.get("name"), n.get("state"),
                n.get("media_title"), n.get("media_artist"))).lower()
            if query not in hay:
                continue
        items.append(n)
    total = len(items)
    items = items[:limit]
    return {"ok": True, "action": "devices", "backend": "homeassistant",
            "entities": items, "count": len(items), "total": total,
            "truncated": total > limit,
            "message": "сущности не найдены" if not items else None}


def _smarthome_ha_action(cfg: dict, args: dict, action: str) -> dict:
    ha = _ha_config(cfg, args)
    if action == "devices":
        return _ha_devices(ha, args)
    if action == "get":
        ents = _ha_entities_arg(args) or ([str(args.get("entity"))] if args.get("entity") else [])
        if not ents:
            raise DeviceToolError("не указан entity_id")
        eid = ents[0]
        if not re.match(r"^[A-Za-z0-9_]+\.[A-Za-z0-9_]+$", eid):
            raise DeviceToolError(f"некорректный entity_id: {eid!r}")
        st = _ha_request(ha, "/api/states/" + urllib.parse.quote(eid, safe=""))
        if not isinstance(st, dict):
            raise DeviceToolError(f"сущность не найдена: {eid}")
        return {"ok": True, "action": "get", "backend": "homeassistant", "entity": _norm_ha_state(st)}
    if action in ("turn_on", "turn_off", "toggle"):
        ents = _ha_entities_arg(args)
        if not ents:
            raise DeviceToolError("не указан entity_id (или entities)")
        groups: dict[str, list[str]] = {}
        for eid in ents:
            groups.setdefault(eid.split(".", 1)[0], []).append(eid)
        called = []
        for domain, ids in groups.items():
            data = _ha_service_data(args, domain, action)
            r = _ha_call_service(ha, domain, action, ids, data)
            r["entities"] = ids
            called.append(r)
        return {"ok": True, "action": action, "backend": "homeassistant",
                "services_called": called}
    if action == "set":
        ents = _ha_entities_arg(args)
        if not ents:
            raise DeviceToolError("не указан entity_id для set")
        if len(ents) != 1:
            raise DeviceToolError("action=set поддерживает один entity_id; для нескольких используйте service")
        eid = ents[0]
        domain = eid.split(".", 1)[0]
        data = _ha_service_data(args, domain, "set")
        if domain == "light":
            if not data:
                raise DeviceToolError("для света укажите brightness (0–100%), color_temp_k, color_temp или rgb_color")
            r = _ha_call_service(ha, "light", "turn_on", [eid], data)
        elif domain == "climate":
            if args.get("mode") or args.get("hvac_mode"):
                mode = _clean_text(args.get("mode") or args.get("hvac_mode"), 32).lower()
                r = _ha_call_service(ha, "climate", "set_hvac_mode", [eid], {"hvac_mode": mode})
                if args.get("temperature") is not None:
                    r2 = _ha_call_service(ha, "climate", "set_temperature", [eid],
                                          {"temperature": data["temperature"]})
                    return {"ok": True, "action": "set", "backend": "homeassistant",
                            "entity_id": eid, "services_called": [r, r2]}
                return {"ok": True, "action": "set", "backend": "homeassistant",
                        "entity_id": eid, "services_called": [r]}
            if args.get("temperature") is None:
                raise DeviceToolError("для климата укажите temperature или mode/hvac_mode")
            r = _ha_call_service(ha, "climate", "set_temperature", [eid],
                                 {"temperature": data["temperature"]})
        elif domain == "cover":
            if args.get("position") is None:
                raise DeviceToolError("для штор/жалюзи укажите position (0–100)")
            r = _ha_call_service(ha, "cover", "set_cover_position", [eid],
                                 {"position": data["position"]})
        elif domain == "media_player":
            if args.get("volume") is not None:
                r = _ha_call_service(ha, "media_player", "volume_set", [eid],
                                     {"volume_level": data["volume_level"]})
            elif args.get("source"):
                r = _ha_call_service(ha, "media_player", "select_source", [eid],
                                     {"source": data["source"]})
            else:
                raise DeviceToolError("для медиаплеера укажите volume (0–100) или source")
        elif domain == "water_heater":
            if args.get("temperature") is None:
                raise DeviceToolError("для водонагревателя укажите temperature")
            r = _ha_call_service(ha, "water_heater", "set_temperature", [eid],
                                 {"temperature": data["temperature"]})
        elif domain == "fan":
            if args.get("percentage") is None:
                raise DeviceToolError("для вентилятора укажите percentage (0–100)")
            r = _ha_call_service(ha, "fan", "set_percentage", [eid],
                                 {"percentage": data["percentage"]})
        elif domain in ("switch", "input_boolean", "automation", "siren", "valve"):
            st = str(args.get("state") or "").strip().lower()
            if st in ("on", "вкл", "включить", "1", "true"):
                r = _ha_call_service(ha, domain, "turn_on", [eid], {})
            elif st in ("off", "выкл", "выключить", "0", "false"):
                r = _ha_call_service(ha, domain, "turn_off", [eid], {})
            else:
                raise DeviceToolError("укажите state=on или state=off")
        else:
            raise DeviceToolError(
                f"действие set не поддерживается для домена {domain}; используйте action=service"
            )
        return {"ok": True, "action": "set", "backend": "homeassistant",
                "entity_id": eid, "services_called": [r]}
    if action == "service":
        domain = _clean_text(args.get("domain") or args.get("service_domain"), 64).lower()
        service = _clean_text(args.get("service") or args.get("service_name") or args.get("name"), 64).lower()
        if not domain or not service:
            raise DeviceToolError("для action=service укажите domain и service (например light.turn_on)")
        ents = _ha_entities_arg(args)
        data = {}
        if isinstance(args.get("data"), dict):
            data = dict(args["data"])
        if isinstance(args.get("service_data"), dict):
            data.update(args["service_data"])
        if args.get("brightness") is not None:
            data.setdefault("brightness", int(round(_as_float(args.get("brightness"), 100, 0, 100) * 255 / 100)))
        r = _ha_call_service(ha, domain, service, ents, data)
        r.update({"ok": True, "action": "service", "backend": "homeassistant"})
        return r
    raise DeviceToolError("неизвестное действие Home Assistant: " + action)


def _mqtt_config(cfg: dict) -> dict:
    sh = cfg.get("smarthome") if isinstance(cfg.get("smarthome"), dict) else {}
    mqtt = sh.get("mqtt") if isinstance(sh.get("mqtt"), dict) else {}
    if not mqtt.get("host"):
        raise DeviceToolError(
            "MQTT-брокер не настроен: smarthome action=save mqtt_host=192.168.1.10 "
            "mqtt_port=1883 mqtt_username=... mqtt_password=..."
        )
    out = dict(mqtt)
    out["host"] = _clean_host(out["host"], "MQTT-хост")
    out["tls"] = bool(out.get("tls"))
    out["port"] = _as_int(out.get("port") or (8883 if out["tls"] else 1883),
                          8883 if out["tls"] else 1883, 1, 65535)
    out["prefix"] = str(out.get("zigbee_prefix") or "zigbee2mqtt").strip("/") or "zigbee2mqtt"
    return out


def _mqtt_pack_str(s: str) -> bytes:
    b = str(s).encode("utf-8")
    if len(b) > 65535:
        raise DeviceToolError("строка MQTT слишком длинная")
    return struct.pack("!H", len(b)) + b


def _mqtt_encode_len(n: int) -> bytes:
    out = bytearray()
    while True:
        digit = n % 128
        n //= 128
        if n > 0:
            digit |= 0x80
        out.append(digit)
        if n == 0:
            break
        if len(out) > 4:
            raise DeviceToolError("слишком большой MQTT-пакет")
    return bytes(out)


def _mqtt_packet(first_byte: int, body: bytes) -> bytes:
    return bytes([first_byte]) + _mqtt_encode_len(len(body)) + body


def _mqtt_recv_exact(sock: socket.socket, n: int, deadline: float) -> bytes:
    data = bytearray()
    while len(data) < n:
        remaining = deadline - time.time()
        if remaining <= 0:
            raise socket.timeout()
        sock.settimeout(max(0.05, remaining))
        chunk = sock.recv(n - len(data))
        if not chunk:
            raise ConnectionError("соединение закрыто")
        data.extend(chunk)
    return bytes(data)


def _mqtt_read_packet(sock: socket.socket, timeout: float = 10.0):
    """Прочитать MQTT-пакет; None при таймауте ожидания."""
    deadline = time.time() + max(0.05, timeout)
    try:
        first = _mqtt_recv_exact(sock, 1, deadline)
    except socket.timeout:
        return None
    except ConnectionError as e:
        raise DeviceToolError(f"MQTT: {e}")
    ptype = first[0] >> 4
    flags = first[0] & 0x0F
    mult = 1
    length = 0
    try:
        for _ in range(4):
            b = _mqtt_recv_exact(sock, 1, deadline)[0]
            length += (b & 127) * mult
            if not (b & 128):
                break
            mult *= 128
        else:
            raise DeviceToolError("некорректный MQTT-пакет (remaining length)")
        body = _mqtt_recv_exact(sock, length, deadline) if length else b""
    except socket.timeout:
        return None
    except ConnectionError as e:
        raise DeviceToolError(f"MQTT: {e}")
    if length > 1024 * 1024:
        raise DeviceToolError("MQTT-пакет слишком большой")
    return ptype, flags, body


def _mqtt_open(mcfg: dict, timeout: float = 10.0) -> socket.socket:
    host = mcfg["host"]
    port = int(mcfg["port"])
    try:
        raw = socket.create_connection((host, port), timeout=timeout)
    except Exception as e:
        raise DeviceToolError(f"не удалось подключиться к MQTT-брокеру {host}:{port}: {e}")
    sock: socket.socket = raw
    if mcfg.get("tls"):
        try:
            ctx = ssl._create_unverified_context() if mcfg.get("insecure") else ssl.create_default_context()
            sock = ctx.wrap_socket(raw, server_hostname=host)
        except Exception as e:
            try:
                raw.close()
            except Exception:
                pass
            raise DeviceToolError(f"ошибка TLS при подключении к MQTT: {e}")
    user = str(mcfg.get("username") or "")
    password = str(mcfg.get("password") or "")
    if password and not user:
        sock.close()
        raise DeviceToolError("для пароля MQTT укажите также username")
    client_id = str(mcfg.get("client_id") or ("ornit-" + uuid.uuid4().hex[:12]))
    flags = 0x02  # clean session
    if user:
        flags |= 0x80
    if password:
        flags |= 0x40
    payload = _mqtt_pack_str(client_id)
    if user:
        payload += _mqtt_pack_str(user)
    if password:
        payload += _mqtt_pack_str(password)
    var_header = _mqtt_pack_str("MQTT") + bytes([4, flags]) + struct.pack("!H", 30)
    try:
        sock.sendall(_mqtt_packet(0x10, var_header + payload))
        pkt = _mqtt_read_packet(sock, timeout)
    except DeviceToolError:
        sock.close()
        raise
    except Exception as e:
        sock.close()
        raise DeviceToolError(f"ошибка MQTT CONNECT: {e}")
    if pkt is None:
        sock.close()
        raise DeviceToolError("MQTT-брокер не ответил на CONNECT")
    ptype, flags_r, body = pkt
    if ptype != 2 or len(body) < 2:
        sock.close()
        raise DeviceToolError("MQTT-брокер вернул неожиданный ответ на CONNECT")
    rc = body[1]
    if rc != 0:
        sock.close()
        codes = {
            1: "неподдерживаемая версия протокола", 2: "идентификатор клиента отклонён",
            3: "сервис недоступен", 4: "неверное имя пользователя или пароль",
            5: "нет авторизации",
        }
        raise DeviceToolError(f"MQTT-брокер отклонил подключение: {codes.get(rc, f'код {rc}')}")
    return sock


def _mqtt_close(sock: socket.socket, clean: bool = True) -> None:
    try:
        if clean:
            sock.sendall(b"\xe0\x00")
    except Exception:
        pass
    try:
        sock.close()
    except Exception:
        pass


def _mqtt_publish_raw(mcfg: dict, topic: str, payload_text: str, qos: int = 0,
                      retain: bool = False, timeout: float = 10.0) -> int:
    if not topic or len(topic) > 65535 or any(c in topic for c in "\x00\r\n") or any(c in topic for c in "+#"):
        raise DeviceToolError(f"некорректный MQTT topic для публикации: {topic!r}")
    data = payload_text.encode("utf-8")
    if len(data) > 256 * 1024:
        raise DeviceToolError("MQTT-сообщение слишком большое (максимум 256 КБ)")
    sock = _mqtt_open(mcfg, timeout=timeout)
    try:
        flags = (qos << 1) | (1 if retain else 0)
        body = _mqtt_pack_str(topic)
        packet_id = None
        if qos > 0:
            packet_id = 1
            body += struct.pack("!H", packet_id)
        body += data
        sock.sendall(_mqtt_packet(0x30 | flags, body))
        if qos == 1:
            deadline = time.time() + max(5.0, timeout)
            while time.time() < deadline:
                pkt = _mqtt_read_packet(sock, deadline - time.time())
                if pkt is None:
                    raise DeviceToolError("MQTT-брокер не подтвердил публикацию (PUBACK)")
                ptype, _f, pbody = pkt
                if ptype == 4 and len(pbody) >= 2:
                    pid = struct.unpack("!H", pbody[:2])[0]
                    if pid == packet_id:
                        return len(data)
                # прочие пакеты игнорируем
            raise DeviceToolError("MQTT-брокер не подтвердил публикацию (PUBACK)")
        return len(data)
    except DeviceToolError:
        raise
    except Exception as e:
        raise DeviceToolError(f"ошибка MQTT publish: {e}")
    finally:
        _mqtt_close(sock)


def _mqtt_subscribe_raw(mcfg: dict, topic: str, timeout: float = 3.0,
                        count: int = 1) -> list[dict]:
    if not topic or len(topic) > 65535 or any(c in topic for c in "\x00\r\n"):
        raise DeviceToolError(f"некорректный MQTT topic: {topic!r}")
    deadline = time.time() + max(0.5, timeout)
    sock = _mqtt_open(mcfg, timeout=min(10.0, max(2.0, timeout)))
    messages: list[dict] = []
    try:
        body = struct.pack("!H", 1) + _mqtt_pack_str(topic) + b"\x00"
        sock.sendall(_mqtt_packet(0x82, body))
        suback = _mqtt_read_packet(sock, min(10.0, max(2.0, timeout)))
        if suback is None:
            raise DeviceToolError("MQTT-брокер не ответил на SUBSCRIBE")
        ptype, _flags, pbody = suback
        if ptype != 9 or len(pbody) < 3:
            raise DeviceToolError("MQTT-брокер отклонил подписку")
        if pbody[2] == 0x80:
            raise DeviceToolError(f"MQTT-брокер запретил подписку на {topic}")
        while len(messages) < count and time.time() < deadline:
            pkt = _mqtt_read_packet(sock, deadline - time.time())
            if pkt is None:
                break
            ptype, flags, pbody = pkt
            if ptype == 3:
                if len(pbody) < 2:
                    continue
                tlen = struct.unpack("!H", pbody[:2])[0]
                if len(pbody) < 2 + tlen:
                    continue
                msg_topic = pbody[2:2 + tlen].decode("utf-8", "replace")
                idx = 2 + tlen
                qos = (flags >> 1) & 3
                pid = None
                if qos > 0:
                    if len(pbody) < idx + 2:
                        continue
                    pid = struct.unpack("!H", pbody[idx:idx + 2])[0]
                    idx += 2
                payload = pbody[idx:].decode("utf-8", "replace")
                if qos == 1 and pid is not None:
                    try:
                        sock.sendall(_mqtt_packet(0x40, struct.pack("!H", pid)))
                    except Exception:
                        pass
                messages.append({"topic": msg_topic, "payload": payload, "qos": qos})
            elif ptype == 6:  # PUBREL -> PUBCOMP
                if len(pbody) >= 2:
                    try:
                        sock.sendall(_mqtt_packet(0x70, pbody[:2]))
                    except Exception:
                        pass
        return messages
    except DeviceToolError:
        raise
    except Exception as e:
        raise DeviceToolError(f"ошибка MQTT subscribe: {e}")
    finally:
        _mqtt_close(sock)


def _mqtt_publish_action(cfg: dict, args: dict) -> dict:
    mcfg = _mqtt_config(cfg)
    if args.get("mqtt_host"):
        mcfg["host"] = _clean_host(args["mqtt_host"], "MQTT-хост")
    if args.get("mqtt_port"):
        mcfg["port"] = _as_int(args["mqtt_port"], mcfg["port"], 1, 65535)
    if args.get("mqtt_username") is not None:
        mcfg["username"] = str(args.get("mqtt_username") or "")
    if args.get("mqtt_password") is not None:
        mcfg["password"] = str(args.get("mqtt_password") or "")
    topic = _clean_text(args.get("topic") or args.get("mqtt_topic"), 512)
    if not topic:
        raise DeviceToolError("не указан topic для MQTT-публикации")
    payload = None
    if "payload" in args:
        payload = args.get("payload")
    elif "message" in args:
        payload = args.get("message")
    elif isinstance(args.get("data"), (dict, list)):
        payload = args.get("data")
    if payload is None:
        payload = ""
    if isinstance(payload, (dict, list)):
        payload_text = json.dumps(payload, ensure_ascii=False)
    else:
        payload_text = str(payload)
    qos = _as_int(args.get("qos") or 0, 0, 0, 1)
    if qos not in (0, 1):
        raise DeviceToolError("поддерживается MQTT QoS 0 или 1")
    retain = _truthy(args.get("retain"), False)
    timeout = _as_int(args.get("timeout") or 10, 10, 1, 60)
    size = _mqtt_publish_raw(mcfg, topic, payload_text, qos=qos, retain=retain, timeout=timeout)
    return {"ok": True, "action": "mqtt_publish", "backend": "mqtt",
            "host": mcfg["host"], "port": mcfg["port"], "topic": topic,
            "payload": payload_text[:1000], "qos": qos, "retain": retain,
            "bytes": size}


def _mqtt_subscribe_action(cfg: dict, args: dict) -> dict:
    mcfg = _mqtt_config(cfg)
    topic = _clean_text(args.get("topic") or args.get("filter") or args.get("mqtt_topic"), 512)
    if not topic:
        raise DeviceToolError("не указан topic для MQTT-подписки")
    timeout = _as_int(args.get("timeout") or 3, 3, 1, 30)
    count = _as_int(args.get("count") or 1, 1, 1, 50)
    messages = _mqtt_subscribe_raw(mcfg, topic, timeout=float(timeout), count=count)
    return {"ok": True, "action": "mqtt_subscribe", "backend": "mqtt",
            "host": mcfg["host"], "port": mcfg["port"], "topic": topic,
            "messages": messages, "count": len(messages),
            "message": "сообщений не получено" if not messages else None}


def _zigbee_action(cfg: dict, args: dict, action: str) -> dict:
    mcfg = _mqtt_config(cfg)
    prefix = _clean_text(args.get("prefix") or mcfg.get("prefix") or "zigbee2mqtt", 128).strip("/")
    if not prefix or any(c in prefix for c in " \r\n\x00+#"):
        raise DeviceToolError("некорректный zigbee_prefix")
    device = _clean_text(args.get("device") or args.get("name") or args.get("friendly_name")
                         or args.get("entity") or args.get("target"), 128)
    if not device:
        raise DeviceToolError("не указано Zigbee-устройство (device/name)")
    if "/" in device or any(c in device for c in "\r\n\x00#+"):
        raise DeviceToolError(f"некорректное имя Zigbee-устройства: {device!r}")
    state_topic = f"{prefix}/{device}"
    if action in ("zigbee_get", "zigbee_state"):
        timeout = _as_int(args.get("timeout") or 3, 3, 1, 30)
        messages = _mqtt_subscribe_raw(mcfg, state_topic, timeout=float(timeout), count=1)
        last_payload = messages[-1]["payload"] if messages else None
        parsed = None
        if last_payload is not None:
            try:
                parsed = json.loads(last_payload)
            except Exception:
                parsed = None
        return {"ok": True, "action": action, "backend": "zigbee2mqtt",
                "device": device, "topic": state_topic,
                "state": parsed if isinstance(parsed, dict) else last_payload,
                "messages": messages, "count": len(messages),
                "message": "состояние не получено (устройство не ответило)" if not messages else None}
    # zigbee set
    data: dict = {}
    if isinstance(args.get("data"), dict):
        data.update(args["data"])
    if args.get("state") not in (None, ""):
        st = str(args.get("state")).strip().lower()
        if st in ("on", "вкл", "включить", "1", "true", "да", "open", "открыть"):
            data.setdefault("state", "ON")
        elif st in ("off", "выкл", "выключить", "0", "false", "нет", "close", "закрыть"):
            data.setdefault("state", "OFF")
        elif st in ("toggle", "переключить"):
            data.setdefault("state", "TOGGLE")
        else:
            data.setdefault("state", str(args.get("state")))
    if args.get("brightness") is not None:
        pct = _as_float(args.get("brightness"), 0, 0, 100)
        data.setdefault("brightness", int(round(pct * 254 / 100)))
    if args.get("color_temp") is not None:
        data.setdefault("color_temp", _as_int(args.get("color_temp"), 300, 100, 1000))
    if args.get("color_temp_k") is not None:
        data.setdefault("color_temp_kelvin", _as_int(args.get("color_temp_k"), 3000, 1000, 20000))
    if isinstance(args.get("color"), dict):
        data.setdefault("color", args["color"])
    if args.get("position") is not None:
        data.setdefault("position", _as_int(args.get("position"), 0, 0, 100))
    if args.get("temperature") is not None:
        data.setdefault("current_heating_setpoint", _as_float(args.get("temperature"), 22, -50, 100))
    if args.get("mode"):
        data.setdefault("system_mode", _clean_text(args.get("mode"), 64))
    if args.get("payload") not in (None, ""):
        raw_payload = args.get("payload")
        payload_text = raw_payload if isinstance(raw_payload, str) else json.dumps(raw_payload, ensure_ascii=False)
    else:
        if not data:
            raise DeviceToolError(
                "не указаны параметры Zigbee-устройства (state, brightness, color_temp_k, "
                "position, temperature или data)"
            )
        payload_text = json.dumps(data, ensure_ascii=False)
    topic = f"{state_topic}/set"
    timeout = _as_int(args.get("timeout") or 10, 10, 1, 60)
    size = _mqtt_publish_raw(mcfg, topic, payload_text, qos=0, retain=False, timeout=timeout)
    return {"ok": True, "action": action, "backend": "zigbee2mqtt",
            "device": device, "topic": topic, "payload": data if data else payload_text,
            "bytes": size}


def _tool_smarthome(args: dict) -> dict:
    raw_action = str(args.get("action") or "status").strip().lower()
    aliases = {
        "save": "save", "configure": "save", "setup": "save", "set_config": "save",
        "настроить": "save", "сохранить": "save",
        "status": "status", "info": "status", "статус": "status",
        "remove": "remove", "forget": "remove", "delete": "remove",
        "devices": "devices", "states": "devices", "list": "devices", "entities": "devices",
        "устройства": "devices", "список": "devices", "датчики": "devices",
        "get": "get", "state": "get", "entity": "get", "показать": "get", "состояние": "get",
        "turn_on": "turn_on", "on": "turn_on", "включить": "turn_on", "вкл": "turn_on",
        "turn_off": "turn_off", "off": "turn_off", "выключить": "turn_off", "выкл": "turn_off",
        "toggle": "toggle", "переключить": "toggle",
        "set": "set", "установить": "set", "задать": "set",
        "service": "service", "call_service": "service", "call": "service", "сервис": "service",
        "mqtt_publish": "mqtt_publish", "publish": "mqtt_publish", "mqtt_send": "mqtt_publish",
        "mqtt_subscribe": "mqtt_subscribe", "subscribe": "mqtt_subscribe", "mqtt_read": "mqtt_subscribe",
        "zigbee": "zigbee_set", "zigbee_set": "zigbee_set", "zigbee_state": "zigbee_get",
        "zigbee_get": "zigbee_get",
    }
    action = aliases.get(raw_action, raw_action)
    with _CONFIG_LOCK:
        cfg = _load_config()
    if action == "save":
        with _CONFIG_LOCK:
            cfg = _load_config()
            res = _smarthome_save(cfg, args)
            _save_config(cfg)
            return res
    if action == "status":
        sh = cfg.get("smarthome") if isinstance(cfg.get("smarthome"), dict) else {}
        pub = _smarthome_public(sh)
        return {"ok": True, "action": "status", **pub,
                "message": None if (pub["homeassistant"]["configured"] or pub["mqtt"]["configured"])
                else "умный дом не настроен: smarthome action=save ..."}
    if action == "remove":
        backend = str(args.get("backend") or args.get("service") or "").strip().lower()
        with _CONFIG_LOCK:
            cfg = _load_config()
            sh = cfg.get("smarthome") if isinstance(cfg.get("smarthome"), dict) else {}
            if backend in ("mqtt", "zigbee", "zigbee2mqtt", "mqtt"):
                sh.pop("mqtt", None)
            elif backend in ("ha", "homeassistant", "home_assistant"):
                sh.pop("homeassistant", None)
            else:
                raise DeviceToolError("укажите backend=homeassistant или mqtt для remove")
            if sh:
                cfg["smarthome"] = sh
            else:
                cfg.pop("smarthome", None)
            _save_config(cfg)
        return {"ok": True, "action": "remove", "backend": backend,
                "message": "настройки удалены"}
    if action in ("devices", "get", "turn_on", "turn_off", "toggle", "set", "service"):
        return _smarthome_ha_action(cfg, args, action)
    if action == "mqtt_publish":
        return _mqtt_publish_action(cfg, args)
    if action == "mqtt_subscribe":
        return _mqtt_subscribe_action(cfg, args)
    if action in ("zigbee_set", "zigbee_get"):
        return _zigbee_action(cfg, args, action)
    raise DeviceToolError(
        "неизвестное действие smarthome: " + raw_action
        + " (save, status, remove, devices/get/turn_on/turn_off/toggle/set/service, "
          "mqtt_publish, mqtt_subscribe, zigbee, zigbee_get, remove)"
    )


# ------------------------------------------------------------------ 28. ТВ и колонки
_TV_TYPES = ("dlna", "chromecast", "ir", "cec")
_TV_SERVICE_LABELS = {
    "avtransport": "AVTransport",
    "renderingcontrol": "RenderingControl",
    "connectionmanager": "ConnectionManager",
}


def _xml_local(tag: str) -> str:
    return str(tag).rsplit("}", 1)[-1]


def _xml_text(node, local: str) -> str | None:
    for el in node.iter():
        if _xml_local(el.tag) == local and (el.text or "").strip():
            return (el.text or "").strip()
    return None


def _ssdp_discover(timeout: int = 3) -> list[dict]:
    """Найти UPnP MediaRenderer через SSDP M-SEARCH."""
    timeout = max(1, min(int(timeout), 10))
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    sock.settimeout(0.4)
    responses: dict[str, dict] = {}
    try:
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
        targets = [
            "urn:schemas-upnp-org:device:MediaRenderer:1",
            "urn:schemas-upnp-org:service:AVTransport:1",
        ]
        for st in targets:
            msg = (
                "M-SEARCH * HTTP/1.1\r\n"
                "HOST: 239.255.255.250:1900\r\n"
                'MAN: "ssdp:discover"\r\n'
                "MX: 1\r\n"
                f"ST: {st}\r\n\r\n"
            )
            try:
                sock.sendto(msg.encode("ascii"), ("239.255.255.250", 1900))
            except Exception:
                pass
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                data, addr = sock.recvfrom(65535)
            except socket.timeout:
                continue
            except Exception:
                break
            text = data.decode("utf-8", "replace")
            lines = text.splitlines()
            if not lines or "200" not in lines[0]:
                continue
            headers: dict[str, str] = {}
            for line in lines[1:]:
                if ":" in line:
                    k, v = line.split(":", 1)
                    headers[k.strip().lower()] = v.strip()
            location = headers.get("location")
            if not location:
                continue
            usn = headers.get("usn") or location
            key = headers.get("usn") or location
            if key in responses:
                continue
            try:
                host = urllib.parse.urlsplit(location).hostname
            except Exception:
                host = addr[0]
            responses[key] = {
                "location": location,
                "host": host or addr[0],
                "st": headers.get("st"),
                "usn": usn,
                "server": headers.get("server"),
            }
    finally:
        try:
            sock.close()
        except Exception:
            pass
    return list(responses.values())


def _dlna_fetch_description(location: str, timeout: int = 6) -> dict:
    url = _valid_url(location)
    client = _HttpClient(url.rsplit("/", 1)[0] if url.count("/") > 3 else url, timeout=timeout, cookies=False)
    status, hdrs, text = client.request(url, method="GET")
    if status != 200:
        raise DeviceToolError(f"не удалось получить описание DLNA-устройства {url}: HTTP {status}")
    try:
        root = ET.fromstring(text)
    except Exception as e:
        raise DeviceToolError(f"некорректный XML описания DLNA {url}: {e}")
    base = url
    url_base = _xml_text(root, "URLBase")
    if url_base:
        try:
            base = urllib.parse.urljoin(url, url_base)
        except Exception:
            base = url
    friendly = _xml_text(root, "friendlyName") or "DLNA-устройство"
    manufacturer = _xml_text(root, "manufacturer")
    model = _xml_text(root, "modelName") or _xml_text(root, "modelNumber")
    udn = _xml_text(root, "UDN")
    services: dict[str, dict] = {}
    for svc in root.iter():
        if _xml_local(svc.tag) != "service":
            continue
        stype = _xml_text(svc, "serviceType") or ""
        curl = _xml_text(svc, "controlURL")
        if not stype or not curl:
            continue
        if "AVTransport" in stype:
            key = "av_transport"
        elif "RenderingControl" in stype:
            key = "rendering_control"
        elif "ConnectionManager" in stype:
            key = "connection_manager"
        else:
            continue
        full = urllib.parse.urljoin(base, curl)
        services[key] = {"service_type": stype, "control_url": full}
    if "av_transport" not in services:
        raise DeviceToolError(f"у устройства «{friendly}» не найден сервис AVTransport (DLNA)")
    return {
        "name": friendly,
        "friendly_name": friendly,
        "manufacturer": manufacturer,
        "model": model,
        "udn": udn,
        "url": url,
        "location": url,
        "host": urllib.parse.urlsplit(url).hostname,
        "services": services,
        "av_transport": services.get("av_transport"),
        "rendering_control": services.get("rendering_control"),
    }


def _dlna_soap(service: dict, action: str, body_args: dict, timeout: int = 10) -> dict:
    control_url = service.get("control_url")
    stype = service.get("service_type")
    if not control_url or not stype:
        raise DeviceToolError("у DLNA-устройства не настроен нужный сервис (AVTransport/RenderingControl)")
    parts = []
    for k, v in body_args.items():
        val = _xml_escape(str(v if v is not None else ""), {'"': "&quot;", "'": "&apos;"})
        parts.append(f"<{k}>{val}</{k}>")
    envelope = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" '
        's:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/">'
        f'<s:Body><u:{action} xmlns:u="{stype}">{"".join(parts)}</u:{action}></s:Body>'
        '</s:Envelope>'
    ).encode("utf-8")
    req = urllib.request.Request(
        control_url, data=envelope, method="POST",
        headers={
            "Content-Type": 'text/xml; charset="utf-8"',
            "SOAPACTION": f'"{stype}#{action}"',
            "Connection": "close",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read(2 * 1024 * 1024).decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        try:
            raw = e.read(1024 * 1024).decode("utf-8", "replace")
        except Exception:
            raw = ""
        desc = None
        code = None
        try:
            root = ET.fromstring(raw)
            desc = _xml_text(root, "errorDescription")
            code = _xml_text(root, "errorCode")
        except Exception:
            pass
        if desc or code:
            raise DeviceToolError(f"DLNA {action}: ошибка {code or e.code} — {desc or 'отклонено устройством'}")
        raise DeviceToolError(f"DLNA {action}: HTTP {e.code}: {_trim(raw, 300)}")
    except urllib.error.URLError as e:
        raise DeviceToolError(f"DLNA {action}: нет связи с устройством ({getattr(e, 'reason', e)})")
    except Exception as e:
        raise DeviceToolError(f"DLNA {action}: {e}")
    try:
        root = ET.fromstring(raw)
    except Exception:
        raise DeviceToolError(f"DLNA {action}: некорректный ответ устройства: {_trim(raw, 300)}")
    result: dict = {}
    for el in root.iter():
        loc = _xml_local(el.tag)
        if loc and len(el) == 0 and (el.text or "").strip():
            if loc not in result:
                result[loc] = (el.text or "").strip()
    return result


def _dlna_metadata(url: str, title: str, mime: str = "video/mp4") -> str:
    t = _xml_escape(title or "Media")
    u = _xml_escape(url)
    m = _xml_escape(mime or "video/mp4")
    return (
        '<DIDL-Lite xmlns="urn:schemas-upnp-org:metadata-1-0/DIDL-Lite/" '
        'xmlns:dc="http://purl.org/dc/elements/1.1/" '
        'xmlns:upnp="urn:schemas-upnp-org:metadata-1-0/upnp/">'
        '<item id="0" parentID="-1" restricted="1">'
        f"<dc:title>{t}</dc:title>"
        "<upnp:class>object.item</upnp:class>"
        f'<res protocolInfo="http-get:*:{m}:*">{u}</res>'
        "</item></DIDL-Lite>"
    )


def _dlna_ensure(dev: dict) -> dict:
    if dev.get("services") and dev.get("av_transport"):
        return dev
    loc = dev.get("url") or dev.get("location")
    if not loc:
        raise DeviceToolError("у DLNA-устройства не указан url описания")
    info = _dlna_fetch_description(loc)
    dev = dict(dev)
    for k in ("services", "av_transport", "rendering_control", "friendly_name", "manufacturer", "model", "udn", "host"):
        if info.get(k) is not None:
            dev[k] = info[k]
    if not dev.get("name"):
        dev["name"] = info.get("name")
    return dev


def _dlna_status(dev: dict) -> dict:
    dev = _dlna_ensure(dev)
    av = dev.get("av_transport") or {}
    info = _dlna_soap(av, "GetTransportInfo", {"InstanceID": 0})
    out: dict = {
        "state": info.get("CurrentTransportState"),
        "status": info.get("CurrentTransportStatus"),
        "speed": info.get("Speed"),
    }
    try:
        pos = _dlna_soap(av, "GetPositionInfo", {"InstanceID": 0})
        for src, dst in (("Track", "track"), ("TrackDuration", "duration"),
                         ("RelTime", "position"), ("TrackURI", "uri"),
                         ("TrackMetaData", "metadata")):
            if pos.get(src) is not None:
                out[dst] = _trim(pos.get(src), 500) if src == "TrackMetaData" else pos.get(src)
    except DeviceToolError:
        pass
    rc = dev.get("rendering_control")
    if rc:
        try:
            vol = _dlna_soap(rc, "GetVolume", {"InstanceID": 0, "Channel": "Master"})
            if vol.get("CurrentVolume") is not None:
                out["volume"] = _as_int(vol.get("CurrentVolume"), 0, 0, 100)
            mute = _dlna_soap(rc, "GetMute", {"InstanceID": 0, "Channel": "Master"})
            if mute.get("CurrentMute") is not None:
                out["muted"] = _truthy(mute.get("CurrentMute"), False)
        except DeviceToolError:
            pass
    out["ok"] = True
    out["action"] = "status"
    out["type"] = "dlna"
    out["device"] = dev.get("name") or dev.get("friendly_name")
    return out


def _dlna_volume(dev: dict, action: str, args: dict) -> dict:
    dev = _dlna_ensure(dev)
    rc = dev.get("rendering_control")
    if not rc:
        raise DeviceToolError("у DLNA-устройства нет сервиса RenderingControl (громкость недоступна)")
    if action in ("volume_get", "volume_status"):
        vol = _dlna_soap(rc, "GetVolume", {"InstanceID": 0, "Channel": "Master"})
        mute = _dlna_soap(rc, "GetMute", {"InstanceID": 0, "Channel": "Master"})
        return {"ok": True, "action": "volume_get", "type": "dlna", "device": dev.get("name"),
                "volume": _as_int(vol.get("CurrentVolume"), 0, 0, 100),
                "muted": _truthy(mute.get("CurrentMute"), False)}
    if action in ("volume_set", "volume"):
        val = args.get("volume") if args.get("volume") is not None else args.get("value")
        if val is None:
            raise DeviceToolError("укажите volume (0–100)")
        vol = _as_int(val, 50, 0, 100)
        _dlna_soap(rc, "SetVolume", {"InstanceID": 0, "Channel": "Master", "DesiredVolume": vol})
        # Некоторые DLNA-приёмники (например, приложение-ресивер на Android TV)
        # отвечают 200 OK, но не меняют громкость. Проверяем фактическое значение.
        check = _dlna_soap(rc, "GetVolume", {"InstanceID": 0, "Channel": "Master"})
        actual = _as_int(check.get("CurrentVolume"), 0, 0, 100)
        if actual != vol:
            raise DeviceToolError(
                f"DLNA-устройство не изменило громкость (запрошено {vol}, сейчас {actual}); "
                "похоже, DLNA-приёмник не управляет громкостью телевизора — "
                "настройте телевизор как Chromecast (host/port 8009), ИК-пульт или HDMI-CEC"
            )
        return {"ok": True, "action": "volume_set", "type": "dlna", "device": dev.get("name"), "volume": actual}
    if action in ("volume_up", "volume_down"):
        vol = _dlna_soap(rc, "GetVolume", {"InstanceID": 0, "Channel": "Master"})
        cur = _as_int(vol.get("CurrentVolume"), 0, 0, 100)
        step = _as_int(args.get("step") or args.get("value") or 5, 5, 1, 100)
        new = max(0, min(100, cur + step if action == "volume_up" else cur - step))
        _dlna_soap(rc, "SetVolume", {"InstanceID": 0, "Channel": "Master", "DesiredVolume": new})
        check = _dlna_soap(rc, "GetVolume", {"InstanceID": 0, "Channel": "Master"})
        actual = _as_int(check.get("CurrentVolume"), 0, 0, 100)
        if actual != new:
            raise DeviceToolError(
                f"DLNA-устройство не изменило громкость (запрошено {new}, сейчас {actual}); "
                "похоже, DLNA-приёмник не управляет громкостью телевизора — "
                "настройте телевизор как Chromecast (host/port 8009), ИК-пульт или HDMI-CEC"
            )
        return {"ok": True, "action": action, "type": "dlna", "device": dev.get("name"),
                "volume": actual, "previous": cur}
    if action in ("mute", "unmute"):
        flag = 1 if action == "mute" else 0
        _dlna_soap(rc, "SetMute", {"InstanceID": 0, "Channel": "Master", "DesiredMute": flag})
        check = _dlna_soap(rc, "GetMute", {"InstanceID": 0, "Channel": "Master"})
        actual = _truthy(check.get("CurrentMute"), False)
        if actual != bool(flag):
            raise DeviceToolError(
                f"DLNA-устройство не изменило режим без звука (сейчас muted={actual}); "
                "похоже, DLNA-приёмник не управляет звуком телевизора"
            )
        return {"ok": True, "action": action, "type": "dlna", "device": dev.get("name"),
                "muted": actual}
    raise DeviceToolError("неподдерживаемое действие громкости DLNA")


def _dlna_action(dev: dict, action: str, args: dict) -> dict:
    dev = _dlna_ensure(dev)
    av = dev.get("av_transport") or {}
    name = dev.get("name") or dev.get("friendly_name")
    control = {
        "play": ("Play", {"InstanceID": 0, "Speed": "1"}),
        "pause": ("Pause", {"InstanceID": 0}),
        "stop": ("Stop", {"InstanceID": 0}),
        "next": ("Next", {"InstanceID": 0}),
        "previous": ("Previous", {"InstanceID": 0}),
    }
    if action in control:
        act, params = control[action]
        _dlna_soap(av, act, params)
        return {"ok": True, "action": action, "type": "dlna", "device": name,
                "message": f"команда {action} отправлена"}
    if action == "seek":
        target = args.get("time") or args.get("position") or args.get("value")
        if target in (None, "") and args.get("seconds") is not None:
            secs = max(0, _as_int(args.get("seconds"), 0, 0, 86400 * 7))
            target = f"{secs // 3600:02d}:{(secs % 3600) // 60:02d}:{secs % 60:02d}"
        if not target:
            raise DeviceToolError("укажите time (ЧЧ:ММ:СС), position или seconds")
        _dlna_soap(av, "Seek", {"InstanceID": 0, "Unit": "REL_TIME", "Target": str(target)})
        return {"ok": True, "action": "seek", "type": "dlna", "device": name, "position": str(target)}
    if action in ("cast", "open", "play_url", "media"):
        url = args.get("url") or args.get("uri") or args.get("media")
        if not url:
            raise DeviceToolError("укажите url медиафайла/потока для DLNA")
        url = str(url).strip()
        if not re.match(r"^https?://", url):
            raise DeviceToolError("DLNA принимает http/https URL (локальный файл сначала опубликуйте по HTTP)")
        title = _clean_text(args.get("title") or args.get("name") or url.rsplit("/", 1)[-1], 200)
        mime = _clean_text(args.get("mime") or args.get("content_type") or "video/mp4", 100)
        metadata = args.get("metadata") or _dlna_metadata(url, title, mime)
        try:
            _dlna_soap(av, "Stop", {"InstanceID": 0})
        except DeviceToolError:
            pass
        _dlna_soap(av, "SetAVTransportURI", {
            "InstanceID": 0, "CurrentURI": url, "CurrentURIMetaData": metadata})
        _dlna_soap(av, "Play", {"InstanceID": 0, "Speed": "1"})
        return {"ok": True, "action": "cast", "type": "dlna", "device": name,
                "url": url, "title": title, "message": "медиа отправлено на DLNA-устройство"}
    if action in ("volume_get", "volume_set", "volume_up", "volume_down", "mute", "unmute"):
        return _dlna_volume(dev, action, args)
    raise DeviceToolError(f"действие {action} не поддерживается для DLNA")


# ---- Chromecast (Cast v2, минимальный protobuf) ----
def _pb_varint(n: int) -> bytes:
    n = int(n)
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            b |= 0x80
        out.append(b)
        if not n:
            break
    return bytes(out)


def _pb_varint_val(buf: bytes, pos: int) -> tuple[int, int]:
    shift = 0
    val = 0
    while pos < len(buf):
        b = buf[pos]
        pos += 1
        val |= (b & 0x7F) << shift
        if not (b & 0x80):
            return val, pos
        shift += 7
        if shift > 63:
            break
    raise DeviceToolError("некорректный protobuf в сообщении Chromecast")


def _pb_field_varint(num: int, val: int) -> bytes:
    return _pb_varint((num << 3) | 0) + _pb_varint(val)


def _pb_field_bytes(num: int, data: bytes) -> bytes:
    return _pb_varint((num << 3) | 2) + _pb_varint(len(data)) + data


def _pb_field_str(num: int, text: str) -> bytes:
    return _pb_field_bytes(num, str(text).encode("utf-8"))


def _cast_encode(src: str, dst: str, namespace: str, payload: dict) -> bytes:
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return (
        _pb_field_varint(1, 0)
        + _pb_field_str(2, src)
        + _pb_field_str(3, dst)
        + _pb_field_str(4, namespace)
        + _pb_field_varint(5, 0)
        + _pb_field_bytes(6, raw)
    )


def _cast_decode(data: bytes) -> dict:
    pos = 0
    out: dict = {}
    while pos < len(data):
        tag, pos = _pb_varint_val(data, pos)
        num = tag >> 3
        wire = tag & 7
        if wire == 0:
            val, pos = _pb_varint_val(data, pos)
            if num == 5:
                out["payload_type"] = val
        elif wire == 2:
            ln, pos = _pb_varint_val(data, pos)
            chunk = data[pos:pos + ln]
            pos += ln
            if num in (2, 3, 4, 6):
                out[{2: "source_id", 3: "destination_id", 4: "namespace", 6: "payload"}[num]] = chunk.decode("utf-8", "replace")
        elif wire == 1:
            pos += 8
        elif wire == 5:
            pos += 4
        else:
            break
    if out.get("payload"):
        try:
            out["json"] = json.loads(out["payload"])
        except Exception:
            out["json"] = None
    return out


class _CastSession:
    def __init__(self, host: str, port: int = 8009, timeout: int = 10):
        self.host = host
        self.port = _as_int(port, 8009, 1, 65535)
        self.timeout = max(2, int(timeout))
        self.sock = None
        self.src = "sender-0"
        self.req = 0
        self.transport_id: str | None = None
        self.connected: set[str] = {"receiver-0"}
        self.volume: dict | None = None
        self.apps: list[dict] = []

    def __enter__(self):
        self.open()
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()

    def open(self):
        try:
            raw = socket.create_connection((self.host, self.port), timeout=self.timeout)
        except Exception as e:
            raise DeviceToolError(f"не удалось подключиться к Chromecast {self.host}:{self.port}: {e}")
        try:
            ctx = ssl._create_unverified_context()
            self.sock = ctx.wrap_socket(raw, server_hostname=self.host)
        except Exception as e:
            try:
                raw.close()
            except Exception:
                pass
            raise DeviceToolError(f"ошибка TLS Chromecast {self.host}:{self.port}: {e}")
        self.sock.settimeout(self.timeout)
        # Виртуальное соединение Cast v2 открывается в namespace tp.connection;
        # CONNECT в namespace receiver устройство отклоняет (присылает CLOSE).
        self._connect("receiver-0")

    def _connect(self, dst: str):
        self._send(self.src, dst, "urn:x-cast:com.google.cast.tp.connection",
                   {"type": "CONNECT", "origin": {}})
        self.connected.add(dst)

    def close(self):
        if self.sock is not None:
            try:
                self.sock.close()
            except Exception:
                pass
            self.sock = None

    def _send(self, src: str, dst: str, namespace: str, payload: dict):
        if self.sock is None:
            raise DeviceToolError("Chromecast: нет соединения")
        msg = _cast_encode(src, dst, namespace, payload)
        try:
            self.sock.sendall(struct.pack("!I", len(msg)) + msg)
        except Exception as e:
            raise DeviceToolError(f"Chromecast: ошибка отправки: {e}")

    def _read_one(self, timeout: float) -> dict | None:
        if self.sock is None:
            return None
        deadline = time.time() + max(0.1, timeout)
        try:
            hdr = b""
            while len(hdr) < 4:
                remaining = deadline - time.time()
                if remaining <= 0:
                    return None
                self.sock.settimeout(remaining)
                chunk = self.sock.recv(4 - len(hdr))
                if not chunk:
                    raise DeviceToolError("Chromecast закрыл соединение")
                hdr += chunk
            ln = struct.unpack("!I", hdr)[0]
            if ln > 4 * 1024 * 1024:
                raise DeviceToolError("Chromecast: слишком большое сообщение")
            body = b""
            while len(body) < ln:
                remaining = deadline - time.time()
                if remaining <= 0:
                    return None
                self.sock.settimeout(remaining)
                chunk = self.sock.recv(ln - len(body))
                if not chunk:
                    raise DeviceToolError("Chromecast закрыл соединение")
                body += chunk
            return _cast_decode(body)
        except socket.timeout:
            return None
        except DeviceToolError:
            raise
        except Exception as e:
            raise DeviceToolError(f"Chromecast: ошибка чтения: {e}")

    def _apply_receiver(self, js: dict):
        status = js.get("status") if isinstance(js, dict) else None
        if not isinstance(status, dict):
            return
        if isinstance(status.get("volume"), dict):
            self.volume = status["volume"]
        apps = status.get("applications")
        if isinstance(apps, list):
            self.apps = [a for a in apps if isinstance(a, dict)]
            for app in self.apps:
                if app.get("transportId"):
                    self.transport_id = str(app["transportId"])
                    break

    def _read_until(self, pred, timeout: float = 8.0, apply_receiver: bool = False):
        deadline = time.time() + timeout
        while time.time() < deadline:
            msg = self._read_one(deadline - time.time())
            if msg is None:
                break
            js = msg.get("json") if isinstance(msg.get("json"), dict) else {}
            if apply_receiver and js.get("type") == "RECEIVER_STATUS":
                self._apply_receiver(js)
            if pred(msg, js):
                return msg
        return None

    def _request(self, dst: str, namespace: str, payload: dict, want_type: str,
                 timeout: float = 8.0, apply_receiver: bool = False):
        self.req += 1
        req_id = self.req
        payload = dict(payload)
        payload["requestId"] = req_id
        self._send(self.src, dst, namespace, payload)
        msg = self._read_until(
            lambda _m, js: js.get("type") == want_type and (
                js.get("requestId") == req_id or "requestId" not in js),
            timeout=timeout, apply_receiver=apply_receiver)
        return msg

    def refresh_receiver(self, timeout: float = 8.0) -> dict | None:
        msg = self._request("receiver-0", "urn:x-cast:com.google.cast.receiver",
                            {"type": "GET_STATUS"}, "RECEIVER_STATUS", timeout=timeout,
                            apply_receiver=True)
        if not msg:
            raise DeviceToolError("Chromecast не ответил на запрос состояния")
        return msg.get("json")

    def launch_default_receiver(self, timeout: float = 12.0) -> None:
        msg = self._request("receiver-0", "urn:x-cast:com.google.cast.receiver",
                            {"type": "LAUNCH", "appId": "CC1AD845"},
                            "RECEIVER_STATUS", timeout=timeout, apply_receiver=True)
        if msg and not self.transport_id:
            # иногда транспорт появляется не сразу
            deadline = time.time() + timeout
            while time.time() < deadline and not self.transport_id:
                m = self._read_until(lambda _m, js: js.get("type") == "RECEIVER_STATUS",
                                     timeout=min(2.0, max(0.5, deadline - time.time())),
                                     apply_receiver=True)
                if not m:
                    break
        if not self.transport_id:
            raise DeviceToolError("Chromecast не запустил приложение для приёма медиа (Default Media Receiver)")

    def ensure_transport(self) -> str:
        if not self.transport_id:
            self.refresh_receiver()
        if not self.transport_id:
            self.launch_default_receiver()
        if not self.transport_id:
            raise DeviceToolError("Chromecast: не удалось получить transportId")
        if self.transport_id not in self.connected:
            self._connect(self.transport_id)
            self.connected.add(self.transport_id)
        return self.transport_id

    def media_status(self, timeout: float = 6.0) -> dict | None:
        transport = self.ensure_transport()
        msg = self._request(transport, "urn:x-cast:com.google.cast.media",
                            {"type": "GET_STATUS"}, "MEDIA_STATUS", timeout=timeout)
        if not msg:
            return None
        js = msg.get("json") or {}
        statuses = js.get("status")
        if isinstance(statuses, list) and statuses:
            return statuses[0] if isinstance(statuses[0], dict) else None
        return None

    def media_command(self, command: str, extra: dict | None = None, timeout: float = 8.0) -> dict | None:
        status = self.media_status(timeout=timeout)
        if not status or status.get("mediaSessionId") is None:
            raise DeviceToolError("Chromecast: сейчас ничего не воспроизводится")
        if command == "QUEUE_UPDATE":
            payload = {"type": "QUEUE_UPDATE", "mediaSessionId": status["mediaSessionId"]}
        else:
            payload = {"type": "MEDIA_PLAYER", "command": command,
                       "mediaSessionId": status["mediaSessionId"]}
        if extra:
            payload.update(extra)
        transport = self.ensure_transport()
        msg = self._request(transport, "urn:x-cast:com.google.cast.media", payload,
                            "MEDIA_STATUS", timeout=timeout)
        if not msg:
            raise DeviceToolError(f"Chromecast не подтвердил команду {command}")
        js = msg.get("json") or {}
        if js.get("type") == "INVALID_REQUEST" or js.get("type") == "INVALID_PLAYER_STATE":
            raise DeviceToolError(f"Chromecast отклонил команду {command}: {js.get('reason') or js.get('type')}")
        sts = js.get("status")
        return sts[0] if isinstance(sts, list) and sts else None


def _cast_status(host: str, port: int, timeout: int) -> dict:
    with _CastSession(host, port, timeout) as cs:
        js = cs.refresh_receiver()
        vol = cs.volume or {}
        apps = cs.apps
        out: dict = {
            "ok": True, "action": "status", "type": "chromecast", "host": cs.host, "port": cs.port,
            "volume": round(float(vol.get("level", 0)) * 100) if vol.get("level") is not None else None,
            "muted": vol.get("muted") if vol else None,
            "app": None, "media": None,
        }
        if apps:
            out["app"] = {"name": apps[0].get("displayName"), "app_id": apps[0].get("appId"),
                          "status": apps[0].get("status")}
        if cs.transport_id:
            try:
                st = cs.media_status(timeout=min(6, max(2, timeout)))
            except DeviceToolError:
                st = None
            if st:
                media = st.get("media") if isinstance(st.get("media"), dict) else {}
                md = media.get("metadata") if isinstance(media.get("metadata"), dict) else {}
                out["media"] = {
                    "state": st.get("playerState"), "session_id": st.get("mediaSessionId"),
                    "current_time": st.get("currentTime"),
                    "duration": media.get("duration"),
                    "content_id": media.get("contentId"),
                    "content_type": media.get("contentType"),
                    "title": md.get("title"), "artist": md.get("artist"),
                    "album": md.get("albumName"),
                }
        return out


def _cast_volume(host: str, port: int, timeout: int, action: str, args: dict) -> dict:
    with _CastSession(host, port, timeout) as cs:
        cs.refresh_receiver()
        cur = round(float((cs.volume or {}).get("level", 0)) * 100)
        muted = bool((cs.volume or {}).get("muted", False))
        if action == "volume_get":
            return {"ok": True, "action": "volume_get", "type": "chromecast",
                    "host": host, "port": port, "volume": cur, "muted": muted}
        if action in ("mute", "unmute"):
            new_muted = action == "mute"
            payload = {"type": "SET_VOLUME", "volume": {"muted": new_muted}}
        else:
            if action in ("volume_set", "volume"):
                val = args.get("volume") if args.get("volume") is not None else args.get("value")
                if val is None:
                    raise DeviceToolError("укажите volume (0–100)")
                new = _as_int(val, 50, 0, 100)
            elif action == "volume_up":
                new = min(100, cur + _as_int(args.get("step") or args.get("value") or 5, 5, 1, 100))
            elif action == "volume_down":
                new = max(0, cur - _as_int(args.get("step") or args.get("value") or 5, 5, 1, 100))
            else:
                raise DeviceToolError(f"неподдерживаемое действие громкости: {action}")
            payload = {"type": "SET_VOLUME", "volume": {"level": round(new / 100.0, 3), "muted": False}}
        msg = cs._request("receiver-0", "urn:x-cast:com.google.cast.receiver", payload,
                          "RECEIVER_STATUS", timeout=max(4, timeout), apply_receiver=True)
        if not msg:
            raise DeviceToolError("Chromecast не подтвердил изменение громкости")
        # Первый RECEIVER_STATUS в ответ на SET_VOLUME часто содержит ещё старое
        # значение, фактическое состояние приходит отдельным обновлением.
        try:
            cs.refresh_receiver(timeout=min(3, max(2, timeout)))
        except DeviceToolError:
            pass
        vol = cs.volume or {}
        return {"ok": True, "action": action if action not in ("volume",) else "volume_set",
                "type": "chromecast", "host": host, "port": port,
                "volume": round(float(vol.get("level", 0)) * 100),
                "muted": bool(vol.get("muted", False))}


def _cast_action(host: str, port: int, timeout: int, action: str, args: dict) -> dict:
    if action in ("volume_get", "volume_set", "volume", "volume_up", "volume_down", "mute", "unmute"):
        return _cast_volume(host, port, timeout, action, args)
    if action in ("cast", "open", "play_url", "media"):
        url = args.get("url") or args.get("uri") or args.get("media")
        if not url:
            raise DeviceToolError("укажите url медиафайла/потока для Chromecast")
        url = str(url).strip()
        if not re.match(r"^https?://", url):
            raise DeviceToolError("Chromecast принимает http/https URL (локальный файл сначала опубликуйте по HTTP)")
        content_type = _clean_text(args.get("mime") or args.get("content_type") or "", 120)
        if not content_type:
            lower = url.split("?", 1)[0].lower()
            if lower.endswith((".mp3",)):
                content_type = "audio/mpeg"
            elif lower.endswith((".jpg", ".jpeg")):
                content_type = "image/jpeg"
            elif lower.endswith((".png",)):
                content_type = "image/png"
            elif lower.endswith((".m3u8",)):
                content_type = "application/x-mpegURL"
            elif lower.endswith((".webm",)):
                content_type = "video/webm"
            else:
                content_type = "video/mp4"
        title = _clean_text(args.get("title") or args.get("name") or "", 200)
        with _CastSession(host, port, timeout) as cs:
            cs.refresh_receiver()
            transport = cs.ensure_transport()
            media = {"contentId": url, "streamType": "BUFFERED", "contentType": content_type}
            if title:
                media["metadata"] = {"type": 0, "metadataType": 0, "title": title}
            payload = {"type": "LOAD", "media": media, "autoplay": True,
                       "currentTime": float(args.get("start_time") or 0)}
            msg = cs._request(transport, "urn:x-cast:com.google.cast.media", payload,
                              "MEDIA_STATUS", timeout=max(8, timeout))
            if not msg:
                raise DeviceToolError("Chromecast не подтвердил загрузку медиа")
            js = msg.get("json") or {}
            if js.get("type") in ("INVALID_REQUEST", "LOAD_FAILED", "LOAD_CANCELLED"):
                raise DeviceToolError(f"Chromecast отклонил воспроизведение: {js.get('reason') or js.get('type')}")
            return {"ok": True, "action": "cast", "type": "chromecast", "host": host, "port": port,
                    "url": url, "title": title or None, "message": "медиа отправлено на Chromecast"}
    cmd_map = {"play": "PLAY", "pause": "PAUSE", "stop": "STOP"}
    if action in cmd_map:
        with _CastSession(host, port, timeout) as cs:
            cs.media_command(cmd_map[action], timeout=max(5, timeout))
            return {"ok": True, "action": action, "type": "chromecast", "host": host, "port": port,
                    "message": f"команда {action} отправлена"}
    if action == "seek":
        secs = args.get("seconds")
        if secs is None:
            t = args.get("time") or args.get("position")
            if t in (None, ""):
                raise DeviceToolError("укажите seconds или time (ЧЧ:ММ:СС)")
            m = re.match(r"^(\d+):(\d{1,2}):(\d{1,2})$", str(t).strip())
            if m:
                secs = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + int(m.group(3))
            else:
                secs = _as_int(t, 0, 0, 86400 * 7)
        secs = max(0.0, float(secs))
        with _CastSession(host, port, timeout) as cs:
            cs.media_command("SEEK", {"currentTime": secs}, timeout=max(5, timeout))
            return {"ok": True, "action": "seek", "type": "chromecast", "host": host, "port": port,
                    "position": secs}
    if action in ("next", "previous"):
        with _CastSession(host, port, timeout) as cs:
            cs.media_command("QUEUE_UPDATE", {"jump": 1 if action == "next" else -1},
                             timeout=max(5, timeout))
            return {"ok": True, "action": action, "type": "chromecast", "host": host, "port": port,
                    "message": f"команда {action} отправлена"}
    if action == "status":
        return _cast_status(host, port, timeout)
    raise DeviceToolError(f"действие {action} не поддерживается для Chromecast")


def _avahi_cast_devices(timeout: int = 4) -> list[dict]:
    if not _which("avahi-browse"):
        return []
    try:
        r = _run(["avahi-browse", "-rtp", "_googlecast._tcp"], timeout=max(2, min(int(timeout), 12)))
    except Exception:
        return []
    out = []
    seen = set()
    for line in (r.stdout or "").splitlines():
        if not line.startswith("=;") or ";IPv4;" not in line:
            continue
        parts = line.split(";")
        if len(parts) < 10:
            continue
        name, host, address, port = parts[3], parts[6], parts[7], parts[8]
        txt = parts[9] if len(parts) > 9 else ""
        try:
            ipaddress.IPv4Address(address)
        except Exception:
            continue
        if (address, port) in seen:
            continue
        seen.add((address, port))
        txt_map = {}
        for m in re.finditer(r'([A-Za-z0-9_]+)=([^"\s]*)', txt):
            txt_map[m.group(1)] = m.group(2)
        friendly = _avahi_unescape(txt_map.get("fn") or name)
        model = _avahi_unescape(txt_map.get("md")) or None
        out.append({
            "type": "chromecast", "name": friendly, "host": address,
            "port": _as_int(port, 8009, 1, 65535),
            "model": model, "id": txt_map.get("id"),
            "service": "_googlecast._tcp", "location": None,
        })
    return out


def _tv_discover(args: dict) -> dict:
    timeout = _as_int(args.get("timeout") or 3, 3, 1, 10)
    mode = str(args.get("protocol") or args.get("mode") or "all").strip().lower()
    devices: list[dict] = []
    errors: list[str] = []
    if mode in ("all", "ssdp", "dlna", "upnp"):
        try:
            ssdp = _ssdp_discover(timeout)
        except Exception as e:
            ssdp = []
            errors.append(f"SSDP: {e}")
        merged: dict[str, dict] = {}
        for s in ssdp:
            desc = None
            try:
                desc = _dlna_fetch_description(s["location"], timeout=max(3, timeout))
            except Exception as e:
                errors.append(f"{s.get('host')}: {e}")
            key = (desc or {}).get("udn") or s["location"]
            if key in merged:
                continue
            if desc:
                dev = {
                    "type": "dlna", "name": desc.get("name") or s.get("host"),
                    "host": desc.get("host") or s.get("host"), "port": _as_int(
                        urllib.parse.urlsplit(desc.get("url", "")).port, 80, 1, 65535),
                    "location": s["location"], "url": desc.get("url"),
                    "services": desc.get("services") or {},
                    "manufacturer": desc.get("manufacturer"), "model": desc.get("model"),
                    "udn": desc.get("udn"), "service": "upnp",
                }
            else:
                url = s["location"]
                dev = {
                    "type": "dlna", "name": s.get("host"), "host": s.get("host"),
                    "port": _as_int(urllib.parse.urlsplit(url).port, 80, 1, 65535),
                    "location": url, "url": url, "service": "upnp",
                    "description_error": True,
                }
            merged[key] = dev
        devices.extend(merged.values())
    if mode in ("all", "avahi", "mdns", "chromecast", "cast"):
        try:
            cast = _avahi_cast_devices(timeout)
        except Exception as e:
            cast = []
            errors.append(f"Avahi: {e}")
        for dev in cast:
            if not any(d["type"] == "chromecast" and d.get("host") == dev.get("host")
                       and d.get("port") == dev.get("port") for d in devices):
                devices.append(dev)
    return {
        "ok": True, "action": "discover", "devices": devices, "count": len(devices),
        "errors": errors[:10] or None,
        "message": "телевизоры и колонки не найдены (проверьте, что устройства в той же сети)" if not devices else None,
    }


def _tv_devices(cfg: dict) -> dict:
    td = cfg.get("tv_devices")
    return td if isinstance(td, dict) else {}


def _tv_public(name: str, dev: dict) -> dict:
    out = {"name": name, "type": dev.get("type"), "host": dev.get("host") or dev.get("ip"),
           "port": dev.get("port"), "url": dev.get("url") or dev.get("location")}
    for k in ("model", "manufacturer", "udn", "remote", "cec_device", "commands", "location"):
        if dev.get(k) not in (None, "", {}):
            out[k] = dev[k]
    return {k: v for k, v in out.items() if v is not None}


def _tv_save(cfg: dict, args: dict) -> dict:
    raw_name = args.get("name") or args.get("alias") or args.get("id") or args.get("device")
    name = _valid_alias(raw_name, "имя устройства")
    devices = _tv_devices(cfg)
    existing = None
    for k, v in devices.items():
        if str(k).lower() == name.lower():
            name = k
            existing = dict(v) if isinstance(v, dict) else None
            break
    typ = str(args.get("type") or args.get("kind") or (existing or {}).get("type") or "").strip().lower()
    aliases = {"cast": "chromecast", "googlecast": "chromecast", "google_cast": "chromecast",
               "upnp": "dlna", "ir": "ir", "infrared": "ir", "cec": "cec", "hdmi_cec": "cec",
               "hdmi-cec": "cec"}
    typ = aliases.get(typ, typ)
    if typ == "shell" or typ not in _TV_TYPES:
        raise DeviceToolError("укажите type=dlna, chromecast, ir или cec")
    if existing and existing.get("type") != typ:
        existing = None  # при смене типа убираем устаревшие поля DLNA/Chromecast
    dev = dict(existing or {})
    dev["type"] = typ
    if typ == "dlna":
        loc = args.get("url") or args.get("location") or args.get("control_url") or dev.get("url") or dev.get("location")
        if not loc:
            host = args.get("host") or args.get("ip")
            if host:
                found = _tv_discover({"timeout": 3, "protocol": "ssdp"})
                host_s = _clean_host(host)
                match = [d for d in found.get("devices", []) if d.get("host") == host_s]
                if match:
                    loc = match[0].get("location") or match[0].get("url")
            if not loc:
                raise DeviceToolError("для DLNA укажите url/location — адрес XML-описания устройства (его вернёт tv action=discover)")
        loc = _valid_url(loc)
        try:
            info = _dlna_fetch_description(loc, timeout=6)
        except DeviceToolError as e:
            raise DeviceToolError(f"не удалось прочитать DLNA-описание {loc}: {e}")
        dev.update({
            "url": info["url"], "location": info.get("location") or info["url"],
            "host": info.get("host"), "name": info.get("friendly_name") or name,
            "services": info.get("services") or {},
            "av_transport": info.get("av_transport"),
            "rendering_control": info.get("rendering_control"),
            "model": info.get("model"), "manufacturer": info.get("manufacturer"),
            "udn": info.get("udn"),
        })
    elif typ == "chromecast":
        host = args.get("host") or args.get("ip") or dev.get("host")
        if not host and args.get("url"):
            host = urllib.parse.urlsplit(_valid_url(args.get("url"))).hostname
        if not host:
            raise DeviceToolError("для Chromecast укажите host/ip (порт по умолчанию 8009)")
        dev["host"] = _clean_host(host, "хост Chromecast")
        dev["port"] = _as_int(args.get("port") or dev.get("port") or 8009, 8009, 1, 65535)
    elif typ == "ir":
        remote = args.get("remote") or dev.get("remote")
        if not remote:
            raise DeviceToolError("для ИК-устройства укажите remote (имя пульта для irsend)")
        remote = _clean_text(remote, 128)
        if not re.match(r"^[A-Za-z0-9_.:+-]+$", remote):
            raise DeviceToolError(f"некорректное имя ИК-пульта: {remote!r}")
        dev["remote"] = remote
        if isinstance(args.get("commands"), dict):
            cmds = {}
            for k, v in args["commands"].items():
                if re.match(r"^[A-Za-z0-9_.+-]+$", str(k)) and re.match(r"^[A-Za-z0-9_.+-]+$", str(v)):
                    cmds[str(k)] = str(v)
            dev["commands"] = cmds
    elif typ == "cec":
        dev["cec_device"] = _as_int(args.get("cec_device") or args.get("device_id") or dev.get("cec_device") or 0, 0, 0, 15)
    devices[name] = dev
    cfg["tv_devices"] = devices
    return {"ok": True, "action": "save", "device": _tv_public(name, dev),
            "path": _config_path(), "message": "устройство сохранено"}


def _tv_resolve(cfg: dict, args: dict) -> tuple[str | None, dict]:
    raw = args.get("device") or args.get("target") or args.get("name") or args.get("id")
    devices = _tv_devices(cfg)
    typ_arg = str(args.get("type") or args.get("kind") or "").strip().lower()
    typ_arg = {"cast": "chromecast", "upnp": "dlna", "googlecast": "chromecast", "hdmi_cec": "cec"}.get(typ_arg, typ_arg)
    if raw not in (None, ""):
        rs = str(raw).strip()
        if rs in devices and isinstance(devices[rs], dict):
            return rs, dict(devices[rs])
        for k, v in devices.items():
            if str(k).lower() == rs.lower() and isinstance(v, dict):
                return k, dict(v)
        if typ_arg in _TV_TYPES:
            dev = {"type": typ_arg}
            if typ_arg == "chromecast":
                dev["host"] = _clean_host(rs, "хост Chromecast")
                dev["port"] = _as_int(args.get("port") or 8009, 8009, 1, 65535)
                return None, dev
            if typ_arg == "dlna":
                dev["url"] = _valid_url(rs)
                return None, dev
            if typ_arg == "ir":
                dev["remote"] = _clean_text(args.get("remote") or rs, 128)
                return None, dev
            if typ_arg == "cec":
                dev["cec_device"] = _as_int(args.get("cec_device") or 0, 0, 0, 15)
                return None, dev
        names = ", ".join(devices.keys())
        raise DeviceToolError(
            f"устройство «{rs}» не найдено в сохранённых"
            + (f" ({names})" if names else " — сначала выполните tv action=discover и action=save")
        )
    if typ_arg in _TV_TYPES and (args.get("host") or args.get("ip") or args.get("url") or args.get("remote")):
        dev = {"type": typ_arg}
        if typ_arg == "chromecast":
            dev["host"] = _clean_host(args.get("host") or args.get("ip"), "хост Chromecast")
            dev["port"] = _as_int(args.get("port") or 8009, 8009, 1, 65535)
        elif typ_arg == "dlna":
            dev["url"] = _valid_url(args.get("url") or args.get("location"))
        elif typ_arg == "ir":
            dev["remote"] = _clean_text(args.get("remote"), 128)
        elif typ_arg == "cec":
            dev["cec_device"] = _as_int(args.get("cec_device") or 0, 0, 0, 15)
        return None, dev
    if len(devices) == 1:
        k, v = next(iter(devices.items()))
        if isinstance(v, dict):
            return k, dict(v)
    if not devices:
        raise DeviceToolError(
            "нет сохранённых устройств: найдите ТВ командой tv action=discover, затем сохраните "
            "tv action=save name=... type=chromecast|dlna|ir|cec ..."
        )
    raise DeviceToolError("укажите device (одно из сохранённых: " + ", ".join(devices.keys()) + ")")


def _ir_list(remote: str | None = None) -> dict:
    if not _which("irsend"):
        raise DeviceToolError("irsend не найден (установите lirc / irsend)")
    cmd = ["irsend", "LIST", remote or "", ""]
    r = _run(cmd, timeout=10)
    if r.returncode != 0:
        raise DeviceToolError("irsend LIST: " + _trim((r.stderr or r.stdout or "").strip() or "ошибка", 400))
    lines = [line.strip() for line in (r.stdout or "").splitlines() if line.strip()]
    items = []
    for line in lines:
        m = re.match(r"^irsend:\s*(.+)$", line)
        items.append(m.group(1) if m else line)
    return {"ok": True, "action": "ir_list", "remote": remote, "items": items, "count": len(items)}


def _ir_send(remote: str, command: str) -> dict:
    if not _which("irsend"):
        raise DeviceToolError("irsend не найден (установите lirc / irsend)")
    remote = _clean_text(remote, 128)
    command = _clean_text(command, 128)
    if not remote or not command:
        raise DeviceToolError("укажите remote и command для ИК-пульта")
    if not re.match(r"^[A-Za-z0-9_.:+-]+$", remote) or not re.match(r"^[A-Za-z0-9_.+-]+$", command):
        raise DeviceToolError("некорректное имя ИК-пульта или команды")
    r = _run(["irsend", "SEND_ONCE", remote, command], timeout=10)
    out = _trim((r.stdout or "") + ("\n" + r.stderr if r.stderr else ""), 1000).strip()
    if r.returncode != 0:
        raise DeviceToolError(f"irsend не смог отправить {remote}/{command}: {out or 'ошибка'}")
    return {"ok": True, "action": "ir_send", "remote": remote, "command": command,
            "output": out or None, "message": "ИК-команда отправлена"}


_CEC_COMMANDS = {
    "power_on": "on {dev}", "power_off": "standby {dev}", "play": "play",
    "pause": "pause", "stop": "stop", "next": "next", "previous": "previous",
    "volume_up": "volup", "volume_down": "voldown", "mute": "mute", "unmute": "mute",
    "record": "record", "rewind": "rewind", "fast_forward": "ff", "forward": "ff",
    "back": "back", "select": "select", "up": "up", "down": "down", "left": "left",
    "right": "right", "root_menu": "root", "setup_menu": "setup",
}


def _cec_run(command: str, device: int = 0, timeout: int = 10) -> dict:
    if not _which("cec-client"):
        raise DeviceToolError("cec-client не найден (установите cec-utils)")
    device = _as_int(device, 0, 0, 15)
    cmd = command.strip()
    if not cmd:
        raise DeviceToolError("не указана команда HDMI-CEC")
    if any(c in cmd for c in "\r\n\x00"):
        raise DeviceToolError("некорректная команда HDMI-CEC")
    if "{dev}" in cmd:
        cmd = cmd.format(dev=device)
    r = _run(["cec-client", "-s", "-d", "1"], timeout=timeout, input_text=cmd + "\n")
    out = _trim(((r.stdout or "") + ("\n" + r.stderr if r.stderr else "")).strip(), 1500)
    low = out.lower()
    if r.returncode != 0 or any(x in low for x in ("not supported", "failed", "no device", "error")):
        raise DeviceToolError(f"HDMI-CEC не выполнил «{cmd}»: {out or 'нет ответа'}")
    return {"ok": True, "action": "cec_send", "command": cmd, "device_id": device,
            "output": out or None, "message": "команда HDMI-CEC отправлена"}


def _tv_ir_action(dev: dict, action: str, args: dict) -> dict:
    remote = dev.get("remote")
    if not remote:
        raise DeviceToolError("для ИК-устройства не указан remote")
    if action == "ir_list":
        return _ir_list(remote)
    cmds = dev.get("commands") if isinstance(dev.get("commands"), dict) else {}
    button = args.get("button") or args.get("command") or args.get("key") or cmds.get(action) or action
    if action in ("volume_set", "volume", "seek"):
        raise DeviceToolError("ИК-пульт не поддерживает абсолютные значения — используйте key с именем кнопки или volume_up/volume_down")
    return _ir_send(remote, str(button))


def _tv_cec_action(dev: dict, action: str, args: dict) -> dict:
    dev_id = _as_int(dev.get("cec_device") if dev.get("cec_device") is not None else 0, 0, 0, 15)
    if action == "cec_send":
        return _cec_run(str(args.get("command") or args.get("key") or "on {dev}"), dev_id)
    if action in ("volume_set", "volume"):
        raise DeviceToolError("HDMI-CEC не поддерживает установку громкости в процентах — используйте volume_up/volume_down")
    cmd = args.get("command") or args.get("key") or _CEC_COMMANDS.get(action)
    if not cmd:
        raise DeviceToolError(f"действие {action} не поддерживается для HDMI-CEC")
    return _cec_run(str(cmd), dev_id)


def _tool_tv(args: dict) -> dict:
    raw_action = str(args.get("action") or "discover").strip().lower()
    aliases = {
        "discover": "discover", "scan": "discover", "find": "discover", "search": "discover",
        "найти": "discover", "поиск": "discover",
        "devices": "devices", "list": "devices", "list_devices": "devices", "устройства": "devices",
        "save": "save", "add": "save", "configure": "save", "сохранить": "save",
        "remove": "remove", "delete": "remove", "forget": "remove", "удалить": "remove",
        "status": "status", "info": "status", "state": "status", "статус": "status",
        "play": "play", "pause": "pause", "stop": "stop", "next": "next", "previous": "previous",
        "seek": "seek", "cast": "cast", "open": "cast", "play_url": "cast", "media": "cast",
        "volume_get": "volume_get", "volume": "volume_set", "volume_set": "volume_set",
        "volume_up": "volume_up", "volume_down": "volume_down", "mute": "mute", "unmute": "unmute",
        "key": "key", "button": "key", "press": "key", "команда": "key",
        "ir_list": "ir_list", "ir_send": "ir_send", "cec_send": "cec_send",
        "power_on": "power_on", "power_off": "power_off",
    }
    action = aliases.get(raw_action, raw_action)
    with _CONFIG_LOCK:
        cfg = _load_config()
    if action == "discover":
        return _tv_discover(args)
    if action == "devices":
        devices = _tv_devices(cfg)
        items = [_tv_public(k, v) for k, v in devices.items() if isinstance(v, dict)]
        return {"ok": True, "action": "devices", "devices": items, "count": len(items),
                "message": "сохранённых устройств нет" if not items else None}
    if action == "save":
        with _CONFIG_LOCK:
            cfg = _load_config()
            res = _tv_save(cfg, args)
            _save_config(cfg)
            return res
    if action == "remove":
        raw = args.get("device") or args.get("name") or args.get("id") or args.get("target")
        if not raw:
            raise DeviceToolError("укажите имя устройства для удаления")
        with _CONFIG_LOCK:
            cfg = _load_config()
            devices = _tv_devices(cfg)
            key = None
            if str(raw) in devices:
                key = str(raw)
            else:
                for k in devices:
                    if str(k).lower() == str(raw).lower():
                        key = k
                        break
            if not key:
                raise DeviceToolError(f"сохранённое устройство не найдено: {raw}")
            devices.pop(key, None)
            if devices:
                cfg["tv_devices"] = devices
            else:
                cfg.pop("tv_devices", None)
            _save_config(cfg)
        return {"ok": True, "action": "remove", "device": key, "message": "устройство удалено"}
    # глобальные ИК/CEC действия без сохранённого устройства
    if action == "ir_list":
        return _ir_list(args.get("remote") or None)
    if action == "ir_send" and not (args.get("device") or args.get("target") or args.get("name")):
        if not (args.get("remote") and (args.get("command") or args.get("key") or args.get("button"))):
            raise DeviceToolError("для ir_send укажите remote и command")
        return _ir_send(str(args.get("remote")), str(args.get("command") or args.get("key") or args.get("button")))
    if action == "cec_send" and not (args.get("device") or args.get("target") or args.get("name")):
        cmd = args.get("command") or args.get("key")
        if not cmd:
            raise DeviceToolError("для cec_send укажите command (например 'on 0', 'standby 0', 'volup') или key")
        return _cec_run(str(cmd), _as_int(args.get("cec_device") or args.get("device_id") or 0, 0, 0, 15))

    name, dev = _tv_resolve(cfg, args)
    typ = dev.get("type")
    timeout = _as_int(args.get("timeout") or 8, 8, 2, 60)
    if action == "status" or action == "info":
        if typ == "chromecast":
            res = _cast_status(dev["host"], dev.get("port") or 8009, timeout)
        elif typ == "dlna":
            res = _dlna_status(dev)
        elif typ == "cec":
            res = {"ok": True, "action": "status", "type": "cec",
                   "device_id": _as_int(dev.get("cec_device") or 0, 0, 0, 15),
                   "message": "HDMI-CEC доступен через cec-client; состояние зависит от ТВ"}
        elif typ == "ir":
            res = {"ok": True, "action": "status", "type": "ir", "remote": dev.get("remote"),
                   "message": "ИК-пульт готов (состояние устройства не читается)"}
        else:
            raise DeviceToolError(f"неизвестный тип устройства: {typ}")
        if name:
            res["device"] = name
        return res
    if action in ("ir_list",):
        return _ir_list(dev.get("remote") if typ == "ir" else args.get("remote"))
    if action in ("ir_send", "cec_send"):
        if typ == "ir":
            return _ir_send(str(dev.get("remote") or args.get("remote") or ""),
                            str(args.get("command") or args.get("key") or args.get("button") or ""))
        if typ == "cec":
            return _cec_run(str(args.get("command") or args.get("key") or "on {dev}"),
                            _as_int(dev.get("cec_device") if dev.get("cec_device") is not None else 0, 0, 0, 15))
        raise DeviceToolError(f"действие {action} не подходит для типа {typ}")
    if action == "key":
        key = str(args.get("key") or args.get("button") or args.get("command") or "").strip()
        if not key:
            raise DeviceToolError("укажите key (например power, volume_up, play, home)")
        if typ == "ir":
            res = _tv_ir_action(dev, "key", args)
        elif typ == "cec":
            if key.lower() in _CEC_COMMANDS:
                res = _tv_cec_action(dev, key.lower(), {})
            else:
                res = _tv_cec_action(dev, "key", {"command": key})
        elif typ == "chromecast":
            low = key.lower()
            mapped = {"play": "play", "pause": "pause", "stop": "stop", "play_pause": "play",
                      "volume_up": "volume_up", "volume_down": "volume_down",
                      "mute": "mute", "unmute": "unmute", "status": "status"}.get(low)
            if not mapped:
                raise DeviceToolError(f"клавиша {key} не поддерживается Chromecast")
            res = _cast_action(dev["host"], dev.get("port") or 8009, timeout, mapped, args)
        else:
            mapped = {"play": "play", "pause": "pause", "stop": "stop",
                      "volume_up": "volume_up", "volume_down": "volume_down",
                      "mute": "mute", "unmute": "unmute"}.get(key.lower())
            if not mapped:
                raise DeviceToolError(f"клавиша {key} не поддерживается DLNA")
            res = _dlna_action(dev, mapped, args)
        if name:
            res.setdefault("device", name)
        return res
    if action in ("power_on", "power_off") and typ not in ("ir", "cec"):
        raise DeviceToolError(f"включение/выключение не поддерживается по {typ} — настройте ИК-пульт или HDMI-CEC")
    if action == "volume" or action == "volume_set":
        action = "volume_set"
    if typ == "dlna":
        res = _dlna_action(dev, action, args)
    elif typ == "chromecast":
        res = _cast_action(dev["host"], dev.get("port") or 8009, timeout, action, args)
    elif typ == "ir":
        res = _tv_ir_action(dev, action, args)
    elif typ == "cec":
        res = _tv_cec_action(dev, action, args)
    else:
        raise DeviceToolError(f"неизвестный тип устройства: {typ}")
    if name:
        res.setdefault("device", name)
    return res


# ------------------------------------------------------------------ 29. Bluetooth
def _bt_require() -> str:
    exe = _which("bluetoothctl")
    if not exe:
        raise DeviceToolError("bluetoothctl не найден (установите bluez)")
    return exe


def _bt_run(command: str, timeout: int = 15, env: dict | None = None):
    exe = _bt_require()
    try:
        return _run([exe] + shlex.split(command), timeout=timeout, env=env)
    except SystemToolError as e:
        raise DeviceToolError(str(e))


def _bt_bool(val) -> bool:
    return str(val or "").strip().lower() in ("yes", "true", "1", "on")


def _bt_show() -> dict:
    r = _bt_run("show", timeout=8)
    out = r.stdout or ""
    info: dict = {"controller": None, "name": None, "alias": None, "powered": False,
                  "discoverable": False, "pairable": False, "discovering": False,
                  "raw": _trim(out + ("\n" + r.stderr if r.stderr else ""), 2000)}
    m = re.search(r"Controller\s+([0-9A-Fa-f:]{17})", out)
    if m:
        info["controller"] = m.group(1).upper()
    for line in out.splitlines():
        if ":" not in line:
            continue
        k, v = line.split(":", 1)
        k = k.strip().lower()
        v = v.strip()
        if k == "name":
            info["name"] = v
        elif k == "alias":
            info["alias"] = v
        elif k in ("powered", "discoverable", "pairable", "discovering"):
            info[k] = _bt_bool(v)
    if not info["controller"] and r.returncode != 0:
        msg = _trim((r.stderr or out or "").strip(), 500)
        raise DeviceToolError(f"не удалось получить состояние Bluetooth: {msg or 'bluetoothctl show'}") 
    return info


def _bt_parse_devices(text: str) -> list[dict]:
    out: list[dict] = []
    seen = set()
    for line in (text or "").splitlines():
        line = line.strip()
        m = re.search(r"(?:\[NEW\]\s+|\[CHG\]\s+)?Device\s+([0-9A-Fa-f:]{17})\s*(.*)$", line)
        if not m:
            continue
        mac = m.group(1).upper()
        name = re.sub(r"\s+\([^)]*\)\s*$", "", m.group(2)).strip()
        if mac in seen:
            if name and not next(x for x in out if x["mac"] == mac).get("name"):
                next(x for x in out if x["mac"] == mac)["name"] = name
            continue
        seen.add(mac)
        out.append({"mac": mac, "name": name or None})
    return out


def _bt_connected_macs() -> set[str]:
    try:
        r = _bt_run("devices Connected", timeout=8)
    except DeviceToolError:
        return set()
    return {d["mac"] for d in _bt_parse_devices(r.stdout or "")}


def _bt_info(mac: str) -> dict:
    r = _bt_run("info " + mac, timeout=10)
    out = r.stdout or ""
    if r.returncode != 0 or not out.strip():
        msg = _trim((r.stderr or out or "устройство не найдено").strip(), 400)
        raise DeviceToolError(f"Bluetooth-устройство {mac} не найдено: {msg}")
    info: dict = {"mac": mac}
    uuids = []
    for line in out.splitlines():
        if ":" not in line:
            continue
        k, v = line.split(":", 1)
        k = k.strip().lower()
        v = v.strip()
        if k == "uuid":
            uuids.append(v)
            continue
        if k in ("connected", "paired", "bonded", "trusted", "blocked", "legacypairing"):
            if k == "legacypairing":
                info["legacy_pairing"] = _bt_bool(v)
            else:
                info[k] = _bt_bool(v)
        elif k in ("name", "alias", "class", "icon", "modalias", "rssi"):
            info[k] = v
        elif k == "battery percentage":
            m = re.search(r"\((\d+)%?\)", v)
            if m:
                info["battery"] = int(m.group(1))
            else:
                m = re.search(r"(\d+)", v)
                if m:
                    info["battery"] = int(m.group(1))
        elif k == "battery":
            m = re.search(r"(\d+)", v)
            if m:
                info["battery"] = int(m.group(1))
    if uuids:
        info["uuids"] = uuids
    info["name"] = info.get("name") or info.get("alias")
    return info


def _bt_target(args: dict, cfg: dict | None = None) -> dict:
    raw = args.get("device") or args.get("mac") or args.get("address") or args.get("name") or args.get("target") or args.get("id")
    if raw in (None, ""):
        raise DeviceToolError("укажите Bluetooth-устройство: MAC-адрес или имя (device/name)")
    s = str(raw).strip()
    aliases = (cfg or {}).get("bluetooth_aliases") if isinstance((cfg or {}).get("bluetooth_aliases"), dict) else {}
    for k, v in aliases.items():
        if str(k).lower() == s.lower():
            return {"mac": _normalize_mac(v), "name": str(k), "alias": str(k)}
    if _is_mac(s):
        mac = _normalize_mac(s)
        name = None
        try:
            info = _bt_info(mac)
            name = info.get("name")
        except DeviceToolError:
            pass
        return {"mac": mac, "name": name}
    _bt_require()
    r = _bt_run("devices", timeout=8)
    known = _bt_parse_devices(r.stdout or "")
    exact = [d for d in known if (d.get("name") or "").lower() == s.lower()]
    if len(exact) == 1:
        return {"mac": exact[0]["mac"], "name": exact[0]["name"]}
    sub = [d for d in known if s.lower() in (d.get("name") or "").lower()]
    if len(sub) == 1:
        return {"mac": sub[0]["mac"], "name": sub[0]["name"]}
    if len(sub) > 1:
        raise DeviceToolError("найдено несколько Bluetooth-устройств: " +
                              ", ".join(f"{d.get('name')} ({d['mac']})" for d in sub[:6]) +
                              " — уточните MAC или имя")
    raise DeviceToolError(f"Bluetooth-устройство «{s}» не найдено среди известных — выполните scan или укажите MAC")


def _bt_power(on: bool) -> dict:
    target = "on" if on else "off"
    r = _bt_run("power " + target, timeout=10)
    out = _trim((r.stdout or "") + ("\n" + r.stderr if r.stderr else ""), 800)
    if r.returncode != 0 or "failed" in out.lower():
        raise DeviceToolError(f"не удалось переключить Bluetooth: {out or 'ошибка'}")
    show = _bt_show()
    return {"ok": True, "action": "power_on" if on else "power_off",
            "powered": show.get("powered"), "controller": show.get("controller"),
            "message": "Bluetooth включён" if on else "Bluetooth выключен"}


def _bt_scan(args: dict) -> dict:
    _bt_require()
    show = _bt_show()
    if not show.get("powered"):
        raise DeviceToolError("Bluetooth выключен — сначала включите: bluetooth action=power_on")
    secs = _as_int(args.get("timeout") or 8, 8, 2, 30)
    out = ""
    try:
        r = _bt_run(f"--timeout {secs} scan on", timeout=secs + 8)
        out = (r.stdout or "") + ("\n" + r.stderr if r.stderr else "")
        if r.returncode != 0 and "timeout" in (r.stderr or "").lower() and "invalid" in (r.stderr or "").lower():
            r = None
        elif r.returncode != 0 and not re.search(r"Device\s+[0-9A-Fa-f:]{17}", out):
            raise DeviceToolError("сканирование Bluetooth не удалось: " + _trim((r.stderr or out).strip(), 400))
    except Exception:
        r = None
    if r is None:
        exe = _bt_require()
        proc = subprocess.Popen([exe], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True, errors="replace", env=_cmd_env())
        try:
            out, _ = proc.communicate(input="scan on\n", timeout=secs)
        except subprocess.TimeoutExpired:
            proc.kill()
            out, _ = proc.communicate()
        out = out or ""
    found = _bt_parse_devices(out)
    try:
        known = _bt_parse_devices(_bt_run("devices", timeout=8).stdout or "")
    except DeviceToolError:
        known = []
    seen = {d["mac"] for d in found}
    for d in known:
        if d["mac"] not in seen:
            found.append(d)
    connected = _bt_connected_macs()
    for d in found:
        d["connected"] = d["mac"] in connected
    return {"ok": True, "action": "scan", "devices": found, "count": len(found),
            "message": "новых устройств не найдено" if not found else None}


def _bt_devices(args: dict) -> dict:
    _bt_require()
    _bt_show()
    r = _bt_run("devices", timeout=10)
    devices = _bt_parse_devices(r.stdout or "")
    connected = _bt_connected_macs()
    limit = _as_int(args.get("limit") or 50, 50, 1, 200)
    query = str(args.get("query") or args.get("name") or "").strip().lower()
    if query:
        devices = [d for d in devices if query in (d.get("name") or "").lower() or query in d["mac"].lower()]
    total = len(devices)
    items = []
    for d in devices[:limit]:
        d = dict(d)
        d["connected"] = d["mac"] in connected
        try:
            info = _bt_info(d["mac"])
            d["paired"] = info.get("paired")
            d["trusted"] = info.get("trusted")
            d["battery"] = info.get("battery")
            d["icon"] = info.get("icon")
            if info.get("alias"):
                d["alias"] = info.get("alias")
        except DeviceToolError:
            pass
        items.append(d)
    return {"ok": True, "action": "devices", "devices": items, "count": len(items),
            "total": total, "truncated": total > limit,
            "message": "известных Bluetooth-устройств нет" if not items else None}


def _bt_pair_or_connect(dev: dict, action: str, args: dict) -> dict:
    mac = dev["mac"]
    timeout = _as_int(args.get("timeout") or 25, 25, 5, 90)
    _bt_show()  # проверка наличия контроллера
    if action == "pair":
        r = _bt_run(f"--agent NoInputNoOutput pair {mac}", timeout=timeout)
        out = (r.stdout or "") + ("\n" + r.stderr if r.stderr else "")
        if r.returncode != 0 or "failed" in out.lower() or "not available" in out.lower():
            r2 = _bt_run(f"pair {mac}", timeout=timeout)
            out += "\n" + (r2.stdout or "") + ("\n" + r2.stderr if r2.stderr else "")
            r = r2
        low = out.lower()
        if "failed" in low and "alreadyexists" not in low and "already paired" not in low:
            raise DeviceToolError("не удалось сопрячь: " + _trim(out.strip(), 600))
        try:
            info = _bt_info(mac)
        except DeviceToolError:
            info = {}
        if not info.get("paired") and "pairing successful" not in low and "alreadyexists" not in low and "already paired" not in low:
            raise DeviceToolError("сопряжение не подтверждено: " + _trim(out.strip(), 600))
        res = {"ok": True, "action": "pair", "device": dev.get("name"), "mac": mac,
               "paired": True, "trusted": info.get("trusted"), "output": _trim(out.strip(), 1000)}
        if _truthy(args.get("connect"), False) or _truthy(args.get("and_connect"), False):
            res["connect"] = _bt_pair_or_connect(dev, "connect", args)
        return res
    # connect / disconnect
    if action == "connect":
        before = _bt_info(mac)
        if before.get("connected"):
            return {"ok": True, "action": "connect", "device": before.get("name") or dev.get("name"),
                    "mac": mac, "connected": True, "already_connected": True}
        if before.get("paired") is False and not _truthy(args.get("force"), False):
            raise DeviceToolError("устройство не сопряжено — сначала выполните pair")
        r = _bt_run(f"connect {mac}", timeout=timeout)
        out = (r.stdout or "") + ("\n" + r.stderr if r.stderr else "")
        try:
            after = _bt_info(mac)
        except DeviceToolError:
            after = {}
        if not after.get("connected"):
            if r.returncode != 0 or "failed" in out.lower() or "not available" in out.lower():
                raise DeviceToolError("не удалось подключиться: " + _trim(out.strip(), 600))
            # некоторые контроллеры отвечают успехом без немедленного Connected
            if "connection successful" not in out.lower():
                raise DeviceToolError("подключение не подтверждено: " + _trim(out.strip(), 600))
        return {"ok": True, "action": "connect", "device": after.get("name") or dev.get("name"),
                "mac": mac, "connected": True, "battery": after.get("battery"),
                "icon": after.get("icon"), "output": _trim(out.strip(), 1000)}
    if action == "disconnect":
        try:
            before = _bt_info(mac)
        except DeviceToolError:
            before = {}
        if before and before.get("connected") is False:
            return {"ok": True, "action": "disconnect", "device": before.get("name") or dev.get("name"),
                    "mac": mac, "connected": False, "already_disconnected": True}
        r = _bt_run(f"disconnect {mac}", timeout=timeout)
        out = (r.stdout or "") + ("\n" + r.stderr if r.stderr else "")
        try:
            after = _bt_info(mac)
        except DeviceToolError:
            after = {}
        if after.get("connected"):
            raise DeviceToolError("устройство всё ещё подключено: " + _trim(out.strip(), 500))
        return {"ok": True, "action": "disconnect", "device": after.get("name") or before.get("name") or dev.get("name"),
                "mac": mac, "connected": False, "output": _trim(out.strip(), 1000)}
    raise DeviceToolError(f"неподдерживаемое действие: {action}")


def _bt_send(args: dict) -> dict:
    dev = _bt_target(args)
    mac = dev["mac"]
    raw_path = args.get("file") or args.get("path") or args.get("local")
    if not raw_path:
        raise DeviceToolError("не указан файл для отправки (file/path)")
    path = _resolve_path(str(raw_path))
    if not os.path.isfile(path):
        raise DeviceToolError(f"файл не найден: {path}")
    timeout = _as_int(args.get("timeout") or 90, 90, 10, 600)
    size = os.path.getsize(path)
    if _which("bluetooth-sendto"):
        r = _run(["bluetooth-sendto", f"--device={mac}", path], timeout=timeout)
        out = _trim(((r.stdout or "") + ("\n" + r.stderr if r.stderr else "")).strip(), 1500)
        if r.returncode == 0:
            return {"ok": True, "action": "send", "backend": "bluetooth-sendto", "device": dev.get("name"),
                    "mac": mac, "file": path, "bytes": size, "output": out or None}
        raise DeviceToolError("bluetooth-sendto не смог отправить файл: " + (out or f"код {r.returncode}"))
    if _which("obexftp"):
        r = _run(["obexftp", "-b", mac, "-p", path], timeout=timeout)
        out = _trim(((r.stdout or "") + ("\n" + r.stderr if r.stderr else "")).strip(), 1500)
        if r.returncode != 0:
            raise DeviceToolError("obexftp не смог отправить файл: " + (out or f"код {r.returncode}"))
        return {"ok": True, "action": "send", "backend": "obexftp", "device": dev.get("name"),
                "mac": mac, "file": path, "bytes": size, "output": out or None}
    if _which("obexctl"):
        cmd = f"connect {mac}\nsend {path}\ndisconnect\nquit\n"
        proc = subprocess.Popen([_which("obexctl")], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True, errors="replace", env=_cmd_env())
        try:
            out, _ = proc.communicate(input=cmd, timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            out, _ = proc.communicate()
            raise DeviceToolError("obexctl не завершил отправку за отведённое время")
        out = _trim((out or "").strip(), 1800)
        low = out.lower()
        if any(x in low for x in ("failed", "not available", "no such file", "error")) or (
                "transfer" not in low and "complete" not in low and "success" not in low and proc.returncode != 0):
            raise DeviceToolError("obexctl не смог отправить файл: " + (out or "нет ответа"))
        return {"ok": True, "action": "send", "backend": "obexctl", "device": dev.get("name"),
                "mac": mac, "file": path, "bytes": size, "output": out}
    raise DeviceToolError(
        "для отправки файлов по Bluetooth нужна утилита bluetooth-sendto (пакет bluez-tools), "
        "obexftp или obexctl"
    )


def _bt_receive(args: dict) -> dict:
    root = _resolve_path(args.get("path") or args.get("dir") or "bluetooth",
                         default_dir=_workspace_dir())
    os.makedirs(root, exist_ok=True)
    obexd = _which("obexd")
    obexctl = _which("obexctl")
    if not obexd:
        raise DeviceToolError(
            "для приёма файлов по Bluetooth нужен obexd (пакет bluez-obex); сейчас он не установлен. "
            "Можно принимать файлы через transfer (KDE Connect/ADB/SMB/SCP) или установить bluez-obex"
        )
    started = False
    running = False
    try:
        if _which("busctl"):
            br = _run(["busctl", "--user", "list"], timeout=5)
            running = "org.bluez.obex" in (br.stdout or "")
    except Exception:
        running = False
    if not running:
        try:
            subprocess.Popen([obexd, "-r", root], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, start_new_session=True, env=_cmd_env())
            time.sleep(0.6)
            if _which("busctl"):
                br = _run(["busctl", "--user", "list"], timeout=5)
                running = "org.bluez.obex" in (br.stdout or "")
            else:
                running = True
            started = running
        except Exception as e:
            raise DeviceToolError(f"не удалось запустить obexd: {e}")
    if not running:
        raise DeviceToolError(
            "obexd не запустился (нет сеансовой D-Bus?); запустите 'obexd -r " + root + "' в сеансе пользователя"
        )
    return {"ok": True, "action": "receive", "enabled": True, "directory": root,
            "started": started, "obexctl": bool(obexctl),
            "message": "приём файлов по Bluetooth готов: отправьте файл с телефона на этот компьютер; "
                       f"файлы появятся в {root}"}


def _bt_alias_save(cfg: dict, args: dict) -> dict:
    raw_name = args.get("name") or args.get("alias")
    name = _valid_alias(raw_name, "имя Bluetooth-устройства")
    raw_mac = args.get("mac") or args.get("address") or args.get("device")
    mac = _normalize_mac(raw_mac)
    aliases = cfg.get("bluetooth_aliases") if isinstance(cfg.get("bluetooth_aliases"), dict) else {}
    aliases[name] = mac
    cfg["bluetooth_aliases"] = aliases
    return {"ok": True, "action": "save_alias", "name": name, "mac": mac,
            "message": "псевдоним Bluetooth-устройства сохранён"}


def _bt_alias_remove(cfg: dict, args: dict) -> dict:
    raw = args.get("name") or args.get("alias") or args.get("device")
    if not raw:
        raise DeviceToolError("укажите имя псевдонима")
    aliases = cfg.get("bluetooth_aliases") if isinstance(cfg.get("bluetooth_aliases"), dict) else {}
    key = None
    for k in aliases:
        if str(k).lower() == str(raw).lower():
            key = k
            break
    if not key:
        raise DeviceToolError(f"псевдоним не найден: {raw}")
    aliases.pop(key, None)
    if aliases:
        cfg["bluetooth_aliases"] = aliases
    else:
        cfg.pop("bluetooth_aliases", None)
    return {"ok": True, "action": "remove_alias", "name": key, "message": "псевдоним удалён"}


def _tool_bluetooth(args: dict) -> dict:
    raw_action = str(args.get("action") or "status").strip().lower()
    aliases = {
        "status": "status", "info": "info", "show": "status", "статус": "status",
        "devices": "devices", "list": "devices", "list_devices": "devices", "устройства": "devices",
        "scan": "scan", "discover": "scan", "search": "scan", "поиск": "scan", "сканировать": "scan",
        "device_info": "info", "get": "info", "info_device": "info",
        "pair": "pair", "сопрячь": "pair", "спарить": "pair",
        "connect": "connect", "подключить": "connect",
        "disconnect": "disconnect", "отключить": "disconnect",
        "trust": "trust", "untrust": "untrust",
        "remove": "remove", "forget": "remove", "delete": "remove", "удалить": "remove",
        "power_on": "power_on", "power": "power_on", "on": "power_on", "включить": "power_on",
        "power_off": "power_off", "off": "power_off", "выключить": "power_off",
        "send": "send", "send_file": "send", "отправить": "send", "передать": "send",
        "receive": "receive", "accept": "receive", "принять": "receive",
        "save_alias": "save_alias", "alias": "save_alias",
        "remove_alias": "remove_alias", "aliases": "aliases",
    }
    action = aliases.get(raw_action, raw_action)
    if action == "info" and not any(args.get(k) for k in ("device", "mac", "name", "target", "id", "address")):
        action = "status"
    with _CONFIG_LOCK:
        cfg = _load_config()
    if action == "status":
        show = _bt_show()
        connected = []
        try:
            conn_macs = _bt_connected_macs()
            for mac in conn_macs:
                try:
                    inf = _bt_info(mac)
                except DeviceToolError:
                    inf = {"mac": mac}
                connected.append(inf)
        except DeviceToolError:
            pass
        show["connected_devices"] = connected
        show["connected_count"] = len(connected)
        show["ok"] = True
        show["action"] = "status"
        return show
    if action == "power_on":
        return _bt_power(True)
    if action == "power_off":
        return _bt_power(False)
    if action == "scan":
        return _bt_scan(args)
    if action == "devices":
        return _bt_devices(args)
    if action == "aliases":
        al = cfg.get("bluetooth_aliases") if isinstance(cfg.get("bluetooth_aliases"), dict) else {}
        items = [{"name": k, "mac": v} for k, v in al.items()]
        return {"ok": True, "action": "aliases", "aliases": items, "count": len(items)}
    if action == "save_alias":
        with _CONFIG_LOCK:
            cfg = _load_config()
            res = _bt_alias_save(cfg, args)
            _save_config(cfg)
            return res
    if action == "remove_alias":
        with _CONFIG_LOCK:
            cfg = _load_config()
            res = _bt_alias_remove(cfg, args)
            _save_config(cfg)
            return res
    if action == "send":
        return _bt_send(args)
    if action == "receive":
        return _bt_receive(args)
    if action in ("info", "pair", "connect", "disconnect", "trust", "untrust", "remove"):
        dev = _bt_target(args, cfg)
        mac = dev["mac"]
        if action == "info":
            info = _bt_info(mac)
            info.update({"ok": True, "action": "info", "mac": mac})
            return info
        if action == "pair":
            return _bt_pair_or_connect(dev, "pair", args)
        if action == "connect":
            return _bt_pair_or_connect(dev, "connect", args)
        if action == "disconnect":
            return _bt_pair_or_connect(dev, "disconnect", args)
        if action in ("trust", "untrust"):
            cmd = "trust" if action == "trust" else "untrust"
            r = _bt_run(f"{cmd} {mac}", timeout=15)
            out = (r.stdout or "") + ("\n" + r.stderr if r.stderr else "")
            if r.returncode != 0 or "failed" in out.lower():
                raise DeviceToolError(f"не удалось изменить доверие: {_trim(out.strip(), 500)}")
            info = _bt_info(mac)
            return {"ok": True, "action": action, "device": info.get("name") or dev.get("name"),
                    "mac": mac, "trusted": info.get("trusted")}
        if action == "remove":
            try:
                _bt_run(f"disconnect {mac}", timeout=10)
            except DeviceToolError:
                pass
            r = _bt_run(f"remove {mac}", timeout=15)
            out = (r.stdout or "") + ("\n" + r.stderr if r.stderr else "")
            if r.returncode != 0 or "failed" in out.lower():
                raise DeviceToolError(f"не удалось удалить устройство: {_trim(out.strip(), 500)}")
            return {"ok": True, "action": "remove", "device": dev.get("name"), "mac": mac,
                    "message": "устройство удалено из Bluetooth"}
    raise DeviceToolError(
        "неизвестное действие bluetooth: " + raw_action
        + " (status, devices, scan, info, pair, connect, disconnect, trust, untrust, remove, "
          "power_on, power_off, send, receive, save_alias, remove_alias, aliases)"
    )


# ------------------------------------------------------------------ 30. Передача файлов
_TRANSFER_TYPES = ("kdeconnect", "adb", "smb", "scp")


def _transfer_targets(cfg: dict) -> dict:
    td = cfg.get("transfer_targets")
    return td if isinstance(td, dict) else {}


def _transfer_public(name: str, t: dict) -> dict:
    out = {
        "name": name, "type": t.get("type"),
        "host": t.get("host"), "port": t.get("port"),
        "user": t.get("user") or t.get("username"),
        "remote_dir": t.get("remote_dir"),
        "share": t.get("share"), "domain": t.get("domain"),
        "serial": t.get("serial"), "device_id": t.get("device_id"),
        "key": t.get("key"),
        "has_password": bool(t.get("password")),
    }
    return {k: v for k, v in out.items() if v is not None}


def _transfer_save(cfg: dict, args: dict) -> dict:
    raw_name = args.get("name") or args.get("alias") or args.get("target") or args.get("id")
    name = _valid_alias(raw_name, "имя цели передачи")
    targets = _transfer_targets(cfg)
    existing = None
    for k, v in targets.items():
        if str(k).lower() == name.lower():
            name = k
            existing = dict(v) if isinstance(v, dict) else None
            break
    typ = str(args.get("type") or args.get("kind") or (existing or {}).get("type") or "").strip().lower()
    aliases = {"kde": "kdeconnect", "kde_connect": "kdeconnect", "kde-connect": "kdeconnect",
               "android": "adb", "samba": "smb", "cifs": "smb", "ssh": "scp", "openssh": "scp"}
    typ = aliases.get(typ, typ)
    if typ not in _TRANSFER_TYPES:
        raise DeviceToolError("укажите type=kdeconnect, adb, smb или scp")
    old = existing or {}
    t: dict = {"type": typ}
    if typ == "kdeconnect":
        dev_id = args.get("device_id") or args.get("kde_id") or args.get("target_id") or old.get("device_id")
        if dev_id not in (None, ""):
            dev_id = _clean_text(dev_id, 128)
            if not re.match(r"^[A-Za-z0-9_.:-]+$", dev_id):
                raise DeviceToolError(f"некорректный device_id KDE Connect: {dev_id!r}")
            t["device_id"] = dev_id
    elif typ == "adb":
        serial = args.get("serial") or args.get("android_device") or old.get("serial")
        if serial not in (None, ""):
            serial = _clean_text(serial, 128)
            if serial.startswith("-") or any(c in serial for c in " \r\n\t\x00"):
                raise DeviceToolError(f"некорректный serial ADB: {serial!r}")
            t["serial"] = serial
        rdir = args.get("remote_dir") if "remote_dir" in args else old.get("remote_dir")
        t["remote_dir"] = _clean_text(rdir or "/sdcard/Download", 500) or "/sdcard/Download"
    elif typ == "smb":
        host_raw = args.get("host") or args.get("ip") or args.get("address") or old.get("host")
        if not host_raw:
            raise DeviceToolError("для SMB укажите host/IP компьютера или NAS")
        t["host"] = _clean_host(host_raw, "хост SMB")
        share_raw = args.get("share") or old.get("share")
        if not share_raw:
            raise DeviceToolError("для SMB укажите share (имя общей папки)")
        share = _clean_text(share_raw, 200).strip("/\\")
        if not share or any(c in share for c in "\r\n\x00\""):
            raise DeviceToolError(f"некорректная SMB-папка: {share_raw!r}")
        t["share"] = share
        t["port"] = _as_int(args.get("port") or old.get("port") or 445, 445, 1, 65535)
        user = args.get("username") if args.get("username") not in (None, "") else (args.get("user") or old.get("user"))
        if user not in (None, ""):
            u = _clean_text(user, 128)
            if u.startswith("-") or any(c in u for c in "\r\n\x00="):
                raise DeviceToolError("некорректное имя пользователя SMB")
            t["user"] = u
        if "domain" in args or old.get("domain") is not None:
            d = args.get("domain") if "domain" in args else old.get("domain")
            if d not in (None, ""):
                d = _clean_text(d, 128)
                if any(c in d for c in "\r\n\x00"):
                    raise DeviceToolError("некорректный домен SMB")
                t["domain"] = d
        pw = old.get("password")
        if "password" in args:
            pw = str(args.get("password") or "")
        if pw:
            if any(c in str(pw) for c in "\r\n\x00"):
                raise DeviceToolError("некорректный пароль SMB")
            t["password"] = str(pw)
        rdir = args.get("remote_dir") if "remote_dir" in args else old.get("remote_dir")
        if rdir not in (None, ""):
            rdir = _clean_text(rdir, 500).replace("\\", "/").strip("/")
            if any(c in rdir for c in "\r\n\x00\"") or rdir.startswith(".."):
                raise DeviceToolError("некорректный remote_dir SMB")
            t["remote_dir"] = rdir
    elif typ == "scp":
        host_raw = args.get("host") or args.get("ip") or args.get("address") or old.get("host")
        if not host_raw:
            raise DeviceToolError("для SCP укажите host/IP")
        t["host"] = _clean_host(host_raw, "хост SCP")
        t["port"] = _as_int(args.get("port") or old.get("port") or 22, 22, 1, 65535)
        user = args.get("username") if args.get("username") not in (None, "") else (args.get("user") or old.get("user"))
        if user not in (None, ""):
            t["user"] = _clean_user(user, "имя пользователя SCP")
        pw = old.get("password")
        if "password" in args:
            pw = str(args.get("password") or "")
        if pw:
            if any(c in str(pw) for c in "\r\n\x00"):
                raise DeviceToolError("некорректный пароль SCP")
            t["password"] = str(pw)
        key = args.get("key") if "key" in args else (args.get("identity_file") if "identity_file" in args else old.get("key"))
        if key not in (None, ""):
            k = os.path.expanduser(_clean_text(key, 500))
            if not os.path.isfile(k):
                raise DeviceToolError(f"SSH-ключ не найден: {k}")
            t["key"] = k
        rdir = args.get("remote_dir") if "remote_dir" in args else old.get("remote_dir")
        t["remote_dir"] = _clean_text(rdir or "~", 500) or "~"
    targets[name] = t
    cfg["transfer_targets"] = targets
    return {"ok": True, "action": "save", "target": _transfer_public(name, t),
            "path": _config_path(), "message": "цель передачи сохранена (пароль не выводится)"}


def _transfer_resolve(cfg: dict, args: dict) -> tuple[str | None, dict]:
    raw = args.get("target") or args.get("name") or args.get("device") or args.get("id")
    targets = _transfer_targets(cfg)
    typ_raw = str(args.get("type") or args.get("kind") or "").strip().lower()
    typ_arg = {"kde": "kdeconnect", "android": "adb", "samba": "smb", "ssh": "scp"}.get(typ_raw, typ_raw)
    if raw not in (None, ""):
        rs = str(raw).strip()
        if rs in targets and isinstance(targets[rs], dict):
            return rs, dict(targets[rs])
        for k, v in targets.items():
            if str(k).lower() == rs.lower() and isinstance(v, dict):
                return k, dict(v)
        if typ_arg in _TRANSFER_TYPES:
            tmp: dict = {}
            # разовая цель: копируем только явно переданные поля
            if typ_arg == "kdeconnect":
                tmp["device_id"] = args.get("device_id") or args.get("kde_id") or rs
            elif typ_arg == "adb":
                tmp["serial"] = args.get("serial") or rs
                tmp["remote_dir"] = args.get("remote_dir") or "/sdcard/Download"
            elif typ_arg == "smb":
                u = _clean_text(args.get("user") or args.get("username") or "", 128)
                if u and (u.startswith("-") or any(c in u for c in "\r\n\x00=")):
                    raise DeviceToolError("некорректное имя пользователя SMB")
                sh = _clean_text(args.get("share"), 200).strip("/\\")
                if not sh or any(c in sh for c in "\r\n\x00\""):
                    raise DeviceToolError("некорректная SMB-папка")
                tmp.update({"host": _clean_host(rs, "хост SMB"), "share": sh, "user": u or None,
                            "password": args.get("password"), "domain": args.get("domain"),
                            "port": args.get("port") or 445, "remote_dir": args.get("remote_dir")})
            elif typ_arg == "scp":
                u = _clean_user(args.get("user") or args.get("username"), "имя пользователя SCP") if (args.get("user") or args.get("username")) else None
                tmp.update({"host": _clean_host(rs, "хост SCP"), "user": u,
                            "password": args.get("password"), "key": args.get("key"),
                            "port": args.get("port") or 22, "remote_dir": args.get("remote_dir") or "~"})
            tmp["type"] = typ_arg
            return None, {k: v for k, v in tmp.items() if v is not None}
        raise DeviceToolError(
            f"цель передачи «{rs}» не найдена"
            + (" (сохранены: " + ", ".join(targets.keys()) + ")" if targets else
               " — сохраните transfer action=save name=... type=... или укажите type=scp|smb|adb|kdeconnect")
        )
    # разовая цель без сохранённого имени (type=scp host=... и т.п.)
    if typ_arg in _TRANSFER_TYPES:
        host = args.get("host") or args.get("ip") or args.get("address")
        if typ_arg == "kdeconnect" and (args.get("device_id") or args.get("kde_id")):
            tmp = {"type": typ_arg, "device_id": args.get("device_id") or args.get("kde_id")}
            return None, tmp
        if typ_arg == "adb":
            tmp = {"type": typ_arg, "serial": args.get("serial"),
                   "remote_dir": args.get("remote_dir") or "/sdcard/Download"}
            return None, {k: v for k, v in tmp.items() if v is not None}
        if typ_arg == "smb" and host and args.get("share"):
            u = _clean_text(args.get("user") or args.get("username") or "", 128)
            if u and (u.startswith("-") or any(c in u for c in "\r\n\x00=")):
                raise DeviceToolError("некорректное имя пользователя SMB")
            sh = _clean_text(args.get("share"), 200).strip("/\\")
            if not sh or any(c in sh for c in "\r\n\x00\""):
                raise DeviceToolError("некорректная SMB-папка")
            tmp = {"type": typ_arg, "host": _clean_host(host, "хост SMB"), "share": sh,
                   "user": u or None,
                   "password": args.get("password"), "domain": args.get("domain"),
                   "port": args.get("port") or 445, "remote_dir": args.get("remote_dir")}
            return None, {k: v for k, v in tmp.items() if v is not None}
        if typ_arg == "scp" and host:
            u = _clean_user(args.get("user") or args.get("username"), "имя пользователя SCP") if (args.get("user") or args.get("username")) else None
            tmp = {"type": typ_arg, "host": _clean_host(host, "хост SCP"), "user": u,
                   "password": args.get("password"), "key": args.get("key"),
                   "port": args.get("port") or 22, "remote_dir": args.get("remote_dir") or "~"}
            return None, {k: v for k, v in tmp.items() if v is not None}
    if len(targets) == 1:
        k, v = next(iter(targets.items()))
        if isinstance(v, dict):
            return k, dict(v)
    if not targets:
        raise DeviceToolError(
            "нет сохранённых целей передачи: transfer action=save name=phone type=adb ..."
        )
    raise DeviceToolError("укажите target (одна из сохранённых целей: " + ", ".join(targets.keys()) + ")")


def _split_backend_output(r) -> str:
    return _trim(((r.stdout or "") + ("\n" + r.stderr if r.stderr else "")).strip(), 2500)


def _kde_devices() -> list[dict]:
    if not _which("kdeconnect-cli"):
        return []
    r = _run(["kdeconnect-cli", "-l"], timeout=8)
    out = r.stdout or ""
    devices = []
    for line in out.splitlines():
        line = line.strip()
        if not line.startswith("-"):
            continue
        body = line.lstrip("-").strip()
        m = re.match(r"^(.*?):\s*([A-Za-z0-9_.:-]+)(?:\s*\((.*)\))?\s*$", body)
        if m:
            devices.append({"name": m.group(1).strip(), "id": m.group(2).strip(),
                            "status": (m.group(3) or "").strip() or None})
        else:
            devices.append({"name": body, "id": None, "status": None})
    return devices


def _adb_devices() -> list[dict]:
    adb = _which("adb")
    if not adb:
        return []
    r = _run([adb, "devices", "-l"], timeout=10)
    devices = []
    for line in (r.stdout or "").splitlines():
        line = line.strip()
        if not line or line.lower().startswith("list of devices") or line.startswith("*"):
            continue
        parts = line.split()
        if len(parts) < 2:
            continue
        dev = {"serial": parts[0], "status": parts[1]}
        for tok in parts[2:]:
            if ":" in tok:
                k, v = tok.split(":", 1)
                dev[k] = v
        devices.append(dev)
    return devices


def _transfer_backends() -> dict:
    kd_tool = _which("kdeconnect-cli")
    adb_tool = _which("adb")
    smb_tool = _which("smbclient")
    scp_tool = _which("scp")
    backends: dict = {
        "kdeconnect": {"available": bool(kd_tool), "path": kd_tool, "devices": []},
        "adb": {"available": bool(adb_tool), "path": adb_tool, "devices": []},
        "smb": {"available": bool(smb_tool), "path": smb_tool},
        "scp": {"available": bool(scp_tool), "path": scp_tool, "askpass": bool(_which("ssh"))},
    }
    errors = []
    if kd_tool:
        try:
            backends["kdeconnect"]["devices"] = _kde_devices()
        except Exception as e:
            errors.append(f"kdeconnect-cli: {e}")
    if adb_tool:
        try:
            backends["adb"]["devices"] = _adb_devices()
        except Exception as e:
            errors.append(f"adb: {e}")
    available = [k for k in _TRANSFER_TYPES if backends[k]["available"]]
    return {"ok": True, "action": "backends", "backends": backends, "available": available,
            "errors": errors[:5] or None,
            "message": None if available else
            "не найдены утилиты передачи (kdeconnect-cli, adb, smbclient, scp)"}


def _kde_resolve_id(t: dict, args: dict) -> str:
    dev_id = t.get("device_id") or args.get("device_id") or args.get("kde_id")
    if dev_id:
        dev_id = str(dev_id).strip()
        if not re.match(r"^[A-Za-z0-9_.:-]+$", dev_id):
            raise DeviceToolError(f"некорректный device_id KDE Connect: {dev_id!r}")
        return dev_id
    devices = _kde_devices()
    ids = [d["id"] for d in devices if d.get("id")]
    if len(ids) == 1:
        return ids[0]
    if not ids:
        raise DeviceToolError("KDE Connect не нашёл устройств — подключите телефон в приложении KDE Connect")
    raise DeviceToolError("несколько устройств KDE Connect — укажите device_id или сохраните цель с device_id")


def _adb_resolve_serial(t: dict, args: dict) -> str:
    serial = t.get("serial") or args.get("serial")
    if serial:
        serial = str(serial).strip()
        if serial.startswith("-") or any(c in serial for c in " \r\n\t\x00"):
            raise DeviceToolError(f"некорректный serial ADB: {serial!r}")
        return serial
    devices = [d for d in _adb_devices() if d.get("status") == "device"]
    if len(devices) == 1:
        return devices[0]["serial"]
    if not devices:
        raise DeviceToolError("не найдено авторизованных Android-устройств (adb devices); подключите телефон по USB или Wi-Fi ADB")
    raise DeviceToolError("подключено несколько Android-устройств — укажите serial или сохраните цель с serial")


def _join_remote(base: str, name: str, style: str = "posix") -> str:
    base = str(base or "").strip()
    if not base:
        return name
    if style == "windows":
        base = base.replace("\\", "/")
    if base.endswith("/"):
        return base + name
    return base + "/" + name


def _make_askpass_env(password: str) -> tuple[str, dict]:
    path, env_var = _make_askpass()
    env = {
        "SSH_ASKPASS": path,
        "SSH_ASKPASS_REQUIRE": "force",
        "DISPLAY": os.environ.get("DISPLAY") or ":0",
        env_var: password,
    }
    return path, env


def _run_scp(cmd: list[str], *, password: str = "", timeout: int = 120) -> dict:
    askpass = None
    env = None
    try:
        if password:
            askpass, env = _make_askpass_env(password)
        try:
            r = _run(cmd, timeout=timeout, env=env, input_text="")
        except SystemToolError as e:
            raise DeviceToolError(_redact(str(e), [password]))
        out = _redact(((r.stdout or "") + ("\n" + r.stderr if r.stderr else "")).strip(), [password])
        if r.returncode != 0:
            raise DeviceToolError("scp не выполнил передачу: " + _trim(out or f"код {r.returncode}", 1200))
        return {"exit_code": r.returncode, "output": _trim(out, 2000)}
    finally:
        if askpass:
            try:
                os.unlink(askpass)
            except Exception:
                pass


def _smb_auth_file(t: dict) -> str | None:
    user = t.get("user") or t.get("username") or ""
    password = t.get("password") or ""
    domain = t.get("domain") or ""
    if not user and not password:
        return None
    cache = _cache_dir()
    os.makedirs(cache, exist_ok=True)
    fd, path = tempfile.mkstemp(prefix="ornit-smb-", suffix=".auth", dir=cache)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            if user:
                f.write(f"username = {user}\n")
            f.write(f"password = {password}\n")
            if domain:
                f.write(f"domain = {domain}\n")
        os.chmod(path, 0o600)
    except Exception:
        try:
            os.close(fd)
        except Exception:
            pass
        try:
            os.unlink(path)
        except Exception:
            pass
        raise
    return path


def _transfer_collect_local(args: dict) -> list[str]:
    raw_files = args.get("files")
    raws: list[str] = []
    if isinstance(raw_files, (list, tuple)):
        raws.extend(str(x) for x in raw_files if str(x).strip())
    elif raw_files not in (None, ""):
        s = str(raw_files).strip()
        if os.path.exists(_resolve_path(s)) or "," not in s:
            raws.append(s)
        else:
            raws.extend(x.strip() for x in s.split(",") if x.strip())
    if not raws:
        one = args.get("file") or args.get("path") or args.get("source") or args.get("local")
        if one not in (None, ""):
            if isinstance(one, (list, tuple)):
                raws.extend(str(x) for x in one if str(x).strip())
            else:
                s = str(one).strip()
                if "," in s and not os.path.exists(_resolve_path(s)):
                    raws.extend(x.strip() for x in s.split(",") if x.strip())
                else:
                    raws.append(s)
    if not raws:
        raise DeviceToolError("не указан файл для передачи (file/path/files)")
    out = []
    for raw in raws:
        p = _resolve_path(raw)
        if not os.path.exists(p):
            raise DeviceToolError(f"файл или папка не найдены: {p}")
        out.append(p)
    return out


def _transfer_send_one(t: dict, target_name: str | None, local: str, args: dict) -> dict:
    typ = t.get("type")
    timeout = _as_int(args.get("timeout") or 180, 180, 5, 1800)
    base = os.path.basename(local.rstrip("/"))
    if typ == "kdeconnect":
        if not os.path.isfile(local):
            raise DeviceToolError("KDE Connect передаёт только файлы (папки не поддерживаются)")
        exe = _which("kdeconnect-cli")
        if not exe:
            raise DeviceToolError("kdeconnect-cli не найден (установите kdeconnect)")
        dev_id = _kde_resolve_id(t, args)
        try:
            r = _run([exe, "--device", dev_id, "--share", local], timeout=timeout)
        except SystemToolError as e:
            raise DeviceToolError(str(e))
        out = _split_backend_output(r)
        if r.returncode != 0 or re.search(r"\bfailed\b|not found|no such device", out, re.I):
            raise DeviceToolError("kdeconnect-cli не смог отправить файл: " + (out or f"код {r.returncode}"))
        return {"backend": "kdeconnect", "device_id": dev_id, "local": local,
                "bytes": os.path.getsize(local), "output": out or None}
    if typ == "adb":
        exe = _which("adb")
        if not exe:
            raise DeviceToolError("adb не найден (установите android-tools-adb / platform-tools)")
        serial = _adb_resolve_serial(t, args)
        remote_arg = args.get("remote") or args.get("remote_path") or args.get("remote_file")
        if remote_arg:
            remote = str(remote_arg).strip()
        else:
            rdir = str(t.get("remote_dir") or "/sdcard/Download").strip()
            if os.path.isdir(local):
                remote = rdir if rdir.endswith("/") else rdir + "/"
            else:
                remote = _join_remote(rdir, base)
        if any(c in remote for c in "\r\n\x00"):
            raise DeviceToolError("некорректный удалённый путь ADB")
        try:
            r = _run([exe, "-s", serial, "push", local, remote], timeout=timeout)
        except SystemToolError as e:
            raise DeviceToolError(str(e))
        out = _split_backend_output(r)
        if r.returncode != 0 or re.search(r"^adb: error:|failed to copy|no such file or directory", out, re.I | re.M):
            raise DeviceToolError("adb push не выполнен: " + (out or f"код {r.returncode}"))
        return {"backend": "adb", "serial": serial, "local": local, "remote": remote,
                "bytes": os.path.getsize(local) if os.path.isfile(local) else None, "output": out or None}
    if typ == "smb":
        if not os.path.isfile(local):
            raise DeviceToolError("SMB-передача поддерживает только файлы (папку упакуйте в архив)")
        exe = _which("smbclient")
        if not exe:
            raise DeviceToolError("smbclient не найден (установите smbclient)")
        host = t.get("host")
        share = t.get("share")
        if not host or not share:
            raise DeviceToolError("для SMB не указаны host/share")
        remote_arg = args.get("remote") or args.get("remote_path")
        if remote_arg:
            remote = str(remote_arg).strip().replace("\\", "/")
        else:
            rdir = str(t.get("remote_dir") or "").strip().strip("/")
            remote = _join_remote(rdir, base)
        if any(c in remote for c in "\r\n\x00\"") or "\"" in local or "\n" in local:
            raise DeviceToolError("некорректный путь для smbclient (кавычки и переводы строк недопустимы)")
        port = _as_int(t.get("port") or 445, 445, 1, 65535)
        auth = _smb_auth_file(t)
        password = str(t.get("password") or "")
        cmd = [exe, f"//{host}/{share}", "-p", str(port), "-c", f'put "{local}" "{remote}"']
        if auth:
            cmd += ["-A", auth]
        else:
            cmd += ["-N"]
        try:
            try:
                r = _run(cmd, timeout=timeout)
            except SystemToolError as e:
                raise DeviceToolError(_redact(str(e), [password]))
            out = _redact(_split_backend_output(r), [password])
            if r.returncode != 0 or "NT_STATUS_" in out:
                raise DeviceToolError("smbclient не смог отправить файл: " + (out or f"код {r.returncode}"))
        finally:
            if auth:
                try:
                    os.unlink(auth)
                except Exception:
                    pass
        return {"backend": "smb", "host": host, "share": share, "local": local, "remote": remote,
                "bytes": os.path.getsize(local), "output": out or None}
    if typ == "scp":
        exe = _which("scp")
        if not exe:
            raise DeviceToolError("scp не найден (установите openssh-client)")
        host = t.get("host")
        if not host:
            raise DeviceToolError("для SCP не указан host")
        user = _clean_user(t.get("user") or t.get("username")) if (t.get("user") or t.get("username")) else None
        port = _as_int(t.get("port") or 22, 22, 1, 65535)
        remote_arg = args.get("remote") or args.get("remote_path")
        if remote_arg:
            remote = str(remote_arg).strip()
        else:
            rdir = str(t.get("remote_dir") or "~").strip()
            remote = _join_remote(rdir, base)
        dest = f"{user}@{host}:{remote}" if user else f"{host}:{remote}"
        cmd = [exe, "-P", str(port), "-o", "StrictHostKeyChecking=accept-new",
               "-o", "ConnectTimeout=12", "-o", "NumberOfPasswordPrompts=1"]
        key = t.get("key")
        if key:
            if not os.path.isfile(os.path.expanduser(str(key))):
                raise DeviceToolError(f"SSH-ключ не найден: {key}")
            cmd += ["-i", os.path.expanduser(str(key)), "-o", "IdentitiesOnly=yes"]
        password = str(t.get("password") or "")
        if not password:
            cmd += ["-o", "BatchMode=yes"]
        if os.path.isdir(local):
            cmd.append("-r")
        cmd += [local, dest]
        res = _run_scp(cmd, password=password, timeout=timeout)
        return {"backend": "scp", "host": host, "user": user, "local": local, "remote": remote,
                "bytes": os.path.getsize(local) if os.path.isfile(local) else None,
                "output": res.get("output")}
    raise DeviceToolError(f"неизвестный тип цели передачи: {typ}")


def _transfer_destination(args: dict) -> tuple[str, bool]:
    default_dir = os.path.join(_workspace_dir(), "transfers")
    raw = args.get("dest") or args.get("output") or args.get("path") or args.get("local")
    if raw in (None, ""):
        os.makedirs(default_dir, exist_ok=True)
        return default_dir, True
    s = str(raw).strip()
    is_dir_hint = s.endswith("/") or s.endswith(os.sep)
    p = _resolve_path(s, default_dir=_workspace_dir())
    if is_dir_hint or os.path.isdir(p):
        os.makedirs(p, exist_ok=True)
        return p, True
    parent = os.path.dirname(p) or "."
    try:
        os.makedirs(parent, exist_ok=True)
    except Exception as e:
        raise DeviceToolError(f"не удалось создать папку {parent}: {e}")
    return p, False


def _transfer_receive_one(t: dict, target_name: str | None, args: dict) -> dict:
    typ = t.get("type")
    timeout = _as_int(args.get("timeout") or 180, 180, 5, 1800)
    remote = args.get("remote") or args.get("remote_path") or args.get("source_remote") or args.get("file_remote")
    if typ == "kdeconnect":
        raise DeviceToolError(
            "KDE Connect не умеет скачивать файлы по команде с ПК: на телефоне выберите «Поделиться → KDE Connect → компьютер», "
            "файл появится в ~/Downloads. Для скачивания по команде используйте ADB, SMB или SCP"
        )
    if remote in (None, ""):
        raise DeviceToolError("укажите удалённый путь (remote/remote_path), который нужно скачать")
    remote = str(remote).strip()
    if any(c in remote for c in "\r\n\x00"):
        raise DeviceToolError("некорректный удалённый путь")
    dest, dest_is_dir = _transfer_destination(args)
    base = os.path.basename(remote.rstrip("/\\")) or "download"
    if typ == "adb":
        exe = _which("adb")
        if not exe:
            raise DeviceToolError("adb не найден (установите android-tools-adb / platform-tools)")
        serial = _adb_resolve_serial(t, args)
        local_path = os.path.join(dest, base) if dest_is_dir else dest
        try:
            r = _run([exe, "-s", serial, "pull", remote, dest], timeout=timeout)
        except SystemToolError as e:
            raise DeviceToolError(str(e))
        out = _split_backend_output(r)
        if r.returncode != 0 or re.search(r"^adb: error:|failed to copy|no such file", out, re.I | re.M):
            raise DeviceToolError("adb pull не выполнен: " + (out or f"код {r.returncode}"))
        if os.path.isdir(dest) and not remote.endswith("/"):
            local_path = os.path.join(dest, base)
        return {"backend": "adb", "serial": serial, "remote": remote, "local": local_path,
                "exists": os.path.exists(local_path), "output": out or None}
    if typ == "smb":
        exe = _which("smbclient")
        if not exe:
            raise DeviceToolError("smbclient не найден (установите smbclient)")
        host = t.get("host")
        share = t.get("share")
        if not host or not share:
            raise DeviceToolError("для SMB не указаны host/share")
        local_path = os.path.join(dest, base) if dest_is_dir else dest
        parent = os.path.dirname(local_path) or "."
        os.makedirs(parent, exist_ok=True)
        remote_smb = remote.replace("\\", "/").lstrip("/")
        if any(c in remote_smb for c in "\r\n\x00\"") or "\"" in local_path:
            raise DeviceToolError("некорректный путь для smbclient (кавычки и переводы строк недопустимы)")
        port = _as_int(t.get("port") or 445, 445, 1, 65535)
        auth = _smb_auth_file(t)
        password = str(t.get("password") or "")
        cmd = [exe, f"//{host}/{share}", "-p", str(port), "-c", f'get "{remote_smb}" "{local_path}"']
        if auth:
            cmd += ["-A", auth]
        else:
            cmd += ["-N"]
        try:
            try:
                r = _run(cmd, timeout=timeout)
            except SystemToolError as e:
                raise DeviceToolError(_redact(str(e), [password]))
            out = _redact(_split_backend_output(r), [password])
            if r.returncode != 0 or "NT_STATUS_" in out:
                raise DeviceToolError("smbclient не смог скачать файл: " + (out or f"код {r.returncode}"))
        finally:
            if auth:
                try:
                    os.unlink(auth)
                except Exception:
                    pass
        if not os.path.exists(local_path):
            raise DeviceToolError("smbclient завершился без ошибки, но файл не появился: " + local_path)
        return {"backend": "smb", "host": host, "share": share, "remote": remote,
                "local": local_path, "bytes": os.path.getsize(local_path), "output": out or None}
    if typ == "scp":
        exe = _which("scp")
        if not exe:
            raise DeviceToolError("scp не найден (установите openssh-client)")
        host = t.get("host")
        if not host:
            raise DeviceToolError("для SCP не указан host")
        user = _clean_user(t.get("user") or t.get("username")) if (t.get("user") or t.get("username")) else None
        port = _as_int(t.get("port") or 22, 22, 1, 65535)
        source = f"{user}@{host}:{remote}" if user else f"{host}:{remote}"
        cmd = [exe, "-P", str(port), "-o", "StrictHostKeyChecking=accept-new",
               "-o", "ConnectTimeout=12", "-o", "NumberOfPasswordPrompts=1"]
        key = t.get("key")
        if key:
            if not os.path.isfile(os.path.expanduser(str(key))):
                raise DeviceToolError(f"SSH-ключ не найден: {key}")
            cmd += ["-i", os.path.expanduser(str(key)), "-o", "IdentitiesOnly=yes"]
        password = str(t.get("password") or "")
        if not password:
            cmd += ["-o", "BatchMode=yes"]
        if _truthy(args.get("recursive"), False):
            cmd.append("-r")
        cmd += [source, dest]
        res = _run_scp(cmd, password=password, timeout=timeout)
        local_path = os.path.join(dest, base) if dest_is_dir else dest
        if not args.get("recursive") and dest_is_dir and not os.path.exists(local_path):
            # scp мог сохранить под другим именем — проверим самый свежий файл в папке
            try:
                files = sorted((os.path.join(dest, f) for f in os.listdir(dest)), key=os.path.getmtime)
                if files:
                    local_path = files[-1]
            except Exception:
                pass
        return {"backend": "scp", "host": host, "user": user, "remote": remote,
                "local": local_path, "exists": os.path.exists(local_path), "output": res.get("output")}
    raise DeviceToolError(f"неизвестный тип цели передачи: {typ}")


def _tool_transfer(args: dict) -> dict:
    raw_action = str(args.get("action") or "backends").strip().lower()
    aliases = {
        "backends": "backends", "status": "backends", "info": "backends", "tools": "backends",
        "возможности": "backends", "статус": "backends",
        "targets": "targets", "list": "targets", "list_targets": "targets", "цели": "targets",
        "save": "save", "add": "save", "configure": "save", "save_target": "save", "сохранить": "save",
        "remove": "remove", "delete": "remove", "forget": "remove", "удалить": "remove",
        "send": "send", "upload": "send", "push": "send", "copy": "send", "отправить": "send",
        "передать": "send", "загрузить": "send",
        "receive": "receive", "download": "receive", "pull": "receive", "fetch": "receive",
        "get": "receive", "скачать": "receive", "получить": "receive",
    }
    action = aliases.get(raw_action, raw_action)
    with _CONFIG_LOCK:
        cfg = _load_config()
    if action == "backends":
        res = _transfer_backends()
        targets = _transfer_targets(cfg)
        res["targets"] = [_transfer_public(k, v) for k, v in targets.items() if isinstance(v, dict)]
        res["target_count"] = len(res["targets"])
        return res
    if action == "targets":
        targets = _transfer_targets(cfg)
        items = [_transfer_public(k, v) for k, v in targets.items() if isinstance(v, dict)]
        return {"ok": True, "action": "targets", "targets": items, "count": len(items),
                "message": "сохранённых целей передачи нет" if not items else None}
    if action == "save":
        with _CONFIG_LOCK:
            cfg = _load_config()
            res = _transfer_save(cfg, args)
            _save_config(cfg)
            return res
    if action == "remove":
        raw = args.get("target") or args.get("name") or args.get("id") or args.get("device")
        if not raw:
            raise DeviceToolError("укажите имя цели передачи для удаления")
        with _CONFIG_LOCK:
            cfg = _load_config()
            targets = _transfer_targets(cfg)
            key = None
            if str(raw) in targets:
                key = str(raw)
            else:
                for k in targets:
                    if str(k).lower() == str(raw).lower():
                        key = k
                        break
            if not key:
                raise DeviceToolError(f"цель передачи не найдена: {raw}")
            targets.pop(key, None)
            if targets:
                cfg["transfer_targets"] = targets
            else:
                cfg.pop("transfer_targets", None)
            _save_config(cfg)
        return {"ok": True, "action": "remove", "target": key, "message": "цель передачи удалена"}
    if action in ("send", "receive"):
        tgt_name, t = _transfer_resolve(cfg, args)
        if action == "send":
            files = _transfer_collect_local(args)
            results = []
            for local in files:
                r = _transfer_send_one(t, tgt_name, local, args)
                if tgt_name:
                    r["target"] = tgt_name
                results.append(r)
            single = results[0] if len(results) == 1 else None
            out = {"ok": True, "action": "send", "type": t.get("type"), "target": tgt_name,
                   "count": len(results), "results": results}
            if single:
                for k in ("backend", "local", "remote", "bytes", "serial", "device_id", "host", "share"):
                    if k in single:
                        out[k] = single[k]
                out["output"] = single.get("output")
            return out
        res = _transfer_receive_one(t, tgt_name, args)
        res["ok"] = True
        res["action"] = "receive"
        res["type"] = t.get("type")
        if tgt_name:
            res["target"] = tgt_name
        return res
    raise DeviceToolError(
        "неизвестное действие transfer: " + raw_action
        + " (backends, targets, save, remove, send, receive)"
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
            "network",
            "Локальная сеть и устройства в ней. action=status (интерфейсы, IP, шлюз, DNS, Wi-Fi), "
            "scan (кто подключён к локальной сети: IP, MAC, имена, mDNS-сервисы; subnet по "
            "умолчанию — текущая сеть, timeout, limit; использует nmap/arp-scan → ping + ARP + "
            "avahi), neighbors (таблица ARP/соседей и mDNS), ports (открытые порты устройства: "
            "target/host, ports — список/диапазон/имена сервисов через запятую, по умолчанию "
            "популярные порты; nmap → TCP-подключение), resolve (имя/IP через DNS и Avahi).",
            {
                "action": {"type": "string", "enum": ["status", "scan", "neighbors", "ports", "resolve"], "description": "Действие"},
                "subnet": {"type": "string", "description": "Подсеть, например 192.168.1.0/24 (по умолчанию текущая)"},
                "target": {"type": "string", "description": "IP/имя устройства для ports или resolve"},
                "host": {"type": "string", "description": "Имя или IP для resolve"},
                "ports": {"type": "string", "description": "Порты для ports: '22,80,443' или '1-1024' или 'ssh,http,https'"},
                "timeout": {"type": "integer", "description": "Таймаут сканирования в секундах"},
                "limit": {"type": "integer", "description": "Максимум устройств в ответе scan"},
                "no_nmap": {"type": "boolean", "description": "Не использовать nmap/arp-scan, только встроенные методы"},
            },
            ["action"],
        ),
        f(
            "router",
            "Управление роутером. action=save — сохранить параметры (type=keenetic|openwrt, url "
            "или host, username, password; для OpenWrt Wi-Fi/гостевой сети также ssh_user/"
            "ssh_password или ssh_host; пароли хранятся локально в devices.json с правами 600 и "
            "не выводятся). Действия: status, clients (список подключённых клиентов), wifi_list, "
            "wifi_on, wifi_off, wifi_toggle, wifi_restart (интерфейс interface), guest_on/guest_off "
            "(ssid или interface/guest_interface), reboot (delay), remove. Поддерживаются Keenetic "
            "RCI и OpenWrt ubus + SSH.",
            {
                "action": {"type": "string", "enum": ["save", "status", "clients", "wifi_list", "wifi_on", "wifi_off", "wifi_toggle", "wifi_restart", "guest_on", "guest_off", "reboot", "remove"], "description": "Действие"},
                "type": {"type": "string", "enum": ["keenetic", "openwrt"], "description": "Тип роутера"},
                "url": {"type": "string", "description": "Базовый URL роутера (например http://192.168.1.1)"},
                "host": {"type": "string", "description": "IP/имя роутера (если не указан url)"},
                "port": {"type": "integer", "description": "Порт веб-интерфейса"},
                "username": {"type": "string", "description": "Логин роутера"},
                "password": {"type": "string", "description": "Пароль роутера (не выводится в ответах)"},
                "insecure": {"type": "boolean", "description": "Не проверять HTTPS-сертификат"},
                "transport": {"type": "string", "enum": ["auto", "ubus", "ssh", "rci"], "description": "Транспорт для OpenWrt"},
                "ssh_host": {"type": "string", "description": "Имя сохранённого SSH-хоста роутера (или адрес)"},
                "ssh_user": {"type": "string", "description": "Пользователь SSH для OpenWrt"},
                "ssh_password": {"type": "string", "description": "Пароль SSH для OpenWrt (не выводится)"},
                "ssh_key": {"type": "string", "description": "Путь к SSH-ключу для OpenWrt"},
                "ssh_port": {"type": "integer", "description": "Порт SSH (по умолчанию 22)"},
                "interface": {"type": "string", "description": "Имя Wi-Fi интерфейса/секции"},
                "guest_interface": {"type": "string", "description": "Интерфейс/секция гостевой сети"},
                "guest_ssid": {"type": "string", "description": "SSID гостевой сети"},
                "ssid": {"type": "string", "description": "SSID гостевой сети для guest_on/off"},
                "all": {"type": "boolean", "description": "Показать всех клиентов, включая неактивных"},
                "delay": {"type": "integer", "description": "Задержка перезагрузки OpenWrt, секунды"},
            },
            ["action"],
        ),
        f(
            "ssh",
            "SSH/Telnet-подключение и выполнение команд на другом устройстве. action=hosts "
            "(сохранённые хосты), save (name/alias, host или user@host, protocol=ssh|telnet, "
            "port, user, password или key — пароль хранится только локально), remove, run "
            "(выполнить command на хосте из host/alias или параметров; можно stdin), test "
            "(проверить подключение; по умолчанию echo ornit-ok). Пароль OpenSSH передаётся "
            "через SSH_ASKPASS и не попадает в аргументы командной строки.",
            {
                "action": {"type": "string", "enum": ["hosts", "save", "remove", "run", "test"], "description": "Действие"},
                "name": {"type": "string", "description": "Имя/alias сохраняемого или выбранного хоста"},
                "alias": {"type": "string", "description": "То же, что name"},
                "host": {"type": "string", "description": "Адрес устройства (можно user@host, .local, IP)"},
                "user": {"type": "string", "description": "Имя пользователя"},
                "protocol": {"type": "string", "enum": ["ssh", "telnet"], "description": "Протокол (по умолчанию ssh)"},
                "port": {"type": "integer", "description": "Порт (по умолчанию 22 или 23)"},
                "password": {"type": "string", "description": "Пароль (не выводится в ответах)"},
                "key": {"type": "string", "description": "Путь к приватному SSH-ключу"},
                "command": {"type": "string", "description": "Команда для выполнения (run)"},
                "stdin": {"type": "string", "description": "Текст, передаваемый в stdin команды"},
                "timeout": {"type": "integer", "description": "Таймаут, секунды"},
            },
            ["action"],
        ),
        f(
            "smarthome",
            "Умный дом: Home Assistant (REST API), MQTT и Zigbee2MQTT. action=save (ha_url + "
            "ha_token и/или mqtt_host, mqtt_port, mqtt_username, mqtt_password, mqtt_tls, "
            "zigbee_prefix; секреты хранятся локально и не выводятся), status, remove, devices "
            "(список сущностей: domain, query, limit), get (entity_id), turn_on/turn_off/toggle "
            "(entity_id/entities), set (свет: brightness 0–100, color_temp_k, color_temp, "
            "rgb_color; климат: temperature, mode; шторы: position; медиаплеер: volume, source; "
            "вентилятор: percentage), service (domain, service, entity_id, data — любые сервисы "
            "Home Assistant, например scene.turn_on), mqtt_publish (topic, payload, qos, retain), "
            "mqtt_subscribe (topic, timeout, count), zigbee_set и zigbee_get (device/name, state, "
            "brightness, color_temp_k, position, temperature, mode, data).",
            {
                "action": {"type": "string", "enum": ["save", "status", "remove", "devices", "get", "turn_on", "turn_off", "toggle", "set", "service", "mqtt_publish", "mqtt_subscribe", "zigbee_set", "zigbee_get"], "description": "Действие"},
                "backend": {"type": "string", "enum": ["homeassistant", "mqtt", "zigbee"], "description": "Бэкенд для save/remove"},
                "ha_url": {"type": "string", "description": "URL Home Assistant (например http://homeassistant:8123)"},
                "ha_token": {"type": "string", "description": "Долгоживущий токен Home Assistant (не выводится)"},
                "mqtt_host": {"type": "string", "description": "Адрес MQTT-брокера"},
                "mqtt_port": {"type": "integer", "description": "Порт MQTT (1883 / 8883 для TLS)"},
                "mqtt_username": {"type": "string", "description": "Логин MQTT"},
                "mqtt_password": {"type": "string", "description": "Пароль MQTT (не выводится)"},
                "mqtt_tls": {"type": "boolean", "description": "Использовать TLS для MQTT"},
                "zigbee_prefix": {"type": "string", "description": "Префикс топиков Zigbee2MQTT (по умолчанию zigbee2mqtt)"},
                "insecure": {"type": "boolean", "description": "Не проверять HTTPS/TLS-сертификаты"},
                "entity_id": {"type": "string", "description": "ID сущности Home Assistant, например light.kitchen"},
                "entities": {"type": "array", "items": {"type": "string"}, "description": "Несколько entity_id"},
                "domain": {"type": "string", "description": "Домен сущностей (light, switch, sensor...) или домен сервиса"},
                "service": {"type": "string", "description": "Сервис Home Assistant или имя сервиса для action=service"},
                "data": {"type": "object", "description": "Дополнительные данные сервиса/устройства"},
                "query": {"type": "string", "description": "Поиск по имени/ID сущности для devices"},
                "limit": {"type": "integer", "description": "Максимум сущностей в devices"},
                "brightness": {"type": "number", "description": "Яркость света 0–100%"},
                "color_temp_k": {"type": "integer", "description": "Цветовая температура в кельвинах"},
                "color_temp": {"type": "integer", "description": "Цветовая температура в mired (Home Assistant/Zigbee)"},
                "rgb_color": {"type": "array", "items": {"type": "integer"}, "description": "Цвет RGB [r,g,b]"},
                "temperature": {"type": "number", "description": "Целевая температура климата"},
                "mode": {"type": "string", "description": "Режим климата/термостата (heat, cool, off...)"},
                "position": {"type": "integer", "description": "Положение штор/жалюзи 0–100"},
                "volume": {"type": "number", "description": "Громкость медиаплеера 0–100"},
                "source": {"type": "string", "description": "Источник медиаплеера"},
                "percentage": {"type": "integer", "description": "Скорость вентилятора 0–100"},
                "transition": {"type": "number", "description": "Плавный переход, секунды"},
                "state": {"type": "string", "description": "Состояние для zigbee_set (on/off/toggle) или switch"},
                "device": {"type": "string", "description": "Имя Zigbee-устройства (friendly_name)"},
                "topic": {"type": "string", "description": "MQTT-топик"},
                "payload": {"type": "string", "description": "Полезная нагрузка MQTT (строка или JSON)"},
                "qos": {"type": "integer", "description": "MQTT QoS 0 или 1"},
                "retain": {"type": "boolean", "description": "MQTT retain"},
                "count": {"type": "integer", "description": "Сколько MQTT-сообщений ждать"},
                "timeout": {"type": "integer", "description": "Таймаут, секунды"},
            },
            ["action"],
        ),
        f(
            "tv",
            "Телевизоры, колонки и медиаустройства. action=discover (SSDP/DLNA + mDNS/Chromecast "
            "в локальной сети: protocol=all|ssdp|avahi, timeout), devices (сохранённые), save "
            "(name, type=dlna|chromecast|ir|cec; для dlna — url/location XML-описания, для "
            "chromecast — host/port 8009, для ir — remote, для cec — cec_device 0–15), remove, "
            "status, cast (url медиафайла/потока, title, mime; DLNA/Chromecast), play, pause, "
            "stop, next, previous, seek (time ЧЧ:ММ:СС или seconds), volume_get, volume_set "
            "(volume 0–100), volume_up/down (step), mute, unmute, key (кнопка пульта), ir_send "
            "(remote, command), ir_list (remote), cec_send (command для cec-client, device_id). "
            "Локальный файл для DLNA/Chromecast нужно предварительно опубликовать по HTTP.",
            {
                "action": {"type": "string", "enum": ["discover", "devices", "save", "remove", "status", "cast", "play", "pause", "stop", "next", "previous", "seek", "volume_get", "volume_set", "volume_up", "volume_down", "mute", "unmute", "key", "ir_send", "ir_list", "cec_send", "power_on", "power_off"], "description": "Действие"},
                "device": {"type": "string", "description": "Имя сохранённого устройства, target для Ir/CEC или имя для save"},
                "name": {"type": "string", "description": "Имя устройства (при save) / target"},
                "target": {"type": "string", "description": "Имя сохранённого устройства"},
                "type": {"type": "string", "enum": ["dlna", "chromecast", "ir", "cec"], "description": "Тип устройства"},
                "url": {"type": "string", "description": "URL XML-описания DLNA или медиапотока для cast"},
                "location": {"type": "string", "description": "То же, что url для DLNA"},
                "uri": {"type": "string", "description": "URL медиа для cast"},
                "media": {"type": "string", "description": "URL медиа для cast"},
                "host": {"type": "string", "description": "IP/имя Chromecast или DLNA"},
                "port": {"type": "integer", "description": "Порт (Chromecast 8009)"},
                "protocol": {"type": "string", "enum": ["all", "ssdp", "avahi"], "description": "Метод обнаружения"},
                "remote": {"type": "string", "description": "Имя ИК-пульта для irsend"},
                "command": {"type": "string", "description": "Команда ИК/CEC/key"},
                "key": {"type": "string", "description": "Кнопка пульта: power_on, power_off, volume_up, volume_down, mute, play, pause, stop, next, previous..."},
                "cec_device": {"type": "integer", "description": "Логический адрес HDMI-CEC (по умолчанию 0)"},
                "device_id": {"type": "integer", "description": "Логический адрес HDMI-CEC"},
                "title": {"type": "string", "description": "Название медиа"},
                "mime": {"type": "string", "description": "MIME-тип медиа"},
                "volume": {"type": "number", "description": "Громкость 0–100 или значение volume_set"},
                "step": {"type": "integer", "description": "Шаг изменения громкости"},
                "time": {"type": "string", "description": "Позиция для seek в формате ЧЧ:ММ:СС"},
                "position": {"type": "string", "description": "Позиция для seek"},
                "seconds": {"type": "number", "description": "Позиция для seek в секундах"},
                "timeout": {"type": "integer", "description": "Таймаут, секунды"},
            },
            ["action"],
        ),
        f(
            "bluetooth",
            "Bluetooth: наушники, колонки и передача файлов. action=status (контроллер, включён ли, "
            "подключённые устройства), devices (известные устройства, query/limit), scan (timeout), "
            "info, pair (device), connect/disconnect (device — MAC или имя; можно подключить "
            "наушники/колонку), trust/untrust, remove, power_on/power_off, send (file/path на "
            "устройство по Bluetooth), receive (подготовить приём файлов с телефона в "
            "workspace/bluetooth; нужен obexd/bluez-obex), save_alias/remove_alias/aliases "
            "(псевдонимы имён устройств).",
            {
                "action": {"type": "string", "enum": ["status", "devices", "scan", "info", "pair", "connect", "disconnect", "trust", "untrust", "remove", "power_on", "power_off", "send", "receive", "save_alias", "remove_alias", "aliases"], "description": "Действие"},
                "device": {"type": "string", "description": "MAC-адрес или имя Bluetooth-устройства"},
                "name": {"type": "string", "description": "Имя устройства или псевдонима"},
                "mac": {"type": "string", "description": "MAC-адрес устройства"},
                "file": {"type": "string", "description": "Файл для отправки по Bluetooth"},
                "path": {"type": "string", "description": "Путь к файлу или папке приёма"},
                "timeout": {"type": "integer", "description": "Таймаут сканирования/подключения, секунды"},
                "query": {"type": "string", "description": "Фильтр списка устройств"},
                "limit": {"type": "integer", "description": "Максимум устройств в списке"},
                "connect": {"type": "boolean", "description": "После pair сразу подключиться"},
                "force": {"type": "boolean", "description": "Подключать без проверки сопряжения"},
                "alias": {"type": "string", "description": "Псевдоним имени устройства"},
                "address": {"type": "string", "description": "MAC-адрес для сохранения псевдонима"},
            },
            ["action"],
        ),
        f(
            "transfer",
            "Передача файлов на телефон/ТВ/другой ПК и обратно. Бэкенды: KDE Connect "
            "(kdeconnect-cli), ADB (adb push/pull), SMB (smbclient), SCP (scp). action=backends "
            "(доступные утилиты и устройства), targets (сохранённые цели), save (name, "
            "type=kdeconnect|adb|smb|scp; adb — serial, remote_dir; smb — host, share, user, "
            "password, domain, remote_dir; scp — host, user, password/key, port, remote_dir), "
            "remove, send (target, file/files/path; remote — путь на устройстве), receive "
            "(target, remote — что скачать; dest/output — куда сохранить, по умолчанию "
            "workspace/transfers/). Пароли хранятся только локально и не выводятся. KDE Connect "
            "принимает файлы с телефона через «Поделиться» на телефоне.",
            {
                "action": {"type": "string", "enum": ["backends", "targets", "save", "remove", "send", "receive"], "description": "Действие"},
                "target": {"type": "string", "description": "Имя сохранённой цели передачи"},
                "name": {"type": "string", "description": "Имя цели при save"},
                "type": {"type": "string", "enum": ["kdeconnect", "adb", "smb", "scp"], "description": "Тип передачи"},
                "host": {"type": "string", "description": "Хост для SMB/SCP"},
                "share": {"type": "string", "description": "SMB-папка (share)"},
                "user": {"type": "string", "description": "Пользователь SMB/SCP"},
                "username": {"type": "string", "description": "То же, что user"},
                "password": {"type": "string", "description": "Пароль (не выводится)"},
                "domain": {"type": "string", "description": "Домен SMB"},
                "port": {"type": "integer", "description": "Порт SMB/SCP"},
                "remote_dir": {"type": "string", "description": "Папка назначения по умолчанию на удалённом устройстве"},
                "serial": {"type": "string", "description": "Serial ADB (если подключено несколько устройств)"},
                "device_id": {"type": "string", "description": "ID устройства KDE Connect"},
                "key": {"type": "string", "description": "SSH-ключ для SCP"},
                "file": {"type": "string", "description": "Файл или папка для отправки"},
                "files": {"type": "array", "items": {"type": "string"}, "description": "Несколько файлов для отправки"},
                "path": {"type": "string", "description": "Путь к файлу или папке"},
                "remote": {"type": "string", "description": "Удалённый путь для send/receive"},
                "remote_path": {"type": "string", "description": "То же, что remote"},
                "dest": {"type": "string", "description": "Куда сохранить скачанный файл/папку"},
                "output": {"type": "string", "description": "То же, что dest"},
                "timeout": {"type": "integer", "description": "Таймаут передачи, секунды"},
                "recursive": {"type": "boolean", "description": "Скачивать папку рекурсивно (SCP)"},
            },
            ["action"],
        ),
    ]


SCHEMAS = get_schemas()


def action_label(name: str, args: dict) -> str:
    args = args if isinstance(args, dict) else {}
    a = str(args.get("action") or "").strip().lower()
    if name == "network":
        if a in ("scan", "discover", "devices", "scan_network", "кто_в_сети", "скан"):
            return "сканирую локальную сеть"
        if a in ("ports", "port_scan", "scan_ports", "порты"):
            t = args.get("target") or args.get("host") or args.get("ip") or ""
            return "проверяю открытые порты" + (f" {t}" if t else "")
        if a in ("neighbors", "arp", "соседи"):
            return "смотрю соседей в сети"
        if a in ("resolve", "lookup", "dns", "найти"):
            return "определяю адрес устройства"
        return "смотрю состояние сети"
    if name == "router":
        labels = {
            "save": "сохраняю настройки роутера", "configure": "сохраняю настройки роутера",
            "status": "смотрю состояние роутера", "info": "смотрю состояние роутера",
            "clients": "смотрю клиентов роутера", "devices": "смотрю клиентов роутера",
            "wifi_list": "смотрю Wi-Fi сети роутера", "wifi": "смотрю Wi-Fi сети роутера",
            "wifi_on": "включаю Wi-Fi на роутере", "wifi_off": "выключаю Wi-Fi на роутере",
            "wifi_toggle": "переключаю Wi-Fi на роутере", "wifi_restart": "перезапускаю Wi-Fi на роутере",
            "wifi_reload": "перезапускаю Wi-Fi на роутере", "guest_on": "включаю гостевой Wi-Fi",
            "guest_off": "выключаю гостевой Wi-Fi", "reboot": "перезагружаю роутер",
            "restart": "перезагружаю роутер", "remove": "удаляю настройки роутера",
        }
        return labels.get(a, "управляю роутером")
    if name == "ssh":
        if a in ("run", "exec", "command", "cmd", "execute", "выполнить", "команда"):
            h = args.get("host") or args.get("alias") or args.get("name") or ""
            return "выполняю команду по SSH/Telnet" + (f" на {h}" if h else "")
        if a in ("test", "check", "ping", "проверить", "connect"):
            return "проверяю SSH/Telnet-подключение"
        if a in ("save", "add", "configure", "сохранить"):
            return "сохраняю SSH/Telnet-хост"
        if a in ("remove", "delete", "удалить"):
            return "удаляю SSH/Telnet-хост"
        return "смотрю сохранённые SSH/Telnet-хосты"
    if name == "smarthome":
        labels = {
            "save": "сохраняю настройки умного дома", "configure": "сохраняю настройки умного дома",
            "status": "смотрю состояние умного дома", "devices": "смотрю устройства умного дома",
            "get": "смотрю датчик/состояние", "turn_on": "включаю устройство умного дома",
            "on": "включаю устройство умного дома", "turn_off": "выключаю устройство умного дома",
            "off": "выключаю устройство умного дома", "toggle": "переключаю устройство умного дома",
            "set": "настраиваю устройство умного дома", "service": "вызываю сценарий/сервис Home Assistant",
            "mqtt_publish": "отправляю MQTT-команду", "mqtt_subscribe": "читаю MQTT-топик",
            "zigbee_set": "управляю Zigbee-устройством", "zigbee_get": "смотрю Zigbee-устройство",
            "remove": "удаляю настройки умного дома",
        }
        return labels.get(a, "управляю умным домом")
    if name == "tv":
        t = args.get("device") or args.get("target") or args.get("name") or ""
        suffix = f" {t}" if t and a not in ("save", "discover", "ir_send", "cec_send") else ""
        if a in ("discover", "scan", "find", "search", "найти", "поиск"):
            return "ищу телевизоры и колонки"
        if a in ("devices", "list", "устройства"):
            return "смотрю сохранённые ТВ и колонки"
        if a in ("save", "add", "сохранить"):
            return "сохраняю устройство ТВ/колонки"
        if a in ("remove", "delete", "удалить"):
            return "удаляю устройство ТВ/колонки"
        if a in ("cast", "open", "play_url", "media"):
            return "запускаю медиа на устройстве" + suffix
        if a in ("status", "info", "state", "статус"):
            return "смотрю состояние устройства" + suffix
        if a in ("volume_get", "volume_set", "volume", "volume_up", "volume_down", "mute", "unmute"):
            return "меняю громкость" + suffix
        if a in ("ir_send", "ir_list", "cec_send"):
            return "отправляю команду пульта"
        if a.startswith("volume"):
            return "меняю громкость" + suffix
        return "управляю телевизором/колонкой" + suffix
    if name == "bluetooth":
        if a in ("status", "show", "info", "статус"):
            return "смотрю состояние Bluetooth"
        if a in ("devices", "list", "устройства"):
            return "смотрю Bluetooth-устройства"
        if a in ("scan", "discover", "поиск", "сканировать"):
            return "сканирую Bluetooth-устройства"
        if a in ("pair", "сопрячь", "спарить"):
            return "сопрягаю Bluetooth-устройство"
        if a in ("connect", "подключить"):
            return "подключаю Bluetooth-устройство"
        if a in ("disconnect", "отключить"):
            return "отключаю Bluetooth-устройство"
        if a in ("send", "send_file", "отправить", "передать"):
            return "отправляю файл по Bluetooth"
        if a in ("receive", "accept", "принять"):
            return "готовлю приём файлов по Bluetooth"
        if a == "power_on":
            return "включаю Bluetooth"
        if a == "power_off":
            return "выключаю Bluetooth"
        return "управляю Bluetooth"
    if name == "transfer":
        t = args.get("target") or args.get("name") or ""
        suffix = f" ({t})" if t else ""
        if a in ("send", "upload", "push", "copy", "отправить", "передать", "загрузить"):
            return "передаю файл" + suffix
        if a in ("receive", "download", "pull", "fetch", "скачать", "получить"):
            return "скачиваю файл" + suffix
        if a in ("save", "add", "configure", "сохранить"):
            return "сохраняю цель передачи файлов"
        if a in ("remove", "delete", "удалить"):
            return "удаляю цель передачи файлов"
        if a in ("targets", "list", "цели"):
            return "смотрю цели передачи файлов"
        return "проверяю способы передачи файлов"
    return f"инструмент {name}"


_EXECUTORS = {
    "network": _tool_network,
    "router": _tool_router,
    "ssh": _tool_ssh,
    "smarthome": _tool_smarthome,
    "tv": _tool_tv,
    "bluetooth": _tool_bluetooth,
    "transfer": _tool_transfer,
}


def execute_tool(name: str, args: dict | None = None) -> dict:
    args = args if isinstance(args, dict) else {}
    fn = _EXECUTORS.get(name)
    if fn is None:
        return {"ok": False, "error": f"неизвестный инструмент устройств: {name}"}
    try:
        res = fn(args)
        return res if isinstance(res, dict) else {"ok": True, "result": res}
    except SystemToolError as e:
        return {"ok": False, "error": str(e)}
    except Exception as e:
        return {"ok": False, "error": f"ошибка инструмента {name}: {e}"}
