"""42. Разработка: сборка, тесты, линтеры и работа с базами данных / SQL.

Команды определяются по файлам проекта (Makefile, package.json, pyproject.toml,
Cargo.toml, go.mod, pubspec.yaml и др.) или задаются явно. SQLite работает
через стандартный sqlite3; PostgreSQL/MySQL — через psycopg2/pymysql или CLI
psql/mysql. Пароли БД хранятся локально в extra.json (права 600) и не выводятся.
"""
from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import sqlite3
import subprocess
import time

from ._common import (
    ExtraToolError, _CONFIG_LOCK, clean_text, config_path, load_config, redact_all,
    save_config,
)
from system_tools import _as_int, _resolve_path, _trim, _truthy, _which, _workspace_dir

_PROJECT_MARKERS = {
    "make": ["Makefile", "makefile", "GNUmakefile"],
    "node": ["package.json"],
    "python": ["pyproject.toml", "setup.py", "setup.cfg", "requirements.txt", "pytest.ini", "tox.ini"],
    "rust": ["Cargo.toml"],
    "go": ["go.mod"],
    "dart": ["pubspec.yaml"],
    "java": ["pom.xml", "build.gradle", "build.gradle.kts"],
    "cmake": ["CMakeLists.txt"],
    "ruby": ["Gemfile"],
    "php": ["composer.json"],
    "dotnet": ["global.json"],
}


def _project_dir(args: dict) -> str:
    raw = args.get("path") or args.get("cwd") or args.get("dir")
    base = _resolve_path(str(raw), default_dir=_workspace_dir()) if raw not in (None, "") else _workspace_dir()
    if not os.path.isdir(base):
        raise ExtraToolError(f"папка не найдена: {base}")
    return os.path.realpath(base)


def _read_text(path: str, limit: int = 200000) -> str:
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read(limit)
    except Exception:
        return ""


def _package_json(cwd: str) -> dict:
    try:
        with open(os.path.join(cwd, "package.json"), encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _make_targets(cwd: str) -> list[str]:
    for name in ("GNUmakefile", "makefile", "Makefile"):
        p = os.path.join(cwd, name)
        if os.path.isfile(p):
            text = _read_text(p)
            return re.findall(r"^([A-Za-z0-9_.\-]+)\s*:(?!=)", text, re.M)
    return []


def detect_project(cwd: str) -> dict:
    present = []
    marker_files = []
    for kind, files in _PROJECT_MARKERS.items():
        for f in files:
            if os.path.exists(os.path.join(cwd, f)):
                if kind not in present:
                    present.append(kind)
                marker_files.append(f)
                break
    if "package.json" not in marker_files and any(
        os.path.exists(os.path.join(cwd, x)) for x in ("package-lock.json", "yarn.lock", "pnpm-lock.yaml")
    ):
        if "node" not in present:
            present.append("node")
    if any(os.path.exists(os.path.join(cwd, x)) for x in ("*.py",)):
        if "python" not in present:
            present.append("python")
    if not any(p["kind"] == "python" for p in []):
        pass
    # python по наличию .py в корне
    try:
        if any(f.endswith(".py") for f in os.listdir(cwd)):
            if "python" not in present:
                present.append("python")
    except Exception:
        pass
    targets = _make_targets(cwd)
    pkg = _package_json(cwd)
    scripts = pkg.get("scripts") if isinstance(pkg.get("scripts"), dict) else {}
    return {"types": present, "markers": marker_files, "make_targets": targets,
            "npm_scripts": sorted(scripts.keys()) if scripts else []}


def _suggest(cwd: str, action: str) -> tuple[str, str]:
    """Вернуть (команда, описание) для build/test/lint."""
    det = detect_project(cwd)
    types = det["types"]
    targets = det["make_targets"]
    pkg_scripts = det["npm_scripts"]
    # Makefile с явной целью — уважаем его
    if "make" in types and action in targets and _which("make"):
        return f"make {action}", "Makefile"
    if "node" in types:
        if action == "build" and "build" in pkg_scripts:
            return "npm run build", "package.json scripts.build"
        if action == "test" and "test" in pkg_scripts:
            return "npm test", "package.json scripts.test"
        if action == "lint":
            if "lint" in pkg_scripts:
                return "npm run lint", "package.json scripts.lint"
            local = os.path.join(cwd, "node_modules", ".bin", "eslint")
            if os.path.isfile(local):
                return "node_modules/.bin/eslint .", "eslint"
            if _which("eslint"):
                return "eslint .", "eslint"
        if action == "build" and "build" in pkg_scripts:
            return "npm run build", "package.json scripts.build"
    if "python" in types:
        if action == "build":
            if _which("python3") and importlib.util.find_spec("build"):
                return "python3 -m build", "python -m build"
            return "python3 -m compileall -q .", "python compileall"
        if action == "test":
            if _which("pytest"):
                return "pytest -q", "pytest"
            return "python3 -m unittest discover -v", "unittest"
        if action == "lint":
            for tool, cmd in (("ruff", "ruff check ."), ("flake8", "flake8 ."), ("pylint", "pylint .")):
                if _which(tool):
                    return cmd, tool
            return "python3 -m py_compile *.py", "py_compile"
    if "rust" in types:
        if action == "build":
            return "cargo build", "cargo"
        if action == "test":
            return "cargo test", "cargo"
        if action == "lint":
            return "cargo clippy -- -D warnings", "cargo clippy"
    if "go" in types:
        if action == "build":
            return "go build ./...", "go"
        if action == "test":
            return "go test ./...", "go"
        if action == "lint":
            return "go vet ./...", "go vet"
    if "dart" in types:
        if action == "build":
            return "flutter build linux --release", "flutter"
        if action == "test":
            return "flutter test", "flutter"
        if action == "lint":
            return "flutter analyze", "flutter"
    if "java" in types:
        if os.path.exists(os.path.join(cwd, "pom.xml")) and _which("mvn"):
            return f"mvn {action if action != 'lint' else 'verify'}", "maven"
        if os.path.exists(os.path.join(cwd, "gradlew")):
            return f"./gradlew {action}", "gradle"
        if _which("gradle"):
            return f"gradle {action}", "gradle"
    if "cmake" in types:
        if action == "build":
            return "cmake -S . -B build && cmake --build build", "cmake"
        if action == "test":
            return "ctest --test-dir build --output-on-failure", "ctest"
    if action in targets and _which("make"):
        return f"make {action}", "Makefile"
    raise ExtraToolError(
        f"не удалось определить команду для {action} в {cwd} "
        f"(найдено: {', '.join(types) or 'ничего'}). Укажите command явно."
    )


def _run_shell(command: str, cwd: str, timeout: int = 120) -> dict:
    env = dict(os.environ)
    env.setdefault("LC_ALL", "C")
    env.setdefault("LANG", "C")
    started = time.time()
    try:
        r = subprocess.run(
            ["bash", "-lc", command], cwd=cwd, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            errors="replace", timeout=max(1, min(int(timeout), 1800)), env=env,
        )
        out = r.stdout or ""
        err = r.stderr or ""
        code = r.returncode
        timed_out = False
    except subprocess.TimeoutExpired as e:
        out = e.stdout.decode("utf-8", "replace") if isinstance(e.stdout, bytes) else (e.stdout or "")
        err = e.stderr.decode("utf-8", "replace") if isinstance(e.stderr, bytes) else (e.stderr or "")
        code = 124
        timed_out = True
    except FileNotFoundError as e:
        raise ExtraToolError(f"не удалось запустить команду: {e}")
    elapsed = round(time.time() - started, 2)
    out = redact_all(_trim(out, 8000))
    err = redact_all(_trim(err, 6000))
    return {
        "ok": True, "action": "run", "command": redact_all(command), "cwd": cwd,
        "exit_code": code, "passed": code == 0 and not timed_out,
        "timed_out": timed_out, "elapsed_s": elapsed,
        "stdout": out, "stderr": err,
        "truncated": len(out) >= 8000 or len(err) >= 6000,
    }


# ------------------------------------------------------------------ SQL / БД
def _databases_cfg(cfg: dict) -> dict:
    v = cfg.get("databases")
    return v if isinstance(v, dict) else {}


def _public_db(conn: dict) -> dict:
    return {
        "name": conn.get("name"),
        "engine": conn.get("engine"),
        "host": conn.get("host") or "",
        "port": conn.get("port"),
        "database": conn.get("database") or "",
        "user": conn.get("user") or "",
        "has_password": bool(conn.get("password")),
        "schema": conn.get("schema") or "",
    }


def _jsonable(v):
    if v is None or isinstance(v, (bool, int, float, str)):
        return v
    if isinstance(v, (bytes, bytearray, memoryview)):
        b = bytes(v)
        try:
            return b.decode("utf-8")
        except Exception:
            return b.hex()
    return str(v)


def _rows_from_cursor(cur, limit: int) -> tuple[list[str], list[dict], bool]:
    cols_raw = [str(d[0]) for d in (cur.description or [])]
    cols: list[str] = []
    seen: dict[str, int] = {}
    for c in cols_raw:
        if c in seen:
            seen[c] += 1
            cols.append(f"{c}_{seen[c]}")
        else:
            seen[c] = 0
            cols.append(c)
    rows = []
    extra = False
    for i, row in enumerate(cur):
        if i >= limit:
            extra = True
            break
        if cols:
            rows.append({cols[j]: _jsonable(row[j]) for j in range(len(cols))})
        else:
            rows.append({"_": [_jsonable(x) for x in row]})
    return cols, rows, extra


def _is_read_sql(sql: str) -> bool:
    s = re.sub(r"^\s*(?:--[^\n]*\n|/\*.*?\*/\s*)*", "", sql, flags=re.S).strip()
    return bool(re.match(r"^(select|with|pragma|explain|values|show|describe|desc)\b", s, re.I))


def _resolve_db_target(args: dict) -> tuple[str, dict]:
    cfg = load_config()
    name = clean_text(args.get("connection") or args.get("db_name") or args.get("name"), 80)
    if name and name in _databases_cfg(cfg):
        conn = dict(_databases_cfg(cfg)[name])
        conn["name"] = name
        return str(conn.get("engine") or "sqlite"), conn
    engine = str(args.get("engine") or "").strip().lower()
    if engine in ("postgresql", "postgres"):
        engine = "postgres"
    if engine in ("mysql", "mariadb"):
        engine = "mysql"
    if engine == "sqlite" or (not engine and (args.get("path") or args.get("database"))):
        raw = args.get("path") or args.get("database")
        if raw in (None, ""):
            raise ExtraToolError("укажите путь к файлу SQLite (path) или сохранённое подключение (connection)")
        if str(raw).strip() == ":memory:":
            path = ":memory:"
        else:
            path = _resolve_path(str(raw), default_dir=_workspace_dir())
        return "sqlite", {"engine": "sqlite", "path": path, "name": ""}
    if engine in ("postgres", "mysql"):
        return engine, {
            "engine": engine,
            "host": clean_text(args.get("host") or "127.0.0.1", 200),
            "port": _as_int(args.get("port") or (5432 if engine == "postgres" else 3306), 5432, 1, 65535),
            "database": clean_text(args.get("database") or args.get("db"), 200),
            "user": clean_text(args.get("user") or args.get("username"), 200),
            "password": str(args.get("password") or ""),
        }
    raise ExtraToolError("неизвестная СУБД; поддерживаются sqlite, postgres, mysql")


def _execute_sqlite(conn: dict, sql: str, params, limit: int, timeout: int) -> dict:
    path = conn["path"]
    read = _is_read_sql(sql)
    if path != ":memory:":
        parent = os.path.dirname(path) or "."
        if not os.path.isdir(parent):
            os.makedirs(parent, exist_ok=True)
        if not read and not os.path.exists(path):
            pass
        elif read and not os.path.exists(path):
            raise ExtraToolError(f"файл базы данных не найден: {path}")
    if params is not None and isinstance(params, str):
        s = params.strip()
        if not s:
            params = None
        else:
            try:
                params = json.loads(s)
            except Exception:
                raise ExtraToolError("params должен быть JSON-массивом или JSON-объектом")
    if params is not None and not isinstance(params, (list, tuple, dict)):
        raise ExtraToolError("params должен быть списком или объектом")
    try:
        con = sqlite3.connect(path, timeout=max(1, timeout))
    except Exception as e:
        raise ExtraToolError(f"не удалось открыть SQLite {path}: {e}")
    started = time.time()
    try:
        cur = con.cursor()
        if read:
            if params is not None:
                cur.execute(sql, params)
            else:
                cur.execute(sql)
            cols, rows, extra = _rows_from_cursor(cur, limit)
            return {
                "ok": True, "engine": "sqlite", "path": path, "mode": "read",
                "columns": cols, "rows": rows, "row_count": len(rows),
                "truncated": extra, "elapsed_ms": int((time.time() - started) * 1000),
            }
        else:
            if params is not None:
                cur.execute(sql, params)
                con.commit()
                return {
                    "ok": True, "engine": "sqlite", "path": path, "mode": "write",
                    "rowcount": cur.rowcount, "lastrowid": cur.lastrowid,
                    "elapsed_ms": int((time.time() - started) * 1000),
                }
            # несколько операторов без параметров
            stmts = [s.strip() for s in sql.split(";") if s.strip()]
            total = 0
            last_id = None
            if len(stmts) <= 1:
                cur.execute(sql)
                total = cur.rowcount
                last_id = cur.lastrowid
            else:
                for st in stmts:
                    cur.execute(st)
                    total += max(0, cur.rowcount)
                    last_id = cur.lastrowid
            con.commit()
            return {
                "ok": True, "engine": "sqlite", "path": path, "mode": "write",
                "statements": max(1, len(stmts)), "rowcount": total,
                "lastrowid": last_id,
                "elapsed_ms": int((time.time() - started) * 1000),
            }
    except sqlite3.Error as e:
        raise ExtraToolError(f"SQLite: {e}")
    finally:
        try:
            con.close()
        except Exception:
            pass


def _execute_external(engine: str, conn: dict, sql: str, params, limit: int, timeout: int) -> dict:
    read = _is_read_sql(sql)
    # 1) Python-драйверы, если установлены
    if params is not None and isinstance(params, str):
        try:
            params = json.loads(params) if params.strip() else None
        except Exception:
            raise ExtraToolError("params должен быть JSON-списком или объектом")
    if engine == "postgres":
        try:
            import psycopg2  # type: ignore
            import psycopg2.extras  # type: ignore
        except Exception:
            psycopg2 = None
        if psycopg2 is not None:
            try:
                c = psycopg2.connect(
                    host=conn.get("host") or None, port=conn.get("port") or 5432,
                    dbname=conn.get("database") or None, user=conn.get("user") or None,
                    password=conn.get("password") or None, connect_timeout=timeout,
                )
            except Exception as e:
                raise ExtraToolError(f"PostgreSQL: {redact_all(str(e))[:300]}")
            try:
                cur = c.cursor(cursor_factory=psycopg2.extras.RealDictCursor if read else None)
                cur.execute(sql, params or None)
                if read:
                    rows = []
                    extra = False
                    for i, row in enumerate(cur):
                        if i >= limit:
                            extra = True
                            break
                        rows.append({k: _jsonable(v) for k, v in dict(row).items()})
                    cols = [d[0] for d in (cur.description or [])]
                    return {"ok": True, "engine": "postgres", "mode": "read", "columns": cols,
                            "rows": rows, "row_count": len(rows), "truncated": extra}
                c.commit()
                return {"ok": True, "engine": "postgres", "mode": "write",
                        "rowcount": cur.rowcount}
            except Exception as e:
                raise ExtraToolError(f"PostgreSQL: {redact_all(str(e))[:400]}")
            finally:
                try:
                    c.close()
                except Exception:
                    pass
    if engine == "mysql":
        try:
            import pymysql  # type: ignore
        except Exception:
            pymysql = None
        if pymysql is not None:
            try:
                c = pymysql.connect(
                    host=conn.get("host") or "127.0.0.1", port=int(conn.get("port") or 3306),
                    user=conn.get("user") or "", password=conn.get("password") or "",
                    database=conn.get("database") or None, connect_timeout=timeout,
                )
            except Exception as e:
                raise ExtraToolError(f"MySQL: {redact_all(str(e))[:300]}")
            try:
                cur = c.cursor()
                cur.execute(sql, params or None)
                if read:
                    cols, rows, extra = _rows_from_cursor(cur, limit)
                    return {"ok": True, "engine": "mysql", "mode": "read", "columns": cols,
                            "rows": rows, "row_count": len(rows), "truncated": extra}
                c.commit()
                return {"ok": True, "engine": "mysql", "mode": "write", "rowcount": cur.rowcount}
            except Exception as e:
                raise ExtraToolError(f"MySQL: {redact_all(str(e))[:400]}")
            finally:
                try:
                    c.close()
                except Exception:
                    pass
    # 2) CLI psql / mysql
    secret = str(conn.get("password") or "")
    if engine == "postgres":
        psql = _which("psql")
        if not psql:
            raise ExtraToolError("нет psycopg2 и psql — установите драйвер PostgreSQL или клиент psql")
        cmd = [psql, "-X", "--csv", "-v", "ON_ERROR_STOP=1",
               "-h", str(conn.get("host") or "127.0.0.1"), "-p", str(conn.get("port") or 5432),
               "-U", str(conn.get("user") or "postgres")]
        if conn.get("database"):
            cmd += ["-d", str(conn["database"])]
        cmd += ["-c", sql]
        env = dict(os.environ)
        if secret:
            env["PGPASSWORD"] = secret
    else:
        mysql = _which("mysql")
        if not mysql:
            raise ExtraToolError("нет pymysql и mysql — установите драйвер MySQL или клиент mysql")
        cmd = [mysql, "--batch", "--raw", "-h", str(conn.get("host") or "127.0.0.1"),
               "-P", str(conn.get("port") or 3306), "-u", str(conn.get("user") or "root")]
        if conn.get("database"):
            cmd += ["-D", str(conn["database"])]
        cmd += ["-e", sql]
        env = dict(os.environ)
        if secret:
            env["MYSQL_PWD"] = secret
    try:
        r = subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE, text=True, errors="replace",
                           timeout=max(5, timeout), env=env)
    except subprocess.TimeoutExpired:
        raise ExtraToolError(f"{engine}: запрос не уложился в {timeout} с")
    if r.returncode != 0:
        msg = redact_all((r.stderr or r.stdout or "").strip())
        if secret:
            msg = msg.replace(secret, "***")
        raise ExtraToolError(f"{engine}: {msg[:500]}")
    out = r.stdout or ""
    if read and out.strip():
        try:
            import csv as _csv
            import io as _io
            reader = list(_csv.reader(_io.StringIO(out)))
            if reader:
                cols = reader[0]
                rows = [dict(zip(cols, row)) for row in reader[1:limit + 1]]
                return {"ok": True, "engine": engine, "mode": "read", "columns": cols,
                        "rows": rows, "row_count": len(rows),
                        "truncated": len(reader) - 1 > limit, "raw": _trim(out, 8000)}
        except Exception:
            pass
    return {"ok": True, "engine": engine, "mode": "read" if read else "write",
            "output": redact_all(_trim(out, 8000))}


def tool_dev(args: dict | None = None) -> dict:
    args = args if isinstance(args, dict) else {}
    action = str(args.get("action") or "detect").strip().lower()

    if action in ("detect", "status", "info"):
        cwd = _project_dir(args)
        det = detect_project(cwd)
        suggested = {}
        for kind in ("build", "test", "lint"):
            try:
                cmd, desc = _suggest(cwd, kind)
                suggested[kind] = {"command": cmd, "source": desc}
            except ExtraToolError:
                pass
        return {"ok": True, "action": "detect", "path": cwd, **det, "suggested": suggested}
    if action in ("build", "test", "lint", "format", "check"):
        cwd = _project_dir(args)
        timeout = _as_int(args.get("timeout") or 180, 180, 1, 1800)
        override = clean_text(args.get("command") or args.get("cmd"), 2000)
        if override:
            cmd, source = override, "command"
        else:
            cmd, source = _suggest(cwd, action)
        extra_args = clean_text(args.get("extra_args") or args.get("args"), 1000)
        if extra_args:
            cmd = cmd + " " + extra_args
        res = _run_shell(cmd, cwd, timeout)
        res.update({"action": action, "source": source})
        return res
    if action in ("run", "exec", "command"):
        cwd = _project_dir(args)
        cmd = clean_text(args.get("command") or args.get("cmd"), 4000)
        if not cmd:
            raise ExtraToolError("укажите команду (command)")
        timeout = _as_int(args.get("timeout") or 120, 120, 1, 1800)
        return _run_shell(cmd, cwd, timeout)

    # ---- работа с БД
    if action in ("save_db", "db_save"):
        engine = str(args.get("engine") or "sqlite").strip().lower()
        if engine in ("postgresql", "postgres"):
            engine = "postgres"
        if engine in ("mysql", "mariadb"):
            engine = "mysql"
        if engine not in ("sqlite", "postgres", "mysql"):
            raise ExtraToolError("engine должен быть sqlite, postgres или mysql")
        name = clean_text(args.get("name") or args.get("connection"), 80)
        if not name:
            raise ExtraToolError("укажите имя подключения (name)")
        if not re.match(r"^[A-Za-z0-9_.\-]+$", name):
            raise ExtraToolError(f"некорректное имя подключения: {name!r}")
        entry: dict = {"name": name, "engine": engine}
        if engine == "sqlite":
            raw = args.get("path") or args.get("database")
            if raw in (None, ""):
                raise ExtraToolError("укажите путь к файлу SQLite (path)")
            entry["path"] = _resolve_path(str(raw), default_dir=_workspace_dir())
        else:
            entry.update({
                "host": clean_text(args.get("host") or "127.0.0.1", 200),
                "port": _as_int(args.get("port") or (5432 if engine == "postgres" else 3306),
                                5432 if engine == "postgres" else 3306, 1, 65535),
                "database": clean_text(args.get("database") or args.get("db"), 200),
                "user": clean_text(args.get("user") or args.get("username"), 200),
                "schema": clean_text(args.get("schema") or ("public" if engine == "postgres" else ""), 100),
            })
            pw = args.get("password")
            if pw not in (None, ""):
                entry["password"] = str(pw)
        with _CONFIG_LOCK:
            cfg = load_config()
            dbs = _databases_cfg(cfg)
            old = dbs.get(name) if isinstance(dbs.get(name), dict) else {}
            if not entry.get("password") and old.get("password"):
                entry["password"] = old["password"]
            dbs[name] = entry
            cfg["databases"] = dbs
            save_config(cfg)
        return {"ok": True, "action": "save_db", "connection": _public_db(entry),
                "path": config_path(), "message": "подключение сохранено (пароль не выводится)"}
    if action in ("remove_db", "db_remove"):
        name = clean_text(args.get("name") or args.get("connection"), 80)
        if not name:
            raise ExtraToolError("укажите имя подключения (name)")
        with _CONFIG_LOCK:
            cfg = load_config()
            dbs = _databases_cfg(cfg)
            existed = name in dbs
            dbs.pop(name, None)
            cfg["databases"] = dbs
            save_config(cfg)
        return {"ok": True, "action": "remove_db", "name": name, "removed": existed,
                "path": config_path()}
    if action in ("list_dbs", "db_list", "dbs"):
        cfg = load_config()
        dbs = _databases_cfg(cfg)
        pub = []
        for name, v in sorted(dbs.items()):
            if isinstance(v, dict):
                c = dict(v)
                c["name"] = name
                pub.append(_public_db(c))
        return {"ok": True, "action": "list_dbs", "count": len(pub), "connections": pub,
                "config_path": config_path()}
    if action in ("db_tables", "tables"):
        engine, conn = _resolve_db_target(args)
        if engine != "sqlite":
            q = {
                "postgres": "SELECT table_name FROM information_schema.tables WHERE table_schema = current_schema() ORDER BY table_name",
                "mysql": "SHOW TABLES",
            }[engine]
            return tool_dev({**args, "action": "sql", "query": q, "connection": args.get("connection"),
                             "engine": engine, "path": args.get("path")})
        path = conn["path"]
        if path != ":memory:" and not os.path.exists(path):
            raise ExtraToolError(f"файл базы данных не найден: {path}")
        con = sqlite3.connect(path)
        try:
            cur = con.execute(
                "SELECT type, name FROM sqlite_master WHERE type IN ('table','view') "
                "AND name NOT LIKE 'sqlite_%' ORDER BY type, name"
            )
            items = [{"type": t, "name": n} for t, n in cur.fetchall()]
            return {"ok": True, "action": "tables", "engine": "sqlite", "path": path,
                    "count": len(items), "tables": items}
        except sqlite3.Error as e:
            raise ExtraToolError(f"SQLite: {e}")
        finally:
            con.close()
    if action in ("db_schema", "schema"):
        engine, conn = _resolve_db_target(args)
        if engine != "sqlite":
            raise ExtraToolError("schema пока поддерживается для SQLite; для других СУБД используйте query")
        path = conn["path"]
        if path != ":memory:" and not os.path.exists(path):
            raise ExtraToolError(f"файл базы данных не найден: {path}")
        table = clean_text(args.get("table"), 120)
        con = sqlite3.connect(path)
        try:
            if table:
                rows = con.execute(
                    "SELECT type, name, sql FROM sqlite_master WHERE name = ? ORDER BY type", (table,)
                ).fetchall()
            else:
                rows = con.execute(
                    "SELECT type, name, sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' "
                    "ORDER BY CASE type WHEN 'table' THEN 0 WHEN 'view' THEN 1 ELSE 2 END, name"
                ).fetchall()
            items = [{"type": t, "name": n, "sql": s} for t, n, s in rows]
            return {"ok": True, "action": "schema", "engine": "sqlite", "path": path,
                    "count": len(items), "objects": items}
        except sqlite3.Error as e:
            raise ExtraToolError(f"SQLite: {e}")
        finally:
            con.close()
    if action in ("sql", "query", "db_query", "db_exec", "execute"):
        engine, conn = _resolve_db_target(args)
        sql = str(args.get("query") or args.get("sql") or args.get("statement") or "").strip()
        if not sql:
            raise ExtraToolError("укажите SQL-запрос (query)")
        if len(sql) > 200000:
            raise ExtraToolError("слишком длинный SQL-запрос")
        limit = _as_int(args.get("limit") or 200, 200, 1, 2000)
        timeout = _as_int(args.get("timeout") or 30, 30, 1, 300)
        if engine == "sqlite":
            res = _execute_sqlite(conn, sql, args.get("params"), limit, timeout)
        else:
            res = _execute_external(engine, conn, sql, args.get("params"), limit, timeout)
        res["action"] = "sql"
        return res
    raise ExtraToolError(
        f"неизвестное действие dev: {action} (detect, build, test, lint, run, sql, db_tables, "
        "db_schema, save_db, remove_db, list_dbs)"
    )
