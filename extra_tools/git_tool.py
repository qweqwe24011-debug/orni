"""41. Git / GitHub / GitLab: коммиты, ветки, PR/MR, обзоры и issue.

Локальные операции — через git CLI. Для GitHub/GitLab используются gh/glab CLI,
а если их нет — REST API с токеном, сохранённым локально в
~/.config/voice-assistant/extra.json (права 600; токен не возвращается).
"""
from __future__ import annotations

import json
import os
import re
import urllib.parse

from ._common import (
    ExtraToolError, _CONFIG_LOCK, clean_list, clean_text, config_path, http_json,
    load_config, redact, redact_all, save_config, valid_url,
)
from system_tools import _as_int, _resolve_path, _run, _trim, _truthy, _which, _workspace_dir

_REF_RE = re.compile(r"^[A-Za-z0-9._/\-]+$")


def _check_ref(val, what: str = "имя ветки/тега", required: bool = True) -> str:
    s = clean_text(val, 200)
    if not s:
        if required:
            raise ExtraToolError(f"укажите {what}")
        return ""
    if s.startswith("-") or ".." in s or not _REF_RE.match(s):
        raise ExtraToolError(f"некорректное {what}: {s!r}")
    return s


def _git(args: list[str], cwd: str, timeout: int = 60):
    try:
        r = _run(
            ["git"] + list(args), cwd=cwd, timeout=timeout,
            env={"GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C", "LANG": "C"},
        )
    except Exception as e:
        raise ExtraToolError(f"не удалось запустить git: {e}")
    return r


def _out(r, limit: int = 12000) -> str:
    text = (r.stdout or "").strip()
    err = (r.stderr or "").strip()
    if r.returncode != 0:
        msg = err or text or f"код {r.returncode}"
        raise ExtraToolError(redact_all(_trim(msg, 3000)))
    if err:
        text = (text + "\n" + err).strip() if text else err
    return redact_all(_trim(text, limit))


def _repo_dir(args: dict, *, must_be_repo: bool = True) -> str:
    raw = args.get("repo_dir") or args.get("cwd") or args.get("path")
    if raw in (None, ""):
        base = _workspace_dir()
    else:
        base = _resolve_path(str(raw), default_dir=_workspace_dir())
    if os.path.isfile(base):
        base = os.path.dirname(base)
    if not os.path.isdir(base):
        raise ExtraToolError(f"папка не найдена: {base}")
    if not must_be_repo:
        return os.path.realpath(base)
    r = _git(["rev-parse", "--show-toplevel"], base, timeout=15)
    if r.returncode != 0:
        raise ExtraToolError(f"не git-репозиторий: {base}")
    return os.path.realpath((r.stdout or base).strip().splitlines()[0])


def _validate_git_url(raw: str) -> str:
    s = clean_text(raw, 1000)
    if not s:
        raise ExtraToolError("укажите URL репозитория (url)")
    if s.startswith("-"):
        raise ExtraToolError("некорректный URL")
    if re.match(r"^[\w.+-]+@[\w.-]+:.+$", s):
        return s
    if re.match(r"^(https?|ssh|git)://", s, re.I):
        return s
    raise ExtraToolError("поддерживаются https://, ssh://, git:// и git@host:path")


def _git_token_cfg(cfg: dict, provider: str) -> dict:
    g = cfg.get("git") if isinstance(cfg.get("git"), dict) else {}
    v = g.get(provider)
    return dict(v) if isinstance(v, dict) else {}


def _public_git_cfg(cfg: dict) -> dict:
    out = {}
    for p in ("github", "gitlab"):
        v = _git_token_cfg(cfg, p)
        out[p] = {
            "has_token": bool(v.get("token")),
            "base_url": v.get("base_url") or ("https://api.github.com" if p == "github" else "https://gitlab.com/api/v4"),
            "repo": v.get("repo") or "",
        }
    return out


def _remote_url(repo_dir: str) -> str:
    r = _git(["remote", "get-url", "origin"], repo_dir, timeout=15)
    if r.returncode != 0:
        return ""
    return (r.stdout or "").strip()


def _parse_repo_from_url(url: str) -> str:
    s = str(url or "").strip()
    if not s:
        return ""
    m = re.match(r"^[\w.+-]+@[\w.-]+:(.+)$", s)
    path = m.group(1) if m else ""
    if not path:
        try:
            u = urllib.parse.urlparse(s)
            path = (u.path or "").lstrip("/")
        except Exception:
            path = ""
    if path.endswith(".git"):
        path = path[:-4]
    path = path.strip("/")
    if re.match(r"^[\w.-]+(?:/[\w.-]+)+$", path):
        return path
    return ""


def _provider(args: dict, cfg: dict, repo_dir: str | None = None) -> str:
    p = str(args.get("provider") or "").strip().lower()
    if p in ("github", "gh"):
        return "github"
    if p in ("gitlab", "gl"):
        return "gitlab"
    remote = _remote_url(repo_dir) if repo_dir else ""
    low = remote.lower()
    if "gitlab" in low:
        return "gitlab"
    if "github" in low:
        return "github"
    if _git_token_cfg(cfg, "github").get("token"):
        return "github"
    if _git_token_cfg(cfg, "gitlab").get("token"):
        return "gitlab"
    return "github"


def _resolve_repo(args: dict, cfg: dict, provider: str, repo_dir: str | None) -> str:
    raw = clean_text(args.get("repo"), 300)
    if not raw and repo_dir:
        try:
            raw = _parse_repo_from_url(_remote_url(repo_dir))
        except Exception:
            raw = ""
    if not raw:
        raw = _git_token_cfg(cfg, provider).get("repo") or ""
    raw = raw.strip().strip("/")
    if raw and raw.endswith(".git"):
        raw = raw[:-4]
    if not raw:
        raise ExtraToolError(
            "не удалось определить репозиторий (укажите repo='owner/repo' или запускайте внутри git-репозитория)"
        )
    if not re.match(r"^[\w.-]+(?:/[\w.-]+)+$", raw):
        raise ExtraToolError(f"некорректное имя репозитория: {raw!r} (ожидается owner/repo)")
    return raw


def _gh_bin() -> str | None:
    return shutil_which("gh")


def shutil_which(name: str) -> str | None:
    p = _which(name)
    return p


def _glab_bin() -> str | None:
    return _which("glab")


def _api_call(provider: str, cfg: dict, repo: str, method: str, path: str,
              *, json_body=None, params: dict | None = None, timeout: int = 30):
    v = _git_token_cfg(cfg, provider)
    token = str(v.get("token") or "").strip()
    if not token:
        raise ExtraToolError(
            f"нет токена {provider}: сохраните его через git action=save provider={provider} token=... "
            f"или установите CLI {'gh' if provider == 'github' else 'glab'}"
        )
    secrets = [token]
    headers = {"Accept": "application/json", "User-Agent": "OrnitAssistant/1.0"}
    if provider == "github":
        base = str(v.get("base_url") or "https://api.github.com").rstrip("/")
        headers["Authorization"] = f"Bearer {token}"
        headers["Accept"] = "application/vnd.github+json"
        headers["X-GitHub-Api-Version"] = "2022-11-28"
        url = base + path
    else:
        base = str(v.get("base_url") or "https://gitlab.com/api/v4").rstrip("/")
        headers["PRIVATE-TOKEN"] = token
        proj = urllib.parse.quote(repo, safe="")
        url = base + path.replace("{project}", proj)
    try:
        data, resp = http_json(
            url, method=method, headers=headers, params=params, json_body=json_body,
            timeout=timeout, secrets=secrets,
        )
    except Exception as e:
        raise ExtraToolError(redact(str(e), secrets))
    status = resp.get("status") if isinstance(resp, dict) else 200
    if isinstance(status, int) and status >= 400:
        detail = ""
        if isinstance(data, dict):
            detail = str(data.get("message") or data.get("error") or data.get("errors") or "")
        if not detail:
            detail = str((resp or {}).get("text") or "")[:300]
        raise ExtraToolError(redact(f"API {provider} HTTP {status}: {detail}", secrets))
    return data


# --------------------------------------------------------------- GitHub REST
def _gh_do(args: dict, cfg: dict, repo: str, action: str) -> dict:
    repo_q = urllib.parse.quote(repo, safe="/")
    num = _as_int(args.get("number") or args.get("iid") or 0, 0, 0, 10 ** 9)
    n_limit = _as_int(args.get("limit") or 20, 20, 1, 100)
    state = clean_text(args.get("state") or "open", 30)
    if state == "opened":
        state = "open"
    if action == "pr_list":
        data = _api_call("github", cfg, repo, "GET", f"/repos/{repo_q}/pulls",
                         params={"state": state, "per_page": n_limit})
        items = []
        for p in data if isinstance(data, list) else []:
            items.append({
                "number": p.get("number"), "title": p.get("title"), "state": p.get("state"),
                "author": (p.get("user") or {}).get("login"),
                "url": p.get("html_url"), "created_at": p.get("created_at"),
                "head": (p.get("head") or {}).get("ref"),
                "base": (p.get("base") or {}).get("ref"),
                "draft": p.get("draft", False),
            })
        return {"ok": True, "action": "pr_list", "provider": "github", "repo": repo,
                "count": len(items), "pull_requests": items}
    if action == "pr_view":
        if not num:
            return _gh_do({**args, "number": 1}, cfg, repo, "pr_list")
        p = _api_call("github", cfg, repo, "GET", f"/repos/{repo_q}/pulls/{num}")
        out = {
            "ok": True, "action": "pr_view", "provider": "github", "repo": repo,
            "number": p.get("number") if isinstance(p, dict) else num,
            "title": p.get("title") if isinstance(p, dict) else "",
            "state": p.get("state") if isinstance(p, dict) else "",
            "author": ((p.get("user") or {}).get("login") if isinstance(p, dict) else ""),
            "url": p.get("html_url") if isinstance(p, dict) else "",
            "body": _trim(str(p.get("body") or ""), 4000) if isinstance(p, dict) else "",
            "head": ((p.get("head") or {}).get("ref") if isinstance(p, dict) else ""),
            "base": ((p.get("base") or {}).get("ref") if isinstance(p, dict) else ""),
            "mergeable": p.get("mergeable") if isinstance(p, dict) else None,
            "merged": p.get("merged") if isinstance(p, dict) else False,
        }
        if _truthy(args.get("comments"), True):
            try:
                cs = _api_call("github", cfg, repo, "GET", f"/repos/{repo_q}/issues/{num}/comments",
                               params={"per_page": 50})
                out["comments"] = [{
                    "author": (c.get("user") or {}).get("login"),
                    "created_at": c.get("created_at"),
                    "body": _trim(str(c.get("body") or ""), 1500),
                } for c in (cs if isinstance(cs, list) else [])]
            except ExtraToolError:
                out["comments"] = []
        return out
    if action == "pr_create":
        title = clean_text(args.get("title"), 300)
        if not title:
            raise ExtraToolError("укажите заголовок PR (title)")
        head = clean_text(args.get("head") or args.get("source_branch"), 200)
        base = clean_text(args.get("base") or args.get("target_branch") or "main", 200)
        if not head:
            raise ExtraToolError("укажите ветку с изменениями (head)")
        body = str(args.get("body") or args.get("description") or "")
        p = _api_call("github", cfg, repo, "POST", f"/repos/{repo_q}/pulls",
                      json_body={"title": title, "body": body, "head": head, "base": base})
        return {"ok": True, "action": "pr_create", "provider": "github", "repo": repo,
                "number": p.get("number") if isinstance(p, dict) else None,
                "title": p.get("title") if isinstance(p, dict) else title,
                "url": p.get("html_url") if isinstance(p, dict) else "",
                "state": p.get("state") if isinstance(p, dict) else "open"}
    if action == "pr_review":
        if not num:
            raise ExtraToolError("укажите номер PR (number)")
        ev = str(args.get("event") or args.get("verdict") or "comment").strip().lower()
        emap = {
            "approve": "APPROVE", "approved": "APPROVE", "одобрить": "APPROVE",
            "request_changes": "REQUEST_CHANGES", "request-changes": "REQUEST_CHANGES",
            "changes": "REQUEST_CHANGES", "comment": "COMMENT", "комментарий": "COMMENT",
        }
        if ev not in emap:
            raise ExtraToolError("event должен быть approve, request_changes или comment")
        body = str(args.get("body") or args.get("text") or "").strip()
        if ev == "REQUEST_CHANGES" and not body:
            raise ExtraToolError("для request_changes нужен комментарий (body)")
        payload = {"event": emap[ev]}
        if body:
            payload["body"] = body
        data = _api_call("github", cfg, repo, "POST", f"/repos/{repo_q}/pulls/{num}/reviews",
                         json_body=payload)
        return {"ok": True, "action": "pr_review", "provider": "github", "repo": repo,
                "number": num, "event": emap[ev],
                "review_id": data.get("id") if isinstance(data, dict) else None,
                "state": data.get("state") if isinstance(data, dict) else ""}
    if action == "pr_merge":
        if not num:
            raise ExtraToolError("укажите номер PR (number)")
        method = str(args.get("method") or args.get("merge_method") or "merge").strip().lower()
        if method not in ("merge", "squash", "rebase"):
            raise ExtraToolError("method должен быть merge, squash или rebase")
        payload = {"merge_method": method}
        msg = clean_text(args.get("message") or args.get("commit_message"), 500)
        if msg:
            payload["commit_title"] = msg
        data = _api_call("github", cfg, repo, "PUT", f"/repos/{repo_q}/pulls/{num}/merge",
                         json_body=payload)
        return {"ok": True, "action": "pr_merge", "provider": "github", "repo": repo,
                "number": num, "method": method,
                "merged": data.get("merged") if isinstance(data, dict) else True,
                "message": (data.get("message") if isinstance(data, dict) else "") or ""}
    if action == "issue_list":
        data = _api_call("github", cfg, repo, "GET", f"/repos/{repo_q}/issues",
                         params={"state": state, "per_page": n_limit})
        items = []
        for it in data if isinstance(data, list) else []:
            if "pull_request" in it and it.get("pull_request") is not None:
                continue
            items.append({
                "number": it.get("number"), "title": it.get("title"),
                "state": it.get("state"),
                "author": (it.get("user") or {}).get("login"),
                "labels": [l.get("name") for l in (it.get("labels") or []) if isinstance(l, dict)],
                "url": it.get("html_url"), "created_at": it.get("created_at"),
            })
        return {"ok": True, "action": "issue_list", "provider": "github", "repo": repo,
                "count": len(items), "issues": items}
    if action == "issue_create":
        title = clean_text(args.get("title"), 300)
        if not title:
            raise ExtraToolError("укажите заголовок issue (title)")
        labels = clean_list(args.get("labels"), 20)
        payload = {"title": title, "body": str(args.get("body") or args.get("description") or "")}
        if labels:
            payload["labels"] = labels
        it = _api_call("github", cfg, repo, "POST", f"/repos/{repo_q}/issues", json_body=payload)
        return {"ok": True, "action": "issue_create", "provider": "github", "repo": repo,
                "number": it.get("number") if isinstance(it, dict) else None,
                "title": title, "url": it.get("html_url") if isinstance(it, dict) else ""}
    if action == "issue_view":
        if not num:
            raise ExtraToolError("укажите номер issue (number)")
        it = _api_call("github", cfg, repo, "GET", f"/repos/{repo_q}/issues/{num}")
        return {"ok": True, "action": "issue_view", "provider": "github", "repo": repo,
                "number": it.get("number") if isinstance(it, dict) else num,
                "title": it.get("title") if isinstance(it, dict) else "",
                "state": it.get("state") if isinstance(it, dict) else "",
                "author": ((it.get("user") or {}).get("login") if isinstance(it, dict) else ""),
                "labels": [l.get("name") for l in (it.get("labels") or []) if isinstance(l, dict)] if isinstance(it, dict) else [],
                "body": _trim(str(it.get("body") or ""), 4000) if isinstance(it, dict) else "",
                "url": it.get("html_url") if isinstance(it, dict) else ""}
    raise ExtraToolError(f"неизвестное действие GitHub/GitLab: {action}")


# --------------------------------------------------------------- GitLab REST
def _gl_do(args: dict, cfg: dict, repo: str, action: str) -> dict:
    qrepo = urllib.parse.quote(repo, safe="")
    proj_path = "/projects/{project}"
    num = _as_int(args.get("number") or args.get("iid") or 0, 0, 0, 10 ** 9)
    n_limit = _as_int(args.get("limit") or 20, 20, 1, 100)
    state = clean_text(args.get("state") or "opened", 30)
    if state == "open":
        state = "opened"
    if action == "pr_list":
        data = _api_call("gitlab", cfg, repo, "GET", proj_path + "/merge_requests",
                         params={"state": state, "per_page": n_limit})
        items = []
        for m in data if isinstance(data, list) else []:
            items.append({
                "number": m.get("iid"), "title": m.get("title"), "state": m.get("state"),
                "author": (m.get("author") or {}).get("username"),
                "url": m.get("web_url"), "created_at": m.get("created_at"),
                "head": m.get("source_branch"), "base": m.get("target_branch"),
                "draft": m.get("draft", False),
            })
        return {"ok": True, "action": "pr_list", "provider": "gitlab", "repo": repo,
                "count": len(items), "pull_requests": items}
    if action == "pr_view":
        if not num:
            raise ExtraToolError("укажите номер MR (number)")
        m = _api_call("gitlab", cfg, repo, "GET", proj_path + f"/merge_requests/{num}")
        out = {
            "ok": True, "action": "pr_view", "provider": "gitlab", "repo": repo,
            "number": m.get("iid") if isinstance(m, dict) else num,
            "title": m.get("title") if isinstance(m, dict) else "",
            "state": m.get("state") if isinstance(m, dict) else "",
            "author": ((m.get("author") or {}).get("username") if isinstance(m, dict) else ""),
            "url": m.get("web_url") if isinstance(m, dict) else "",
            "body": _trim(str(m.get("description") or ""), 4000) if isinstance(m, dict) else "",
            "head": m.get("source_branch") if isinstance(m, dict) else "",
            "base": m.get("target_branch") if isinstance(m, dict) else "",
            "merged": bool(m.get("merged_at")) if isinstance(m, dict) else False,
        }
        if _truthy(args.get("comments"), True):
            try:
                ns = _api_call("gitlab", cfg, repo, "GET",
                               proj_path + f"/merge_requests/{num}/notes", params={"per_page": 50, "sort": "asc"})
                out["comments"] = [{
                    "author": (n.get("author") or {}).get("username"),
                    "created_at": n.get("created_at"),
                    "body": _trim(str(n.get("body") or ""), 1500),
                } for n in (ns if isinstance(ns, list) else []) if not n.get("system")]
            except ExtraToolError:
                out["comments"] = []
        return out
    if action == "pr_create":
        title = clean_text(args.get("title"), 300)
        if not title:
            raise ExtraToolError("укажите заголовок MR (title)")
        src = clean_text(args.get("head") or args.get("source_branch"), 200)
        dst = clean_text(args.get("base") or args.get("target_branch") or "main", 200)
        if not src:
            raise ExtraToolError("укажите исходную ветку (source_branch/head)")
        payload = {
            "title": title, "description": str(args.get("body") or args.get("description") or ""),
            "source_branch": src, "target_branch": dst,
        }
        m = _api_call("gitlab", cfg, repo, "POST", proj_path + "/merge_requests", json_body=payload)
        return {"ok": True, "action": "pr_create", "provider": "gitlab", "repo": repo,
                "number": m.get("iid") if isinstance(m, dict) else None,
                "title": m.get("title") if isinstance(m, dict) else title,
                "url": m.get("web_url") if isinstance(m, dict) else "",
                "state": m.get("state") if isinstance(m, dict) else "opened"}
    if action == "pr_review":
        if not num:
            raise ExtraToolError("укажите номер MR (number)")
        ev = str(args.get("event") or args.get("verdict") or "comment").strip().lower()
        body = str(args.get("body") or args.get("text") or "").strip()
        if ev in ("approve", "approved", "одобрить"):
            data = _api_call("gitlab", cfg, repo, "POST",
                             proj_path + f"/merge_requests/{num}/approve", json_body={})
            if body:
                _api_call("gitlab", cfg, repo, "POST",
                          proj_path + f"/merge_requests/{num}/notes",
                          json_body={"body": body})
            return {"ok": True, "action": "pr_review", "provider": "gitlab", "repo": repo,
                    "number": num, "event": "APPROVE", "approved": True}
        if ev in ("request_changes", "request-changes", "changes"):
            if not body:
                raise ExtraToolError("для request_changes нужен комментарий (body)")
            n = _api_call("gitlab", cfg, repo, "POST",
                          proj_path + f"/merge_requests/{num}/notes",
                          json_body={"body": "**Request changes:** " + body})
            return {"ok": True, "action": "pr_review", "provider": "gitlab", "repo": repo,
                    "number": num, "event": "REQUEST_CHANGES",
                    "note_id": n.get("id") if isinstance(n, dict) else None}
        if not body:
            raise ExtraToolError("укажите текст комментария (body)")
        n = _api_call("gitlab", cfg, repo, "POST",
                      proj_path + f"/merge_requests/{num}/notes", json_body={"body": body})
        return {"ok": True, "action": "pr_review", "provider": "gitlab", "repo": repo,
                "number": num, "event": "COMMENT",
                "note_id": n.get("id") if isinstance(n, dict) else None}
    if action == "pr_merge":
        if not num:
            raise ExtraToolError("укажите номер MR (number)")
        method = str(args.get("method") or "merge").strip().lower()
        payload = {}
        if method in ("squash",):
            payload["squash"] = True
        elif method in ("rebase",):
            payload["merge_when_pipeline_succeeds"] = False
        data = _api_call("gitlab", cfg, repo, "PUT",
                         proj_path + f"/merge_requests/{num}/merge", json_body=payload)
        return {"ok": True, "action": "pr_merge", "provider": "gitlab", "repo": repo,
                "number": num, "method": method,
                "merged": data.get("state") == "merged" if isinstance(data, dict) else True,
                "state": data.get("state") if isinstance(data, dict) else "merged"}
    if action == "issue_list":
        data = _api_call("gitlab", cfg, repo, "GET", proj_path + "/issues",
                         params={"state": state, "per_page": n_limit})
        items = []
        for it in data if isinstance(data, list) else []:
            items.append({
                "number": it.get("iid"), "title": it.get("title"), "state": it.get("state"),
                "author": (it.get("author") or {}).get("username"),
                "labels": it.get("labels") or [], "url": it.get("web_url"),
                "created_at": it.get("created_at"),
            })
        return {"ok": True, "action": "issue_list", "provider": "gitlab", "repo": repo,
                "count": len(items), "issues": items}
    if action == "issue_create":
        title = clean_text(args.get("title"), 300)
        if not title:
            raise ExtraToolError("укажите заголовок issue (title)")
        payload = {"title": title, "description": str(args.get("body") or args.get("description") or "")}
        labels = clean_list(args.get("labels"), 20)
        if labels:
            payload["labels"] = ",".join(labels)
        it = _api_call("gitlab", cfg, repo, "POST", proj_path + "/issues", json_body=payload)
        return {"ok": True, "action": "issue_create", "provider": "gitlab", "repo": repo,
                "number": it.get("iid") if isinstance(it, dict) else None,
                "title": title, "url": it.get("web_url") if isinstance(it, dict) else ""}
    if action == "issue_view":
        if not num:
            raise ExtraToolError("укажите номер issue (number)")
        it = _api_call("gitlab", cfg, repo, "GET", proj_path + f"/issues/{num}")
        return {"ok": True, "action": "issue_view", "provider": "gitlab", "repo": repo,
                "number": it.get("iid") if isinstance(it, dict) else num,
                "title": it.get("title") if isinstance(it, dict) else "",
                "state": it.get("state") if isinstance(it, dict) else "",
                "author": ((it.get("author") or {}).get("username") if isinstance(it, dict) else ""),
                "labels": it.get("labels") or [] if isinstance(it, dict) else [],
                "body": _trim(str(it.get("description") or ""), 4000) if isinstance(it, dict) else "",
                "url": it.get("web_url") if isinstance(it, dict) else ""}
    raise ExtraToolError(f"неизвестное действие GitHub/GitLab: {action}")


def _gh_cli(args: dict, repo: str, action: str, repo_dir: str | None) -> dict:
    gh = _which("gh")
    if not gh:
        raise ExtraToolError("gh не установлен")
    base = [gh]
    if repo:
        base += ["--repo", repo]
    num = str(args.get("number") or args.get("iid") or "").strip()
    n_limit = str(_as_int(args.get("limit") or 20, 20, 1, 100))
    state = clean_text(args.get("state") or "open", 30)
    cmd: list[str]
    if action == "pr_list":
        cmd = ["pr", "list", "--state", state, "--limit", n_limit,
               "--json", "number,title,state,author,url,createdAt,headRefName,baseRefName"]
        r = _run(base + cmd, cwd=repo_dir, timeout=60, env={"GH_PROMPT_DISABLED": "1"})
        if r.returncode != 0:
            raise ExtraToolError(redact_all((r.stderr or r.stdout).strip())[:800])
        try:
            items = json.loads(r.stdout)
        except Exception:
            items = []
        return {"ok": True, "action": "pr_list", "provider": "github", "repo": repo,
                "count": len(items), "pull_requests": items}
    if action == "pr_view":
        if not num:
            raise ExtraToolError("укажите номер PR (number)")
        cmd = ["pr", "view", num, "--json",
               "number,title,state,author,body,url,mergeable,headRefName,baseRefName,comments"]
        r = _run(base + cmd, cwd=repo_dir, timeout=60, env={"GH_PROMPT_DISABLED": "1"})
        if r.returncode != 0:
            raise ExtraToolError(redact_all((r.stderr or r.stdout).strip())[:800])
        try:
            data = json.loads(r.stdout)
        except Exception:
            data = {}
        return {"ok": True, "action": "pr_view", "provider": "github", "repo": repo,
                "number": data.get("number") or num, "title": data.get("title") or "",
                "state": data.get("state") or "", "author": (data.get("author") or {}).get("login"),
                "url": data.get("url") or "", "body": _trim(str(data.get("body") or ""), 4000),
                "head": data.get("headRefName") or "", "base": data.get("baseRefName") or "",
                "comments": data.get("comments") or []}
    if action == "pr_create":
        title = clean_text(args.get("title"), 300)
        if not title:
            raise ExtraToolError("укажите заголовок PR (title)")
        head = clean_text(args.get("head") or args.get("source_branch"), 200)
        base_branch = clean_text(args.get("base") or args.get("target_branch") or "main", 200)
        body = str(args.get("body") or args.get("description") or "")
        cmd = ["pr", "create", "--title", title, "--body", body, "--base", base_branch]
        if head:
            cmd += ["--head", head]
        r = _run(base + cmd, cwd=repo_dir, timeout=60, env={"GH_PROMPT_DISABLED": "1"})
        if r.returncode != 0:
            raise ExtraToolError(redact_all((r.stderr or r.stdout).strip())[:800])
        url = ""
        for line in (r.stdout or "").splitlines():
            if line.strip().startswith("http"):
                url = line.strip()
        return {"ok": True, "action": "pr_create", "provider": "github", "repo": repo,
                "title": title, "url": redact_all(url), "output": redact_all(_trim(r.stdout or "", 1000))}
    if action == "pr_review":
        if not num:
            raise ExtraToolError("укажите номер PR (number)")
        ev = str(args.get("event") or args.get("verdict") or "comment").strip().lower()
        flag = {"approve": "--approve", "approved": "--approve",
                "request_changes": "--request-changes", "request-changes": "--request-changes",
                "changes": "--request-changes", "comment": "--comment"}.get(ev, "--comment")
        body = str(args.get("body") or args.get("text") or "").strip()
        cmd = ["pr", "review", num, flag]
        if body:
            cmd += ["--body", body]
        r = _run(base + cmd, cwd=repo_dir, timeout=60, env={"GH_PROMPT_DISABLED": "1"})
        if r.returncode != 0:
            raise ExtraToolError(redact_all((r.stderr or r.stdout).strip())[:800])
        return {"ok": True, "action": "pr_review", "provider": "github", "repo": repo,
                "number": num, "event": flag, "output": redact_all(_trim(r.stdout or "", 1000))}
    if action == "pr_merge":
        if not num:
            raise ExtraToolError("укажите номер PR (number)")
        method = str(args.get("method") or "merge").strip().lower()
        flag = {"merge": "--merge", "squash": "--squash", "rebase": "--rebase"}.get(method, "--merge")
        cmd = ["pr", "merge", num, flag]
        r = _run(base + cmd, cwd=repo_dir, timeout=120, env={"GH_PROMPT_DISABLED": "1"})
        if r.returncode != 0:
            raise ExtraToolError(redact_all((r.stderr or r.stdout).strip())[:800])
        return {"ok": True, "action": "pr_merge", "provider": "github", "repo": repo,
                "number": num, "method": method, "output": redact_all(_trim(r.stdout or "", 1000))}
    if action == "issue_list":
        cmd = ["issue", "list", "--state", state, "--limit", n_limit,
               "--json", "number,title,state,author,labels,url,createdAt"]
        r = _run(base + cmd, cwd=repo_dir, timeout=60, env={"GH_PROMPT_DISABLED": "1"})
        if r.returncode != 0:
            raise ExtraToolError(redact_all((r.stderr or r.stdout).strip())[:800])
        try:
            items = json.loads(r.stdout)
        except Exception:
            items = []
        return {"ok": True, "action": "issue_list", "provider": "github", "repo": repo,
                "count": len(items), "issues": items}
    if action == "issue_create":
        title = clean_text(args.get("title"), 300)
        if not title:
            raise ExtraToolError("укажите заголовок issue (title)")
        cmd = ["issue", "create", "--title", title]
        body = str(args.get("body") or args.get("description") or "")
        if body:
            cmd += ["--body", body]
        labels = clean_list(args.get("labels"), 20)
        if labels:
            cmd += ["--label", ",".join(labels)]
        r = _run(base + cmd, cwd=repo_dir, timeout=60, env={"GH_PROMPT_DISABLED": "1"})
        if r.returncode != 0:
            raise ExtraToolError(redact_all((r.stderr or r.stdout).strip())[:800])
        url = ""
        for line in (r.stdout or "").splitlines():
            if line.strip().startswith("http"):
                url = line.strip()
        return {"ok": True, "action": "issue_create", "provider": "github", "repo": repo,
                "title": title, "url": redact_all(url), "output": redact_all(_trim(r.stdout or "", 1000))}
    if action == "issue_view":
        if not num:
            raise ExtraToolError("укажите номер issue (number)")
        cmd = ["issue", "view", num, "--json", "number,title,state,author,labels,body,url"]
        r = _run(base + cmd, cwd=repo_dir, timeout=60, env={"GH_PROMPT_DISABLED": "1"})
        if r.returncode != 0:
            raise ExtraToolError(redact_all((r.stderr or r.stdout).strip())[:800])
        try:
            data = json.loads(r.stdout)
        except Exception:
            data = {}
        return {"ok": True, "action": "issue_view", "provider": "github", "repo": repo,
                "number": data.get("number") or num, "title": data.get("title") or "",
                "state": data.get("state") or "", "author": (data.get("author") or {}).get("login"),
                "labels": data.get("labels") or [], "body": _trim(str(data.get("body") or ""), 4000),
                "url": data.get("url") or ""}
    raise ExtraToolError(f"неизвестное действие GitHub: {action}")


def _glab_cli(args: dict, repo: str, action: str, repo_dir: str | None) -> dict:
    glab = _which("glab")
    if not glab:
        raise ExtraToolError("glab не установлен")
    base = [glab]
    if repo:
        base += ["-R", repo]
    num = str(args.get("number") or args.get("iid") or "").strip()
    n_limit = str(_as_int(args.get("limit") or 20, 20, 1, 100))
    state = clean_text(args.get("state") or "opened", 30)
    if action == "pr_list":
        r = _run(base + ["mr", "list", "-F", "json", "--per-page", n_limit], cwd=repo_dir, timeout=60,
                 env={"GITLAB_TOKEN": ""})
        if r.returncode != 0:
            raise ExtraToolError(redact_all((r.stderr or r.stdout).strip())[:800])
        try:
            data = json.loads(r.stdout)
        except Exception:
            data = []
        items = []
        if isinstance(data, list):
            for m in data:
                if not isinstance(m, dict):
                    continue
                items.append({
                    "number": m.get("iid"), "title": m.get("title"),
                    "state": m.get("state"), "author": (m.get("author") or {}).get("username"),
                    "url": m.get("web_url"), "created_at": m.get("created_at"),
                    "head": m.get("source_branch"), "base": m.get("target_branch"),
                })
        return {"ok": True, "action": "pr_list", "provider": "gitlab", "repo": repo,
                "count": len(items), "pull_requests": items}
    if action == "pr_view":
        if not num:
            raise ExtraToolError("укажите номер MR (number)")
        r = _run(base + ["mr", "view", num, "-F", "json"], cwd=repo_dir, timeout=60)
        if r.returncode != 0:
            raise ExtraToolError(redact_all((r.stderr or r.stdout).strip())[:800])
        try:
            m = json.loads(r.stdout)
        except Exception:
            m = {}
        return {"ok": True, "action": "pr_view", "provider": "gitlab", "repo": repo,
                "number": m.get("iid") or num, "title": m.get("title") or "",
                "state": m.get("state") or "", "author": (m.get("author") or {}).get("username"),
                "url": m.get("web_url") or "", "body": _trim(str(m.get("description") or ""), 4000),
                "head": m.get("source_branch") or "", "base": m.get("target_branch") or "",
                "comments": m.get("notes") or []}
    if action == "pr_create":
        title = clean_text(args.get("title"), 300)
        if not title:
            raise ExtraToolError("укажите заголовок MR (title)")
        src = clean_text(args.get("head") or args.get("source_branch"), 200)
        dst = clean_text(args.get("base") or args.get("target_branch") or "main", 200)
        if not src:
            raise ExtraToolError("укажите исходную ветку (source_branch/head)")
        body = str(args.get("body") or args.get("description") or "")
        cmd = ["mr", "create", "--title", title, "--description", body,
               "--source-branch", src, "--target-branch", dst, "--yes"]
        r = _run(base + cmd, cwd=repo_dir, timeout=60)
        if r.returncode != 0:
            raise ExtraToolError(redact_all((r.stderr or r.stdout).strip())[:800])
        url = ""
        for line in (r.stdout or "").splitlines():
            if "http" in line:
                m = re.search(r"https?://\S+", line)
                if m:
                    url = m.group(0)
        return {"ok": True, "action": "pr_create", "provider": "gitlab", "repo": repo,
                "title": title, "url": redact_all(url), "output": redact_all(_trim(r.stdout or "", 1000))}
    if action == "pr_review":
        if not num:
            raise ExtraToolError("укажите номер MR (number)")
        ev = str(args.get("event") or args.get("verdict") or "comment").strip().lower()
        body = str(args.get("body") or args.get("text") or "").strip()
        if ev in ("approve", "approved", "одобрить"):
            r = _run(base + ["mr", "approve", num], cwd=repo_dir, timeout=60)
            if r.returncode != 0:
                raise ExtraToolError(redact_all((r.stderr or r.stdout).strip())[:800])
            if body:
                _run(base + ["mr", "note", num, "-m", body], cwd=repo_dir, timeout=60)
            return {"ok": True, "action": "pr_review", "provider": "gitlab", "repo": repo,
                    "number": num, "event": "APPROVE", "output": redact_all(_trim(r.stdout or "", 1000))}
        if not body:
            raise ExtraToolError("укажите текст комментария (body)")
        msg = ("**Request changes:** " + body) if ev in ("request_changes", "request-changes", "changes") else body
        r = _run(base + ["mr", "note", num, "-m", msg], cwd=repo_dir, timeout=60)
        if r.returncode != 0:
            raise ExtraToolError(redact_all((r.stderr or r.stdout).strip())[:800])
        return {"ok": True, "action": "pr_review", "provider": "gitlab", "repo": repo,
                "number": num, "event": "REQUEST_CHANGES" if msg.startswith("**Request") else "COMMENT",
                "output": redact_all(_trim(r.stdout or "", 1000))}
    if action == "pr_merge":
        if not num:
            raise ExtraToolError("укажите номер MR (number)")
        method = str(args.get("method") or "merge").strip().lower()
        cmd = ["mr", "merge", num, "--yes"]
        if method == "squash":
            cmd.append("--squash")
        elif method == "rebase":
            cmd.append("--rebase")
        r = _run(base + cmd, cwd=repo_dir, timeout=120)
        if r.returncode != 0:
            raise ExtraToolError(redact_all((r.stderr or r.stdout).strip())[:800])
        return {"ok": True, "action": "pr_merge", "provider": "gitlab", "repo": repo,
                "number": num, "method": method, "output": redact_all(_trim(r.stdout or "", 1000))}
    if action == "issue_list":
        r = _run(base + ["issue", "list", "-F", "json", "--per-page", n_limit], cwd=repo_dir, timeout=60)
        if r.returncode != 0:
            raise ExtraToolError(redact_all((r.stderr or r.stdout).strip())[:800])
        return {"ok": True, "action": "issue_list", "provider": "gitlab", "repo": repo,
                "output": redact_all(_trim(r.stdout or "", 4000))}
    if action == "issue_create":
        title = clean_text(args.get("title"), 300)
        if not title:
            raise ExtraToolError("укажите заголовок issue (title)")
        cmd = ["issue", "create", "--title", title]
        body = str(args.get("body") or args.get("description") or "")
        if body:
            cmd += ["--description", body]
        r = _run(base + cmd, cwd=repo_dir, timeout=60)
        if r.returncode != 0:
            raise ExtraToolError(redact_all((r.stderr or r.stdout).strip())[:800])
        return {"ok": True, "action": "issue_create", "provider": "gitlab", "repo": repo,
                "title": title, "output": redact_all(_trim(r.stdout or "", 1000))}
    if action == "issue_view":
        if not num:
            raise ExtraToolError("укажите номер issue (number)")
        r = _run(base + ["issue", "view", num], cwd=repo_dir, timeout=60)
        if r.returncode != 0:
            raise ExtraToolError(redact_all((r.stderr or r.stdout).strip())[:800])
        return {"ok": True, "action": "issue_view", "provider": "gitlab", "repo": repo,
                "number": num, "output": redact_all(_trim(r.stdout or "", 4000))}
    raise ExtraToolError(f"неизвестное действие GitLab: {action}")


def tool_git(args: dict | None = None) -> dict:
    args = args if isinstance(args, dict) else {}
    action = str(args.get("action") or "status").strip().lower()

    # ---- конфиги токенов
    if action in ("save", "token_save", "setup_token"):
        provider = str(args.get("provider") or "github").strip().lower()
        if provider in ("gh", "github"):
            provider = "github"
        elif provider in ("gl", "gitlab"):
            provider = "gitlab"
        else:
            raise ExtraToolError("provider должен быть github или gitlab")
        token = clean_text(args.get("token") or args.get("access_token"), 500)
        if token and (" " in token or "\n" in token):
            raise ExtraToolError("некорректный токен")
        base_url = ""
        if args.get("base_url") or args.get("api_url"):
            base_url = valid_url(args.get("base_url") or args.get("api_url"), "https").rstrip("/")
        repo = clean_text(args.get("repo"), 200) or ""
        with _CONFIG_LOCK:
            cfg = load_config()
            g = cfg.get("git") if isinstance(cfg.get("git"), dict) else {}
            cur = dict(g.get(provider) or {}) if isinstance(g.get(provider), dict) else {}
            if not token and not cur.get("token"):
                raise ExtraToolError("укажите токен (token)")
            if token:
                cur["token"] = token
            if base_url:
                cur["base_url"] = base_url
            if repo:
                cur["repo"] = repo
            g[provider] = cur
            cfg["git"] = g
            save_config(cfg)
        return {
            "ok": True, "action": "save", "provider": provider,
            "config": _public_git_cfg(load_config()),
            "path": config_path(),
            "message": "токен сохранён локально (не выводится)",
        }
    if action in ("remove", "token_remove"):
        provider = str(args.get("provider") or "github").strip().lower()
        provider = {"gh": "github", "github": "github", "gl": "gitlab", "gitlab": "gitlab"}.get(provider)
        if not provider:
            raise ExtraToolError("provider должен быть github или gitlab")
        with _CONFIG_LOCK:
            cfg = load_config()
            g = cfg.get("git") if isinstance(cfg.get("git"), dict) else {}
            existed = provider in g
            g.pop(provider, None)
            cfg["git"] = g
            save_config(cfg)
        return {"ok": True, "action": "remove", "provider": provider, "removed": existed,
                "config": _public_git_cfg(load_config()), "path": config_path()}

    if action == "status" and args.get("path") in (None, "") and args.get("repo_dir") in (None, ""):
        # общий статус без репозитория
        cfg = load_config()
        try:
            rd = _repo_dir({}, must_be_repo=True)
        except ExtraToolError:
            rd = ""
        out = {
            "ok": True, "action": "status",
            "git": _which("git") or "",
            "gh": _which("gh") or "",
            "glab": _which("glab") or "",
            "tokens": _public_git_cfg(cfg),
            "config_path": config_path(),
            "repo": rd,
        }
        if rd:
            r = _git(["remote", "get-url", "origin"], rd, timeout=10)
            out["origin"] = redact_all((r.stdout or "").strip()) if r.returncode == 0 else ""
            r2 = _git(["rev-parse", "--abbrev-ref", "HEAD"], rd, timeout=10)
            out["branch"] = (r2.stdout or "").strip() if r2.returncode == 0 else ""
        return out

    # ---- PR / issue действия
    pr_actions = {"pr_list", "pr_view", "pr_create", "pr_review", "pr_merge",
                  "issue_list", "issue_create", "issue_view"}
    if action in pr_actions:
        cfg = load_config()
        if args.get("provider") or args.get("repo"):
            try:
                rd = _repo_dir(args, must_be_repo=True)
            except ExtraToolError:
                rd = None
        else:
            try:
                rd = _repo_dir(args, must_be_repo=True)
            except ExtraToolError:
                rd = None
        provider = _provider(args, cfg, rd)
        repo = _resolve_repo(args, cfg, provider, rd)
        cli_ok = bool(_which("gh" if provider == "github" else "glab"))
        if cli_ok:
            try:
                if provider == "github":
                    return _gh_cli(args, repo, action, rd)
                return _glab_cli(args, repo, action, rd)
            except ExtraToolError:
                if not _git_token_cfg(cfg, provider).get("token"):
                    raise
                # если CLI не справился, пробуем API с сохранённым токеном
        if provider == "github":
            return _gh_do(args, cfg, repo, action)
        return _gl_do(args, cfg, repo, action)

    # ---- локальные git-операции
    repo_dir = _repo_dir(args)

    if action in ("status",):
        r = _git(["status", "--porcelain=v1", "-b"], repo_dir)
        text = _out(r, 8000)
        lines = text.splitlines()
        branch = ""
        files = []
        if lines and lines[0].startswith("## "):
            head = lines[0][3:]
            branch = head.split("...")[0].split(" ")[0]
            lines = lines[1:]
        for line in lines:
            if len(line) >= 4:
                files.append({"status": line[:2].strip() or "??", "path": line[3:]})
        return {
            "ok": True, "action": "status", "repo": repo_dir,
            "branch": branch, "dirty": bool(files), "files": files,
            "output": text,
        }
    if action in ("diff", "changes"):
        cmd = ["diff", "--no-color"]
        if _truthy(args.get("staged") or args.get("cached"), False):
            cmd.append("--cached")
        if _truthy(args.get("stat"), False):
            cmd.append("--stat")
        if _truthy(args.get("name_only"), False):
            cmd.append("--name-only")
        if args.get("target") or args.get("ref"):
            ref = clean_text(args.get("target") or args.get("ref"), 200)
            if ref.startswith("-"):
                raise ExtraToolError("некорректная ссылка")
            cmd.append(ref)
        if args.get("file") or args.get("path_filter"):
            f = clean_text(args.get("file") or args.get("path_filter"), 500)
            cmd += ["--", f]
        r = _git(cmd, repo_dir)
        if r.returncode not in (0, 1):
            _out(r)
        text = redact_all(_trim((r.stdout or ""), _as_int(args.get("max_chars") or 12000, 12000, 500, 40000)))
        return {"ok": True, "action": "diff", "repo": repo_dir, "output": text,
                "chars": len(text), "truncated": len(r.stdout or "") > len(text)}
    if action in ("log", "commits"):
        n = _as_int(args.get("limit") or args.get("count") or 10, 10, 1, 200)
        r = _git(["log", f"-{n}", "--date=iso", "--pretty=format:%H%x09%an%x09%ad%x09%s"], repo_dir)
        text = _out(r, 40000)
        commits = []
        for line in text.splitlines():
            parts = line.split("\t", 3)
            if len(parts) == 4:
                commits.append({
                    "hash": parts[0], "short": parts[0][:7], "author": parts[1],
                    "date": parts[2], "subject": redact_all(parts[3]),
                })
        return {"ok": True, "action": "log", "repo": repo_dir, "count": len(commits),
                "commits": commits}
    if action in ("branches", "branch_list"):
        r = _git(["branch", "-a", "-vv"], repo_dir)
        return {"ok": True, "action": "branches", "repo": repo_dir, "output": _out(r, 8000)}
    if action in ("branch_create", "branch"):
        name = _check_ref(args.get("name") or args.get("branch") or args.get("target"), "имя ветки")
        start = _check_ref(args.get("start") or args.get("from"), "стартовая ветка", required=False)
        if _truthy(args.get("switch") or args.get("checkout"), False):
            cmd = ["checkout", "-b", name] + ([start] if start else [])
        else:
            cmd = ["branch", name] + ([start] if start else [])
        r = _git(cmd, repo_dir)
        return {"ok": True, "action": "branch_create", "repo": repo_dir, "branch": name,
                "output": _out(r, 2000)}
    if action in ("checkout", "switch"):
        target = _check_ref(args.get("target") or args.get("branch") or args.get("name"), "ветка/ссылка")
        if _truthy(args.get("create"), False):
            cmd = ["checkout", "-b", target]
        else:
            cmd = ["checkout", target]
        r = _git(cmd, repo_dir)
        out = _out(r, 4000)
        rr = _git(["rev-parse", "--abbrev-ref", "HEAD"], repo_dir)
        branch = (rr.stdout or "").strip() if rr.returncode == 0 else target
        return {"ok": True, "action": "checkout", "repo": repo_dir, "branch": branch, "output": out}
    if action in ("branch_delete", "delete_branch"):
        name = _check_ref(args.get("name") or args.get("branch") or args.get("target"), "имя ветки")
        cmd = ["branch", "-D" if _truthy(args.get("force"), False) else "-d", name]
        r = _git(cmd, repo_dir)
        return {"ok": True, "action": "branch_delete", "repo": repo_dir, "branch": name,
                "output": _out(r, 2000)}
    if action in ("commit",):
        message = clean_text(args.get("message") or args.get("text") or args.get("msg"), 4000)
        if not message:
            raise ExtraToolError("укажите сообщение коммита (message)")
        files_raw = args.get("files") or args.get("paths")
        files = clean_list(files_raw, 200) if files_raw not in (None, "") else []
        if files:
            r = _git(["add", "--"] + files, repo_dir)
            _out(r)
        elif not _truthy(args.get("stage") is False, False):
            r = _git(["add", "-A"], repo_dir)
            _out(r)
        r = _git(["commit", "-m", message], repo_dir, timeout=120)
        if r.returncode != 0:
            out = (r.stdout or "") + "\n" + (r.stderr or "")
            if "nothing to commit" in out.lower() or "нечего коммитить" in out.lower():
                raise ExtraToolError("нечего коммитить: нет изменений")
            _out(r)
        out_text = _out(r, 4000)
        rh = _git(["rev-parse", "--short", "HEAD"], repo_dir)
        return {
            "ok": True, "action": "commit", "repo": repo_dir,
            "commit": (rh.stdout or "").strip() if rh.returncode == 0 else "",
            "output": out_text,
        }
    if action in ("pull",):
        remote = _check_ref(args.get("remote"), "remote", required=False)
        branch = _check_ref(args.get("branch"), "ветка", required=False)
        cmd = ["pull"]
        if _truthy(args.get("rebase"), False):
            cmd.append("--rebase")
        if remote:
            cmd.append(remote)
            if branch:
                cmd.append(branch)
        r = _git(cmd, repo_dir, timeout=240)
        return {"ok": True, "action": "pull", "repo": repo_dir, "output": _out(r, 6000)}
    if action in ("push",):
        remote = _check_ref(args.get("remote") or "origin", "remote", required=False)
        branch = _check_ref(args.get("branch"), "ветка", required=False)
        cmd = ["push"]
        if _truthy(args.get("set_upstream"), True) and branch:
            cmd.append("-u")
        if remote:
            cmd.append(remote)
            if branch:
                cmd.append(branch)
        r = _git(cmd, repo_dir, timeout=240)
        return {"ok": True, "action": "push", "repo": repo_dir, "output": _out(r, 4000)}
    if action in ("fetch",):
        r = _git(["fetch", "--all", "--prune"], repo_dir, timeout=240)
        return {"ok": True, "action": "fetch", "repo": repo_dir, "output": _out(r, 4000)}
    if action in ("remotes", "remote"):
        r = _git(["remote", "-v"], repo_dir)
        return {"ok": True, "action": "remotes", "repo": repo_dir, "output": _out(r, 4000)}
    if action in ("show",):
        rev = clean_text(args.get("rev") or args.get("ref") or "HEAD", 200)
        if rev.startswith("-"):
            raise ExtraToolError("некорректная ссылка")
        r = _git(["show", "--stat", "--patch", "--no-color", rev], repo_dir)
        return {"ok": True, "action": "show", "repo": repo_dir, "rev": rev,
                "output": _out(r, _as_int(args.get("max_chars") or 12000, 12000, 500, 40000))}
    if action in ("stash",):
        op = str(args.get("op") or args.get("subaction") or "list").strip().lower()
        msg = clean_text(args.get("message"), 300)
        if op in ("list", "show"):
            cmd = ["stash", "list"]
        elif op in ("push", "save"):
            cmd = ["stash", "push"] + (["-m", msg] if msg else [])
        elif op in ("pop", "apply", "drop"):
            cmd = ["stash", op]
            idx = args.get("index")
            if idx not in (None, ""):
                cmd.append(f"stash@{{{_as_int(idx, 0, 0, 100)}}}")
        elif op in ("clear",):
            cmd = ["stash", "clear"]
        else:
            raise ExtraToolError("op для stash: list, push, pop, apply, drop, clear")
        r = _git(cmd, repo_dir)
        return {"ok": True, "action": "stash", "repo": repo_dir, "op": op, "output": _out(r, 4000)}
    if action in ("tag",):
        op = str(args.get("op") or args.get("subaction") or "list").strip().lower()
        name = _check_ref(args.get("name") or args.get("tag"), "имя тега", required=(op != "list"))
        if op in ("list", "show"):
            r = _git(["tag", "-l"], repo_dir)
        elif op in ("create", "add"):
            msg = clean_text(args.get("message"), 500)
            cmd = ["tag", "-a", name, "-m", msg] if msg else ["tag", name]
            r = _git(cmd, repo_dir)
        elif op in ("delete", "remove"):
            r = _git(["tag", "-d", name], repo_dir)
        else:
            raise ExtraToolError("op для tag: list, create, delete")
        return {"ok": True, "action": "tag", "repo": repo_dir, "op": op, "output": _out(r, 4000)}
    if action in ("blame",):
        file_rel = clean_text(args.get("file") or args.get("path"), 500)
        if not file_rel or file_rel.startswith("-"):
            raise ExtraToolError("укажите файл (file)")
        cmd = ["blame", "--date=short"]
        if args.get("start") or args.get("end"):
            st = _as_int(args.get("start") or 1, 1, 1, 10 ** 7)
            en = _as_int(args.get("end") or st, st, 1, 10 ** 7)
            cmd += ["-L", f"{st},{en}"]
        cmd += ["--", file_rel]
        r = _git(cmd, repo_dir)
        return {"ok": True, "action": "blame", "repo": repo_dir,
                "output": _out(r, _as_int(args.get("max_chars") or 8000, 8000, 500, 30000))}
    if action in ("merge",):
        ref = _check_ref(args.get("ref") or args.get("branch") or args.get("target"), "ветка/ссылка")
        cmd = ["merge", "--no-edit", ref]
        if _truthy(args.get("abort"), False):
            cmd = ["merge", "--abort"]
        r = _git(cmd, repo_dir, timeout=120)
        if r.returncode != 0:
            msg = ((r.stdout or "") + "\n" + (r.stderr or "")).strip()
            raise ExtraToolError(redact_all("git merge: " + _trim(msg, 2000)))
        return {"ok": True, "action": "merge", "repo": repo_dir, "ref": ref,
                "output": _out(r, 4000)}
    if action in ("clone",):
        url = _validate_git_url(args.get("url") or args.get("remote_url"))
        dest_raw = args.get("dest") or args.get("path") or ""
        if dest_raw in (None, ""):
            base = os.path.basename(url.rstrip("/"))
            if base.endswith(".git"):
                base = base[:-4]
            dest = os.path.join(_workspace_dir(), base)
        else:
            dest = _resolve_path(str(dest_raw), default_dir=_workspace_dir())
        if os.path.exists(dest) and os.listdir(dest) if os.path.isdir(dest) else os.path.exists(dest):
            raise ExtraToolError(f"папка назначения уже существует и не пуста: {dest}")
        parent = os.path.dirname(dest) or "."
        os.makedirs(parent, exist_ok=True)
        cmd = ["clone"]
        depth = _as_int(args.get("depth") or 0, 0, 0, 10000)
        if depth > 0:
            cmd += ["--depth", str(depth)]
        cmd += [url, dest]
        r = _git(cmd, parent, timeout=600)
        return {"ok": True, "action": "clone", "path": os.path.realpath(dest),
                "output": _out(r, 4000)}
    raise ExtraToolError(
        f"неизвестное действие git: {action} (status, diff, log, branches, branch_create, "
        "branch_delete, checkout, commit, pull, push, fetch, remotes, show, stash, tag, blame, "
        "merge, clone, save, remove, pr_list, pr_view, pr_create, pr_review, pr_merge, "
        "issue_list, issue_create, issue_view)"
    )
