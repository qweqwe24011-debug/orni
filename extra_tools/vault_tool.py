"""45. Сейф: менеджер паролей и 2FA (AES-256-GCM + PBKDF2-SHA256).

Сейф хранится в зашифрованном файле ~/.config/voice-assistant/vault.enc
(права 600; путь меняется переменной VOICE_ASSISTANT_VAULT). Мастер-пароль
нигде не сохраняется — только производный ключ в памяти на время сессии
(автоблокировка через VOICE_ASSISTANT_VAULT_TIMEOUT секунд, по умолчанию 300).

Безопасность:
* пароли и TOTP-секреты никогда не возвращаются в результатах инструментов —
  пароль маскируется, копируется в буфер обмена (get/copy/generate);
* TOTP-код считается локально (stdlib hmac) и не раскрывает секрет;
* при неверном мастер-пароле действует задержка после серии попыток;
* экспорт — только зашифрованный файл, импорт — из зашифрованного сейфа.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import struct
import tempfile
import threading
import time
import urllib.parse
import uuid

from ._common import (
    ExtraToolError, clean_list, clean_text, now_iso, redact_all,
)
from system_tools import _as_int, _resolve_path, _truthy, _workspace_dir

_VAULT_LOCK = threading.RLock()
_AAD = b"ornit-vault-v1"
_MASK = "••••••••"
_DEFAULT_ITERATIONS = 390000
_MAX_FAILS = 8
_FAIL_WINDOW = 300
_FAIL_LOCK_SECONDS = 60
_CLIPBOARD_WRITER = None

_SESSION: dict = {
    "key": None,
    "entries": {},
    "meta": {},
    "unlocked_at": None,
    "last_used": None,
    "path": "",
}
_FAILS: dict = {"times": [], "until": 0.0}


class _BadPassword(Exception):
    pass


# ------------------------------------------------------------------ путь/настройки
def vault_path() -> str:
    raw = os.environ.get("VOICE_ASSISTANT_VAULT")
    if raw:
        return os.path.realpath(os.path.abspath(os.path.expanduser(raw)))
    return os.path.join(os.path.expanduser("~"), ".config", "voice-assistant", "vault.enc")


def _iterations() -> int:
    raw = os.environ.get("VOICE_ASSISTANT_VAULT_ITERATIONS")
    if raw:
        try:
            v = int(str(raw).strip())
            if 10000 <= v <= 5000000:
                return v
        except Exception:
            pass
    return _DEFAULT_ITERATIONS


def _timeout() -> int:
    raw = os.environ.get("VOICE_ASSISTANT_VAULT_TIMEOUT", "300")
    try:
        v = int(str(raw).strip())
    except Exception:
        v = 300
    return max(0, min(v, 86400))


# ------------------------------------------------------------------ криптография
def _crypto():
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
        from cryptography.hazmat.primitives import hashes
        from cryptography.exceptions import InvalidTag
    except Exception:
        raise ExtraToolError(
            "для сейфа нужен модуль cryptography (установите: pip install cryptography)"
        )
    return AESGCM, PBKDF2HMAC, hashes, InvalidTag


def _derive_key(password: str, salt: bytes, iterations: int) -> bytes:
    AESGCM, PBKDF2HMAC, hashes, _InvalidTag = _crypto()
    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=32,
        salt=salt,
        iterations=int(iterations),
    )
    return kdf.derive(password.encode("utf-8"))


def _encrypt_payload(key: bytes, payload: dict, salt: bytes, iterations: int,
                     created_at: str) -> dict:
    AESGCM, _PBKDF2HMAC, _hashes, _InvalidTag = _crypto()
    nonce = os.urandom(12)
    plain = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    ct = AESGCM(key).encrypt(nonce, plain, _AAD)
    return {
        "version": 1,
        "kdf": "pbkdf2-sha256",
        "cipher": "aes-256-gcm",
        "iterations": int(iterations),
        "salt": base64.b64encode(salt).decode("ascii"),
        "nonce": base64.b64encode(nonce).decode("ascii"),
        "ciphertext": base64.b64encode(ct).decode("ascii"),
        "created_at": created_at or now_iso(),
        "updated_at": now_iso(),
    }


def _decrypt_obj(obj: dict, password: str) -> tuple[bytes, dict, bytes, int]:
    AESGCM, _PBKDF2HMAC, _hashes, InvalidTag = _crypto()
    if not isinstance(obj, dict):
        raise ExtraToolError("файл сейфа повреждён или имеет неверный формат")
    try:
        iterations = int(obj.get("iterations") or 0)
        salt = base64.b64decode(str(obj.get("salt") or ""), validate=True)
        nonce = base64.b64decode(str(obj.get("nonce") or ""), validate=True)
        ct = base64.b64decode(str(obj.get("ciphertext") or ""), validate=True)
    except Exception:
        raise ExtraToolError("файл сейфа повреждён или имеет неверный формат")
    if not (10000 <= iterations <= 5000000) or len(salt) < 8 or len(nonce) != 12 or not ct:
        raise ExtraToolError("файл сейфа повреждён или имеет неверный формат")
    key = _derive_key(str(password), salt, iterations)
    try:
        plain = AESGCM(key).decrypt(nonce, ct, _AAD)
    except InvalidTag:
        raise _BadPassword()
    except Exception:
        raise ExtraToolError("не удалось расшифровать сейф")
    try:
        payload = json.loads(plain.decode("utf-8"))
    except Exception:
        raise ExtraToolError("содержимое сейфа повреждено")
    if not isinstance(payload, dict) or not isinstance(payload.get("entries"), dict):
        raise ExtraToolError("содержимое сейфа имеет неверный формат")
    entries = {}
    for k, v in payload["entries"].items():
        if isinstance(v, dict) and isinstance(v.get("title"), str) and v.get("title").strip():
            e = dict(v)
            e["id"] = str(e.get("id") or k)
            entries[e["id"]] = e
    payload["entries"] = entries
    return key, payload, salt, iterations


def _atomic_write_bytes(path: str, data: bytes, mode: int = 0o600) -> None:
    parent = os.path.dirname(path) or "."
    os.makedirs(parent, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".vault-", suffix=".tmp", dir=parent)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            try:
                os.fsync(f.fileno())
            except Exception:
                pass
        try:
            os.chmod(tmp, mode)
        except Exception:
            pass
        os.replace(tmp, path)
        try:
            os.chmod(path, mode)
        except Exception:
            pass
    except Exception:
        try:
            os.unlink(tmp)
        except Exception:
            pass
        raise


def _write_vault_obj(path: str, obj: dict) -> None:
    data = (json.dumps(obj, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    _atomic_write_bytes(path, data, 0o600)


def _read_vault_obj(path: str) -> dict:
    try:
        with open(path, "rb") as f:
            raw = f.read(64 * 1024 * 1024)
    except FileNotFoundError:
        raise ExtraToolError("сейф ещё не создан: выполните action=init с мастер-паролем")
    except Exception:
        raise ExtraToolError("не удалось прочитать файл сейфа")
    try:
        obj = json.loads(raw.decode("utf-8"))
    except Exception:
        raise ExtraToolError("файл сейфа повреждён или имеет неверный формат")
    if not isinstance(obj, dict):
        raise ExtraToolError("файл сейфа повреждён или имеет неверный формат")
    return obj


# ------------------------------------------------------------------ блокировка попыток
def _check_lockout() -> None:
    until = float(_FAILS.get("until") or 0.0)
    now = time.time()
    if until > now:
        raise ExtraToolError(
            f"слишком много неверных попыток — повторите через {int(until - now) + 1} с"
        )


def _record_fail() -> None:
    now = time.time()
    times = [t for t in (_FAILS.get("times") or []) if now - t < _FAIL_WINDOW]
    times.append(now)
    if len(times) >= _MAX_FAILS:
        _FAILS["until"] = now + _FAIL_LOCK_SECONDS
        _FAILS["times"] = []
    else:
        _FAILS["times"] = times


def _reset_fails() -> None:
    _FAILS["times"] = []
    _FAILS["until"] = 0.0


# ------------------------------------------------------------------ сессия
def _drop_session() -> None:
    with _VAULT_LOCK:
        _SESSION["key"] = None
        _SESSION["entries"] = {}
        _SESSION["meta"] = {}
        _SESSION["unlocked_at"] = None
        _SESSION["last_used"] = None
        _SESSION["path"] = ""


def _check_autolock() -> None:
    with _VAULT_LOCK:
        if _SESSION["key"] is None:
            return
        timeout = _timeout()
        last = _SESSION.get("last_used") or 0.0
        if timeout > 0 and last and time.time() - last > timeout:
            _drop_session()
            return
        if _SESSION.get("path") != os.path.realpath(vault_path()):
            _drop_session()


def _require_unlocked() -> dict:
    _check_autolock()
    if _SESSION["key"] is None:
        raise ExtraToolError("сейф заблокирован: выполните action=unlock с мастер-паролем")
    with _VAULT_LOCK:
        _SESSION["last_used"] = time.time()
    return _SESSION


def _save_session() -> None:
    with _VAULT_LOCK:
        if _SESSION["key"] is None:
            raise ExtraToolError("сейф заблокирован")
        meta = _SESSION["meta"] or {}
        created = str(meta.get("created_at") or now_iso())
        payload = {
            "version": 1,
            "entries": _SESSION["entries"],
            "created_at": created,
            "updated_at": now_iso(),
        }
        obj = _encrypt_payload(
            _SESSION["key"], payload, meta["salt"], int(meta["iterations"]), created
        )
        _write_vault_obj(_SESSION["path"], obj)
        meta["updated_at"] = obj["updated_at"]
        _SESSION["last_used"] = time.time()


# ------------------------------------------------------------------ буфер обмена
def _clipboard_write(text: str) -> None:
    writer = _CLIPBOARD_WRITER
    if callable(writer):
        try:
            writer(text)
            return
        except Exception as e:
            raise ExtraToolError(f"не удалось скопировать в буфер обмена: {redact_all(str(e))[:200]}")
    try:
        import assistant_tools as at
        at._clipboard_write_text(text)
    except ExtraToolError:
        raise
    except Exception as e:
        raise ExtraToolError(f"не удалось скопировать в буфер обмена: {redact_all(str(e))[:200]}")


def _copy_best_effort(text: str) -> tuple[bool, str]:
    try:
        _clipboard_write(text)
        return True, ""
    except Exception as e:
        return False, redact_all(str(e))[:200]


# ------------------------------------------------------------------ пароли/TOTP
def _generate_password(length: int, *, symbols: bool = True, digits: bool = True,
                       upper: bool = True, lower: bool = True) -> str:
    length = max(8, min(int(length), 256))
    pools = []
    if lower:
        pools.append("abcdefghijkmnopqrstuvwxyz")
    if upper:
        pools.append("ABCDEFGHJKLMNPQRSTUVWXYZ")
    if digits:
        pools.append("23456789")
    if symbols:
        pools.append("!@#$%^&*()-_=+[]{}:,.?")
    if not pools:
        pools = ["abcdefghijkmnopqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789"]
    chars = [secrets.choice(p) for p in pools]
    alphabet = "".join(pools)
    while len(chars) < length:
        chars.append(secrets.choice(alphabet))
    secrets.SystemRandom().shuffle(chars)
    return "".join(chars[:length])


def _b32_secret(raw: str) -> str:
    s = re.sub(r"[\s-]+", "", str(raw or "").strip()).upper().rstrip("=")
    if not s or not re.fullmatch(r"[A-Z2-7]+", s):
        raise ExtraToolError("некорректный TOTP-секрет (нужен base32: A–Z, 2–7)")
    try:
        base64.b32decode(s + "=" * (-len(s) % 8))
    except Exception:
        raise ExtraToolError("некорректный TOTP-секрет (base32 не декодируется)")
    return s


def _normalize_totp_args(args: dict) -> dict | None:
    raw_uri = args.get("totp_uri") or args.get("otpauth")
    raw_secret = args.get("totp_secret") or args.get("otp_secret")
    if raw_secret is None and args.get("totp") is not None:
        tv = args.get("totp")
        if isinstance(tv, dict):
            raw_secret = tv.get("secret") or tv.get("secret_key") or tv.get("key")
            if not args.get("totp_issuer") and tv.get("issuer"):
                args = {**args, "totp_issuer": tv.get("issuer")}
            if not args.get("totp_account") and tv.get("account"):
                args = {**args, "totp_account": tv.get("account")}
            if not args.get("totp_digits") and tv.get("digits"):
                args = {**args, "totp_digits": tv.get("digits")}
            if not args.get("totp_period") and tv.get("period"):
                args = {**args, "totp_period": tv.get("period")}
            if not args.get("totp_algorithm") and tv.get("algorithm"):
                args = {**args, "totp_algorithm": tv.get("algorithm")}
        elif isinstance(tv, str):
            raw_secret = tv
    issuer = clean_text(args.get("totp_issuer") or args.get("issuer"), 120)
    account = clean_text(args.get("totp_account"), 200)
    digits = _as_int(args.get("totp_digits") or args.get("digits") or 6, 6, 6, 8)
    period = _as_int(args.get("totp_period") or args.get("period") or 30, 30, 5, 300)
    algorithm = str(args.get("totp_algorithm") or args.get("algorithm") or "SHA1").strip().upper()
    uri = clean_text(raw_uri, 2000)
    if not uri and isinstance(raw_secret, str) and raw_secret.strip().lower().startswith("otpauth://"):
        uri = raw_secret.strip()
        raw_secret = None
    if uri:
        parsed = urllib.parse.urlparse(uri)
        if parsed.scheme.lower() != "otpauth":
            raise ExtraToolError("некорректный otpauth URI")
        qs = urllib.parse.parse_qs(parsed.query)
        raw_secret = (qs.get("secret") or [""])[0]
        if not issuer:
            issuer = clean_text((qs.get("issuer") or [""])[0], 120)
        label = urllib.parse.unquote(parsed.path.lstrip("/"))
        if label:
            if ":" in label:
                a, b = label.split(":", 1)
                if not issuer:
                    issuer = clean_text(a.strip(), 120)
                account = account or clean_text(b.strip(), 200)
            else:
                account = account or clean_text(label, 200)
        if "digits" in qs:
            digits = _as_int((qs.get("digits") or ["6"])[0], 6, 6, 8)
        if "period" in qs:
            period = _as_int((qs.get("period") or ["30"])[0], 30, 5, 300)
        if "algorithm" in qs:
            algorithm = str((qs.get("algorithm") or ["SHA1"])[0]).strip().upper()
    if raw_secret in (None, ""):
        if not any(k in args for k in ("totp_secret", "otp_secret", "totp_uri", "otpauth", "totp")):
            return None
        raise ExtraToolError("укажите TOTP-секрет (totp_secret) или otpauth URI")
    sec = _b32_secret(str(raw_secret))
    algo_aliases = {"SHA1": "SHA1", "SHA-1": "SHA1", "SHA256": "SHA256", "SHA-256": "SHA256",
                    "SHA512": "SHA512", "SHA-512": "SHA512"}
    algorithm = algo_aliases.get(algorithm, "")
    if not algorithm:
        raise ExtraToolError("totp_algorithm должен быть SHA1, SHA256 или SHA512")
    return {
        "secret": sec, "issuer": issuer, "account": account,
        "digits": digits, "period": period, "algorithm": algorithm,
    }


def totp_now(totp: dict, at: float | None = None) -> dict:
    sec = _b32_secret(totp.get("secret") or "")
    digits = max(6, min(8, int(totp.get("digits") or 6)))
    period = max(5, min(300, int(totp.get("period") or 30)))
    algorithm = str(totp.get("algorithm") or "SHA1").upper()
    algo = {"SHA1": hashlib.sha1, "SHA256": hashlib.sha256, "SHA512": hashlib.sha512}.get(algorithm)
    if algo is None:
        raise ExtraToolError("неподдерживаемый алгоритм TOTP")
    ts = float(at if at is not None else time.time())
    counter = int(ts // period)
    key = base64.b32decode(sec + "=" * (-len(sec) % 8))
    digest = hmac.new(key, struct.pack(">Q", counter), algo).digest()
    off = digest[-1] & 0x0F
    val = (struct.unpack(">I", digest[off:off + 4])[0] & 0x7FFFFFFF) % (10 ** digits)
    code = f"{val:0{digits}d}"
    remaining = period - (int(ts) % period)
    return {"code": code, "remaining_s": remaining, "period": period, "digits": digits}


# ------------------------------------------------------------------ записи
def _clean_title(raw) -> str:
    s = " ".join(str(raw or "").replace("\r", " ").replace("\n", " ").split())
    if not s:
        raise ExtraToolError("укажите название записи (name/title)")
    if len(s) > 160:
        raise ExtraToolError("слишком длинное название записи (максимум 160 символов)")
    return s


def _single_line(raw, limit: int) -> str:
    s = str(raw if raw is not None else "").replace("\r", " ").replace("\n", " ")
    return " ".join(s.split())[:limit]


def _arg(args: dict, *keys):
    for k in keys:
        if k in args:
            return True, args.get(k)
    return False, None


def _new_id(entries: dict) -> str:
    while True:
        eid = "v-" + uuid.uuid4().hex[:10]
        if eid not in entries:
            return eid


def _find_by_title(entries: dict, title: str) -> dict | None:
    low = title.strip().lower()
    for e in entries.values():
        if str(e.get("title") or "").strip().lower() == low:
            return e
    return None


def _find_entry(entries: dict, args: dict) -> dict:
    ref = args.get("id") or args.get("entry_id") or args.get("entry") or args.get("name") or args.get("title")
    ref = clean_text(ref, 200)
    if not ref:
        raise ExtraToolError("укажите id или название записи (id/name)")
    if ref in entries:
        return entries[ref]
    low = ref.lower()
    by_title = [e for e in entries.values() if str(e.get("title") or "").lower() == low]
    if len(by_title) == 1:
        return by_title[0]
    if len(by_title) > 1:
        raise ExtraToolError("несколько записей с таким названием — укажите id")
    by_prefix = [e for e in entries.values() if str(e.get("id") or "").startswith(ref)]
    if len(by_prefix) == 1:
        return by_prefix[0]
    if len(by_prefix) > 1:
        raise ExtraToolError("несколько записей совпадают с id — укажите id точнее")
    raise ExtraToolError(f"запись не найдена: {ref}")


def _public_entry(e: dict, *, include_notes: bool = False) -> dict:
    totp = e.get("totp") if isinstance(e.get("totp"), dict) else {}
    out = {
        "id": e.get("id"),
        "title": e.get("title"),
        "username": e.get("username") or "",
        "url": e.get("url") or "",
        "folder": e.get("folder") or "",
        "tags": list(e.get("tags") or []),
        "has_password": bool(e.get("password")),
        "password_masked": _MASK if e.get("password") else "",
        "has_totp": bool(totp.get("secret")),
        "created_at": e.get("created_at"),
        "updated_at": e.get("updated_at"),
    }
    if totp:
        out.update({
            "totp_issuer": totp.get("issuer") or "",
            "totp_account": totp.get("account") or "",
            "totp_digits": int(totp.get("digits") or 6),
            "totp_period": int(totp.get("period") or 30),
            "totp_algorithm": str(totp.get("algorithm") or "SHA1").upper(),
        })
    if include_notes:
        out["notes"] = e.get("notes") or ""
    return out


def _apply_fields(entry: dict, args: dict, *, creating: bool) -> dict:
    """Применить поля из args к записи. Возвращает {updated:[], generated_pw: str|None}."""
    updated: list[str] = []
    generated_pw: str | None = None

    has_u, u = _arg(args, "username", "login", "email", "user")
    if has_u:
        entry["username"] = _single_line(u, 300)
        updated.append("username")
    has_url, u = _arg(args, "url", "website", "site")
    if has_url:
        entry["url"] = _single_line(u, 1000)
        updated.append("url")
    has_notes, n = _arg(args, "notes", "note", "comment")
    if has_notes:
        entry["notes"] = str(n if n is not None else "").strip()[:5000]
        updated.append("notes")
    has_tags, t = _arg(args, "tags", "tag")
    if has_tags:
        entry["tags"] = clean_list(t, 20)
        updated.append("tags")
    has_folder, f = _arg(args, "folder", "group")
    if has_folder:
        entry["folder"] = _single_line(f, 80)
        updated.append("folder")

    has_pw, pw_val = _arg(args, "password", "pass")
    gen_flag = _truthy(args.get("generate") if "generate" in args else args.get("generate_password"), False)
    explicit_pw = has_pw and str(pw_val if pw_val is not None else "") != ""
    if explicit_pw:
        pw = str(pw_val)
        if len(pw) > 2000:
            raise ExtraToolError("слишком длинный пароль (максимум 2000 символов)")
        entry["password"] = pw
        updated.append("password")
    elif gen_flag:
        length = _as_int(args.get("length") or args.get("password_length") or 20, 20, 8, 256)
        symbols = _truthy(args.get("symbols"), True)
        digits = _truthy(args.get("digits"), True)
        upper = _truthy(args.get("upper"), True)
        lower = _truthy(args.get("lower"), True)
        pw = _generate_password(length, symbols=symbols, digits=digits, upper=upper, lower=lower)
        entry["password"] = pw
        generated_pw = pw
        updated.append("password")
    elif _truthy(args.get("clear_password"), False):
        if "password" in entry:
            entry.pop("password", None)
            updated.append("password")

    if _truthy(args.get("clear_totp"), False) and "totp" in entry:
        entry.pop("totp", None)
        updated.append("totp")
    totp_args_present = any(
        k in args for k in ("totp_secret", "otp_secret", "totp_uri", "otpauth", "totp")
    ) and not isinstance(args.get("totp"), bool)
    if totp_args_present:
        totp = _normalize_totp_args(args)
        if totp is not None:
            entry["totp"] = totp
            updated.append("totp")

    return {"updated": updated, "generated_pw": generated_pw}


def _finish_entry_update(entry: dict, res: dict) -> dict:
    out = {"ok": True, "entry": _public_entry(entry), "updated": res["updated"]}
    if res.get("generated_pw"):
        copied, note = _copy_best_effort(res["generated_pw"])
        out["generated_password"] = True
        out["password_masked"] = _MASK
        out["copied_to_clipboard"] = copied
        if not copied:
            out["clipboard_note"] = note or "буфер обмена недоступен"
    return out


# ------------------------------------------------------------------ действия
def _status() -> dict:
    _check_autolock()
    path = vault_path()
    exists = os.path.isfile(path)
    with _VAULT_LOCK:
        unlocked = _SESSION["key"] is not None
        out = {
            "ok": True,
            "action": "status",
            "locked": not unlocked,
            "exists": exists,
            "path": path,
            "timeout_s": _timeout(),
            "iterations": _iterations(),
            "crypto": "AES-256-GCM / PBKDF2-SHA256",
            "master_password_stored": False,
            "capabilities": ["passwords", "totp", "copy_to_clipboard", "export_encrypted", "import_encrypted"],
        }
        if exists:
            try:
                st = os.stat(path)
                out["bytes"] = st.st_size
                out["updated_at"] = time.strftime(
                    "%Y-%m-%dT%H:%M:%S%z", time.localtime(st.st_mtime)
                )
            except Exception:
                pass
        if unlocked:
            entries = list(_SESSION["entries"].values())
            folders = sorted({str(e.get("folder") or "") for e in entries if e.get("folder")})
            tags = sorted({str(t) for e in entries for t in (e.get("tags") or []) if str(t)})
            out.update({
                "entries_count": len(entries),
                "with_password": sum(1 for e in entries if e.get("password")),
                "with_totp": sum(1 for e in entries if isinstance(e.get("totp"), dict) and e["totp"].get("secret")),
                "folders": folders,
                "tags": tags[:50],
                "unlocked_at": _SESSION.get("unlocked_at"),
                "last_used": _SESSION.get("last_used"),
                "vault_created_at": (_SESSION.get("meta") or {}).get("created_at"),
            })
        return out


def _unlock_session(path: str, password: str, obj: dict, key: bytes, payload: dict,
                    salt: bytes, iterations: int) -> None:
    with _VAULT_LOCK:
        _SESSION["key"] = key
        _SESSION["entries"] = payload["entries"]
        _SESSION["meta"] = {
            "salt": salt, "iterations": iterations,
            "created_at": str(payload.get("created_at") or obj.get("created_at") or now_iso()),
            "updated_at": obj.get("updated_at") or now_iso(),
        }
        _SESSION["unlocked_at"] = now_iso()
        _SESSION["last_used"] = time.time()
        _SESSION["path"] = os.path.realpath(path)


def _action_init(args: dict) -> dict:
    path = vault_path()
    exists = os.path.isfile(path)
    if exists and not _truthy(args.get("force"), False):
        raise ExtraToolError(
            "сейф уже создан — используйте action=unlock или action=change_password"
        )
    pw = str(
        args.get("master_password") or args.get("password") or args.get("new_password") or ""
    )
    if len(pw) < 8:
        raise ExtraToolError("мастер-пароль должен быть не короче 8 символов")
    salt = os.urandom(16)
    iterations = _iterations()
    key = _derive_key(pw, salt, iterations)
    created = now_iso()
    payload = {"version": 1, "entries": {}, "created_at": created, "updated_at": created}
    obj = _encrypt_payload(key, payload, salt, iterations, created)
    with _VAULT_LOCK:
        _write_vault_obj(path, obj)
        _unlock_session(path, pw, obj, key, payload, salt, iterations)
    _reset_fails()
    out = _status()
    out["action"] = "init"
    out["created"] = True
    out["message"] = "сейф создан и разблокирован; мастер-пароль нигде не сохраняется"
    return out


def _action_unlock(args: dict) -> dict:
    _check_lockout()
    pw = str(args.get("master_password") or args.get("password") or args.get("passphrase") or "")
    if not pw:
        raise ExtraToolError("укажите мастер-пароль (master_password)")
    path = vault_path()
    obj = _read_vault_obj(path)
    try:
        key, payload, salt, iterations = _decrypt_obj(obj, pw)
    except _BadPassword:
        _record_fail()
        raise ExtraToolError("неверный мастер-пароль")
    _reset_fails()
    _unlock_session(path, pw, obj, key, payload, salt, iterations)
    out = _status()
    out["action"] = "unlock"
    out["unlocked"] = True
    return out


def _action_lock() -> dict:
    _drop_session()
    return {"ok": True, "action": "lock", "locked": True, "message": "сейф заблокирован"}


def _action_change_password(args: dict) -> dict:
    new_pw = str(
        args.get("new_password") or args.get("new_master_password") or args.get("password") or ""
    )
    old_pw = str(args.get("old_password") or args.get("current_password") or "")
    if len(new_pw) < 8:
        raise ExtraToolError("новый мастер-пароль должен быть не короче 8 символов")
    _check_autolock()
    path = vault_path()
    with _VAULT_LOCK:
        unlocked = _SESSION["key"] is not None
        if not unlocked:
            if not old_pw:
                _check_lockout()
                raise ExtraToolError(
                    "сейф заблокирован: укажите старый пароль (old_password) и новый (new_password)"
                )
            _check_lockout()
            obj = _read_vault_obj(path)
            try:
                key, payload, salt, iterations = _decrypt_obj(obj, old_pw)
            except _BadPassword:
                _record_fail()
                raise ExtraToolError("неверный мастер-пароль")
            entries = payload["entries"]
            created = str(payload.get("created_at") or obj.get("created_at") or now_iso())
        else:
            if old_pw:
                meta = _SESSION["meta"]
                try:
                    test_key = _derive_key(old_pw, meta["salt"], int(meta["iterations"]))
                except Exception:
                    test_key = b""
                if not hmac.compare_digest(test_key, _SESSION["key"]):
                    raise ExtraToolError("неверный текущий мастер-пароль")
            entries = _SESSION["entries"]
            created = str((_SESSION["meta"] or {}).get("created_at") or now_iso())
        _reset_fails()
        new_salt = os.urandom(16)
        new_iterations = _iterations()
        new_key = _derive_key(new_pw, new_salt, new_iterations)
        payload = {"version": 1, "entries": entries, "created_at": created, "updated_at": now_iso()}
        obj = _encrypt_payload(new_key, payload, new_salt, new_iterations, created)
        _write_vault_obj(path, obj)
        _SESSION["key"] = new_key
        _SESSION["entries"] = entries
        _SESSION["meta"] = {
            "salt": new_salt, "iterations": new_iterations,
            "created_at": created, "updated_at": obj["updated_at"],
        }
        _SESSION["unlocked_at"] = now_iso()
        _SESSION["last_used"] = time.time()
        _SESSION["path"] = os.path.realpath(path)
    return {
        "ok": True, "action": "change_password",
        "message": "мастер-пароль изменён; сейф перешифрован",
        "entries_count": len(entries),
    }


def _action_add_or_update(args: dict, *, mode: str) -> dict:
    _require_unlocked()
    with _VAULT_LOCK:
        entries = _SESSION["entries"]
        if mode == "add":
            title = _clean_title(args.get("name") or args.get("title") or args.get("service") or args.get("site"))
            if _find_by_title(entries, title):
                raise ExtraToolError(
                    f"запись уже существует: «{title}» (используйте action=update или action=save)"
                )
            now = now_iso()
            entry = {
                "id": _new_id(entries), "title": title, "username": "", "url": "",
                "notes": "", "tags": [], "folder": "", "created_at": now, "updated_at": now,
            }
            res = _apply_fields(entry, args, creating=True)
            entry["updated_at"] = now_iso()
            entries[entry["id"]] = entry
            _save_session()
            out = _finish_entry_update(entry, res)
            out["action"] = "add"
            out["created"] = True
            return out

        if mode == "save":
            title = _clean_title(args.get("name") or args.get("title") or args.get("service") or args.get("site"))
            existing = _find_by_title(entries, title)
            if existing is not None:
                args = {**args, "id": existing["id"]}
                mode = "update"
            else:
                if args.get("id"):
                    args = {k: v for k, v in args.items() if k != "id"}
                return _action_add_or_update(args, mode="add")

        if mode == "update":
            entry = _find_entry(entries, args)
            has_title, raw_title = _arg(args, "title", "name", "service", "site")
            if has_title:
                new_title = _clean_title(raw_title)
                other = _find_by_title(entries, new_title)
                if other is not None and other.get("id") != entry.get("id"):
                    raise ExtraToolError(f"запись с названием «{new_title}» уже существует")
                if entry.get("title") != new_title:
                    entry["title"] = new_title
                else:
                    # обновление title не считаем отдельным changed-полем, если менялись другие
                    pass
            res = _apply_fields(entry, args, creating=False)
            changed = list(res["updated"])
            if has_title:
                changed.insert(0, "title")
            if not changed:
                raise ExtraToolError(
                    "нечего обновлять: передайте username, password, url, notes, tags, folder, totp_secret или clear_*"
                )
            entry["updated_at"] = now_iso()
            _save_session()
            out = _finish_entry_update(entry, res)
            out["action"] = "update"
            out["updated"] = changed
            return out
    raise ExtraToolError("неизвестный режим сохранения")


def _action_list(args: dict) -> dict:
    _require_unlocked()
    query = clean_text(args.get("query") or args.get("q") or args.get("search"), 200).lower()
    tag = clean_text(args.get("tag"), 60).lower()
    folder = clean_text(args.get("folder") or args.get("group"), 80).lower()
    limit = _as_int(args.get("limit") or 100, 100, 1, 1000)
    with _VAULT_LOCK:
        items = sorted(_SESSION["entries"].values(), key=lambda e: str(e.get("title") or "").lower())
        out_items = []
        for e in items:
            tags = [str(t).lower() for t in (e.get("tags") or [])]
            if tag and tag not in tags:
                continue
            if folder and str(e.get("folder") or "").lower() != folder:
                continue
            if query:
                hay = " ".join([
                    str(e.get("title") or ""), str(e.get("username") or ""),
                    str(e.get("url") or ""), str(e.get("folder") or ""),
                    " ".join(str(t) for t in (e.get("tags") or [])),
                    str(e.get("notes") or ""),
                ]).lower()
                if query not in hay:
                    continue
            out_items.append(_public_entry(e, include_notes=False))
        total = len(_SESSION["entries"])
    return {
        "ok": True, "action": "list", "count": len(out_items), "total": total,
        "entries": out_items[:limit], "truncated": len(out_items) > limit,
    }


def _field_value(entry: dict, field: str) -> tuple[str, str]:
    """Вернуть (значение, тип) для копирования; для totp значение — текущий код."""
    f = str(field or "password").strip().lower()
    password_keys = {"password", "pass", "пароль"}
    username_keys = {"username", "login", "user", "логин"}
    url_keys = {"url", "site", "website", "ссылка"}
    notes_keys = {"notes", "note", "заметки"}
    totp_keys = {"totp", "otp", "code", "2fa", "код"}
    if f in password_keys:
        return str(entry.get("password") or ""), "password"
    if f in username_keys:
        return str(entry.get("username") or ""), "username"
    if f in url_keys:
        return str(entry.get("url") or ""), "url"
    if f in notes_keys:
        return str(entry.get("notes") or ""), "notes"
    if f in totp_keys:
        totp = entry.get("totp") if isinstance(entry.get("totp"), dict) else {}
        if not totp.get("secret"):
            raise ExtraToolError("у записи нет TOTP")
        return totp_now(totp)["code"], "totp"
    raise ExtraToolError(
        f"неизвестное поле: {field!r} (password, username, url, notes, totp)"
    )


def _action_get(args: dict, *, copy_only: bool = False) -> dict:
    _require_unlocked()
    with _VAULT_LOCK:
        entry = _find_entry(_SESSION["entries"], args)
        pub = _public_entry(entry, include_notes=True)
        field = str(args.get("field") or "password").strip().lower()
        copy_flag = args.get("copy")
        want_copy = _truthy(copy_flag, True) if copy_flag is not None else True
        copied = False
        clipboard_note = ""
        remaining_s = None
        if copy_only:
            want_copy = True
        if want_copy:
            value, kind = _field_value(entry, field)
            if kind == "totp":
                totp = entry.get("totp") if isinstance(entry.get("totp"), dict) else {}
                info = totp_now(totp)
                value, remaining_s = info["code"], info["remaining_s"]
            if not value:
                if copy_only:
                    raise ExtraToolError(f"поле «{field}» у записи пустое")
            else:
                if copy_only:
                    _clipboard_write(value)
                    copied = True
                else:
                    copied, clipboard_note = _copy_best_effort(value)
    if copy_only:
        out = {
            "ok": True, "action": "copy", "id": pub["id"], "title": pub["title"],
            "field": field, "copied_to_clipboard": True,
        }
        if remaining_s is not None:
            out["remaining_s"] = remaining_s
        return out
    pub["action"] = "get"
    pub["ok"] = True
    if copied:
        pub["copied_to_clipboard"] = True
        pub["copied_field"] = field
        if remaining_s is not None:
            pub["remaining_s"] = remaining_s
    elif want_copy:
        pub["copied_to_clipboard"] = False
        if clipboard_note:
            pub["clipboard_note"] = clipboard_note
    return pub


def _action_otp(args: dict) -> dict:
    _require_unlocked()
    with _VAULT_LOCK:
        entry = _find_entry(_SESSION["entries"], args)
        totp = entry.get("totp") if isinstance(entry.get("totp"), dict) else {}
        if not totp.get("secret"):
            raise ExtraToolError(f"у записи «{entry.get('title')}» нет TOTP-секрета")
        info = totp_now(totp)
        out = {
            "ok": True, "action": "otp", "id": entry.get("id"), "title": entry.get("title"),
            "code": info["code"], "remaining_s": info["remaining_s"],
            "period": info["period"], "digits": info["digits"],
            "issuer": totp.get("issuer") or "", "account": totp.get("account") or "",
        }
        if _truthy(args.get("copy"), False):
            _clipboard_write(info["code"])
            out["copied_to_clipboard"] = True
        return out


def _action_delete(args: dict) -> dict:
    _require_unlocked()
    with _VAULT_LOCK:
        entries = _SESSION["entries"]
        entry = _find_entry(entries, args)
        eid, title = entry.get("id"), entry.get("title")
        entries.pop(eid, None)
        _save_session()
        return {"ok": True, "action": "delete", "id": eid, "title": title,
                "removed": True, "remaining": len(entries)}


def _action_generate(args: dict) -> dict:
    length = _as_int(args.get("length") or args.get("password_length") or 20, 20, 8, 256)
    symbols = _truthy(args.get("symbols"), True)
    digits = _truthy(args.get("digits"), True)
    upper = _truthy(args.get("upper"), True)
    lower = _truthy(args.get("lower"), True)
    pw = _generate_password(length, symbols=symbols, digits=digits, upper=upper, lower=lower)
    # Пароль не возвращается в ответе — только в буфер обмена.
    _clipboard_write(pw)
    return {
        "ok": True, "action": "generate", "length": length,
        "symbols": symbols, "digits": digits, "upper": upper, "lower": lower,
        "password_masked": _MASK, "copied_to_clipboard": True,
        "message": "пароль сгенерирован и скопирован в буфер обмена (не сохраняется в сейф)",
    }


def _action_export(args: dict) -> dict:
    _require_unlocked()
    src = vault_path()
    raw_dest = args.get("path") or args.get("output") or args.get("to") or args.get("destination")
    if raw_dest in (None, ""):
        dest = os.path.join(_workspace_dir(), f"vault-export-{time.strftime('%Y%m%d-%H%M%S')}.enc")
    else:
        dest = _resolve_path(str(raw_dest), default_dir=_workspace_dir())
        if os.path.isdir(dest):
            dest = os.path.join(dest, f"vault-export-{time.strftime('%Y%m%d-%H%M%S')}.enc")
    if os.path.realpath(dest) == os.path.realpath(src):
        raise ExtraToolError("путь экспорта совпадает с файлом сейфа")
    try:
        with open(src, "rb") as f:
            data = f.read()
    except FileNotFoundError:
        raise ExtraToolError("файл сейфа не найден")
    _atomic_write_bytes(dest, data, 0o600)
    return {
        "ok": True, "action": "export", "path": dest, "bytes": len(data),
        "encrypted": True,
        "message": "экспортирована зашифрованная копия; для импорта нужен тот же мастер-пароль",
    }


def _unique_title(entries: dict, base: str) -> str:
    if _find_by_title(entries, base) is None:
        return base
    for i in range(2, 1000):
        cand = f"{base} (импорт {i})"[:160]
        if _find_by_title(entries, cand) is None:
            return cand
    return (base + " (импорт)")[:160]


def _action_import(args: dict) -> dict:
    _require_unlocked()
    raw_path = args.get("path") or args.get("file") or args.get("source")
    if raw_path in (None, ""):
        raise ExtraToolError("укажите файл зашифрованного сейфа (path)")
    src = _resolve_path(str(raw_path), default_dir=_workspace_dir())
    if os.path.realpath(src) == os.path.realpath(vault_path()):
        raise ExtraToolError("нельзя импортировать сейф сам в себя")
    import_pw = str(
        args.get("import_password") or args.get("source_password")
        or args.get("password") or args.get("master_password") or ""
    )
    if not import_pw:
        raise ExtraToolError("укажите мастер-пароль импортируемого сейфа (import_password)")
    obj = _read_vault_obj(src)
    try:
        _key, payload, _salt, _iter = _decrypt_obj(obj, import_pw)
    except _BadPassword:
        raise ExtraToolError("неверный мастер-пароль импортируемого сейфа")
    imported = 0
    renamed = 0
    skipped = 0
    titles: list[str] = []
    with _VAULT_LOCK:
        entries = _SESSION["entries"]
        now = now_iso()
        for e in payload["entries"].values():
            if not isinstance(e, dict):
                skipped += 1
                continue
            title = _clean_title(e.get("title"))
            new_title = _unique_title(entries, title)
            if new_title != title:
                renamed += 1
            ne = dict(e)
            ne["id"] = _new_id(entries)
            ne["title"] = new_title
            ne["created_at"] = ne.get("created_at") or now
            ne["updated_at"] = now
            # нормализуем TOTP-секрет, если он есть
            totp = ne.get("totp")
            if isinstance(totp, dict) and totp.get("secret"):
                try:
                    totp = _normalize_totp_args({
                        "totp_secret": totp.get("secret"),
                        "totp_issuer": totp.get("issuer"),
                        "totp_account": totp.get("account"),
                        "totp_digits": totp.get("digits"),
                        "totp_period": totp.get("period"),
                        "totp_algorithm": totp.get("algorithm"),
                    })
                    ne["totp"] = totp
                except ExtraToolError:
                    ne.pop("totp", None)
            entries[ne["id"]] = ne
            imported += 1
            if len(titles) < 50:
                titles.append(new_title)
        _save_session()
        total = len(entries)
    return {
        "ok": True, "action": "import", "source": src,
        "imported": imported, "renamed": renamed, "skipped": skipped,
        "total": total, "titles": titles,
    }


def _action_audit() -> dict:
    _require_unlocked()
    with _VAULT_LOCK:
        entries = list(_SESSION["entries"].values())
    weak: list[dict] = []
    no_password: list[str] = []
    by_hash: dict[str, list[str]] = {}
    no_totp = 0
    for e in entries:
        title = str(e.get("title") or "")
        pw = str(e.get("password") or "")
        if not pw:
            no_password.append(title)
        else:
            if len(pw) < 12 or pw.lower() in {"password", "12345678", "qwerty123", "пароль"}:
                weak.append({"title": title, "reason": "короче 12 символов или простой"})
            if len(pw) < 8:
                weak.append({"title": title, "reason": "короче 8 символов"})
            h = hashlib.sha256(pw.encode("utf-8")).hexdigest()
            by_hash.setdefault(h, []).append(title)
        if not (isinstance(e.get("totp"), dict) and e["totp"].get("secret")):
            no_totp += 1
    reused = [sorted(v) for v in by_hash.values() if len(v) > 1]
    # убираем дубли weak по title
    seen = set()
    weak_out = []
    for w in weak:
        key = (w["title"], w["reason"])
        if key not in seen:
            seen.add(key)
            weak_out.append(w)
    return {
        "ok": True, "action": "audit", "entries_count": len(entries),
        "weak": weak_out[:100], "reused_groups": reused[:50],
        "no_password": no_password[:50], "without_totp": no_totp,
        "note": "пароли и хэши не выводятся — только названия записей",
    }


def tool_vault(args: dict | None = None) -> dict:
    args = args if isinstance(args, dict) else {}
    action = str(args.get("action") or "status").strip().lower()

    if action in ("status", "info"):
        return _status()
    if action in ("init", "create", "setup"):
        return _action_init(args)
    if action in ("unlock", "open"):
        return _action_unlock(args)
    if action in ("lock", "close", "lock_vault"):
        return _action_lock()
    if action in ("change_password", "passwd", "rekey"):
        return _action_change_password(args)
    if action in ("add", "add_entry", "new", "create_entry"):
        return _action_add_or_update(args, mode="add")
    if action in ("save", "upsert"):
        return _action_add_or_update(args, mode="save")
    if action in ("update", "edit", "change", "set"):
        return _action_add_or_update(args, mode="update")
    if action in ("list", "all", "entries"):
        return _action_list(args)
    if action in ("search", "find", "query"):
        return _action_list(args)
    if action in ("get", "show", "view", "detail", "details"):
        return _action_get(args)
    if action in ("copy", "copy_field", "clipboard"):
        return _action_get(args, copy_only=True)
    if action in ("otp", "totp", "code", "2fa", "token"):
        return _action_otp(args)
    if action in ("delete", "remove", "del", "forget"):
        return _action_delete(args)
    if action in ("generate", "gen", "generate_password"):
        return _action_generate(args)
    if action in ("export", "backup", "export_encrypted"):
        return _action_export(args)
    if action in ("import", "import_encrypted", "merge"):
        return _action_import(args)
    if action in ("audit", "check", "security", "health"):
        return _action_audit()
    raise ExtraToolError(
        f"неизвестное действие vault: {action} (status, init, unlock, lock, change_password, "
        "add, save, update, list, search, get, copy, otp, delete, generate, export, import, audit)"
    )
