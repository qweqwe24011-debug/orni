"""37. Долгосрочная память: факты о пользователе, предпочтения и семантический
поиск по памяти, истории чатов и файлам рабочей папки.

Факты хранятся локально в ~/.config/voice-assistant/memory.json (права 600;
путь меняется переменной VOICE_ASSISTANT_MEMORY). Секреты из настроек в ответах
не показываются.
"""
from __future__ import annotations

import datetime as _dt
import json
import math
import os
import re
import threading
import time
import uuid
from collections import Counter

from ._common import (
    ExtraToolError, as_dict, atomic_write, clean_list, clean_text, load_config,
    now_iso, redact_all,
)
from system_tools import _as_int, _resolve_path, _trim, _truthy, _workspace_dir

_LOCK = threading.RLock()
# Сколько файлов максимум индексируем в одном поиске.
_MAX_FILES = 600
_MAX_FILE_BYTES = 1024 * 1024
_TEXT_EXT = {
    ".txt", ".md", ".markdown", ".rst", ".py", ".js", ".ts", ".tsx", ".jsx",
    ".json", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".conf", ".csv", ".tsv",
    ".html", ".htm", ".xml", ".log", ".sh", ".bash", ".zsh", ".c", ".h", ".cpp",
    ".hpp", ".java", ".kt", ".go", ".rs", ".sql", ".tex", ".org",
}
_SKIP_DIRS = {
    ".git", ".hg", ".svn", "node_modules", "__pycache__", ".venv", "venv",
    "dist", "build", ".idea", ".dart_tool", ".cache", "target",
}

_STOP = {
    "и", "в", "во", "не", "что", "он", "на", "я", "с", "со", "как", "а", "то",
    "все", "она", "так", "его", "но", "да", "ты", "к", "у", "же", "вы", "за",
    "бы", "по", "только", "ее", "мне", "было", "вот", "от", "меня", "еще",
    "нет", "о", "из", "ему", "теперь", "когда", "даже", "ну", "вдруг", "ли",
    "если", "уже", "или", "ни", "быть", "был", "него", "до", "вас", "нибудь",
    "опять", "уж", "вам", "ведь", "там", "потом", "себя", "ничего", "ей",
    "может", "они", "тут", "где", "есть", "надо", "ней", "для", "мы", "тебя",
    "их", "чем", "была", "сам", "чтоб", "без", "будто", "чего", "раз", "тоже",
    "себе", "под", "будет", "ж", "тогда", "кто", "этот", "того", "потому",
    "этого", "какой", "совсем", "ним", "здесь", "этом", "один", "почти",
    "мой", "тем", "чтобы", "нее", "сейчас", "были", "куда", "зачем", "всех",
    "никогда", "можно", "при", "наконец", "два", "об", "другой", "хоть",
    "после", "над", "больше", "тот", "через", "эти", "нас", "про", "всего",
    "них", "какая", "много", "разве", "три", "эту", "моя", "впрочем", "хорошо",
    "свою", "этой", "перед", "иногда", "лучше", "чуть", "том", "нельзя",
    "такой", "им", "более", "всегда", "конечно", "всю", "между", "the", "a",
    "an", "and", "or", "of", "to", "in", "on", "for", "is", "are", "be", "with",
    "as", "at", "by", "it", "this", "that", "from", "was", "were", "not", "but",
}

_RU_ENDINGS = (
    "иями", "ями", "ами", "ого", "его", "ому", "ему", "ыми", "ими", "ость",
    "ение", "ание", "ения", "ания", "тель", "ство", "стви", "ской", "ская",
    "ское", "ские", "ского", "ской", "скую", "ться", "ется", "ются", "ился",
    "илась", "или", "ила", "ило", "ать", "ять", "ить", "еть", "ые", "ая",
    "ое", "ие", "ий", "ый", "ой", "ую", "юю", "ов", "ев", "ях", "ах", "ям",
    "ам", "ом", "ем", "ей", "ой", "ий", "ия", "ию", "ии", "а", "я", "у", "ю",
    "ы", "и", "е", "о", "ь", "в", "х",
)


def memory_path() -> str:
    raw = os.environ.get("VOICE_ASSISTANT_MEMORY")
    if raw:
        return os.path.realpath(os.path.abspath(os.path.expanduser(raw)))
    return os.path.join(os.path.expanduser("~"), ".config", "voice-assistant", "memory.json")


def chats_path() -> str:
    raw = os.environ.get("VOICE_ASSISTANT_CHATS")
    if raw:
        return os.path.realpath(os.path.abspath(os.path.expanduser(raw)))
    return os.path.join(os.path.expanduser("~"), ".config", "voice-assistant", "chats.json")


def _default_data() -> dict:
    return {"version": 1, "facts": []}


def load_memory() -> dict:
    path = memory_path()
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            return _default_data()
        if not isinstance(data.get("facts"), list):
            data["facts"] = []
        try:
            os.chmod(path, 0o600)
        except Exception:
            pass
        return data
    except FileNotFoundError:
        return _default_data()
    except Exception:
        return _default_data()


def save_memory(data: dict) -> None:
    path = memory_path()
    with _LOCK:
        atomic_write(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n", 0o600)


def _new_id() -> str:
    return "m-" + uuid.uuid4().hex[:10]


def _norm_text(s: str) -> str:
    return re.sub(r"\s+", " ", str(s or "").strip().lower())


def _stem(tok: str) -> str:
    t = tok.lower().replace("ё", "е")
    for end in _RU_ENDINGS:
        if len(t) - len(end) >= 3 and t.endswith(end):
            return t[: -len(end)]
    return t


def _tokens(text: str) -> list[str]:
    words = re.findall(r"[A-Za-zА-Яа-яЁё0-9_\-]+", str(text or "").lower())
    out = []
    for w in words:
        if len(w) < 2 or w in _STOP:
            continue
        st = _stem(w)
        if st and st not in _STOP:
            out.append(st)
    return out


def _score_documents(query: str, docs: list[dict], limit: int = 10) -> list[dict]:
    """Лексико-семантический поиск: TF-IDF по стеммированным словам + подстрока."""
    q_raw = str(query or "").strip().lower()
    q_tokens = _tokens(q_raw)
    if not q_tokens:
        return []
    n = len(docs)
    doc_tokens: list[Counter] = []
    df: Counter = Counter()
    for d in docs:
        toks = _tokens(d.get("text") or "")
        c = Counter(toks)
        doc_tokens.append(c)
        for t in c:
            df[t] += 1
    # небольшое расширение синонимов не требуется, но учитываем префикс/вхождение
    q_weights: dict[str, float] = {}
    for t in q_tokens:
        idf = math.log((n + 1) / (df.get(t, 0) + 1)) + 1.0
        q_weights[t] = q_weights.get(t, 0.0) + idf
    # для отсутствующих в корпусе слов ищем по вхождению в тексты
    results = []
    for d, c in zip(docs, doc_tokens):
        text_low = (d.get("text") or "").lower()
        score = 0.0
        matched = 0
        for t, qw in q_weights.items():
            tf = c.get(t, 0)
            if tf:
                score += qw * (1.0 + math.log(tf))
                matched += 1
            elif len(t) >= 4 and t in text_low:
                score += qw * 0.6
                matched += 1
            else:
                # совпадение по префиксу (словоформы/опечатки)
                for dt in c:
                    if len(t) >= 4 and len(dt) >= 4 and (dt.startswith(t) or t.startswith(dt)):
                        score += qw * 0.5 * c[dt]
                        matched += 1
                        break
        if q_raw and len(q_raw) >= 3 and q_raw in text_low:
            score *= 1.35
            matched += 1
        if score > 0:
            norm = math.sqrt(sum(v * v for v in c.values())) or 1.0
            d2 = dict(d)
            d2["score"] = round(score / norm, 4)
            d2["matched"] = matched
            if "text" in d2:
                d2["text"] = _trim(d2["text"], 1200)
            results.append(d2)
    results.sort(key=lambda x: (x["score"], x.get("matched", 0), x.get("updated_at", "")), reverse=True)
    return results[:limit]


def _chats_docs(limit_msgs: int = 5000) -> list[dict]:
    path = chats_path()
    try:
        with open(path, encoding="utf-8") as f:
            raw = json.load(f)
    except Exception:
        return []
    chats = raw.get("chats") if isinstance(raw, dict) else raw
    if isinstance(chats, dict):
        chats = list(chats.values())
    docs: list[dict] = []
    if not isinstance(chats, list):
        return docs
    for chat in chats:
        if not isinstance(chat, dict):
            continue
        title = clean_text(chat.get("title"), 120) or "Диалог"
        cid = str(chat.get("id") or "")
        for msg in chat.get("messages") or []:
            if not isinstance(msg, dict):
                continue
            role = str(msg.get("role") or "")
            content = msg.get("content")
            if not isinstance(content, str) or not content.strip():
                continue
            docs.append({
                "scope": "chats",
                "source": f"chat:{cid}",
                "title": title,
                "role": role,
                "text": content[:6000],
                "updated_at": str(chat.get("updated_at") or ""),
            })
            if len(docs) >= limit_msgs:
                return docs
    return docs


def _files_docs(root: str, limit: int = _MAX_FILES) -> tuple[list[dict], int]:
    docs: list[dict] = []
    skipped = 0
    root = os.path.realpath(root)
    if os.path.isfile(root):
        files = [root]
    else:
        files = []
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if d not in _SKIP_DIRS and not d.startswith(".git")]
            for fn in filenames:
                ext = os.path.splitext(fn)[1].lower()
                if ext in _TEXT_EXT or "." not in fn:
                    files.append(os.path.join(dirpath, fn))
                if len(files) >= limit * 2:
                    break
            if len(files) >= limit * 2:
                break
    for fp in files:
        if len(docs) >= limit:
            break
        try:
            st = os.stat(fp)
            if st.st_size <= 0 or st.st_size > _MAX_FILE_BYTES:
                skipped += 1
                continue
            with open(fp, "r", encoding="utf-8", errors="replace") as f:
                text = f.read(_MAX_FILE_BYTES)
        except Exception:
            skipped += 1
            continue
        if not text.strip():
            skipped += 1
            continue
        rel = os.path.relpath(fp, root) if os.path.isdir(root) else os.path.basename(fp)
        docs.append({
            "scope": "files",
            "source": fp,
            "title": rel,
            "text": text[:6000],
            "updated_at": _dt.datetime.fromtimestamp(st.st_mtime).astimezone().isoformat(timespec="seconds"),
        })
    return docs, skipped


def _public_fact(f: dict) -> dict:
    out = {
        "id": f.get("id"),
        "text": f.get("text"),
        "category": f.get("category") or "общее",
        "tags": f.get("tags") or [],
        "source": f.get("source") or "user",
        "created_at": f.get("created_at"),
        "updated_at": f.get("updated_at"),
    }
    if out.get("text"):
        out["text"] = redact_all(out["text"])
    return out


def _find_fact(facts: list[dict], fid: str) -> dict | None:
    key = str(fid or "").strip().lower()
    if not key:
        return None
    for f in facts:
        if str(f.get("id") or "").lower() == key:
            return f
    # допустим префикс id
    matches = [f for f in facts if str(f.get("id") or "").lower().startswith(key)]
    if len(matches) == 1:
        return matches[0]
    return None


def _add_fact(args: dict) -> dict:
    text = clean_text(args.get("text") or args.get("fact") or args.get("content"), 4000)
    if not text:
        raise ExtraToolError("укажите текст факта (text)")
    category = clean_text(args.get("category") or "общее", 60) or "общее"
    tags = clean_list(args.get("tags"), 20)
    source = clean_text(args.get("source") or "user", 120) or "user"
    with _LOCK:
        data = load_memory()
        facts = data["facts"]
        nt = _norm_text(text)
        for f in facts:
            if _norm_text(f.get("text") or "") == nt:
                changed = False
                if category and f.get("category") != category:
                    f["category"] = category
                    changed = True
                if tags:
                    merged = list(dict.fromkeys(list(f.get("tags") or []) + tags))
                    if merged != f.get("tags"):
                        f["tags"] = merged[:20]
                        changed = True
                if changed:
                    f["updated_at"] = now_iso()
                    save_memory(data)
                return {
                    "ok": True, "action": "add", "fact": _public_fact(f),
                    "duplicate": True, "count": len(facts),
                    "message": "такой факт уже запомнен",
                }
        fact = {
            "id": _new_id(), "text": text, "category": category,
            "tags": tags, "source": source, "created_at": now_iso(),
            "updated_at": now_iso(),
        }
        facts.append(fact)
        save_memory(data)
        return {
            "ok": True, "action": "add", "fact": _public_fact(fact),
            "duplicate": False, "count": len(facts),
            "message": "запомнено",
        }


def memory_context(limit: int = 8, max_chars: int = 1400) -> str:
    """Краткий список сохранённых фактов для системного промпта."""
    try:
        data = load_memory()
        facts = list(data.get("facts") or [])
        if not facts:
            return ""
        facts.sort(key=lambda f: str(f.get("updated_at") or ""), reverse=True)
        lines = []
        used = 0
        for f in facts[: max(1, int(limit))]:
            text = redact_all(clean_text(f.get("text"), 300))
            if not text:
                continue
            cat = clean_text(f.get("category"), 40) or "общее"
            line = f"- [{cat}] {text}"
            if used + len(line) > max_chars:
                break
            lines.append(line)
            used += len(line) + 1
        if not lines:
            return ""
        return "\n".join(lines)
    except Exception:
        return ""


def tool_memory(args: dict | None = None) -> dict:
    args = args if isinstance(args, dict) else {}
    action = str(args.get("action") or "list").strip().lower()
    data = load_memory()
    facts = data["facts"]

    if action in ("add", "remember", "save", "learn", "upsert"):
        return _add_fact(args)
    if action in ("prefer", "preference", "preference_add"):
        a = dict(args)
        a["category"] = a.get("category") or "предпочтения"
        return _add_fact(a)
    if action in ("preferences", "prefs"):
        a = dict(args)
        a["category"] = a.get("category") or "предпочтения"
        return tool_memory({**a, "action": "list"})
    if action in ("list", "all", "show"):
        category = clean_text(args.get("category"), 60).lower()
        tag = clean_text(args.get("tag"), 60).lower()
        query = clean_text(args.get("query") or args.get("q"), 300)
        limit = _as_int(args.get("limit") or 50, 50, 1, 500)
        out = []
        for f in facts:
            if category and str(f.get("category") or "").lower() != category:
                continue
            if tag and tag not in [str(t).lower() for t in (f.get("tags") or [])]:
                continue
            if query and query.lower() not in (str(f.get("text") or "") + " " + str(f.get("category") or "")).lower():
                continue
            out.append(f)
        out.sort(key=lambda f: str(f.get("updated_at") or ""), reverse=True)
        return {
            "ok": True, "action": "list", "count": len(out),
            "total": len(facts), "facts": [_public_fact(f) for f in out[:limit]],
            "path": memory_path(),
        }
    if action in ("get", "show_fact"):
        fid = args.get("id") or args.get("fact_id")
        f = _find_fact(facts, fid)
        if not f:
            raise ExtraToolError(f"факт не найден: {fid}")
        return {"ok": True, "action": "get", "fact": _public_fact(f)}
    if action in ("update", "edit"):
        fid = args.get("id") or args.get("fact_id")
        f = _find_fact(facts, fid)
        if not f:
            raise ExtraToolError(f"факт не найден: {fid}")
        new_text = clean_text(args.get("text") or args.get("fact"), 4000)
        if new_text:
            f["text"] = new_text
        if args.get("category") is not None:
            f["category"] = clean_text(args.get("category"), 60) or "общее"
        if args.get("tags") is not None:
            f["tags"] = clean_list(args.get("tags"), 20)
        if args.get("source") is not None:
            f["source"] = clean_text(args.get("source"), 120) or "user"
        f["updated_at"] = now_iso()
        save_memory(data)
        return {"ok": True, "action": "update", "fact": _public_fact(f)}
    if action in ("delete", "remove", "forget", "del"):
        fid = args.get("id") or args.get("fact_id")
        if fid:
            f = _find_fact(facts, fid)
            if not f:
                raise ExtraToolError(f"факт не найден: {fid}")
            facts.remove(f)
            save_memory(data)
            return {"ok": True, "action": "delete", "id": f.get("id"), "count": len(facts)}
        text = clean_text(args.get("text") or args.get("query"), 1000)
        if not text:
            raise ExtraToolError("укажите id или text факта для удаления")
        nt = _norm_text(text)
        removed = [f for f in facts if nt in _norm_text(f.get("text") or "")]
        if not removed:
            raise ExtraToolError("факт не найден")
        for f in removed:
            facts.remove(f)
        save_memory(data)
        return {
            "ok": True, "action": "delete", "removed": len(removed),
            "ids": [f.get("id") for f in removed], "count": len(facts),
        }
    if action in ("clear", "wipe"):
        if not _truthy(args.get("confirm"), False) and not _truthy(args.get("force"), False):
            raise ExtraToolError("для очистки памяти передайте confirm=true")
        n = len(facts)
        data["facts"] = []
        save_memory(data)
        return {"ok": True, "action": "clear", "removed": n, "count": 0}
    if action in ("search", "find", "query"):
        query = clean_text(args.get("query") or args.get("q") or args.get("text"), 1000)
        if not query:
            raise ExtraToolError("укажите поисковый запрос (query)")
        scope = str(args.get("scope") or "all").strip().lower()
        if scope in ("все", "всё"):
            scope = "all"
        limit = _as_int(args.get("limit") or 10, 10, 1, 50)
        docs: list[dict] = []
        skipped = 0
        if scope in ("all", "memory", "память"):
            for f in facts:
                p = _public_fact(f)
                p.update({"scope": "memory", "source": "memory", "title": p.get("category") or "память"})
                docs.append({"scope": "memory", "source": "memory", "title": p.get("category") or "память",
                             "text": p.get("text") or "", "updated_at": p.get("updated_at") or "",
                             "id": p.get("id"), "fact": p})
        if scope in ("all", "chats", "chat", "чаты", "история"):
            docs.extend(_chats_docs())
        if scope in ("all", "files", "file", "файлы", "файл"):
            root_raw = args.get("path") or args.get("folder") or args.get("root")
            root = _resolve_path(root_raw, default_dir=_workspace_dir()) if root_raw not in (None, "") else _workspace_dir()
            if not os.path.exists(root):
                raise ExtraToolError(f"папка или файл не найдены: {root}")
            fdocs, skipped = _files_docs(root)
            docs.extend(fdocs)
        if not docs:
            return {
                "ok": True, "action": "search", "query": query, "scope": scope,
                "count": 0, "results": [], "message": "ничего не найдено",
            }
        results = _score_documents(query, docs, limit=limit)
        for r in results:
            if r.get("scope") == "memory" and "fact" in r:
                r["text"] = redact_all(r.get("text") or "")
            elif r.get("scope") == "files":
                r["path"] = r.get("source")
            elif r.get("scope") == "chats":
                r["chat"] = r.get("source")
        return {
            "ok": True, "action": "search", "query": query, "scope": scope,
            "count": len(results), "searched": len(docs), "skipped_files": skipped,
            "results": results,
        }
    if action in ("stats", "status"):
        cats: Counter = Counter()
        tags: Counter = Counter()
        for f in facts:
            cats[str(f.get("category") or "общее")] += 1
            for t in f.get("tags") or []:
                tags[str(t)] += 1
        return {
            "ok": True, "action": "stats", "count": len(facts),
            "categories": dict(cats), "tags": dict(tags)[:50] if False else dict(tags.most_common(50)),
            "path": memory_path(), "chats_path": chats_path(),
            "workspace": _workspace_dir(),
            "exists": os.path.isfile(memory_path()),
        }
    raise ExtraToolError(f"неизвестное действие memory: {action} (add, list, get, update, delete, clear, search, stats)")
