"""32. Мессенджеры: Telegram (Bot API), Matrix (Client-Server API), WhatsApp (CLI / Cloud API)."""
from __future__ import annotations

import json
import os
import re
import urllib.parse
import uuid

from ._common import (
    CommToolError, clean_phone, clean_text, config_path, find_secret_values, http_json, load_config,
    redact, save_config, valid_alias, valid_url, _CONFIG_LOCK, _run, _which,
)
from system_tools import _as_int, _trim, _truthy


_MESSENGERS = ("telegram", "matrix", "whatsapp")
_ALIASES = {
    "telegram": "telegram", "tg": "telegram", "телеграм": "telegram", "телеграмм": "telegram",
    "matrix": "matrix", "матрица": "matrix", "element": "matrix",
    "whatsapp": "whatsapp", "wa": "whatsapp", "ватсап": "whatsapp", "вотсап": "whatsapp",
}


def _norm_messenger(raw) -> str:
    s = clean_text(raw, 32).lower()
    m = _ALIASES.get(s)
    if not m:
        raise CommToolError("укажите мессенджер: telegram, matrix или whatsapp")
    return m


def _tg_cfg(cfg: dict) -> dict:
    v = cfg.get("telegram")
    return v if isinstance(v, dict) else {}


def _mx_cfg(cfg: dict) -> dict:
    v = cfg.get("matrix")
    return v if isinstance(v, dict) else {}


def _wa_cfg(cfg: dict) -> dict:
    v = cfg.get("whatsapp")
    return v if isinstance(v, dict) else {}


def _whatsapp_cli() -> str | None:
    explicit = clean_text(os.environ.get("VOICE_ASSISTANT_WHATSAPP_CLI"), 500)
    if explicit:
        p = os.path.expanduser(explicit)
        if os.path.isfile(p) and os.access(p, os.X_OK):
            return p
    for name in ("whatsapp-cli", "wacli"):
        p = _which(name)
        if p:
            return p
    return None


def _public_status(cfg: dict) -> dict:
    tg = _tg_cfg(cfg)
    mx = _mx_cfg(cfg)
    wa = _wa_cfg(cfg)
    cli = _whatsapp_cli()
    return {
        "telegram": {
            "configured": bool(tg.get("token")),
            "has_token": bool(tg.get("token")),
            "default_chat": tg.get("default_chat"),
        },
        "matrix": {
            "configured": bool(mx.get("homeserver") and mx.get("access_token")),
            "homeserver": mx.get("homeserver"),
            "user_id": mx.get("user_id"),
            "has_token": bool(mx.get("access_token")),
            "default_room": mx.get("default_room"),
        },
        "whatsapp": {
            "configured": bool(wa.get("cloud_token") and wa.get("phone_number_id")) or bool(cli),
            "cloud_api": bool(wa.get("cloud_token") and wa.get("phone_number_id")),
            "has_token": bool(wa.get("cloud_token")),
            "phone_number_id": wa.get("phone_number_id"),
            "default_to": wa.get("default_to"),
            "cli_available": bool(cli),
            "cli_path": cli,
        },
    }


def _clean_token(raw, what: str, *, min_len: int = 8, max_len: int = 500) -> str:
    s = clean_text(raw, max_len + 1)
    if not s:
        raise CommToolError(f"не указан {what}")
    if len(s) < min_len or len(s) > max_len or any(c.isspace() for c in s) or any(ord(c) < 32 for c in s):
        raise CommToolError(f"некорректный {what} (без пробелов и управляющих символов)")
    return s


def _save(cfg: dict, args: dict) -> dict:
    typ = _norm_messenger(args.get("messenger") or args.get("type") or args.get("service") or args.get("backend"))
    if typ == "telegram":
        tg = dict(_tg_cfg(cfg))
        tok = args.get("token") if "token" in args else args.get("telegram_token")
        if tok is None and "bot_token" in args:
            tok = args.get("bot_token")
        if tok not in (None, ""):
            t = _clean_token(tok, "токен Telegram-бота")
            if not re.match(r"^\d{3,}:[A-Za-z0-9_-]{10,}$", t):
                raise CommToolError("некорректный токен Telegram-бота (ожидается 123456:ABC...)")
            tg["token"] = t
        if not tg.get("token"):
            raise CommToolError("укажите token бота Telegram (получить у @BotFather)")
        for src in ("default_chat", "chat", "chat_id"):
            if src in args and args[src] not in (None, ""):
                tg["default_chat"] = clean_text(args[src], 128)
                break
        cfg["telegram"] = tg
        pub = _public_status(cfg)["telegram"]
        return {"ok": True, "action": "save", "messenger": "telegram", "telegram": pub,
                "path": config_path(), "message": "настройки Telegram сохранены (токен не выводится)"}
    if typ == "matrix":
        mx = dict(_mx_cfg(cfg))
        hs = args.get("homeserver") or args.get("matrix_url") or args.get("url")
        if hs not in (None, ""):
            mx["homeserver"] = valid_url(hs)
        tok = args.get("access_token") if "access_token" in args else args.get("token")
        if tok not in (None, ""):
            mx["access_token"] = _clean_token(tok, "токен Matrix")
        if not mx.get("homeserver"):
            raise CommToolError("укажите homeserver (например https://matrix.example.org)")
        if not mx.get("access_token"):
            raise CommToolError("укажите access_token Matrix")
        if args.get("user_id") not in (None, ""):
            uid = clean_text(args.get("user_id"), 200)
            if not re.match(r"^@[^\s:]+:[^\s:]+$", uid):
                raise CommToolError("некорректный user_id Matrix (ожидается @user:server)")
            mx["user_id"] = uid
        for src in ("default_room", "room", "default_chat"):
            if src in args and args[src] not in (None, ""):
                room = clean_text(args[src], 300)
                if any(ord(c) < 32 for c in room):
                    raise CommToolError("некорректная комната Matrix")
                mx["default_room"] = room
                break
        cfg["matrix"] = mx
        pub = _public_status(cfg)["matrix"]
        return {"ok": True, "action": "save", "messenger": "matrix", "matrix": pub,
                "path": config_path(), "message": "настройки Matrix сохранены (токен не выводится)"}
    # whatsapp
    wa = dict(_wa_cfg(cfg))
    tok = args.get("cloud_token") if "cloud_token" in args else (
        args.get("whatsapp_token") if "whatsapp_token" in args else args.get("token"))
    if tok not in (None, ""):
        wa["cloud_token"] = _clean_token(tok, "токен WhatsApp Cloud API")
    pnid = args.get("phone_number_id") or args.get("phone_id")
    if pnid not in (None, ""):
        p = clean_text(pnid, 64)
        if not re.match(r"^[0-9]{5,30}$", p):
            raise CommToolError("некорректный phone_number_id WhatsApp Cloud API")
        wa["phone_number_id"] = p
    if args.get("default_to") not in (None, ""):
        to = clean_phone(args.get("default_to"), "номер WhatsApp")
        if not (5 <= len(re.sub(r"\D", "", to)) <= 20):
            raise CommToolError("некорректный default_to WhatsApp (номер в международном формате)")
        wa["default_to"] = to
    if not wa.get("cloud_token") and not wa.get("phone_number_id") and not _whatsapp_cli():
        raise CommToolError(
            "для WhatsApp укажите cloud_token и phone_number_id (WhatsApp Cloud API) "
            "или установите локальный CLI whatsapp-cli/wacli"
        )
    if (wa.get("cloud_token") and not wa.get("phone_number_id")) or (
            wa.get("phone_number_id") and not wa.get("cloud_token")):
        raise CommToolError("для WhatsApp Cloud API нужны и cloud_token, и phone_number_id")
    cfg["whatsapp"] = wa
    pub = _public_status(cfg)["whatsapp"]
    return {"ok": True, "action": "save", "messenger": "whatsapp", "whatsapp": pub,
            "path": config_path(), "message": "настройки WhatsApp сохранены (токен не выводится)"}


def _remove(cfg: dict, args: dict) -> dict:
    typ = _norm_messenger(args.get("messenger") or args.get("type") or args.get("service") or args.get("backend"))
    cfg.pop(typ, None)
    return {"ok": True, "action": "remove", "messenger": typ, "message": f"настройки {typ} удалены"}


# ------------------------------------------------------------------ Telegram
def _tg_api(tg: dict, method: str, *, params: dict | None = None, json_body=None, timeout: int = 20):
    token = str(tg.get("token") or "")
    if not token:
        raise CommToolError("Telegram не настроен: messenger action=save messenger=telegram token=...")
    url = f"https://api.telegram.org/bot{token}/{method}"
    try:
        data, _resp = http_json(url, method="POST" if json_body is not None or method in (
            "sendMessage", "getUpdates", "getChat") else "GET",
            params=params if json_body is None and method not in ("sendMessage", "getUpdates", "getChat") else None,
            json_body=json_body, timeout=timeout, secrets=[token])
    except CommToolError:
        raise
    if not isinstance(data, dict):
        raise CommToolError("Telegram API вернул неожиданный ответ")
    if not data.get("ok"):
        desc = redact(str(data.get("description") or "ошибка Telegram API"), [token])
        raise CommToolError(f"Telegram API: {desc} (код {data.get('error_code')})")
    return data.get("result")


def _tg_chat_info(chat: dict) -> dict:
    if not isinstance(chat, dict):
        return {}
    return {
        "id": chat.get("id"),
        "type": chat.get("type"),
        "title": chat.get("title") or " ".join(
            x for x in (chat.get("first_name"), chat.get("last_name")) if x) or None,
        "username": chat.get("username"),
    }


def _tg_get_updates(tg: dict, *, limit: int = 50, timeout: int = 20) -> list[dict]:
    payload = {"timeout": 0, "limit": max(1, min(limit, 100)),
               "allowed_updates": ["message", "channel_post", "edited_message"]}
    offset = tg.get("offset")
    if offset not in (None, ""):
        try:
            payload["offset"] = int(offset)
        except Exception:
            pass
    res = _tg_api(tg, "getUpdates", json_body=payload, timeout=timeout)
    return res if isinstance(res, list) else []


def _tg_messages(tg: dict, args: dict) -> dict:
    limit = _as_int(args.get("limit") or args.get("count") or 20, 20, 1, 100)
    chat_filter = args.get("chat") or args.get("to") or args.get("chat_id")
    chat_filter_s = None
    if chat_filter not in (None, ""):
        chat_filter_s = str(chat_filter).strip()
    ack = _truthy(args.get("ack"), True)
    updates = _tg_get_updates(tg, limit=limit)
    messages = []
    chats: dict = {}
    max_update = None
    for upd in updates:
        if not isinstance(upd, dict):
            continue
        uid = upd.get("update_id")
        if isinstance(uid, int):
            max_update = uid if max_update is None else max(max_update, uid)
        for key in ("message", "channel_post", "edited_message"):
            m = upd.get(key)
            if not isinstance(m, dict):
                continue
            chat = _tg_chat_info(m.get("chat") or {})
            frm = m.get("from") or {}
            sender = " ".join(x for x in (frm.get("first_name"), frm.get("last_name")) if x) or (
                ("@" + frm["username"]) if frm.get("username") else str(frm.get("id") or "unknown"))
            mid = m.get("message_id")
            text = m.get("text") or m.get("caption") or ""
            date = m.get("date")
            if chat:
                chats[str(chat.get("id"))] = chat
            if chat_filter_s is not None:
                cf = chat_filter_s
                if cf.startswith("@"):
                    if str(chat.get("username") or "").lower() != cf[1:].lower():
                        continue
                else:
                    try:
                        if int(cf) != int(chat.get("id")):
                            continue
                    except Exception:
                        if cf.lower() not in str(chat.get("title") or "").lower():
                            continue
            messages.append({
                "messenger": "telegram", "chat": chat, "id": mid, "from": sender,
                "from_id": frm.get("id"), "text": text[:4000], "date_unix": date,
                "is_edited": key == "edited_message",
            })
    if ack and max_update is not None:
        # сохраняем offset, чтобы не получать те же сообщения повторно
        with _CONFIG_LOCK:
            cfg = load_config()
            cur = dict(_tg_cfg(cfg) or {})
            if cur.get("token") == tg.get("token"):
                cur["offset"] = max_update + 1
                cfg["telegram"] = cur
                save_config(cfg)
    messages = messages[-limit:]
    return {"ok": True, "action": "messages", "messenger": "telegram",
            "count": len(messages), "messages": messages,
            "chats": list(chats.values()), "updates_received": len(updates),
            "message": "новых сообщений нет (напишите боту в Telegram)" if not messages else None}


def _tg_chats(tg: dict, args: dict) -> dict:
    limit = _as_int(args.get("limit") or 20, 20, 1, 100)
    updates = _tg_get_updates(tg, limit=limit)
    chats: dict[str, dict] = {}
    for upd in updates:
        if not isinstance(upd, dict):
            continue
        for key in ("message", "channel_post", "edited_message"):
            m = upd.get(key)
            if not isinstance(m, dict):
                continue
            c = _tg_chat_info(m.get("chat") or {})
            cid = c.get("id")
            if cid is None:
                continue
            item = chats.setdefault(str(cid), {**c, "last_text": "", "last_date": None})
            item["last_text"] = (m.get("text") or m.get("caption") or "")[:300]
            item["last_date"] = m.get("date")
    ack = _truthy(args.get("ack"), False)
    if ack and updates:
        ids = [u.get("update_id") for u in updates if isinstance(u.get("update_id"), int)]
        if ids:
            with _CONFIG_LOCK:
                cfg = load_config()
                cur = dict(_tg_cfg(cfg) or {})
                if cur.get("token") == tg.get("token"):
                    cur["offset"] = max(ids) + 1
                    cfg["telegram"] = cur
                    save_config(cfg)
    items = list(chats.values())[:limit]
    return {"ok": True, "action": "chats", "messenger": "telegram", "count": len(items),
            "chats": items,
            "message": "чатов нет (напишите боту, чтобы он увидел чат)" if not items else None}


def _tg_send(tg: dict, args: dict) -> dict:
    chat = args.get("to") or args.get("chat") or args.get("chat_id") or tg.get("default_chat")
    if chat in (None, ""):
        raise CommToolError("укажите чат/получателя (to/chat) или default_chat при сохранении")
    text = str(args.get("text") if "text" in args else (args.get("message") or (args.get("body") or ""))).strip()
    if not text:
        raise CommToolError("не указан текст сообщения (text)")
    if len(text) > 4096:
        raise CommToolError("сообщение Telegram длиннее 4096 символов")
    chat_out = str(chat).strip()
    if re.fullmatch(r"-?\d+", chat_out):
        chat_val = int(chat_out)
    elif chat_out.startswith("@"):
        chat_val = chat_out
    else:
        chat_val = chat_out
    payload = {"chat_id": chat_val, "text": text, "disable_web_page_preview": True}
    res = _tg_api(tg, "sendMessage", json_body=payload, timeout=20)
    chat_info = _tg_chat_info((res or {}).get("chat") or {}) if isinstance(res, dict) else {}
    return {"ok": True, "action": "send", "messenger": "telegram", "sent": True,
            "to": chat_val, "chat": chat_info or None,
            "message_id": (res or {}).get("message_id") if isinstance(res, dict) else None,
            "message": "сообщение отправлено в Telegram"}


# ------------------------------------------------------------------ Matrix
def _mx_base(mx: dict) -> str:
    hs = str(mx.get("homeserver") or "").rstrip("/")
    if not hs:
        raise CommToolError("Matrix не настроен: messenger action=save messenger=matrix homeserver=... access_token=...")
    return hs


def _mx_request(mx: dict, method: str, path: str, *, params: dict | None = None, json_body=None,
                timeout: int = 20):
    token = str(mx.get("access_token") or "")
    if not token:
        raise CommToolError("Matrix не настроен: укажите access_token")
    url = _mx_base(mx) + "/_matrix/client/v3" + path
    try:
        data, resp = http_json(url, method=method, params=params, json_body=json_body,
                               headers={"Authorization": f"Bearer {token}"}, timeout=timeout,
                               secrets=[token])
    except CommToolError:
        raise
    return data


def _mx_require(mx: dict) -> None:
    if not str(mx.get("homeserver") or "").strip() or not str(mx.get("access_token") or "").strip():
        raise CommToolError("Matrix не настроен: messenger action=save messenger=matrix "
                            "homeserver=... access_token=...")


def _mx_room_id(mx: dict, raw) -> str:
    _mx_require(mx)
    s = str(raw or "").strip()
    if not s:
        s = str(mx.get("default_room") or "").strip()
    if not s:
        raise CommToolError("укажите комнату (room/chat/to) или default_room при сохранении")
    if any(ord(c) < 32 for c in s):
        raise CommToolError("некорректный идентификатор комнаты")
    if s.startswith("!") or s.startswith("#"):
        if s.startswith("!"):
            return s
        alias = urllib.parse.quote(s, safe="")
        data = _mx_request(mx, "GET", f"/directory/room/{alias}")
        rid = (data or {}).get("room_id")
        if not rid:
            raise CommToolError(f"комната-алиас не найдена: {s}")
        return str(rid)
    # ищем по имени среди joined rooms
    rooms = _mx_rooms(mx, limit=200)
    sl = s.lower()
    for r in rooms:
        if sl == str(r.get("name") or "").lower() or sl == str(r.get("room_id") or "").lower():
            return str(r["room_id"])
    raise CommToolError(f"комната «{s}» не найдена (используйте room_id !...:server или имя)")


def _mx_rooms(mx: dict, limit: int = 50) -> list[dict]:
    data = _mx_request(mx, "GET", "/joined_rooms")
    ids = (data or {}).get("joined_rooms") if isinstance(data, dict) else []
    out = []
    for rid in list(ids or [])[:max(1, limit)]:
        name = None
        try:
            nm = _mx_request(mx, "GET", f"/rooms/{urllib.parse.quote(str(rid), safe='')}/state/m.room.name")
            if isinstance(nm, dict):
                name = nm.get("name")
        except Exception:
            name = None
        if not name:
            try:
                ca = _mx_request(mx, "GET", f"/rooms/{urllib.parse.quote(str(rid), safe='')}/state/m.room.canonical_alias")
                if isinstance(ca, dict):
                    name = ca.get("alias")
            except Exception:
                name = None
        out.append({"room_id": rid, "name": name or str(rid)})
    return out


def _mx_messages(mx: dict, args: dict) -> dict:
    _mx_require(mx)
    room_id = _mx_room_id(mx, args.get("room") or args.get("chat") or args.get("to"))
    limit = _as_int(args.get("limit") or args.get("count") or 20, 20, 1, 100)
    q = urllib.parse.quote(room_id, safe="")
    data = _mx_request(mx, "GET", f"/rooms/{q}/messages",
                       params={"dir": "b", "limit": limit})
    chunk = (data or {}).get("chunk") if isinstance(data, dict) else []
    messages = []
    for ev in reversed(list(chunk or [])):
        if not isinstance(ev, dict) or ev.get("type") != "m.room.message":
            continue
        content = ev.get("content") or {}
        ts = ev.get("origin_server_ts")
        from datetime import datetime, timezone
        iso = None
        if isinstance(ts, (int, float)):
            iso = datetime.fromtimestamp(ts / 1000.0, tz=timezone.utc).isoformat()
        messages.append({
            "messenger": "matrix", "room_id": room_id, "id": ev.get("event_id"),
            "from": ev.get("sender"), "text": str(content.get("body") or "")[:4000],
            "type": content.get("msgtype"), "date": iso,
        })
    return {"ok": True, "action": "messages", "messenger": "matrix", "room_id": room_id,
            "count": len(messages), "messages": messages,
            "message": "сообщений нет" if not messages else None}


def _mx_send(mx: dict, args: dict) -> dict:
    _mx_require(mx)
    room_id = _mx_room_id(mx, args.get("room") or args.get("chat") or args.get("to"))
    text = str(args.get("text") if "text" in args else (args.get("message") or (args.get("body") or ""))).strip()
    if not text:
        raise CommToolError("не указан текст сообщения (text)")
    if len(text) > 10000:
        raise CommToolError("сообщение Matrix слишком длинное (максимум 10 000 символов)")
    txn = uuid.uuid4().hex
    q = urllib.parse.quote(room_id, safe="")
    data = _mx_request(mx, "PUT", f"/rooms/{q}/send/m.room.message/{txn}",
                       json_body={"msgtype": "m.text", "body": text})
    return {"ok": True, "action": "send", "messenger": "matrix", "sent": True,
            "room_id": room_id, "event_id": (data or {}).get("event_id") if isinstance(data, dict) else None,
            "message": "сообщение отправлено в Matrix"}


# ------------------------------------------------------------------ WhatsApp
def _wa_parse_json(text: str):
    s = (text or "").strip()
    if not s:
        return []
    try:
        return json.loads(s)
    except Exception:
        # CLI может печатать строки до JSON — попробуем последнюю строку/блок
        for line in reversed(s.splitlines()):
            line = line.strip()
            if line.startswith(("{", "[")):
                try:
                    return json.loads(line)
                except Exception:
                    continue
        raise CommToolError("CLI WhatsApp вернул не-JSON ответ: " + _trim(s, 500))


def _wa_cli_chats(cli: str, limit: int) -> list[dict]:
    r = _run([cli, "chats", "--json"], timeout=20)
    if r.returncode != 0:
        raise CommToolError("CLI WhatsApp (chats) завершился с ошибкой: " + _trim((r.stderr or r.stdout or ""), 800))
    data = _wa_parse_json(r.stdout or "")
    if isinstance(data, dict):
        items = data.get("chats") or data.get("result") or []
    elif isinstance(data, list):
        items = data
    else:
        items = []
    out = []
    for it in list(items)[:limit]:
        if isinstance(it, str):
            out.append({"chat": it})
        elif isinstance(it, dict):
            out.append({"chat": it.get("id") or it.get("jid") or it.get("chat") or it.get("name"),
                        "name": it.get("name") or it.get("title"), "last": it.get("last") or it.get("last_message")})
    return out


def _wa_cli_messages(cli: str, chat: str, limit: int) -> list[dict]:
    r = _run([cli, "messages", chat, "--limit", str(limit), "--json"], timeout=25)
    if r.returncode != 0:
        raise CommToolError("CLI WhatsApp (messages) завершился с ошибкой: " + _trim((r.stderr or r.stdout or ""), 800))
    data = _wa_parse_json(r.stdout or "")
    if isinstance(data, dict):
        data = data.get("messages") or data.get("result") or []
    out = []
    for m in list(data or [])[:limit]:
        if isinstance(m, dict):
            out.append({"messenger": "whatsapp", "chat": chat,
                        "from": m.get("from") or m.get("sender") or m.get("author"),
                        "text": str(m.get("text") or m.get("body") or m.get("message") or "")[:4000],
                        "date": m.get("date") or m.get("timestamp") or m.get("time"),
                        "id": m.get("id")})
    return out


def _wa_cloud_send(wa: dict, to: str, text: str) -> dict:
    token = str(wa.get("cloud_token") or "")
    pnid = str(wa.get("phone_number_id") or "")
    if not token or not pnid:
        raise CommToolError("WhatsApp Cloud API не настроен (нужны cloud_token и phone_number_id)")
    if len(text) > 4096:
        raise CommToolError("сообщение WhatsApp длиннее 4096 символов")
    digits = re.sub(r"\D", "", to)
    if not (5 <= len(digits) <= 20):
        raise CommToolError(f"некорректный номер WhatsApp: {to!r}")
    url = f"https://graph.facebook.com/v19.0/{pnid}/messages"
    data, _resp = http_json(url, method="POST", headers={"Authorization": f"Bearer {token}"},
                            json_body={"messaging_product": "whatsapp", "to": digits,
                                       "type": "text", "text": {"body": text}},
                            timeout=20, secrets=[token])
    msg_id = None
    if isinstance(data, dict):
        msgs = data.get("messages") or []
        if msgs and isinstance(msgs[0], dict):
            msg_id = msgs[0].get("id")
        if data.get("error"):
            err = data["error"]
            raise CommToolError("WhatsApp Cloud API: " + redact(str(err.get("message") if isinstance(err, dict) else err), [token]))
    return {"ok": True, "action": "send", "messenger": "whatsapp", "sent": True,
            "backend": "cloud_api", "to": "+" + digits, "message_id": msg_id,
            "message": "сообщение отправлено в WhatsApp"}


def _wa_send(wa: dict, args: dict) -> dict:
    to = args.get("to") or args.get("chat") or args.get("phone") or wa.get("default_to")
    if to in (None, ""):
        raise CommToolError("укажите получателя (to) или default_to при сохранении")
    text = str(args.get("text") if "text" in args else (args.get("message") or (args.get("body") or ""))).strip()
    if not text:
        raise CommToolError("не указан текст сообщения (text)")
    backend = str(args.get("backend") or "auto").strip().lower()
    cli = _whatsapp_cli()
    if backend in ("auto", "cli") and cli and args.get("use_cloud") not in (True, "true", 1):
        r = _run([cli, "send", str(to), text], timeout=35)
        if r.returncode != 0:
            if backend == "cli":
                raise CommToolError("CLI WhatsApp не отправил сообщение: " + _trim((r.stderr or r.stdout or ""), 800))
        else:
            return {"ok": True, "action": "send", "messenger": "whatsapp", "sent": True,
                    "backend": "cli", "to": str(to), "output": _trim(r.stdout or "", 500) or None,
                    "message": "сообщение отправлено в WhatsApp"}
    if wa.get("cloud_token") and wa.get("phone_number_id"):
        return _wa_cloud_send(wa, str(to), text)
    if cli:
        raise CommToolError("CLI WhatsApp не отправил сообщение")
    raise CommToolError("WhatsApp не настроен: укажите cloud_token и phone_number_id "
                        "или установите whatsapp-cli/wacli")


# ------------------------------------------------------------------ диспетчер
def tool_messenger(args: dict) -> dict:
    raw_action = str(args.get("action") or "status").strip().lower()
    aliases = {
        "status": "status", "info": "status", "статус": "status",
        "save": "save", "add": "save", "configure": "save", "сохранить": "save",
        "remove": "remove", "delete": "remove", "удалить": "remove",
        "chats": "chats", "list": "chats", "dialogs": "chats", "чаты": "chats",
        "messages": "messages", "read": "messages", "history": "messages", "inbox": "messages",
        "сообщения": "messages", "читать": "messages",
        "send": "send", "write": "send", "отправить": "send", "написать": "send",
    }
    action = aliases.get(raw_action, raw_action)
    if action not in ("status", "save", "remove", "chats", "messages", "send"):
        raise CommToolError(
            "неизвестное действие messenger: " + raw_action
            + " (status, save, remove, chats, messages, send)"
        )
    with _CONFIG_LOCK:
        cfg = load_config()
    if action == "status":
        st = _public_status(cfg)
        tg_ok = None
        tg_error = None
        if st["telegram"]["configured"]:
            try:
                me = _tg_api(_tg_cfg(cfg), "getMe", timeout=8)
                tg_ok = True
                if isinstance(me, dict):
                    st["telegram"]["bot_username"] = me.get("username")
                    st["telegram"]["bot_name"] = me.get("first_name")
            except Exception as e:
                tg_ok = False
                tg_error = redact(str(e), find_secret_values(cfg))
        mx_ok = None
        mx_error = None
        if st["matrix"]["configured"]:
            try:
                who = _mx_request(_mx_cfg(cfg), "GET", "/account/whoami", timeout=8)
                mx_ok = True
                if isinstance(who, dict) and who.get("user_id"):
                    st["matrix"]["user_id"] = who.get("user_id")
            except Exception as e:
                mx_ok = False
                mx_error = redact(str(e), find_secret_values(cfg))
        if st["telegram"]["configured"]:
            st["telegram"]["connected"] = tg_ok
            if tg_error:
                st["telegram"]["error"] = tg_error
        if st["matrix"]["configured"]:
            st["matrix"]["connected"] = mx_ok
            if mx_error:
                st["matrix"]["error"] = mx_error
        any_configured = any(st[m]["configured"] for m in _MESSENGERS)
        return {"ok": True, "action": "status", **st,
                "message": None if any_configured else
                "мессенджеры не настроены: messenger action=save messenger=telegram|matrix|whatsapp ..."}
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
    messenger = _norm_messenger(
        args.get("messenger") or args.get("type") or args.get("service") or args.get("backend"))
    secrets = find_secret_values(cfg)
    if messenger == "telegram":
        tg = _tg_cfg(cfg)
        if action == "chats":
            return _tg_chats(tg, args)
        if action == "messages":
            return _tg_messages(tg, args)
        if action == "send":
            return _tg_send(tg, args)
    elif messenger == "matrix":
        mx = _mx_cfg(cfg)
        if action == "chats":
            rooms = _mx_rooms(mx, limit=_as_int(args.get("limit") or 50, 50, 1, 200))
            return {"ok": True, "action": "chats", "messenger": "matrix", "count": len(rooms),
                    "chats": rooms, "message": "комнат нет" if not rooms else None}
        if action == "messages":
            return _mx_messages(mx, args)
        if action == "send":
            return _mx_send(mx, args)
    elif messenger == "whatsapp":
        wa = _wa_cfg(cfg)
        if action == "send":
            return _wa_send(wa, args)
        if action in ("chats", "messages"):
            cli = _whatsapp_cli()
            if not cli:
                if action == "chats":
                    raise CommToolError("WhatsApp: чаты доступны только через локальный CLI whatsapp-cli/wacli; "
                                        "Cloud API умеет только отправлять сообщения")
                raise CommToolError("WhatsApp: чтение сообщений доступно только через локальный CLI "
                                    "whatsapp-cli/wacli (Cloud API не отдаёт историю)")
            limit = _as_int(args.get("limit") or args.get("count") or 20, 20, 1, 100)
            if action == "chats":
                items = _wa_cli_chats(cli, limit)
                return {"ok": True, "action": "chats", "messenger": "whatsapp", "count": len(items),
                        "chats": items, "message": "чатов нет" if not items else None}
            chat = args.get("chat") or args.get("room") or args.get("to") or wa.get("default_to")
            if chat in (None, ""):
                if action == "chats":
                    chat = None
                raise CommToolError("укажите чат/номер (chat/to)")
            msgs = _wa_cli_messages(cli, str(chat), limit)
            return {"ok": True, "action": "messages", "messenger": "whatsapp", "chat": str(chat),
                    "count": len(msgs), "messages": msgs,
                    "message": "сообщений нет" if not msgs else None}
    raise CommToolError(
        "неизвестное действие messenger: " + raw_action
        + " (status, save, remove, chats, messages, send)"
    )
