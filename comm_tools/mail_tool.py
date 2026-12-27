"""31. Почта: IMAP/SMTP — чтение, поиск, черновики, отправка, вложения."""
from __future__ import annotations

import base64
import datetime as _dt
import email
import email.header
import email.policy
import email.utils
import imaplib
import mimetypes
import os
import re
import smtplib
import ssl
import time
from email.message import EmailMessage
from html import unescape as _html_unescape

from ._common import (
    MAX_TEXT, CommToolError, clean_email, clean_text, config_path, email_addr,
    find_secret_values, load_config, redact, save_config, split_emails, strip_html,
    valid_alias, _CONFIG_LOCK,
)
from system_tools import _as_int, _resolve_path, _truthy, _trim, _workspace_dir

_MAIL_PROVIDERS = {
    "gmail.com": ("imap.gmail.com", 993, "smtp.gmail.com", 465, "ssl"),
    "googlemail.com": ("imap.gmail.com", 993, "smtp.gmail.com", 465, "ssl"),
    "yandex.ru": ("imap.yandex.ru", 993, "smtp.yandex.ru", 465, "ssl"),
    "ya.ru": ("imap.yandex.ru", 993, "smtp.yandex.ru", 465, "ssl"),
    "yandex.com": ("imap.yandex.com", 993, "smtp.yandex.com", 465, "ssl"),
    "mail.ru": ("imap.mail.ru", 993, "smtp.mail.ru", 465, "ssl"),
    "inbox.ru": ("imap.mail.ru", 993, "smtp.mail.ru", 465, "ssl"),
    "list.ru": ("imap.mail.ru", 993, "smtp.mail.ru", 465, "ssl"),
    "bk.ru": ("imap.mail.ru", 993, "smtp.mail.ru", 465, "ssl"),
    "internet.ru": ("imap.mail.ru", 993, "smtp.mail.ru", 465, "ssl"),
    "outlook.com": ("outlook.office365.com", 993, "smtp.office365.com", 587, "starttls"),
    "hotmail.com": ("outlook.office365.com", 993, "smtp.office365.com", 587, "starttls"),
    "live.com": ("outlook.office365.com", 993, "smtp.office365.com", 587, "starttls"),
    "rambler.ru": ("imap.rambler.ru", 993, "smtp.rambler.ru", 465, "ssl"),
}


# ------------------------------------------------------------------ MUTF-7 для имён папок IMAP
def _mutf7_encode(s: str) -> str:
    out = []
    buf = []
    for ch in s:
        o = ord(ch)
        if 0x20 <= o <= 0x7E and ch != "&":
            if buf:
                b = base64.b64encode("".join(buf).encode("utf-16-be")).decode("ascii").rstrip("=")
                out.append("&" + b.replace("/", ",") + "-")
                buf = []
            out.append(ch)
        else:
            buf.append(ch)
    if buf:
        b = base64.b64encode("".join(buf).encode("utf-16-be")).decode("ascii").rstrip("=")
        out.append("&" + b.replace("/", ",") + "-")
    return "".join(out)


def _mutf7_decode(s: str) -> str:
    out = []
    i = 0
    while i < len(s):
        if s[i] == "&":
            j = s.find("-", i + 1)
            if j == -1:
                out.append(s[i:])
                break
            part = s[i + 1:j]
            if not part:
                out.append("&")
            else:
                b = part.replace(",", "/")
                b += "=" * ((4 - len(b) % 4) % 4)
                try:
                    out.append(base64.b64decode(b).decode("utf-16-be"))
                except Exception:
                    out.append(s[i:j + 1])
            i = j + 1
        else:
            out.append(s[i])
            i += 1
    return "".join(out)


def _imap_quote(s: str) -> str:
    if any(c in s for c in "\r\n\x00"):
        raise CommToolError("некорректное имя папки")
    if re.fullmatch(r"[A-Za-z0-9._/@-]+", s):
        return s
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _decode_header_val(v) -> str:
    if v is None:
        return ""
    try:
        return " ".join(str(v).split())
    except Exception:
        return str(v)


def _parse_addr_list(raw) -> list[str]:
    if not raw:
        return []
    try:
        out = []
        for name, addr in email.utils.getaddresses([str(raw)]):
            if addr:
                out.append(f"{name} <{addr}>" if name else addr)
        return out
    except Exception:
        return [str(raw)]


def _parse_date(raw) -> str | None:
    if not raw:
        return None
    try:
        dt = email.utils.parsedate_to_datetime(str(raw))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=_dt.timezone.utc)
        return dt.isoformat()
    except Exception:
        return clean_text(raw, 80) or None


def _imap_date(raw, what: str) -> str:
    s = clean_text(raw, 32)
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        raise CommToolError(f"некорректная дата {what}: {raw!r} (нужно YYYY-MM-DD)")
    try:
        d = _dt.date.fromisoformat(s)
    except Exception:
        raise CommToolError(f"некорректная дата {what}: {raw!r}")
    months = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
    return f"{d.day:02d}-{months[d.month - 1]}-{d.year}"


# ------------------------------------------------------------------ публичные настройки
def _public_account(name: str, a: dict, default_name: str | None = None) -> dict:
    return {
        "name": name,
        "email": a.get("email"),
        "username": a.get("username"),
        "imap_host": a.get("imap_host"),
        "imap_port": a.get("imap_port"),
        "imap_ssl": bool(a.get("imap_ssl", True)),
        "smtp_host": a.get("smtp_host"),
        "smtp_port": a.get("smtp_port"),
        "smtp_mode": a.get("smtp_mode"),
        "has_password": bool(a.get("password")),
        "default": name == default_name,
    }


def _mail_accounts(cfg: dict) -> dict:
    acc = cfg.get("mail_accounts")
    return acc if isinstance(acc, dict) else {}


def _mail_save(cfg: dict, args: dict) -> dict:
    raw_name = args.get("name") or args.get("alias") or args.get("account")
    email_value = args.get("email") or args.get("address") or args.get("from")
    accounts = _mail_accounts(cfg)
    existing = None
    existing_name = None
    # если имя не указано — берём email или единственный аккаунт
    if raw_name in (None, ""):
        if email_value:
            name = valid_alias(email_addr(email_value), "имя аккаунта")
        elif len(accounts) == 1:
            name = next(iter(accounts))
        else:
            raise CommToolError("укажите name аккаунта (или email)")
    else:
        name = valid_alias(raw_name, "имя аккаунта")
    for k, v in accounts.items():
        if str(k).lower() == name.lower():
            name = k
            existing = dict(v) if isinstance(v, dict) else None
            existing_name = k
            break
    old = existing or {}
    addr_raw = email_value if email_value not in (None, "") else old.get("email")
    if not addr_raw:
        raise CommToolError("укажите email аккаунта")
    if "<" in str(addr_raw) and ">" in str(addr_raw):
        addr = clean_email(email_addr(addr_raw), "email")
    else:
        addr = clean_email(addr_raw, "email")
    domain = addr.rsplit("@", 1)[-1].lower()
    prov = _MAIL_PROVIDERS.get(domain)
    imap_host_raw = args.get("imap_host") or args.get("imap.server") or old.get("imap_host")
    if imap_host_raw in (None, "") and prov:
        imap_host_raw = prov[0]
    if imap_host_raw in (None, ""):
        raise CommToolError("укажите imap_host (например imap.example.com)")
    imap_host = clean_text(imap_host_raw, 200).lower()
    if not re.match(r"^[A-Za-z0-9_.-]+$", imap_host):
        raise CommToolError("некорректный imap_host")
    smtp_host_raw = args.get("smtp_host") or old.get("smtp_host")
    if smtp_host_raw in (None, "") and prov:
        smtp_host_raw = prov[2]
    if smtp_host_raw in (None, ""):
        raise CommToolError("укажите smtp_host (например smtp.example.com)")
    smtp_host = clean_text(smtp_host_raw, 200).lower()
    if not re.match(r"^[A-Za-z0-9_.-]+$", smtp_host):
        raise CommToolError("некорректный smtp_host")
    imap_ssl = _truthy(args.get("imap_ssl"), bool(old.get("imap_ssl", prov[1] == 993 if prov else 993)))
    imap_port = _as_int(args.get("imap_port") or old.get("imap_port") or (993 if imap_ssl else 143),
                        993 if imap_ssl else 143, 1, 65535)
    smtp_port = _as_int(args.get("smtp_port") or old.get("smtp_port") or (prov[3] if prov else (465 if smtp_host.startswith("smtp.") else 587)),
                        587, 1, 65535)
    mode_raw = str(args.get("smtp_mode") or old.get("smtp_mode") or (prov[4] if prov else "")).strip().lower()
    if args.get("smtp_ssl") is not None and not mode_raw:
        mode_raw = "ssl" if _truthy(args.get("smtp_ssl")) else "starttls"
    if not mode_raw:
        if smtp_port == 465:
            mode_raw = "ssl"
        elif smtp_port in (587, 2525):
            mode_raw = "starttls"
        else:
            mode_raw = "starttls"
    if mode_raw in ("tls", "ssl/tls", "ssl-tls"):
        mode_raw = "ssl"
    if mode_raw in ("starttls", "tls-start", "start_tls"):
        mode_raw = "starttls"
    if mode_raw in ("plain", "none", "без шифрования"):
        mode_raw = "plain"
    if mode_raw not in ("ssl", "starttls", "plain"):
        raise CommToolError("smtp_mode должен быть ssl, starttls или plain")
    username = args.get("username") if args.get("username") not in (None, "") else (
        args.get("user") if args.get("user") not in (None, "") else (old.get("username") or addr))
    username = clean_text(username, 254)
    if not username or any(c in username for c in "\r\n\x00"):
        raise CommToolError("некорректный username")
    password = old.get("password") or ""
    if "password" in args:
        password = str(args.get("password") or "")
    if any(c in password for c in "\r\n\x00"):
        raise CommToolError("некорректный пароль (управляющие символы запрещены)")
    if not password:
        raise CommToolError("укажите пароль почты (пароль приложения)")
    from_name = args.get("from_name") if "from_name" in args else old.get("from_name")
    if from_name is None and "<" in str(addr_raw):
        from_name = clean_text(str(addr_raw).split("<", 1)[0], 80).strip().strip('"')
    acc = {
        "email": addr,
        "from_name": clean_text(from_name or "", 80),
        "username": username,
        "password": password,
        "imap_host": imap_host, "imap_port": imap_port, "imap_ssl": imap_ssl,
        "smtp_host": smtp_host, "smtp_port": smtp_port, "smtp_mode": mode_raw,
    }
    accounts[name] = acc
    cfg["mail_accounts"] = accounts
    if not cfg.get("mail_default") or _truthy(args.get("make_default"), False):
        cfg["mail_default"] = name
    return {"ok": True, "action": "save", "account": _public_account(name, acc, cfg.get("mail_default")),
            "path": config_path(), "message": "настройки почты сохранены (пароль не выводится)"}


def _mail_remove(cfg: dict, args: dict) -> dict:
    name = valid_alias(args.get("name") or args.get("alias") or args.get("account"), "имя аккаунта")
    accounts = _mail_accounts(cfg)
    key = None
    for k in accounts:
        if str(k).lower() == name.lower():
            key = k
            break
    if not key:
        raise CommToolError(f"почтовый аккаунт не найден: {name}")
    accounts.pop(key, None)
    if accounts:
        cfg["mail_accounts"] = accounts
        if str(cfg.get("mail_default") or "").lower() == key.lower():
            cfg["mail_default"] = next(iter(accounts))
    else:
        cfg.pop("mail_accounts", None)
        cfg.pop("mail_default", None)
    return {"ok": True, "action": "remove", "account": key, "message": "почтовый аккаунт удалён"}


def _resolve_account(cfg: dict, args: dict) -> tuple[str, dict]:
    accounts = _mail_accounts(cfg)
    if not accounts:
        raise CommToolError("почта не настроена: mail action=save name=... email=... password=... "
                            "imap_host=... smtp_host=...")
    raw = args.get("account") or args.get("name") or args.get("alias")
    if raw not in (None, ""):
        rs = str(raw).strip()
        for k, v in accounts.items():
            if str(k).lower() == rs.lower() and isinstance(v, dict):
                return k, v
        raise CommToolError(f"почтовый аккаунт не найден: {rs} (есть: {', '.join(accounts)})")
    default = cfg.get("mail_default")
    if default and default in accounts and isinstance(accounts[default], dict):
        return default, accounts[default]
    if len(accounts) == 1:
        k, v = next(iter(accounts.items()))
        return k, v
    raise CommToolError("укажите account (сохранены: " + ", ".join(accounts) + ")")


# ------------------------------------------------------------------ IMAP
def _imap_connect(acc: dict, timeout: int = 20) -> imaplib.IMAP4:
    host = acc["imap_host"]
    port = int(acc.get("imap_port") or (993 if acc.get("imap_ssl", True) else 143))
    password = str(acc.get("password") or "")
    try:
        if acc.get("imap_ssl", True):
            ctx = ssl.create_default_context()
            imap = imaplib.IMAP4_SSL(host, port, ssl_context=ctx, timeout=timeout)
        else:
            imap = imaplib.IMAP4(host, port, timeout=timeout)
    except Exception as e:
        raise CommToolError(redact(f"не удалось подключиться к IMAP {host}:{port}: {e}", [password]))
    try:
        typ, data = imap.login(str(acc.get("username") or acc.get("email")), password)
        if typ != "OK":
            raise CommToolError("IMAP: не удалось войти (проверьте логин и пароль приложения)")
        return imap
    except CommToolError:
        try:
            imap.logout()
        except Exception:
            pass
        raise
    except Exception as e:
        try:
            imap.logout()
        except Exception:
            pass
        raise CommToolError(redact(f"ошибка входа в IMAP: {e}", [password]))


def _imap_logout(imap) -> None:
    if not imap:
        return
    try:
        imap.logout()
    except Exception:
        pass


def _imap_list_folders(imap) -> list[dict]:
    try:
        typ, data = imap.list()
    except Exception as e:
        raise CommToolError(f"IMAP не вернул список папок: {e}")
    if typ != "OK":
        raise CommToolError("IMAP: не удалось получить список папок")
    out = []
    for item in data or []:
        if item is None:
            continue
        if isinstance(item, tuple):
            raw = item[0]
        else:
            raw = item
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8", "replace")
        raw = str(raw or "")
        # (\HasNoChildren) "/" "INBOX"
        m = re.match(r'^\((?P<flags>[^)]*)\)\s+(?P<delim>"[^"]*"|NIL)\s+(?P<name>.+)$', raw)
        if not m:
            continue
        flags = m.group("flags").split()
        delim = m.group("delim")
        if delim.startswith('"'):
            delim = delim[1:-1]
        else:
            delim = ""
        name_raw = m.group("name").strip()
        if name_raw.startswith('"') and name_raw.endswith('"'):
            name_raw = name_raw[1:-1].replace('\\"', '"').replace("\\\\", "\\")
        name = _mutf7_decode(name_raw)
        out.append({"name": name, "raw": name_raw, "delimiter": delim,
                    "flags": [f.lower() for f in flags if f]})
    return out


def _folder_find(imap, folder: str) -> str:
    """Вернуть реальное (raw) имя папки, если пользователь дал русское/краткое имя."""
    want = clean_text(folder, 200)
    if not want or any(c in want for c in "\r\n\x00"):
        raise CommToolError("некорректное имя папки")
    try:
        folders = _imap_list_folders(imap)
    except Exception:
        folders = []
    wl = want.lower()
    for f in folders:
        if f["name"].lower() == wl:
            return f["raw"]
    aliases = {"inbox": "INBOX", "входящие": "INBOX", "sent": "Sent", "отправленные": "Sent",
               "drafts": "Drafts", "черновики": "Drafts", "trash": "Trash", "корзина": "Trash",
               "spam": "Spam", "junk": "Spam", "спам": "Spam"}
    target = aliases.get(wl)
    if target:
        for f in folders:
            if f["name"].lower() == target.lower() or target.lower() in f["name"].lower():
                return f["raw"]
    return _mutf7_encode(want) if not want.isascii() else want


def _imap_special(imap, flag: str, names: tuple[str, ...]) -> str | None:
    try:
        folders = _imap_list_folders(imap)
    except Exception:
        return None
    for f in folders:
        if flag.lower() in f["flags"]:
            return f["raw"]
    for f in folders:
        low = f["name"].lower()
        if any(nm.lower() in low for nm in names):
            return f["raw"]
    return None


def _imap_fetch(imap, uid: str, spec: str) -> tuple[str, bytes]:
    try:
        typ, data = imap.uid("fetch", str(uid), spec)
    except Exception as e:
        raise CommToolError(f"IMAP fetch ошибка: {e}")
    if typ != "OK":
        raise CommToolError(f"IMAP не вернул сообщение uid={uid}")
    meta = []
    raw_parts = []
    for item in data or []:
        if item is None:
            continue
        if isinstance(item, tuple):
            meta.append(item[0].decode("utf-8", "replace") if isinstance(item[0], bytes) else str(item[0]))
            if len(item) > 1:
                raw_parts.append(item[1] if isinstance(item[1], bytes) else str(item[1]).encode())
        else:
            meta.append(item.decode("utf-8", "replace") if isinstance(item, bytes) else str(item))
    meta_s = " ".join(meta)
    flags = ""
    fm = re.search(r"FLAGS\s*\(([^)]*)\)", meta_s)
    if fm:
        flags = fm.group(1)
    raw = b"".join(raw_parts)
    return flags, raw


_MAX_NEW_UIDS = 200


def _mail_list(acc: dict, args: dict, *, is_search: bool = False) -> dict:
    folder_arg = clean_text(args.get("folder") or args.get("mailbox") or "INBOX", 200) or "INBOX"
    limit = _as_int(args.get("limit") or args.get("count") or 10, 10, 1, 50)
    unread = _truthy(args.get("unread") or args.get("unseen"), False)
    from_q = clean_text(args.get("from"), 200)
    subject_q = clean_text(args.get("subject"), 200)
    query = clean_text(args.get("query") or args.get("q") or args.get("text"), 300)
    since = args.get("since")
    before = args.get("before")
    criteria: list[str] = []
    if unread:
        criteria.append("UNSEEN")
    if since:
        criteria += ["SINCE", _imap_date(since, "since")]
    if before:
        criteria += ["BEFORE", _imap_date(before, "before")]
    if from_q and from_q.isascii() and '"' not in from_q:
        criteria += ["FROM", '"' + from_q + '"']
    if subject_q and subject_q.isascii() and '"' not in subject_q:
        criteria += ["SUBJECT", '"' + subject_q + '"']
    if query and query.isascii() and '"' not in query and not (from_q or subject_q):
        criteria += ["TEXT", '"' + query + '"']
    if not criteria:
        criteria = ["ALL"]
    imap = _imap_connect(acc)
    try:
        raw_folder = _folder_find(imap, folder_arg)
        typ, _ = imap.select(_imap_quote(raw_folder), readonly=False)
        if typ != "OK":
            raise CommToolError(f"папка не найдена: {folder_arg}")
        try:
            typ, data = imap.uid("search", None, *criteria)
        except Exception:
            # fallback без TEXT для не-ASCII/капризных серверов
            simple = [c for c in criteria if c not in ("TEXT",)]
            if from_q or subject_q or query:
                simple = ["UNSEEN"] if unread else ["ALL"]
            typ, data = imap.uid("search", None, *simple)
        if typ != "OK":
            raise CommToolError("IMAP search не выполнен")
        uids = []
        for part in data or []:
            if isinstance(part, bytes):
                part = part.decode("ascii", "replace")
            for tok in str(part or "").split():
                if tok.isdigit():
                    uids.append(tok)
        # новые сообщения — в конце списка UID
        uids = uids[-_MAX_NEW_UIDS:]
        messages: list[dict] = []
        q_low = query.lower()
        from_low = from_q.lower()
        subj_low = subject_q.lower()
        for uid in reversed(uids):
            if len(messages) >= limit:
                break
            flags, raw = _imap_fetch(
                imap, uid,
                "(FLAGS BODY.PEEK[HEADER.FIELDS (FROM TO SUBJECT DATE MESSAGE-ID)])",
            )
            if not raw:
                continue
            try:
                msg = email.message_from_bytes(raw)
            except Exception:
                continue
            frm = _parse_addr_list(msg.get("From"))
            to = _parse_addr_list(msg.get("To"))
            subj = _decode_header_val(email.header.make_header(email.header.decode_header(msg.get("Subject", ""))))
            date = _parse_date(msg.get("Date"))
            m = {
                "uid": uid,
                "id": uid,
                "from": ", ".join(frm) or _decode_header_val(msg.get("From")),
                "to": to,
                "subject": subj,
                "date": date,
                "seen": "\\Seen" in flags,
                "flagged": "\\Flagged" in flags,
                "message_id": _decode_header_val(msg.get("Message-ID")),
            }
            hay = (m["from"] + " " + m["subject"]).lower()
            if from_low and from_low not in m["from"].lower():
                continue
            if subj_low and subj_low not in m["subject"].lower():
                continue
            if q_low and q_low not in hay:
                continue
            messages.append(m)
        return {"ok": True, "action": "search" if is_search else "list", "folder": clean_text(folder_arg, 200),
                "count": len(messages), "messages": messages,
                "message": "писем нет" if not messages else None}
    finally:
        _imap_logout(imap)


def _extract_body(msg) -> str:
    try:
        part = msg.get_body(preferencelist=("plain", "html"))
        if part is not None:
            content = part.get_content()
            if isinstance(content, bytes):
                content = content.decode("utf-8", "replace")
            if part.get_content_type() == "text/html":
                return strip_html(content)
            return content
    except Exception:
        pass
    for part in msg.walk():
        if part.get_content_maintype() == "multipart":
            continue
        if part.get_content_type() in ("text/plain", "text/html"):
            try:
                payload = part.get_payload(decode=True) or b""
                txt = payload.decode(part.get_content_charset() or "utf-8", "replace")
                return strip_html(txt) if part.get_content_type() == "text/html" else txt
            except Exception:
                continue
    return ""


def _mail_read(acc: dict, args: dict) -> dict:
    uid_raw = args.get("uid") or args.get("id") or args.get("message_id")
    if uid_raw in (None, ""):
        raise CommToolError("укажите uid/id письма (из mail action=list)")
    uid_s = clean_text(uid_raw, 32)
    if not uid_s.isdigit():
        raise CommToolError("uid письма должен быть числом (получите его через mail action=list)")
    folder_arg = clean_text(args.get("folder") or args.get("mailbox") or "INBOX", 200) or "INBOX"
    mark_seen = _truthy(args.get("mark_seen"), True)
    save_att_raw = args.get("save_attachments") or args.get("attachments_dir")
    save_attachments = _truthy(args.get("save_attachments"), False) if args.get("save_attachments") is not None else bool(args.get("attachments_dir"))
    att_dir = None
    if save_attachments:
        if isinstance(save_att_raw, str) and save_att_raw.strip():
            att_dir = _resolve_path(save_att_raw, default_dir=os.path.join(_workspace_dir(), "mail"))
        else:
            att_dir = os.path.join(_workspace_dir(), "mail")
        os.makedirs(att_dir, exist_ok=True)
    imap = _imap_connect(acc)
    try:
        raw_folder = _folder_find(imap, folder_arg)
        typ, _ = imap.select(_imap_quote(raw_folder), readonly=not mark_seen)
        if typ != "OK":
            raise CommToolError(f"папка не найдена: {folder_arg}")
        flags, raw = _imap_fetch(imap, uid_s, "(FLAGS BODY.PEEK[])")
        if not raw:
            raise CommToolError(f"письмо uid={uid_s} не найдено в папке {folder_arg}")
        msg = email.message_from_bytes(raw, policy=email.policy.default)
        attachments = []
        saved = []
        for part in msg.iter_attachments():
            fname = part.get_filename() or "attachment"
            try:
                payload = part.get_payload(decode=True) or b""
            except Exception:
                payload = b""
            info = {"filename": fname, "content_type": part.get_content_type(), "size": len(payload)}
            if att_dir:
                safe = re.sub(r"[^A-Za-z0-9А-Яа-яЁё._ -]", "_", os.path.basename(fname))[:150] or "attachment"
                path = os.path.join(att_dir, safe)
                base, ext = os.path.splitext(path)
                n = 1
                while os.path.exists(path):
                    path = f"{base}-{n}{ext}"
                    n += 1
                try:
                    with open(path, "wb") as f:
                        f.write(payload)
                    info["saved_to"] = path
                    saved.append(path)
                except Exception as e:
                    info["save_error"] = str(e)
            attachments.append(info)
        body = _extract_body(msg)
        if mark_seen:
            try:
                imap.uid("store", uid_s, "+FLAGS", "(\\Seen)")
            except Exception:
                pass
        return {
            "ok": True, "action": "read", "folder": clean_text(folder_arg, 200), "uid": uid_s,
            "from": _parse_addr_list(msg.get("From", "")),
            "to": _parse_addr_list(msg.get("To", "")),
            "cc": _parse_addr_list(msg.get("Cc", "")),
            "subject": _decode_header_val(msg.get("Subject", "")),
            "date": _parse_date(msg.get("Date")),
            "message_id": _decode_header_val(msg.get("Message-ID", "")),
            "flags": flags,
            "body": _trim(body, MAX_TEXT),
            "body_truncated": len(body) > MAX_TEXT,
            "attachments": attachments,
            "saved_attachments": saved or None,
        }
    finally:
        _imap_logout(imap)


def _mail_folders(acc: dict, args: dict) -> dict:
    imap = _imap_connect(acc)
    try:
        folders = _imap_list_folders(imap)
        return {"ok": True, "action": "folders", "count": len(folders),
                "folders": [{"name": f["name"], "flags": f["flags"], "delimiter": f["delimiter"]} for f in folders]}
    finally:
        _imap_logout(imap)


def _mail_mark(acc: dict, args: dict, seen: bool) -> dict:
    uid_s = clean_text(args.get("uid") or args.get("id"), 32)
    if not uid_s.isdigit():
        raise CommToolError("укажите uid письма (число)")
    folder_arg = clean_text(args.get("folder") or args.get("mailbox") or "INBOX", 200) or "INBOX"
    imap = _imap_connect(acc)
    try:
        raw_folder = _folder_find(imap, folder_arg)
        typ, _ = imap.select(_imap_quote(raw_folder), readonly=False)
        if typ != "OK":
            raise CommToolError(f"папка не найдена: {folder_arg}")
        op = "+FLAGS" if seen else "-FLAGS"
        typ, data = imap.uid("store", uid_s, op, "(\\Seen)")
        if typ != "OK":
            raise CommToolError("не удалось изменить флаг письма")
        return {"ok": True, "action": "mark_read" if seen else "mark_unread",
                "folder": clean_text(folder_arg, 200), "uid": uid_s,
                "message": "письмо помечено прочитанным" if seen else "письмо помечено непрочитанным"}
    finally:
        _imap_logout(imap)


def _mail_delete(acc: dict, args: dict) -> dict:
    uid_s = clean_text(args.get("uid") or args.get("id"), 32)
    if not uid_s.isdigit():
        raise CommToolError("укажите uid письма (число)")
    folder_arg = clean_text(args.get("folder") or args.get("mailbox") or "INBOX", 200) or "INBOX"
    permanent = _truthy(args.get("permanent"), False)
    imap = _imap_connect(acc)
    try:
        raw_folder = _folder_find(imap, folder_arg)
        typ, _ = imap.select(_imap_quote(raw_folder), readonly=False)
        if typ != "OK":
            raise CommToolError(f"папка не найдена: {folder_arg}")
        trash = None if permanent else _imap_special(imap, "\\Trash", ("trash", "корзина", "deleted"))
        moved = False
        if trash and trash.lower() != raw_folder.lower():
            try:
                typ, _ = imap.uid("copy", uid_s, _imap_quote(trash))
                if typ == "OK":
                    imap.uid("store", uid_s, "+FLAGS", "(\\Deleted)")
                    imap.expunge()
                    moved = True
            except Exception:
                moved = False
        if not moved:
            typ, _ = imap.uid("store", uid_s, "+FLAGS", "(\\Deleted)")
            if typ != "OK":
                raise CommToolError("не удалось удалить письмо")
            if permanent or _truthy(args.get("expunge"), False):
                imap.expunge()
        return {"ok": True, "action": "delete", "folder": clean_text(folder_arg, 200), "uid": uid_s,
                "moved_to_trash": moved,
                "message": "письмо перемещено в корзину" if moved else "письмо помечено удалённым"}
    finally:
        _imap_logout(imap)


# ------------------------------------------------------------------ отправка и черновики
def _build_message(acc: dict, args: dict, secrets: list[str]) -> tuple[EmailMessage, list[str], list[str], list[str], list[str]]:
    to = split_emails(args.get("to") or args.get("recipient") or args.get("кому"), "получатели")
    if not to:
        raise CommToolError("укажите получателя to")
    cc = split_emails(args.get("cc"), "копия")
    bcc = split_emails(args.get("bcc"), "скрытая копия")
    subject = clean_text(args.get("subject") or args.get("тема"), 400)
    if any(c in subject for c in "\r\n") or "\x00" in subject:
        raise CommToolError("некорректная тема письма")
    body = args.get("body") if "body" in args else (args.get("text") or args.get("message") or "")
    body = str(body or "")
    if len(body) > 200_000:
        raise CommToolError("тело письма слишком большое (максимум 200 000 символов)")
    html_raw = args.get("html")
    html_body = str(html_raw) if html_raw not in (None, "") else ""
    from_name = clean_text(acc.get("from_name") or "", 80)
    addr = acc["email"]
    msg = EmailMessage()
    msg["From"] = f"{from_name} <{addr}>" if from_name else addr
    msg["To"] = ", ".join(to)
    if cc:
        msg["Cc"] = ", ".join(cc)
    if bcc:
        msg["Bcc"] = ", ".join(bcc)
    msg["Subject"] = subject
    msg["Date"] = email.utils.formatdate(localtime=True)
    msg["Message-ID"] = email.utils.make_msgid(domain=addr.rsplit("@", 1)[-1])
    if html_body:
        msg.set_content(body or strip_html(html_body))
        msg.add_alternative(html_body, subtype="html")
    else:
        msg.set_content(body)
    att_raw = args.get("attachments") or args.get("files") or args.get("attach")
    att_paths: list[str] = []
    if att_raw not in (None, ""):
        if isinstance(att_raw, (list, tuple)):
            raws = list(att_raw)
        else:
            raws = [att_raw]
        for raw_p in raws:
            p = _resolve_path(str(raw_p), default_dir=_workspace_dir())
            if not os.path.isfile(p):
                raise CommToolError(f"вложение не найдено: {p}")
            size = os.path.getsize(p)
            if size > 25 * 1024 * 1024:
                raise CommToolError(f"вложение слишком большое (максимум 25 МБ): {os.path.basename(p)}")
            ctype, enc = mimetypes.guess_type(p)
            if ctype and "/" in ctype:
                maintype, subtype = ctype.split("/", 1)
            else:
                maintype, subtype = "application", "octet-stream"
            try:
                with open(p, "rb") as f:
                    data = f.read()
            except Exception as e:
                raise CommToolError(f"не удалось прочитать вложение {p}: {e}")
            msg.add_attachment(data, maintype=maintype, subtype=subtype, filename=os.path.basename(p))
            att_paths.append(p)
    return msg, to, cc, bcc, att_paths


def _smtp_send(acc: dict, msg: EmailMessage, recipients: list[str], timeout: int = 30) -> None:
    host = acc["smtp_host"]
    port = int(acc.get("smtp_port") or 465)
    mode = str(acc.get("smtp_mode") or "ssl").lower()
    username = str(acc.get("username") or acc.get("email") or "")
    password = str(acc.get("password") or "")
    secrets = [password]
    server = None
    try:
        if mode == "ssl":
            ctx = ssl.create_default_context()
            server = smtplib.SMTP_SSL(host, port, timeout=timeout, context=ctx)
        else:
            server = smtplib.SMTP(host, port, timeout=timeout)
            server.ehlo()
            if mode == "starttls":
                ctx = ssl.create_default_context()
                server.starttls(context=ctx)
                server.ehlo()
        if username and password:
            server.login(username, password)
        server.send_message(msg, from_addr=email_addr(acc.get("email")), to_addrs=recipients)
    except smtplib.SMTPAuthenticationError as e:
        raise CommToolError(redact(f"SMTP: не удалось войти (проверьте логин/пароль приложения): {e}", secrets))
    except Exception as e:
        raise CommToolError(redact(f"не удалось отправить письмо через SMTP {host}:{port}: {e}", secrets))
    finally:
        if server is not None:
            try:
                server.quit()
            except Exception:
                try:
                    server.close()
                except Exception:
                    pass


def _imap_append(acc: dict, msg: EmailMessage, *, folder_flag: str, folder_names: tuple[str, ...],
                 default_folder: str, flags: str) -> tuple[str, str | None]:
    """Сохранить копию письма в папку IMAP. Возвращает (folder_name, error|None)."""
    imap = None
    try:
        imap = _imap_connect(acc)
        raw_folder = _imap_special(imap, folder_flag, folder_names) or _mutf7_encode(default_folder)
        typ, data = imap.append(_imap_quote(raw_folder), flags, imaplib.Time2Internaldate(time.time()),
                                msg.as_bytes())
        if typ != "OK":
            return default_folder, redact(str(data)[:200], [str(acc.get("password") or "")])
        return raw_folder, None
    except Exception as e:
        return default_folder, redact(str(e)[:300], [str(acc.get("password") or "")])
    finally:
        _imap_logout(imap)


def _mail_send(acc: dict, args: dict, secrets: list[str], *, draft: bool = False) -> dict:
    msg, to, cc, bcc, att_paths = _build_message(acc, args, secrets)
    if draft:
        folder, err = _imap_append(acc, msg, folder_flag="\\Drafts",
                                   folder_names=("drafts", "черновики"), default_folder="Drafts",
                                   flags="(\\Draft \\Seen)")
        if err:
            raise CommToolError(f"не удалось сохранить черновик: {err}")
        return {"ok": True, "action": "draft", "saved_to": folder, "to": to, "cc": cc or None,
                "subject": _decode_header_val(msg.get("Subject")), "message_id": str(msg.get("Message-ID")),
                "attachments": att_paths or None, "message": "черновик сохранён в папке черновиков"}
    recipients = list(to) + list(cc) + list(bcc)
    _smtp_send(acc, msg, [email_addr(r) for r in recipients])
    out = {
        "ok": True, "action": "send", "sent": True, "to": to, "cc": cc or None, "bcc": bcc or None,
        "subject": _decode_header_val(msg.get("Subject")), "message_id": str(msg.get("Message-ID")),
        "attachments": att_paths or None, "message": "письмо отправлено",
    }
    save_sent = _truthy(args.get("save_sent"), True)
    if save_sent:
        folder, err = _imap_append(acc, msg, folder_flag="\\Sent",
                                   folder_names=("sent", "отправленные"), default_folder="Sent",
                                   flags="(\\Seen)")
        if err:
            out["saved_to_sent"] = False
            out["warning"] = f"письмо отправлено, но копию сохранить не удалось: {err}"
        else:
            out["saved_to_sent"] = True
            out["sent_folder"] = folder
    return out


def _mail_send_draft(acc: dict, args: dict, secrets: list[str]) -> dict:
    uid_s = clean_text(args.get("uid") or args.get("id"), 32)
    if not uid_s.isdigit():
        raise CommToolError("укажите uid черновика (из mail action=list folder=Drafts)")
    folder_arg = clean_text(args.get("folder") or "Drafts", 200)
    imap = _imap_connect(acc)
    try:
        raw_folder = _imap_special(imap, "\\Drafts", ("drafts", "черновики")) or _folder_find(imap, folder_arg)
        typ, _ = imap.select(_imap_quote(raw_folder), readonly=False)
        if typ != "OK":
            raise CommToolError("папка черновиков не найдена")
        flags, raw = _imap_fetch(imap, uid_s, "(FLAGS BODY.PEEK[])")
        if not raw:
            raise CommToolError(f"черновик uid={uid_s} не найден")
        msg = email.message_from_bytes(raw, policy=email.policy.default)
    finally:
        _imap_logout(imap)
    to = _parse_addr_list(msg.get("To", ""))
    cc = _parse_addr_list(msg.get("Cc", ""))
    bcc = _parse_addr_list(msg.get("Bcc", ""))
    recips = [email_addr(r) for r in to + cc + bcc if email_addr(r)]
    if not recips:
        raise CommToolError("в черновике не указаны получатели")
    _smtp_send(acc, msg, recips)
    # удалить черновик после отправки
    imap = None
    try:
        imap = _imap_connect(acc)
        raw_folder = _imap_special(imap, "\\Drafts", ("drafts", "черновики")) or _folder_find(imap, folder_arg)
        imap.select(_imap_quote(raw_folder), readonly=False)
        imap.uid("store", uid_s, "+FLAGS", "(\\Deleted)")
        imap.expunge()
    except Exception:
        pass
    finally:
        _imap_logout(imap)
    return {"ok": True, "action": "send_draft", "sent": True, "to": to, "cc": cc or None,
            "subject": _decode_header_val(msg.get("Subject", "")),
            "message": "черновик отправлен"}


# ------------------------------------------------------------------ диспетчер
def tool_mail(args: dict) -> dict:
    raw_action = str(args.get("action") or "status").strip().lower()
    aliases = {
        "status": "accounts", "list_accounts": "accounts", "accounts": "accounts", "аккаунты": "accounts",
        "save": "save", "add": "save", "configure": "save", "сохранить": "save",
        "remove": "remove", "delete_account": "remove", "удалить": "remove",
        "folders": "folders", "папки": "folders",
        "list": "list", "inbox": "list", "messages": "list", "письма": "list",
        "search": "search", "find": "search", "найти": "search", "поиск": "search",
        "read": "read", "get": "read", "open": "read", "прочитать": "read",
        "send": "send", "отправить": "send",
        "draft": "draft", "save_draft": "draft", "черновик": "draft",
        "send_draft": "send_draft",
        "mark_read": "mark_read", "seen": "mark_read",
        "mark_unread": "mark_unread", "unseen": "mark_unread",
        "delete": "delete", "rm": "delete", "удалить_письмо": "delete",
    }
    action = aliases.get(raw_action, raw_action)
    if action not in ("accounts", "save", "remove", "folders", "list", "search", "read",
                      "send", "draft", "send_draft", "mark_read", "mark_unread", "delete"):
        raise CommToolError(
            "неизвестное действие mail: " + raw_action
            + " (accounts, save, remove, folders, list, search, read, send, draft, send_draft, "
              "mark_read, mark_unread, delete)"
        )
    with _CONFIG_LOCK:
        cfg = load_config()
    if action == "save":
        with _CONFIG_LOCK:
            cfg = load_config()
            res = _mail_save(cfg, args)
            save_config(cfg)
            return res
    if action == "remove":
        with _CONFIG_LOCK:
            cfg = load_config()
            res = _mail_remove(cfg, args)
            save_config(cfg)
            return res
    if action == "accounts":
        accounts = _mail_accounts(cfg)
        default = cfg.get("mail_default")
        items = [_public_account(k, v, default) for k, v in accounts.items() if isinstance(v, dict)]
        return {"ok": True, "action": "accounts", "count": len(items), "accounts": items,
                "default": default,
                "message": "почта не настроена: mail action=save ..." if not items else None}
    account_name, acc = _resolve_account(cfg, args)
    if action == "folders":
        res = _mail_folders(acc, args)
        res["account"] = account_name
        return res
    if action == "list":
        res = _mail_list(acc, args)
        res["account"] = account_name
        return res
    if action == "search":
        res = _mail_list(acc, args, is_search=True)
        res["account"] = account_name
        res["query"] = clean_text(args.get("query") or args.get("q") or args.get("text"), 300) or None
        return res
    if action == "read":
        res = _mail_read(acc, args)
        res["account"] = account_name
        return res
    if action in ("send", "send_draft"):
        secrets = find_secret_values(cfg) + [str(acc.get("password") or "")]
        if action == "send":
            res = _mail_send(acc, args, secrets)
        else:
            res = _mail_send_draft(acc, args, secrets)
        res["account"] = account_name
        return res
    if action == "draft":
        secrets = find_secret_values(cfg) + [str(acc.get("password") or "")]
        res = _mail_send(acc, args, secrets, draft=True)
        res["account"] = account_name
        return res
    if action == "mark_read":
        res = _mail_mark(acc, args, True)
        res["account"] = account_name
        return res
    if action == "mark_unread":
        res = _mail_mark(acc, args, False)
        res["account"] = account_name
        return res
    if action == "delete":
        res = _mail_delete(acc, args)
        res["account"] = account_name
        return res
    raise CommToolError(
        "неизвестное действие mail: " + raw_action
        + " (accounts, save, remove, folders, list, search, read, send, draft, send_draft, "
          "mark_read, mark_unread, delete)"
    )
