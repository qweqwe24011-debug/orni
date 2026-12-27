"""45. Бэкапы и синхронизация папок: задания, снапшоты, восстановление, проверка.

Задания и история снапшотов хранятся локально в ~/.config/voice-assistant/extra.json
(права 600; путь меняется переменной VOICE_ASSISTANT_EXTRA). Для синхронизации
используется rsync (если установлен), иначе встроенное копирование; архивы —
tar.gz (Python tarfile). Поддерживаются локальные и rsync-удалённые пути
(user@host:/path), исключения, ротация старых снапшотов и безопасное
восстановление (проверка путей архива, защита от path traversal).
"""
from __future__ import annotations

import datetime as _dt
import fnmatch
import hashlib
import json
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
import time
import uuid

from ._common import (
    ExtraToolError, _CONFIG_LOCK, atomic_write, clean_list, clean_text, config_path,
    load_config, redact_all, save_config, valid_name,
)
from system_tools import _as_int, _resolve_path, _trim, _truthy, _which, _workspace_dir

_REMOTE_RE = re.compile(r"^(?:[\w.+-]+@)?[\w.-]+:[^/].*$")
_MANIFEST_SUFFIX = ".manifest.json"


def _is_remote(s: str) -> bool:
    s = str(s or "")
    return bool(_REMOTE_RE.match(s)) and not s.startswith("/")


def _backup_cfg(cfg: dict) -> dict:
    v = cfg.get("backups")
    if not isinstance(v, dict):
        v = {}
    if not isinstance(v.get("jobs"), dict):
        v["jobs"] = {}
    if not isinstance(v.get("snapshots"), list):
        v["snapshots"] = []
    cfg["backups"] = v
    return v


def _resolve_target(raw, default_dir: str, *, allow_remote: bool = True) -> str:
    s = clean_text(raw, 2000)
    if not s:
        raise ExtraToolError("путь не указан")
    if any(c in s for c in "\r\n\x00"):
        raise ExtraToolError("некорректный путь")
    if _is_remote(s):
        if not allow_remote:
            raise ExtraToolError("удалённый путь поддерживается только через rsync")
        if s.startswith("-"):
            raise ExtraToolError("некорректный удалённый путь")
        return s
    if s.startswith("-"):
        raise ExtraToolError("некорректный путь")
    return _resolve_path(s, default_dir=default_dir)


def _is_within(child: str, parent: str) -> bool:
    child = os.path.realpath(child)
    parent = os.path.realpath(parent)
    return child == parent or child.startswith(parent.rstrip(os.sep) + os.sep)


def _normalize_job(args: dict, existing: dict | None = None) -> dict:
    a = dict(args)
    if existing:
        base = dict(existing)
        # незаданные поля берём из существующего задания
        for k, v in existing.items():
            a.setdefault(k, v)
    else:
        base = {}
    name = valid_name(a.get("name") or a.get("job"), "имя задания", 80)
    source = _resolve_target(a.get("source") or a.get("from"), _workspace_dir())
    dest = _resolve_target(a.get("destination") or a.get("to") or a.get("dest"), _workspace_dir())
    if not _is_remote(source) and not os.path.exists(source):
        raise ExtraToolError(f"источник не найден: {source}")
    if not _is_remote(source) and not _is_remote(dest):
        if _is_within(dest, source):
            raise ExtraToolError("папка назначения не должна находиться внутри источника")
    mode = str(a.get("mode") or "backup").strip().lower()
    if mode in ("sync", "synchronization", "синхронизация"):
        mode = "sync"
    elif mode in ("backup", "snapshot", "бэкап", "резервное копирование", "copy", "copy"):
        mode = "backup"
    else:
        raise ExtraToolError("mode должен быть backup или sync")
    fmt = str(a.get("format") or "tar.gz").strip().lower()
    if fmt in ("tar", "tgz", "tar.gz", "targz", "archive", "архив"):
        fmt = "tar.gz"
    elif fmt in ("folder", "dir", "directory", "папка", "copy"):
        fmt = "folder"
    else:
        raise ExtraToolError("format должен быть tar.gz или folder")
    if fmt == "folder" and _is_remote(dest or source):
        pass
    exclude = clean_list(a.get("exclude") or a.get("excludes"), 80)
    for pat in exclude:
        if any(c in pat for c in "\r\n\x00"):
            raise ExtraToolError("некорректный шаблон исключения")
    keep = _as_int(a.get("keep") or a.get("retention") or 0, 0, 0, 10000)
    direction = str(a.get("direction") or "push").strip().lower()
    if direction in ("to_remote", "upload", "push", "туда", "вперёд"):
        direction = "push"
    elif direction in ("from_remote", "download", "pull", "обратно", "назад"):
        direction = "pull"
    elif direction in ("two_way", "two-way", "bidirectional", "both", "двусторонняя"):
        direction = "two_way"
    else:
        raise ExtraToolError("direction должен быть push, pull или two_way")
    job = {
        "name": name,
        "source": source,
        "destination": dest,
        "mode": mode,
        "format": fmt,
        "delete": _truthy(a.get("delete"), False) or _truthy(a.get("mirror"), False),
        "exclude": exclude,
        "keep": keep,
        "direction": direction,
        "created_at": (existing or {}).get("created_at") or _now_iso(),
        "updated_at": _now_iso(),
    }
    return job


def _now_iso() -> str:
    return _dt.datetime.now().astimezone().isoformat(timespec="seconds")


def _stamp() -> str:
    return time.strftime("%Y%m%d-%H%M%S")


def _public_job(j: dict) -> dict:
    return {
        "name": j.get("name"),
        "source": j.get("source"),
        "destination": j.get("destination"),
        "mode": j.get("mode") or "backup",
        "format": j.get("format") or "tar.gz",
        "delete": bool(j.get("delete")),
        "exclude": j.get("exclude") or [],
        "keep": j.get("keep") or 0,
        "direction": j.get("direction") or "push",
        "created_at": j.get("created_at"),
        "updated_at": j.get("updated_at"),
    }


def _public_snapshot(s: dict) -> dict:
    return {
        "name": s.get("name"),
        "job": s.get("job") or "",
        "path": s.get("path"),
        "format": s.get("format") or "tar.gz",
        "created_at": s.get("created_at"),
        "bytes": s.get("bytes", 0),
        "files": s.get("files", 0),
        "source": s.get("source") or "",
        "manifest": s.get("manifest") or "",
    }


def _excluded(rel: str, patterns: list[str]) -> bool:
    rel = rel.replace(os.sep, "/").lstrip("./")
    base = os.path.basename(rel)
    for pat in patterns:
        p = str(pat).strip().lstrip("./")
        if not p:
            continue
        if fnmatch.fnmatch(rel, p) or fnmatch.fnmatch(base, p):
            return True
        if "/" not in p and any(fnmatch.fnmatch(part, p) for part in rel.split("/")):
            return True
    return False


def _iter_source_files(source: str, patterns: list[str], max_files: int = 200000):
    """Вернуть (files [(abs, rel)], dirs [rel], total_bytes, skipped)."""
    files: list[tuple[str, str]] = []
    dirs: list[str] = []
    total = 0
    skipped = 0
    if os.path.isfile(source):
        return [(source, os.path.basename(source))], [], os.path.getsize(source), 0
    source = os.path.realpath(source)
    for root, dirnames, filenames in os.walk(source, followlinks=False):
        rel_root = os.path.relpath(root, source).replace(os.sep, "/")
        if rel_root == ".":
            rel_root = ""
        kept_dirs = []
        for d in sorted(dirnames):
            rel = f"{rel_root}/{d}" if rel_root else d
            if _excluded(rel, patterns):
                skipped += 1
                continue
            if os.path.islink(os.path.join(root, d)):
                skipped += 1
                continue
            kept_dirs.append(d)
            dirs.append(rel)
        dirnames[:] = kept_dirs
        for fn in sorted(filenames):
            rel = f"{rel_root}/{fn}" if rel_root else fn
            if _excluded(rel, patterns):
                skipped += 1
                continue
            fp = os.path.join(root, fn)
            if os.path.islink(fp) or not os.path.isfile(fp):
                skipped += 1
                continue
            try:
                sz = os.path.getsize(fp)
            except Exception:
                skipped += 1
                continue
            files.append((fp, rel))
            total += sz
            if len(files) > max_files:
                raise ExtraToolError(f"слишком много файлов в источнике (больше {max_files})")
    return files, dirs, total, skipped


def _sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            b = f.read(1024 * 1024)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def _make_manifest(source: str, files: list[tuple[str, str]], total_bytes: int,
                   skipped: int, job_name: str, kind: str) -> dict:
    entries = []
    hash_files = len(files) <= 5000
    for fp, rel in files:
        e = {"path": rel, "size": os.path.getsize(fp)}
        if hash_files:
            try:
                e["sha256"] = _sha256_file(fp)
            except Exception:
                e["sha256"] = ""
        entries.append(e)
    return {
        "version": 1, "job": job_name, "kind": kind, "source": source,
        "created_at": _now_iso(), "files": len(files), "bytes": total_bytes,
        "skipped": skipped, "checksums": hash_files, "entries": entries,
    }


def _rsync_bin() -> str | None:
    env = os.environ.get("VOICE_ASSISTANT_RSYNC")
    if env:
        return env
    return _which("rsync")


def _rsync_run(args: list[str], timeout: int = 1800) -> tuple[bool, str, int]:
    rb = _rsync_bin()
    if not rb:
        return False, "rsync не найден", 127
    try:
        r = subprocess.run(
            [rb, *args], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True, errors="replace", timeout=timeout,
            env={**os.environ, "LC_ALL": "C", "LANG": "C"},
        )
    except subprocess.TimeoutExpired:
        return False, f"rsync не уложился в {timeout} с", 124
    except Exception as e:
        return False, redact_all(str(e))[:400], 1
    out = ((r.stdout or "") + ("\n" + r.stderr if r.stderr else "")).strip()
    # 24 — vanished source files (обычно предупреждение, не ошибка)
    ok = r.returncode in (0, 24)
    return ok, redact_all(out)[:4000], r.returncode


# ------------------------------------------------------------------ создание бэкапа
def _unique_snapshot_path(base: str, suffix: str = "") -> str:
    p = base + suffix
    i = 1
    while os.path.exists(p) or os.path.exists(p + _MANIFEST_SUFFIX):
        i += 1
        p = f"{base}-{i}{suffix}"
    return p


def _snapshot_base(dest: str, job_name: str) -> str:
    safe_job = re.sub(r"[^\w.@+-]+", "-", str(job_name or "backup"), flags=re.UNICODE).strip("-") or "backup"
    return os.path.join(dest, safe_job, f"{safe_job}-{_stamp()}")


def _snapshot_prefix(dest: str, job_name: str) -> str:
    safe_job = re.sub(r"[^\w.@+-]+", "-", str(job_name or "backup"), flags=re.UNICODE).strip("-") or "backup"
    return f"{safe_job}-"


def _run_backup(job: dict, *, dry_run: bool = False) -> dict:
    source = job["source"]
    dest = job["destination"]
    job_name = job.get("name") or "backup"
    fmt = job.get("format") or "tar.gz"
    exclude = job.get("exclude") or []
    started = time.time()
    if _is_remote(source):
        raise ExtraToolError("бэкап-архив удалённого источника не поддерживается; используйте mode=sync (rsync)")
    if not os.path.exists(source):
        raise ExtraToolError(f"источник не найден: {source}")
    if _is_remote(dest):
        raise ExtraToolError("создание tar-снапшота на удалённом хосте не поддерживается; используйте mode=sync")
    os.makedirs(dest, exist_ok=True)
    base = _snapshot_base(dest, job_name)
    if dry_run:
        files, _dirs, total, skipped = _iter_source_files(source, exclude)
        return {
            "ok": True, "action": "run", "mode": "backup", "dry_run": True,
            "job": job_name, "source": source, "destination": dest,
            "files": len(files), "bytes": total, "skipped": skipped,
            "format": fmt, "elapsed_s": round(time.time() - started, 2),
        }
    files, dirs, total, skipped = _iter_source_files(source, exclude)
    if fmt == "tar.gz":
        snap = _unique_snapshot_path(base, ".tar.gz")
        parent = os.path.dirname(snap) or "."
        os.makedirs(parent, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".backup-", suffix=".tmp", dir=parent)
        os.close(fd)
        try:
            with tarfile.open(tmp, "w:gz") as tf:
                for rel in dirs:
                    ti = tarfile.TarInfo(rel)
                    ti.type = tarfile.DIRTYPE
                    ti.mode = 0o755
                    tf.addfile(ti)
                for fp, rel in files:
                    ti = tf.gettarinfo(fp, arcname=rel)
                    ti.name = rel
                    with open(fp, "rb") as f:
                        tf.addfile(ti, f)
            os.chmod(tmp, 0o600)
            os.replace(tmp, snap)
        except Exception as e:
            try:
                os.unlink(tmp)
            except Exception:
                pass
            raise ExtraToolError(f"не удалось создать архив: {redact_all(str(e))[:300]}")
        kind = "tar.gz"
        out_path = snap
    else:
        snap = _unique_snapshot_path(base, "")
        os.makedirs(snap, exist_ok=False)
        try:
            for rel in dirs:
                os.makedirs(os.path.join(snap, rel), exist_ok=True)
            for fp, rel in files:
                dst = os.path.join(snap, rel)
                os.makedirs(os.path.dirname(dst) or snap, exist_ok=True)
                shutil.copy2(fp, dst)
        except Exception as e:
            shutil.rmtree(snap, ignore_errors=True)
            raise ExtraToolError(f"не удалось скопировать снимок: {redact_all(str(e))[:300]}")
        kind = "folder"
        out_path = snap
    manifest = _make_manifest(source, files, total, skipped, job_name, kind)
    manifest_path = out_path + _MANIFEST_SUFFIX
    atomic_write(manifest_path, json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", 0o600)
    size = os.path.getsize(out_path) if os.path.isfile(out_path) else _dir_size(out_path)
    created = _now_iso()
    # ротация старых снапшотов этого задания
    pruned = []
    keep = int(job.get("keep") or 0)
    if keep > 0:
        pruned = _prune_snapshots(dest, job_name, kind, keep)
    elapsed = round(time.time() - started, 2)
    return {
        "ok": True, "action": "run", "mode": "backup", "job": job_name,
        "source": source, "destination": dest, "format": kind,
        "snapshot": out_path, "snapshot_name": os.path.basename(out_path),
        "manifest": manifest_path, "files": len(files), "source_bytes": total,
        "bytes": size, "skipped": skipped, "pruned": pruned,
        "created_at": created, "elapsed_s": elapsed,
    }


def _dir_size(path: str) -> int:
    total = 0
    for root, _dirs, files in os.walk(path):
        for fn in files:
            try:
                total += os.path.getsize(os.path.join(root, fn))
            except Exception:
                pass
    return total


def _list_snapshot_entries(dest: str, job_name: str, fmt: str) -> list[str]:
    safe_job = re.sub(r"[^\w.@+-]+", "-", str(job_name or "backup"), flags=re.UNICODE).strip("-") or "backup"
    d = os.path.join(dest, safe_job)
    if not os.path.isdir(d):
        return []
    prefix = safe_job + "-"
    out = []
    try:
        names = os.listdir(d)
    except Exception:
        return []
    for n in names:
        if not n.startswith(prefix):
            continue
        p = os.path.join(d, n)
        if fmt == "tar.gz":
            if not n.endswith(".tar.gz") or not os.path.isfile(p):
                continue
            # проверим, что имя похоже на снапшот (prefix + дата)
            if not re.search(r"-\d{8}-\d{6}(?:-\d+)?\.tar\.gz$", n):
                continue
        else:
            if not os.path.isdir(p):
                continue
            if not re.search(r"-\d{8}-\d{6}(?:-\d+)?$", n):
                continue
        out.append(p)
    out.sort(key=lambda p: (os.path.getmtime(p), p))
    return out


def _prune_snapshots(dest: str, job_name: str, fmt: str, keep: int) -> list[str]:
    snaps = _list_snapshot_entries(dest, job_name, fmt)
    removed = []
    while len(snaps) > max(0, keep):
        old = snaps.pop(0)
        try:
            if os.path.isdir(old) and not os.path.islink(old):
                shutil.rmtree(old)
            else:
                os.unlink(old)
            mf = old + _MANIFEST_SUFFIX
            if os.path.isfile(mf):
                os.unlink(mf)
            removed.append(old)
        except Exception:
            pass
    return removed


# ------------------------------------------------------------------ синхронизация
def _sync_source_dest(job: dict, *, dry_run: bool = False, direction: str = "push") -> tuple[str, str]:
    source = job["source"]
    dest = job["destination"]
    if direction == "pull":
        source, dest = dest, source
    return source, dest


def _fallback_sync(source: str, dest: str, patterns: list[str], delete: bool,
                   dry_run: bool = False) -> dict:
    if _is_remote(source) or _is_remote(dest):
        raise ExtraToolError("rsync не найден — синхронизация с удалённым путём невозможна")
    if not os.path.exists(source):
        raise ExtraToolError(f"источник не найден: {source}")
    copied = 0
    updated = 0
    skipped_unchanged = 0
    deleted = 0
    bytes_copied = 0
    if os.path.isfile(source):
        target = dest
        if os.path.isdir(dest):
            target = os.path.join(dest, os.path.basename(source))
        os.makedirs(os.path.dirname(target) or ".", exist_ok=True)
        if dry_run:
            return {"copied": 1, "updated": 0, "unchanged": 0, "deleted": 0,
                    "bytes": os.path.getsize(source), "dry_run": True, "method": "builtin"}
        if not os.path.exists(target) or _sha256_file(source) != _sha256_file(target):
            tmp = target + ".tmp-ornit"
            shutil.copy2(source, tmp)
            os.replace(tmp, target)
            copied += 1
            bytes_copied += os.path.getsize(target)
        else:
            skipped_unchanged += 1
        return {"copied": copied, "updated": 0, "unchanged": skipped_unchanged,
                "deleted": 0, "bytes": bytes_copied, "dry_run": False, "method": "builtin"}
    if not os.path.isdir(source):
        raise ExtraToolError(f"источник не найден: {source}")
    os.makedirs(dest, exist_ok=True)
    src_files, src_dirs, _total, _skipped = _iter_source_files(source, patterns)
    src_map = {rel: fp for fp, rel in src_files}
    # каталоги
    if not dry_run:
        for rel in src_dirs:
            os.makedirs(os.path.join(dest, rel), exist_ok=True)
    # файлы
    for rel, fp in sorted(src_map.items()):
        target = os.path.join(dest, rel)
        try:
            same = (
                os.path.isfile(target)
                and os.path.getsize(target) == os.path.getsize(fp)
                and os.path.getmtime(target) >= os.path.getmtime(fp)
            )
        except Exception:
            same = False
        if same:
            skipped_unchanged += 1
            continue
        exists = os.path.exists(target)
        if dry_run:
            copied += 1
            if exists:
                updated += 1
            continue
        os.makedirs(os.path.dirname(target) or ".", exist_ok=True)
        tmp = target + ".tmp-ornit"
        shutil.copy2(fp, tmp)
        os.replace(tmp, target)
        bytes_copied += os.path.getsize(target)
        if exists:
            updated += 1
        else:
            copied += 1
    # удаление лишних файлов (кроме исключённых)
    if delete and os.path.isdir(dest):
        for root, dirnames, filenames in os.walk(dest, topdown=False, followlinks=False):
            rel_root = os.path.relpath(root, dest).replace(os.sep, "/")
            if rel_root == ".":
                rel_root = ""
            for fn in filenames:
                rel = f"{rel_root}/{fn}" if rel_root else fn
                if rel in src_map or _excluded(rel, patterns) or fn.endswith(".tmp-ornit"):
                    continue
                deleted += 1
                if not dry_run:
                    try:
                        os.unlink(os.path.join(root, fn))
                    except Exception:
                        pass
            if rel_root and rel_root not in src_dirs and not _excluded(rel_root, patterns):
                try:
                    if not os.listdir(root):
                        if not dry_run:
                            os.rmdir(root)
                except Exception:
                    pass
    return {"copied": copied, "updated": updated, "unchanged": skipped_unchanged,
            "deleted": deleted, "bytes": bytes_copied, "dry_run": dry_run,
            "method": "builtin"}


def _run_sync(job: dict, *, dry_run: bool = False, direction: str | None = None) -> dict:
    started = time.time()
    direction = direction or job.get("direction") or "push"
    if direction == "two_way":
        unison = _which("unison")
        if not unison:
            raise ExtraToolError("для двусторонней синхронизации нужен unison (установите unison)")
        source = job["source"]
        dest = job["destination"]
        if _is_remote(source) or _is_remote(dest):
            raise ExtraToolError("unison-синхронизация с удалённым путём не поддерживается в этом режиме")
        if not os.path.exists(source):
            raise ExtraToolError(f"источник не найден: {source}")
        os.makedirs(dest, exist_ok=True)
        cmd = [unison, "-auto", "-batch", "-noninteractive", "-ui", "text"]
        if _truthy(job.get("delete"), False):
            cmd.append("-prefer=newer")
        cmd += [source, dest]
        r = subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE, text=True, errors="replace", timeout=1800)
        out = redact_all(((r.stdout or "") + ("\n" + r.stderr if r.stderr else "")).strip())[:4000]
        return {
            "ok": r.returncode in (0, 1), "action": "run", "mode": "sync",
            "job": job.get("name") or "", "direction": "two_way", "method": "unison",
            "source": source, "destination": dest, "output": out,
            "exit_code": r.returncode, "dry_run": dry_run,
            "elapsed_s": round(time.time() - started, 2),
        }
    source, dest = _sync_source_dest(job, dry_run=dry_run, direction=direction)
    patterns = job.get("exclude") or []
    delete = bool(job.get("delete"))
    if not _is_remote(source) and not os.path.exists(source):
        raise ExtraToolError(f"источник не найден: {source}")
    if not _is_remote(dest):
        if not dry_run:
            os.makedirs(dest, exist_ok=True)
        elif os.path.abspath(dest) == os.path.abspath(source):
            raise ExtraToolError("источник и назначение совпадают")
    rb = _rsync_bin()
    if rb:
        args = ["-a", "--human-readable", "--itemize-changes"]
        if dry_run:
            args.append("--dry-run")
        if delete:
            args.append("--delete")
        for pat in patterns:
            args += ["--exclude", pat]
        src_arg = source if _is_remote(source) else source.rstrip("/") + ("/" if os.path.isdir(source) else "")
        dst_arg = dest if _is_remote(dest) else dest.rstrip("/") + "/"
        args += ["--", src_arg, dst_arg]
        ok, out, code = _rsync_run(args)
        if not ok:
            raise ExtraToolError(f"rsync: {out[:600] or f'код {code}'}")
        lines = [ln for ln in out.splitlines() if ln.strip()]
        changed = len([ln for ln in lines if not ln.startswith("sending ") and not ln.startswith("sent ")
                       and not ln.startswith("total ") and not ln.startswith("created directory")])
        return {
            "ok": True, "action": "run", "mode": "sync", "job": job.get("name") or "",
            "direction": direction, "method": "rsync", "source": source, "destination": dest,
            "delete": delete, "dry_run": dry_run, "changed": changed,
            "output": _trim(out, 6000), "elapsed_s": round(time.time() - started, 2),
        }
    # встроенный fallback только для локальных путей
    res = _fallback_sync(source, dest, patterns, delete, dry_run=dry_run)
    return {
        "ok": True, "action": "run", "mode": "sync", "job": job.get("name") or "",
        "direction": direction, "source": source, "destination": dest,
        "delete": delete, "dry_run": dry_run, **res,
        "elapsed_s": round(time.time() - started, 2),
    }


# ------------------------------------------------------------------ восстановление / проверка
def _find_snapshot(args: dict, cfg: dict) -> tuple[str, dict | None]:
    sb = _backup_cfg(cfg)
    if args.get("snapshot") or args.get("backup_path"):
        raw = args.get("snapshot") or args.get("backup_path")
        p = _resolve_path(str(raw), default_dir=_workspace_dir())
        if not os.path.exists(p):
            raise ExtraToolError(f"снапшот не найден: {p}")
        rec = None
        for s in sb.get("snapshots") or []:
            if isinstance(s, dict) and os.path.realpath(str(s.get("path") or "")) == os.path.realpath(p):
                rec = s
                break
        return p, rec
    ref = clean_text(args.get("job") or args.get("name"), 120)
    if not ref:
        raise ExtraToolError("укажите снапшот (snapshot) или задание (job/name)")
    job = sb["jobs"].get(ref)
    if not isinstance(job, dict):
        raise ExtraToolError(f"задание не найдено: {ref}")
    if _is_remote(job.get("destination")):
        raise ExtraToolError("список снапшотов на удалённом хосте недоступен локально; укажите snapshot путём")
    fmt = job.get("format") or "tar.gz"
    snaps = _list_snapshot_entries(job["destination"], job.get("name") or ref, fmt)
    if not snaps:
        raise ExtraToolError(f"снапшоты задания {ref} не найдены")
    return snaps[-1], None


def _safe_tar_members(tf: tarfile.TarFile, target: str) -> list[tarfile.TarInfo]:
    target_real = os.path.realpath(target)
    safe = []
    for m in tf.getmembers():
        name = m.name.replace("\\", "/")
        if not name or name.startswith("/") or name.startswith("../") or "/../" in ("/" + name + "/"):
            raise ExtraToolError(f"небезопасный путь в архиве: {m.name!r}")
        norm = os.path.normpath(name)
        if norm == ".." or norm.startswith(".." + os.sep) or os.path.isabs(norm):
            raise ExtraToolError(f"небезопасный путь в архиве: {m.name!r}")
        dest = os.path.realpath(os.path.join(target_real, norm))
        if not (dest == target_real or dest.startswith(target_real + os.sep)):
            raise ExtraToolError(f"путь архива выходит за целевую папку: {m.name!r}")
        if m.issym():
            # не распаковываем ссылки, чтобы избежать выхода за пределы папки
            continue
        if m.islnk():
            continue
        if not (m.isfile() or m.isdir()):
            continue
        safe.append(m)
    return safe


def _restore_snapshot(snapshot: str, target: str, overwrite: bool, dry_run: bool) -> dict:
    if not os.path.exists(snapshot):
        raise ExtraToolError(f"снапшот не найден: {snapshot}")
    if os.path.isfile(target) and not overwrite:
        raise ExtraToolError(f"целевой файл уже существует: {target} (overwrite=true — перезаписать)")
    if os.path.isdir(target) and os.listdir(target) and not overwrite:
        raise ExtraToolError(
            f"целевая папка не пуста: {target}. Передайте overwrite=true, чтобы восстановить поверх."
        )
    started = time.time()
    restored_files = 0
    restored_bytes = 0
    if os.path.isdir(snapshot) and not snapshot.endswith(".tar.gz"):
        if dry_run:
            files, _dirs, total, _sk = _iter_source_files(snapshot, [])
            return {"ok": True, "action": "restore", "dry_run": True, "snapshot": snapshot,
                    "target": target, "files": len(files), "bytes": total, "format": "folder"}
        os.makedirs(target, exist_ok=True)
        for root, _dirs, files in os.walk(snapshot):
            rel_root = os.path.relpath(root, snapshot)
            dest_root = target if rel_root == "." else os.path.join(target, rel_root)
            os.makedirs(dest_root, exist_ok=True)
            for fn in files:
                src = os.path.join(root, fn)
                if not os.path.isfile(src):
                    continue
                dst = os.path.join(dest_root, fn)
                os.makedirs(os.path.dirname(dst) or ".", exist_ok=True)
                shutil.copy2(src, dst)
                restored_files += 1
                restored_bytes += os.path.getsize(dst)
        return {"ok": True, "action": "restore", "snapshot": snapshot, "target": target,
                "files": restored_files, "bytes": restored_bytes, "format": "folder",
                "overwrite": overwrite, "elapsed_s": round(time.time() - started, 2)}
    if not os.path.isfile(snapshot):
        raise ExtraToolError("снапшот должен быть .tar.gz файлом или папкой-снимком")
    try:
        with tarfile.open(snapshot, "r:*") as tf:
            members = _safe_tar_members(tf, target)
            if dry_run:
                return {
                    "ok": True, "action": "restore", "dry_run": True, "snapshot": snapshot,
                    "target": target, "files": len([m for m in members if m.isfile()]),
                    "bytes": sum(m.size for m in members if m.isfile()), "format": "tar.gz",
                }
            os.makedirs(target, exist_ok=True)
            for m in members:
                norm = os.path.normpath(m.name.replace("\\", "/"))
                if m.isdir():
                    os.makedirs(os.path.join(target, norm), exist_ok=True)
                    continue
                if not m.isfile():
                    continue
                dst = os.path.join(target, norm)
                os.makedirs(os.path.dirname(dst) or target, exist_ok=True)
                src = tf.extractfile(m)
                if src is None:
                    continue
                tmp = dst + ".tmp-ornit"
                with open(tmp, "wb") as f:
                    shutil.copyfileobj(src, f)
                try:
                    os.chmod(tmp, m.mode & 0o777 or 0o644)
                except Exception:
                    pass
                os.replace(tmp, dst)
                restored_files += 1
                restored_bytes += m.size
    except tarfile.TarError as e:
        raise ExtraToolError(f"архив повреждён: {redact_all(str(e))[:300]}")
    return {
        "ok": True, "action": "restore", "snapshot": snapshot, "target": target,
        "files": restored_files, "bytes": restored_bytes, "format": "tar.gz",
        "overwrite": overwrite, "elapsed_s": round(time.time() - started, 2),
    }


def _verify_snapshot(snapshot: str) -> dict:
    started = time.time()
    manifest = None
    mf_path = snapshot + _MANIFEST_SUFFIX
    if os.path.isfile(mf_path):
        try:
            with open(mf_path, encoding="utf-8") as f:
                manifest = json.load(f)
        except Exception as e:
            raise ExtraToolError(f"манифест повреждён: {e}")
    if os.path.isdir(snapshot):
        files, _dirs, total, _sk = _iter_source_files(snapshot, [])
        return _verify_against(files, snapshot, manifest, started, "folder")
    if not os.path.isfile(snapshot):
        raise ExtraToolError(f"снапшот не найден: {snapshot}")
    tmp = tempfile.mkdtemp(prefix="ornit-verify-")
    try:
        files = []
        try:
            with tarfile.open(snapshot, "r:*") as tf:
                for m in tf.getmembers():
                    if not m.isfile():
                        continue
                    # читаем файл, чтобы проверить целостность gzip/tar
                    src = tf.extractfile(m)
                    if src is None:
                        continue
                    h = hashlib.sha256()
                    size = 0
                    while True:
                        b = src.read(1024 * 1024)
                        if not b:
                            break
                        h.update(b)
                        size += len(b)
                    files.append((m.name, size, h.hexdigest()))
        except (tarfile.TarError, OSError) as e:
            raise ExtraToolError(f"архив повреждён: {redact_all(str(e))[:300]}")
        if manifest and isinstance(manifest.get("entries"), list):
            exp = {str(e.get("path")): e for e in manifest["entries"] if isinstance(e, dict)}
            got = {name: (size, digest) for name, size, digest in files}
            missing = sorted(set(exp) - set(got))
            extra = sorted(set(got) - set(exp))
            mismatch = []
            for p in sorted(set(exp) & set(got)):
                e = exp[p]
                size, digest = got[p]
                if e.get("size") is not None and int(e["size"]) != size:
                    mismatch.append(p)
                elif e.get("sha256") and e["sha256"] != digest:
                    mismatch.append(p)
            ok = not missing and not extra and not mismatch
            return {
                "ok": ok, "action": "verify", "snapshot": snapshot, "format": "tar.gz",
                "manifest": mf_path, "files": len(files), "bytes": sum(f[1] for f in files),
                "checksums_checked": bool(manifest.get("checksums")),
                "missing": missing[:50], "extra": extra[:50], "mismatch": mismatch[:50],
                "elapsed_s": round(time.time() - started, 2),
            }
        return {
            "ok": True, "action": "verify", "snapshot": snapshot, "format": "tar.gz",
            "manifest": "", "files": len(files), "bytes": sum(f[1] for f in files),
            "note": "манифест не найден — проверена только целостность архива",
            "elapsed_s": round(time.time() - started, 2),
        }
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _verify_against(files: list[tuple[str, str]], root: str, manifest: dict | None,
                    started: float, fmt: str) -> dict:
    if not manifest:
        return {"ok": True, "action": "verify", "snapshot": root, "format": fmt,
                "manifest": "", "files": len(files),
                "bytes": sum(os.path.getsize(fp) for fp, _ in files),
                "note": "манифест не найден — проверено наличие файлов",
                "elapsed_s": round(time.time() - started, 2)}
    exp = {str(e.get("path")): e for e in (manifest.get("entries") or []) if isinstance(e, dict)}
    got = {}
    for fp, rel in files:
        h = _sha256_file(fp) if manifest.get("checksums") else ""
        got[rel] = (os.path.getsize(fp), h)
    missing = sorted(set(exp) - set(got))
    extra = sorted(set(got) - set(exp))
    mismatch = []
    for p in sorted(set(exp) & set(got)):
        e = exp[p]
        size, digest = got[p]
        if e.get("size") is not None and int(e["size"]) != size:
            mismatch.append(p)
        elif e.get("sha256") and e["sha256"] != digest:
            mismatch.append(p)
    ok = not missing and not extra and not mismatch
    return {
        "ok": ok, "action": "verify", "snapshot": root, "format": fmt,
        "manifest": root + _MANIFEST_SUFFIX, "files": len(got),
        "bytes": sum(v[0] for v in got.values()),
        "checksums_checked": bool(manifest.get("checksums")),
        "missing": missing[:50], "extra": extra[:50], "mismatch": mismatch[:50],
        "elapsed_s": round(time.time() - started, 2),
    }


def _record_snapshot(cfg: dict, rec: dict) -> None:
    sb = _backup_cfg(cfg)
    snaps = [s for s in sb.get("snapshots") or []
             if isinstance(s, dict) and s.get("path") != rec.get("path")]
    snaps.append(rec)
    if len(snaps) > 1000:
        snaps = snaps[-1000:]
    sb["snapshots"] = snaps


def _run_job(job: dict, args: dict) -> dict:
    mode = str(args.get("mode") or job.get("mode") or "backup").strip().lower()
    if mode in ("sync", "synchronization", "синхронизация"):
        return _run_sync(job, dry_run=_truthy(args.get("dry_run"), False),
                         direction=args.get("direction"))
    # backup
    dry_run = _truthy(args.get("dry_run"), False)
    res = _run_backup(job, dry_run=dry_run)
    if not dry_run:
        with _CONFIG_LOCK:
            cfg = load_config()
            sb = _backup_cfg(cfg)
            snap_rec = {
                "name": res.get("snapshot_name") or os.path.basename(res["snapshot"]),
                "job": job.get("name") or "",
                "path": res["snapshot"], "format": res.get("format"),
                "created_at": res.get("created_at"), "bytes": res.get("bytes", 0),
                "files": res.get("files", 0), "source": job.get("source"),
                "manifest": res.get("manifest") or "",
            }
            _record_snapshot(cfg, snap_rec)
            save_config(cfg)
            if res.get("pruned"):
                pruned_set = {os.path.realpath(p) for p in res["pruned"]}
                sb = _backup_cfg(cfg)
                sb["snapshots"] = [s for s in sb.get("snapshots") or []
                                   if not (isinstance(s, dict) and os.path.realpath(str(s.get("path") or "")) in pruned_set)]
                save_config(cfg)
    return res


def tool_backup(args: dict | None = None) -> dict:
    args = args if isinstance(args, dict) else {}
    action = str(args.get("action") or "status").strip().lower()

    if action in ("status", "info"):
        cfg = load_config()
        sb = _backup_cfg(cfg)
        jobs = [_public_job(j) for j in sb["jobs"].values() if isinstance(j, dict)]
        jobs.sort(key=lambda j: str(j.get("name") or ""))
        return {
            "ok": True, "action": "status", "config_path": config_path(),
            "jobs_count": len(jobs), "snapshots_count": len(sb.get("snapshots") or []),
            "jobs": jobs,
            "tools": {
                "rsync": _rsync_bin() or "",
                "unison": _which("unison") or "",
                "rclone": _which("rclone") or "",
                "restic": _which("restic") or "",
                "borg": _which("borg") or "",
                "tar": _which("tar") or "",
            },
            "capabilities": ["backup", "sync", "snapshots", "restore", "verify", "prune"],
        }
    if action in ("save_job", "add_job", "job_save", "configure", "save"):
        cfg = load_config()
        sb = _backup_cfg(cfg)
        name = valid_name(args.get("name") or args.get("job"), "имя задания", 80)
        existing = sb["jobs"].get(name)
        job = _normalize_job(args, existing if isinstance(existing, dict) else None)
        # имя из args уже проверено; _normalize_job мог вернуть имя
        name = job["name"]
        job["updated_at"] = _now_iso()
        sb["jobs"][name] = job
        save_config(cfg)
        return {
            "ok": True, "action": "save_job", "job": _public_job(job),
            "updated": isinstance(existing, dict), "path": config_path(),
            "message": "задание сохранено",
        }
    if action in ("list_jobs", "jobs", "job_list"):
        cfg = load_config()
        sb = _backup_cfg(cfg)
        jobs = [_public_job(j) for j in sb["jobs"].values() if isinstance(j, dict)]
        jobs.sort(key=lambda j: str(j.get("name") or ""))
        return {"ok": True, "action": "list_jobs", "count": len(jobs), "jobs": jobs,
                "path": config_path()}
    if action in ("get_job", "job", "job_get"):
        cfg = load_config()
        sb = _backup_cfg(cfg)
        name = clean_text(args.get("name") or args.get("job"), 120)
        job = sb["jobs"].get(name)
        if not isinstance(job, dict):
            raise ExtraToolError(f"задание не найдено: {name}")
        return {"ok": True, "action": "get_job", "job": _public_job(job)}
    if action in ("remove_job", "delete_job", "job_remove"):
        cfg = load_config()
        sb = _backup_cfg(cfg)
        name = clean_text(args.get("name") or args.get("job"), 120)
        existed = name in sb["jobs"]
        sb["jobs"].pop(name, None)
        save_config(cfg)
        return {"ok": True, "action": "remove_job", "name": name, "removed": existed,
                "path": config_path()}
    if action in ("run", "backup", "sync", "execute", "start", "snapshot", "create"):
        cfg = load_config()
        sb = _backup_cfg(cfg)
        name = clean_text(args.get("name") or args.get("job"), 120)
        if name and name in sb["jobs"] and isinstance(sb["jobs"][name], dict):
            job = _normalize_job({"name": name}, sb["jobs"][name])
            if args.get("mode"):
                job["mode"] = "sync" if str(args.get("mode")).lower() in ("sync", "синхронизация") else "backup"
            if args.get("format"):
                fmt = str(args.get("format")).lower()
                job["format"] = "folder" if fmt in ("folder", "dir", "directory", "папка") else "tar.gz"
            if args.get("keep") is not None:
                job["keep"] = _as_int(args.get("keep"), 0, 0, 10000)
            if args.get("exclude") is not None:
                job["exclude"] = clean_list(args.get("exclude"), 80)
            if args.get("delete") is not None:
                job["delete"] = _truthy(args.get("delete"), False)
            if args.get("direction"):
                d = str(args.get("direction")).lower()
                job["direction"] = {"pull": "pull", "from_remote": "pull", "two_way": "two_way",
                                    "two-way": "two_way"}.get(d, "push")
            if action in ("sync",) and not args.get("mode"):
                job["mode"] = "sync"
            if action in ("backup", "snapshot", "create") and not args.get("mode"):
                job["mode"] = "backup"
        elif args.get("source") and (args.get("destination") or args.get("to") or args.get("dest")):
            inline_name = valid_name(args.get("name") or args.get("job") or "manual", "имя задания", 80)
            job = _normalize_job({**args, "name": inline_name, "mode": args.get("mode") or (
                "sync" if action == "sync" else "backup" if action in ("backup", "snapshot", "create") else "backup"
            )})
        elif name:
            raise ExtraToolError(f"задание не найдено: {name}")
        else:
            raise ExtraToolError("укажите имя сохранённого задания (name) или source и destination")
        res = _run_job(job, args)
        res["job"] = job.get("name") or res.get("job") or ""
        return res
    if action in ("list_snapshots", "snapshots", "snapshot_list"):
        cfg = load_config()
        sb = _backup_cfg(cfg)
        job_ref = clean_text(args.get("job") or args.get("name"), 120)
        limit = _as_int(args.get("limit") or 50, 50, 1, 500)
        items = []
        for s in sb.get("snapshots") or []:
            if not isinstance(s, dict):
                continue
            if job_ref and s.get("job") != job_ref:
                continue
            if not os.path.exists(str(s.get("path") or "")):
                continue
            items.append(_public_snapshot(s))
        if job_ref and job_ref in sb["jobs"] and not items:
            job = sb["jobs"][job_ref]
            if not _is_remote(job.get("destination")):
                for p in _list_snapshot_entries(job["destination"], job.get("name") or job_ref,
                                                job.get("format") or "tar.gz"):
                    st = os.stat(p)
                    items.append({
                        "name": os.path.basename(p), "job": job_ref, "path": p,
                        "format": job.get("format") or "tar.gz",
                        "created_at": _dt.datetime.fromtimestamp(st.st_mtime).astimezone().isoformat(timespec="seconds"),
                        "bytes": os.path.getsize(p) if os.path.isfile(p) else _dir_size(p),
                        "files": 0, "source": job.get("source") or "",
                        "manifest": p + _MANIFEST_SUFFIX if os.path.isfile(p + _MANIFEST_SUFFIX) else "",
                    })
        items.sort(key=lambda x: str(x.get("created_at") or x.get("path") or ""), reverse=True)
        return {"ok": True, "action": "list_snapshots", "count": len(items),
                "snapshots": items[:limit]}
    if action in ("restore", "recover", "extract"):
        cfg = load_config()
        snapshot, _rec = _find_snapshot(args, cfg)
        raw_target = args.get("target") or args.get("dest") or args.get("destination") or args.get("to")
        if raw_target in (None, ""):
            target = os.path.join(_workspace_dir(), "restore-" + _stamp())
        else:
            if _is_remote(str(raw_target)):
                raise ExtraToolError("восстановление на удалённый путь не поддерживается")
            target = _resolve_path(str(raw_target), default_dir=_workspace_dir())
        overwrite = _truthy(args.get("overwrite") or args.get("force"), False)
        dry_run = _truthy(args.get("dry_run"), False)
        return _restore_snapshot(snapshot, target, overwrite, dry_run)
    if action in ("verify", "check", "verify_snapshot"):
        cfg = load_config()
        snapshot, _rec = _find_snapshot(args, cfg)
        return _verify_snapshot(snapshot)
    if action in ("prune", "rotate", "cleanup"):
        cfg = load_config()
        sb = _backup_cfg(cfg)
        name = clean_text(args.get("name") or args.get("job"), 120)
        job = sb["jobs"].get(name)
        if not isinstance(job, dict):
            raise ExtraToolError(f"задание не найдено: {name}")
        if _is_remote(job.get("destination")):
            raise ExtraToolError("ротация на удалённом хосте недоступна")
        keep = _as_int(args.get("keep") if args.get("keep") is not None else job.get("keep") or 1,
                       1, 0, 10000)
        removed = _prune_snapshots(job["destination"], job.get("name") or name,
                                   job.get("format") or "tar.gz", keep)
        removed_set = {os.path.realpath(p) for p in removed}
        sb["snapshots"] = [s for s in sb.get("snapshots") or []
                           if not (isinstance(s, dict) and os.path.realpath(str(s.get("path") or "")) in removed_set)]
        save_config(cfg)
        return {"ok": True, "action": "prune", "job": name, "keep": keep,
                "removed": removed, "removed_count": len(removed)}
    if action in ("delete_snapshot", "snapshot_delete", "remove_snapshot"):
        cfg = load_config()
        sb = _backup_cfg(cfg)
        raw = args.get("snapshot") or args.get("path")
        if raw in (None, ""):
            raise ExtraToolError("укажите snapshot (путь к снапшоту)")
        p = _resolve_path(str(raw), default_dir=_workspace_dir())
        if not os.path.exists(p):
            raise ExtraToolError(f"снапшот не найден: {p}")
        # не позволяем удалить что угодно вне записей о снапшотах без явного пути к снапшоту
        if os.path.isdir(p) and not os.path.islink(p):
            shutil.rmtree(p)
        else:
            os.unlink(p)
        mf = p + _MANIFEST_SUFFIX
        if os.path.isfile(mf):
            os.unlink(mf)
        sb["snapshots"] = [s for s in sb.get("snapshots") or []
                           if not (isinstance(s, dict) and os.path.realpath(str(s.get("path") or "")) == os.path.realpath(p))]
        save_config(cfg)
        return {"ok": True, "action": "delete_snapshot", "snapshot": p, "removed": True}
    raise ExtraToolError(
        f"неизвестное действие backup: {action} (status, save_job, list_jobs, get_job, "
        "remove_job, run/backup/sync, list_snapshots, restore, verify, prune, delete_snapshot)"
    )
