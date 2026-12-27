"""33. Звонки и SMS через телефон: KDE Connect / ADB / Termux."""
from __future__ import annotations

import datetime as _dt
import json
import re
import shlex

from ._common import (
    CommToolError, clean_phone, clean_text, config_path, is_phone_like, load_config,
    save_config, _CONFIG_LOCK, _run, _which,
)
from system_tools import _as_int, _trim, _truthy


def _phone_cfg(cfg: dict) -> dict:
    v = cfg.get("phone")
    return v if isinstance(v, dict) else {}


def _kde_devices() -> list[dict]:
    exe = _which("kdeconnect-cli")
    if not exe:
        return []
    try:
        r = _run([exe, "-l"], timeout=8)
    except Exception:
        return []
    devices = []
    for line in (r.stdout or "").splitlines():
        line = line.strip()
        if not line.startswith("-"):
            continue
        body = line.lstrip("-").strip()
        m = re.match(r"^(.*?):\s*([A-Za-z0-9_.:-]+)(?:\s*\((.*)\))?\s*$", body)
        if m:
            status = (m.group(3) or "").strip()
            devices.append({"name": m.group(1).strip(), "id": m.group(2).strip(),
                            "status": status or None,
                            "connected": "connected" in status.lower() and "disconnected" not in status.lower(),
                            "paired": "paired" in status.lower()})
        else:
            devices.append({"name": body, "id": None, "status": None, "connected": False, "paired": False})
    return devices


def _adb_devices() -> list[dict]:
    exe = _which("adb")
    if not exe:
        return []
    try:
        r = _run([exe, "devices", "-l"], timeout=10)
    except Exception:
        return []
    out = []
    for line in (r.stdout or "").splitlines():
        line = line.strip()
        if not line or line.lower().startswith("list of devices") or line.startswith("*"):
            continue
        parts = line.split()
        if len(parts) < 2:
            continue
        serial, state = parts[0], parts[1]
        if not serial.startswith("-") and any(c in serial for c in " \t\r\n\x00"):
            continue
        info = {"serial": serial, "state": state}
        for tok in parts[2:]:
            if ":" in tok:
                k, v = tok.split(":", 1)
                info[k] = v
        out.append(info)
    return out


def _public_cfg(cfg: dict) -> dict:
    p = _phone_cfg(cfg)
    return {k: p.get(k) for k in ("name", "device_id", "serial", "backend") if p.get(k) is not None}


def _save(cfg: dict, args: dict) -> dict:
    p = dict(_phone_cfg(cfg))
    for src, dst, limit in (("device_id", "device_id", 128), ("kde_id", "device_id", 128),
                            ("serial", "serial", 128), ("name", "name", 128)):
        if src in args and args[src] not in (None, ""):
            val = clean_text(args[src], limit)
            if any(c in val for c in "\r\n\x00\t ") and dst in ("device_id", "serial"):
                raise CommToolError(f"некорректное значение {src}")
            if dst == "device_id" and not re.fullmatch(r"[A-Za-z0-9_.:-]+", val):
                raise CommToolError(f"некорректный device_id: {val!r}")
            if dst == "serial" and (val.startswith("-") or any(c in val for c in " \t\r\n\x00")):
                raise CommToolError(f"некорректный serial ADB: {val!r}")
            p[dst] = val
    if args.get("backend") not in (None, ""):
        b = str(args.get("backend")).strip().lower()
        if b in ("kde", "kdeconnect", "gsconnect"):
            b = "kdeconnect"
        if b not in ("auto", "kdeconnect", "adb", "termux"):
            raise CommToolError("backend должен быть auto, kdeconnect или adb")
        p["backend"] = b
    if not p:
        raise CommToolError("укажите device_id (KDE Connect) или serial (ADB)")
    cfg["phone"] = p
    return {"ok": True, "action": "save", "phone": _public_cfg(cfg), "path": config_path(),
            "message": "настройки телефона сохранены"}


def _remove(cfg: dict, args: dict) -> dict:
    cfg.pop("phone", None)
    return {"ok": True, "action": "remove", "message": "настройки телефона удалены"}


def _resolve_kde_device(cfg: dict, args: dict) -> dict:
    devices = _kde_devices()
    if not _which("kdeconnect-cli"):
        raise CommToolError("kdeconnect-cli не найден (установите kdeconnect)")
    if not devices:
        raise CommToolError("KDE Connect не видит устройств (подключите телефон в KDE Connect/GSConnect)")
    p = _phone_cfg(cfg)
    want = args.get("device_id") or args.get("device") or args.get("name") or p.get("device_id")
    if want not in (None, ""):
        w = str(want).lower()
        for d in devices:
            if str(d.get("id") or "").lower() == w or str(d.get("name") or "").lower() == w:
                return d
        raise CommToolError("устройство KDE Connect не найдено: " + str(want))
    connected = [d for d in devices if d.get("connected")]
    pool = connected or devices
    if len(pool) == 1:
        return pool[0]
    raise CommToolError("несколько устройств KDE Connect — сохраните device_id (phone action=save device_id=...) "
                        "или передайте device_id")


def _resolve_adb_serial(cfg: dict, args: dict) -> str:
    exe = _which("adb")
    if not exe:
        raise CommToolError("adb не найден (установите android-tools-adb / platform-tools)")
    devices = _adb_devices()
    p = _phone_cfg(cfg)
    want = args.get("serial") or args.get("device_id") or p.get("serial")
    if want not in (None, ""):
        w = str(want)
        for d in devices:
            if d.get("serial") == w:
                if d.get("state") != "device":
                    raise CommToolError(f"ADB-устройство {w} не авторизовано (состояние {d.get('state')}); "
                                        "подтвердите отладку по USB на телефоне")
                return w
        raise CommToolError(f"ADB-устройство не найдено: {w}")
    ok = [d for d in devices if d.get("state") == "device"]
    if len(ok) == 1:
        return ok[0]["serial"]
    if not ok:
        if any(d.get("state") == "unauthorized" for d in devices):
            raise CommToolError("ADB-устройство не авторизовано: подтвердите отладку по USB на телефоне")
        raise CommToolError("ADB-устройств не найдено (подключите телефон по USB или включите wireless ADB)")
    raise CommToolError("подключено несколько ADB-устройств — укажите serial")


def _adb_shell(serial: str, cmd: str, timeout: int = 25):
    adb = _which("adb")
    if not adb:
        raise CommToolError("adb не найден")
    return _run([adb, "-s", serial, "shell", cmd], timeout=timeout)


def _termux_available(serial: str) -> bool:
    try:
        r = _adb_shell(serial, "command -v termux-sms-send", timeout=10)
        return r.returncode == 0 and bool((r.stdout or "").strip())
    except Exception:
        return False


def _parse_content_rows(text: str) -> list[dict]:
    rows = []
    current = None
    for line in (text or "").splitlines():
        if line.startswith("Row:"):
            if current is not None:
                rows.append(current)
            current = {}
            rest = clean_text(line[4:], 20000)
            # после Row: N идут key=value, разделённые ', '
            rest = re.sub(r"^\d+\s+", "", rest)
            parts = re.split(r", (?=[A-Za-z_][A-Za-z0-9_]*=)", rest)
            for part in parts:
                if "=" in part:
                    k, v = part.split("=", 1)
                    k = k.strip()
                    if k.isdigit() and not current:
                        continue
                    current[k] = v
        elif current is not None and line.strip():
            # продолжение значения с переводом строки
            last_key = next(reversed(current), None)
            if last_key:
                current[last_key] += "\n" + line
    if current is not None:
        rows.append(current)
    return rows


def _contacts(serial: str, args: dict) -> dict:
    query = clean_text(args.get("query") or args.get("q") or args.get("name"), 120)
    limit = _as_int(args.get("limit") or 20, 20, 1, 100)
    r = _adb_shell(serial, "content query --uri content://com.android.contacts/data/phones "
                           "--projection display_name:data1", timeout=25)
    if r.returncode != 0:
        msg = _trim((r.stderr or r.stdout or ""), 500)
        raise CommToolError("не удалось получить контакты телефона (нужен доступ ADB к контактам): " + msg)
    rows = _parse_content_rows(r.stdout or "")
    out = []
    seen = set()
    ql = query.lower()
    qdig = re.sub(r"\D", "", query)
    for row in rows:
        name = clean_text(row.get("display_name"), 120)
        phone = clean_text(row.get("data1"), 64)
        if not phone:
            continue
        if ql and ql not in name.lower() and not (qdig and qdig in re.sub(r"\D", "", phone)):
            continue
        key = (name, re.sub(r"\D", "", phone))
        if key in seen:
            continue
        seen.add(key)
        out.append({"name": name or None, "phone": phone})
        if len(out) >= limit:
            break
    return {"ok": True, "action": "contacts", "query": query or None,
            "count": len(out), "contacts": out,
            "message": "контакты не найдены" if not out else None}


def _resolve_recipient(cfg: dict, args: dict, field: str = "to") -> tuple[str, str | None]:
    raw = args.get(field) or args.get("number") or args.get("recipient") or args.get("contact")
    if raw in (None, ""):
        raise CommToolError("укажите номер или имя контакта (to)")
    s = str(raw).strip()
    if is_phone_like(s):
        return clean_phone(s), None
    # ищем контакт по имени через ADB
    serial = _resolve_adb_serial(cfg, args)
    res = _contacts(serial, {"query": s, "limit": 10})
    matches = res.get("contacts") or []
    exact = [c for c in matches if str(c.get("name") or "").strip().lower() == s.lower()]
    if len(exact) == 1:
        return clean_phone(exact[0]["phone"]), exact[0]["name"]
    if len(matches) == 1:
        return clean_phone(matches[0]["phone"]), matches[0].get("name")
    if not matches:
        raise CommToolError(f"контакт не найден: {s}")
    names = ", ".join(f"{c.get('name') or '?'} ({c.get('phone')})" for c in matches[:5])
    raise CommToolError(f"найдено несколько контактов: {names} — укажите номер телефона")


def _decode_termux_sms(data, chat: str | None) -> list[dict]:
    out = []
    for m in data if isinstance(data, list) else []:
        if not isinstance(m, dict):
            continue
        typ = m.get("type")
        folder = {"1": "inbox", "2": "sent", "3": "draft", 1: "inbox", 2: "sent", 3: "draft",
                  "inbox": "inbox", "sent": "sent", "draft": "draft"}.get(typ, str(typ or "inbox"))
        addr = str(m.get("address") or m.get("number") or "")
        body = str(m.get("body") or "")
        if chat and chat.lower() not in addr.lower():
            continue
        ts = m.get("date") or m.get("normalized_date")
        iso = None
        try:
            if isinstance(ts, (int, float)):
                n = float(ts)
                if n > 1e12:
                    n /= 1000.0
                iso = _dt.datetime.fromtimestamp(n, tz=_dt.timezone.utc).isoformat()
            elif ts:
                iso = str(ts)
        except Exception:
            iso = str(ts) if ts else None
        out.append({"id": m.get("id") or m.get("_id"), "address": addr, "body": body[:4000],
                    "date": iso, "folder": folder, "read": bool(m.get("read"))})
    return out


def _sms_list(cfg: dict, args: dict) -> dict:
    serial = _resolve_adb_serial(cfg, args)
    folder_raw = str(args.get("folder") or args.get("box") or "inbox").strip().lower()
    aliases = {"inbox": "inbox", "входящие": "inbox", "sent": "sent", "отправленные": "sent",
               "draft": "draft", "drafts": "draft", "черновики": "draft", "all": "all", "все": "all"}
    folder = aliases.get(folder_raw, folder_raw)
    if folder not in ("inbox", "sent", "draft", "all"):
        raise CommToolError("folder должен быть inbox, sent, draft или all")
    limit = _as_int(args.get("limit") or args.get("count") or 10, 10, 1, 50)
    query = clean_text(args.get("query") or args.get("q") or args.get("address"), 120)
    want_id = clean_text(args.get("id") or args.get("uid"), 32)
    msgs: list[dict] = []
    err = None
    # 1) Termux API (если установлен в Termux на телефоне)
    try:
        r = _adb_shell(serial, "termux-sms-list -l 100", timeout=25)
        if r.returncode == 0 and (r.stdout or "").strip().startswith("["):
            try:
                data = json.loads(r.stdout)
                msgs = _decode_termux_sms(data, None)
            except Exception:
                msgs = []
    except Exception:
        msgs = []
    if not msgs:
        uris = {"inbox": "content://sms/inbox", "sent": "content://sms/sent",
                "draft": "content://sms/draft", "all": "content://sms"}
        cmd = ('content query --uri ' + uris[folder] +
               ' --projection _id:address:body:date:read --sort "date DESC"')
        r = _adb_shell(serial, cmd, timeout=30)
        if r.returncode != 0:
            err = _trim((r.stderr or r.stdout or ""), 500)
            raise CommToolError("не удалось прочитать SMS через ADB (нужен доступ к SMS или Termux API): " + err)
        rows = _parse_content_rows(r.stdout or "")
        for row in rows:
            addr = str(row.get("address") or "")
            body = str(row.get("body") or "")
            sid = row.get("_id") or row.get("id")
            ts = row.get("date")
            iso = None
            try:
                if ts:
                    n = float(ts)
                    if n > 1e12:
                        n /= 1000.0
                    iso = _dt.datetime.fromtimestamp(n, tz=_dt.timezone.utc).isoformat()
            except Exception:
                iso = str(ts) if ts else None
            msgs.append({"id": sid, "address": addr, "body": body[:4000], "date": iso,
                         "folder": folder, "read": str(row.get("read", "0")) in ("1", "true", "True")})
    if folder != "all":
        msgs = [m for m in msgs if m.get("folder") == folder]
    if want_id:
        msgs = [m for m in msgs if str(m.get("id")) == want_id]
    if query:
        ql = query.lower()
        qd = re.sub(r"\D", "", query)
        msgs = [m for m in msgs if ql in str(m.get("address") or "").lower()
                or ql in str(m.get("body") or "").lower()
                or (qd and qd in re.sub(r"\D", "", str(m.get("address") or "")))]
    msgs = msgs[:limit]
    return {"ok": True, "action": "sms_list", "folder": folder, "count": len(msgs),
            "messages": msgs, "message": "SMS не найдены" if not msgs else None}


def _sms_send(cfg: dict, args: dict) -> dict:
    to, contact_name = _resolve_recipient(cfg, args, "to")
    text = str(args.get("text") if "text" in args else (args.get("message") or (args.get("body") or ""))).strip()
    if not text:
        raise CommToolError("не указан текст SMS (text)")
    if len(text) > 2000:
        raise CommToolError("SMS слишком длинное (максимум 2000 символов)")
    if "\x00" in text:
        raise CommToolError("некорректный текст SMS")
    backend = str(args.get("backend") or _phone_cfg(cfg).get("backend") or "auto").strip().lower()
    if backend in ("kde", "kdeconnect", "gsconnect"):
        backend = "kdeconnect"
    if backend not in ("auto", "kdeconnect", "termux", "adb"):
        raise CommToolError("backend должен быть auto, kdeconnect, termux или adb")
    errors = []
    if backend in ("auto", "termux", "adb"):
        try:
            serial = _resolve_adb_serial(cfg, args)
            if _termux_available(serial):
                cmd = f"termux-sms-send -n {shlex.quote(to)} {shlex.quote(text)}"
                r = _adb_shell(serial, cmd, timeout=30)
                if r.returncode == 0:
                    return {"ok": True, "action": "sms_send", "sent": True, "backend": "termux",
                            "to": to, "contact": contact_name, "text": text,
                            "message": "SMS отправлено через Termux API"}
                errors.append("termux-sms-send: " + _trim((r.stderr or r.stdout or ""), 400))
            else:
                errors.append("Termux API (termux-sms-send) на телефоне не найден")
            if backend in ("adb", "auto") and _truthy(args.get("composer"), False):
                cmd = ("am start -a android.intent.action.SENDTO -d "
                       + shlex.quote("sms:" + to) + " --es sms_body " + shlex.quote(text))
                r = _adb_shell(serial, cmd, timeout=20)
                if r.returncode == 0:
                    return {"ok": True, "action": "sms_send", "sent": False, "composer_opened": True,
                            "backend": "adb", "to": to, "contact": contact_name, "text": text,
                            "message": "открыто приложение SMS с готовым черновиком (нужно нажать «Отправить» на телефоне)"}
                errors.append("adb composer: " + _trim((r.stderr or r.stdout or ""), 400))
        except CommToolError as e:
            errors.append(str(e))
    if backend in ("auto", "kdeconnect"):
        try:
            if not _which("kdeconnect-cli"):
                raise CommToolError("kdeconnect-cli не найден")
            dev = _resolve_kde_device(cfg, args)
            did = dev.get("id")
            if not did:
                raise CommToolError("у устройства KDE Connect нет id")
            r = _run([_which("kdeconnect-cli"), "-d", did, "--send-sms", text, "--destination", to], timeout=30)
            out = ((r.stdout or "") + ("\n" + r.stderr if r.stderr else "")).strip()
            if r.returncode == 0 and not re.search(r"\bfailed\b|error", out, re.I):
                return {"ok": True, "action": "sms_send", "sent": True, "backend": "kdeconnect",
                        "to": to, "contact": contact_name, "text": text, "device_id": did,
                        "output": _trim(out, 500) or None, "message": "SMS отправлено через KDE Connect"}
            errors.append("KDE Connect: " + _trim(out or f"код {r.returncode}", 400))
        except CommToolError as e:
            errors.append(str(e))
        except Exception as e:
            errors.append(f"KDE Connect: {e}")
    raise CommToolError(
        "не удалось отправить SMS: " + "; ".join(x for x in errors if x)
        + ". Для реальной отправки нужен Termux API (termux-api + termux-sms-send) или KDE Connect; "
          "можно добавить composer=true, чтобы открыть черновик SMS на телефоне"
    )


def _call(cfg: dict, args: dict) -> dict:
    to, contact_name = _resolve_recipient(cfg, args, "to")
    serial = _resolve_adb_serial(cfg, args)
    action_raw = str(args.get("action") or "call").strip().lower()
    # action в args — это действие инструмента; способ звонка передаём в call_mode/dial
    mode = str(args.get("mode") or args.get("call_mode") or "").strip().lower()
    if mode in ("dial", "dialer", "набор"):
        intent_action = "android.intent.action.DIAL"
        verb = "открываю набор номера"
    else:
        intent_action = "android.intent.action.CALL"
        verb = "звоню"
    cmd = f"am start -a {intent_action} -d {shlex.quote('tel:' + to)}"
    r = _adb_shell(serial, cmd, timeout=20)
    out = ((r.stdout or "") + ("\n" + r.stderr if r.stderr else "")).strip()
    if r.returncode != 0 or re.search(r"Error:|Exception|Permission Denial", out, re.I):
        raise CommToolError("не удалось начать звонок через ADB: " + _trim(out or f"код {r.returncode}", 600))
    return {"ok": True, "action": "call", "started": True, "mode": "dial" if intent_action.endswith("DIAL") else "call",
            "to": to, "contact": contact_name, "backend": "adb", "serial": serial,
            "output": _trim(out, 500) or None,
            "message": f"{verb}: {contact_name + ' (' + to + ')' if contact_name else to}"}


def _ring(cfg: dict, args: dict) -> dict:
    exe = _which("kdeconnect-cli")
    if not exe:
        raise CommToolError("kdeconnect-cli не найден (установите kdeconnect)")
    dev = _resolve_kde_device(cfg, args)
    did = dev.get("id")
    if not did:
        raise CommToolError("у устройства KDE Connect нет id")
    r = _run([exe, "-d", did, "--ring"], timeout=20)
    out = ((r.stdout or "") + ("\n" + r.stderr if r.stderr else "")).strip()
    if r.returncode != 0 or re.search(r"unknown option|unrecognized|error", out, re.I):
        r = _run([exe, "-d", did, "--ping"], timeout=20)
        out = ((r.stdout or "") + ("\n" + r.stderr if r.stderr else "")).strip()
        if r.returncode != 0:
            raise CommToolError("KDE Connect не смог найти телефон: " + _trim(out or f"код {r.returncode}", 600))
        return {"ok": True, "action": "ring", "device_id": did, "device": dev.get("name"),
                "method": "ping", "output": _trim(out, 500) or None,
                "message": "отправлен сигнал на телефон (KDE Connect ping)"}
    return {"ok": True, "action": "ring", "device_id": did, "device": dev.get("name"),
            "method": "ring", "output": _trim(out, 500) or None,
            "message": "телефон звонит (KDE Connect ring)"}


def tool_phone(args: dict) -> dict:
    raw_action = str(args.get("action") or "status").strip().lower()
    aliases = {
        "status": "status", "devices": "status", "info": "status", "статус": "status",
        "save": "save", "configure": "save", "сохранить": "save",
        "remove": "remove", "delete": "remove", "удалить": "remove",
        "contacts": "contacts", "контакты": "contacts",
        "sms": "sms_list", "sms_list": "sms_list", "sms_read": "sms_list", "messages": "sms_list",
        "inbox": "sms_list", "смс": "sms_list",
        "sms_send": "sms_send", "send_sms": "sms_send", "send_sms_action": "sms_send",
        "call": "call", "dial": "call", "звонок": "call", "позвонить": "call",
        "ring": "ring", "find": "ring", "find_phone": "ring", "найти_телефон": "ring",
    }
    action = aliases.get(raw_action, raw_action)
    if action not in ("status", "save", "remove", "contacts", "sms_list", "sms_send", "call", "ring"):
        raise CommToolError(
            "неизвестное действие phone: " + raw_action
            + " (status, save, remove, contacts, sms_list, sms_send, call, dial, ring)"
        )
    # phone action=dial — звонок в режиме набора (не путать с одноимённым действием)
    if raw_action in ("dial", "dialer"):
        args = dict(args)
        args["mode"] = "dial"
        action = "call"
    with _CONFIG_LOCK:
        cfg = load_config()
    if action == "status":
        kde = _which("kdeconnect-cli")
        adb = _which("adb")
        kde_devs = _kde_devices() if kde else []
        adb_devs = _adb_devices() if adb else []
        return {"ok": True, "action": "status",
                "kdeconnect": {"available": bool(kde), "path": kde, "devices": kde_devs},
                "adb": {"available": bool(adb), "path": adb, "devices": adb_devs},
                "selected": _public_cfg(cfg) or None,
                "message": None if (kde_devs or adb_devs) else
                "телефон не найден: подключите KDE Connect/GSConnect или ADB"}
    if action == "save":
        with _CONFIG_LOCK:
            cfg = load_config()
            res = _save(cfg, args)
            save_config(cfg)
            return res
    if action == "remove":
        with _CONFIG_LOCK:
            cfg = load_config()
            res = _remove(cfg, args)
            save_config(cfg)
            return res
    if action == "contacts":
        serial = _resolve_adb_serial(cfg, args)
        res = _contacts(serial, args)
        res["serial"] = serial
        return res
    if action == "sms_list":
        res = _sms_list(cfg, args)
        res["action"] = "sms_list"
        return res
    if action == "sms_send":
        res = _sms_send(cfg, args)
        res["action"] = "sms_send"
        return res
    if action == "call":
        res = _call(cfg, args)
        res["action"] = "call"
        return res
    if action == "ring":
        return _ring(cfg, args)
    raise CommToolError(
        "неизвестное действие phone: " + raw_action
        + " (status, save, remove, contacts, sms_list, sms_send, call, dial, ring)"
    )
