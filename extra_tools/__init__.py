#!/usr/bin/env python3
"""Дополнительные инструменты ассистента «Орнит» (функции 37–45).

* memory — долгосрочная память: факты о пользователе, предпочтения, поиск по
  памяти, истории чатов и файлам рабочей папки;
* voice — голос TTS: выбор голоса Piper, скорость, громкость, уведомления;
* transcribe — транскрибация аудио и встреч, разделение говорящих по паузам,
  протокол встречи;
* translate — перевод текста, документов и голоса;
* git — Git/GitHub/GitLab: коммиты, ветки, PR, issues, обзоры;
* dev — сборка, тесты, линтеры, SQL и подключения к базам данных;
* http — HTTP-запросы, вебхуки, API-пресеты и JSON;
* automation — правила «когда X — сделай Y», макросы, планировщик, cron,
  systemd-таймеры и автозапуск;
* backup — бэкапы, снапшоты, синхронизация папок, восстановление;
* vault — менеджер паролей и 2FA (AES-256-GCM, пароли не возвращаются).

Секреты хранятся локально: ~/.config/voice-assistant/extra.json (права 600;
путь меняется переменной VOICE_ASSISTANT_EXTRA) и зашифрованный
~/.config/voice-assistant/vault.enc (VOICE_ASSISTANT_VAULT). В ответах
инструментов секреты не выводятся.
"""
from __future__ import annotations

from system_tools import SystemToolError

from ._common import (
    ExtraToolError,
    all_secrets,
    config_path,
    find_secret_values,
    load_config,
    redact,
)
from .memory_tool import tool_memory
from .voice_tool import tool_voice
from .transcribe_tool import tool_transcribe
from .translate_tool import tool_translate
from .git_tool import tool_git
from .dev_tool import tool_dev
from .http_tool import tool_http
from .automation_tool import tool_automation
from .backup_tool import tool_backup
from .vault_tool import tool_vault

TOOL_NAMES = (
    "memory", "voice", "transcribe", "translate", "git",
    "dev", "http", "automation", "backup", "vault",
)

_EXECUTORS = {
    "memory": tool_memory,
    "voice": tool_voice,
    "transcribe": tool_transcribe,
    "translate": tool_translate,
    "git": tool_git,
    "dev": tool_dev,
    "http": tool_http,
    "automation": tool_automation,
    "backup": tool_backup,
    "vault": tool_vault,
}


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
            "memory",
            "Долгосрочная память: факты о пользователе и предпочтения (action=add/prefer — "
            "запомнить факт text, category, tags; preferences — список предпочтений; list — "
            "факты с фильтрами category, tag, query; get; update; delete; clear — очистить "
            "всю память с confirm=true) и поиск (search: query, scope=all|memory|chats|files, "
            "path — папка для поиска по файлам, limit). Факты хранятся локально в memory.json "
            "(права 600). Используй, когда пользователь просит запомнить/вспомнить или когда "
            "нужно найти информацию в прошлых чатах и рабочих файлах.",
            {
                "action": {"type": "string", "enum": ["add", "prefer", "preferences", "list", "get", "update", "delete", "clear", "search", "stats"], "description": "Действие"},
                "id": {"type": "string", "description": "id факта"},
                "text": {"type": "string", "description": "Текст факта или запрос"},
                "category": {"type": "string", "description": "Категория: пользователь, предпочтения, работа, проекты, общее и т.п."},
                "tags": {"type": "array", "items": {"type": "string"}, "description": "Теги факта"},
                "source": {"type": "string", "description": "Источник факта"},
                "query": {"type": "string", "description": "Поисковый запрос"},
                "scope": {"type": "string", "enum": ["all", "memory", "chats", "files"], "description": "Где искать"},
                "path": {"type": "string", "description": "Папка или файл для поиска по файлам"},
                "limit": {"type": "integer", "description": "Максимум результатов"},
                "confirm": {"type": "boolean", "description": "Подтверждение для clear"},
            },
            ["action"],
        ),
        f(
            "voice",
            "Голос TTS (Piper): status — текущие настройки; voices — доступные голоса; "
            "set — выбрать голос (voice — имя или имя файла .onnx), скорость (speed, 0.3–3.3, "
            "или length_scale), громкость volume (0–1), enabled (озвучка ответов), "
            "notify_voice / notify_sound (голосовые уведомления и звук); reset — сбросить; "
            "speak/say — озвучить текст (text, play, save_to, output_device); preview — "
            "проверить выбранный голос. Настройки сохраняются в settings.json и сразу "
            "подхватываются приложением.",
            {
                "action": {"type": "string", "enum": ["status", "voices", "set", "reset", "speak", "preview"], "description": "Действие"},
                "voice": {"type": "string", "description": "Имя голоса или путь к .onnx"},
                "voice_id": {"type": "string", "description": "Имя голоса"},
                "speed": {"type": "number", "description": "Скорость речи (1.0 — обычная)"},
                "length_scale": {"type": "number", "description": "Длительность (меньше — быстрее)"},
                "volume": {"type": "number", "description": "Громкость 0–1"},
                "enabled": {"type": "boolean", "description": "Включить/выключить озвучку ответов"},
                "notify_voice": {"type": "boolean", "description": "Озвучивать уведомления голосом"},
                "notify_sound": {"type": "boolean", "description": "Звуковой сигнал уведомлений"},
                "text": {"type": "string", "description": "Текст для озвучки"},
                "message": {"type": "string", "description": "Текст для озвучки"},
                "play": {"type": "boolean", "description": "Проигрывать через динамики"},
                "save_to": {"type": "string", "description": "Сохранить WAV в файл"},
                "output_device": {"type": "string", "description": "Устройство вывода (paplay)"},
            },
            ["action"],
        ),
        f(
            "transcribe",
            "Транскрибация аудио и встреч (Handy/GigaAM + ffmpeg): status; transcribe — "
            "распознать аудио/видео (path, max_chars, save_to); meeting — расшифровать запись "
            "встречи с разделением говорящих по паузам (path, title, speakers — число "
            "говорящих, diarize, min_gap, protocol=true, participants, date, save, output_dir); "
            "protocol — составить протокол встречи (итоги, решения, задачи) по тексту (text) "
            "или файлу/аудио (path), сохранить в save_to. Протоколы сохраняются в "
            "~/ornit-workspace/meetings/.",
            {
                "action": {"type": "string", "enum": ["status", "transcribe", "meeting", "protocol"], "description": "Действие"},
                "path": {"type": "string", "description": "Путь к аудио/видео/текстовому файлу"},
                "file": {"type": "string", "description": "Путь к файлу"},
                "text": {"type": "string", "description": "Текст расшифровки для протокола"},
                "title": {"type": "string", "description": "Название встречи"},
                "speakers": {"type": "integer", "description": "Ожидаемое число говорящих"},
                "diarize": {"type": "boolean", "description": "Разделять говорящих по паузам"},
                "min_gap": {"type": "number", "description": "Минимальная пауза для смены говорящего, с"},
                "protocol": {"type": "boolean", "description": "Составить протокол встречи"},
                "participants": {"type": "array", "items": {"type": "string"}, "description": "Участники"},
                "date": {"type": "string", "description": "Дата встречи"},
                "save": {"type": "boolean", "description": "Сохранить расшифровку и протокол в файлы"},
                "output_dir": {"type": "string", "description": "Папка для сохранения"},
                "max_chars": {"type": "integer", "description": "Максимум символов текста"},
                "save_to": {"type": "string", "description": "Куда сохранить результат"},
            },
            ["action"],
        ),
        f(
            "translate",
            "Перевод текста, документов и голоса: status; languages — список языков; detect — "
            "определить язык (text или path); text — перевести текст (text, to — язык/код, "
            "from — исходный язык, engine=auto|llm|argos|mymemory); document — перевести "
            "документ (path, to, from, output_path — куда сохранить); audio — перевести "
            "аудио/речь (path, to, output_audio — сохранить озвучку, play). Перевод через "
            "локальную LLM, запасные варианты — Argos/MyMemory.",
            {
                "action": {"type": "string", "enum": ["status", "languages", "detect", "text", "document", "audio"], "description": "Действие"},
                "text": {"type": "string", "description": "Текст для перевода"},
                "query": {"type": "string", "description": "Текст для перевода"},
                "to": {"type": "string", "description": "Целевой язык (название или код: ru, en, de...)"},
                "from": {"type": "string", "description": "Исходный язык (необязательно)"},
                "engine": {"type": "string", "enum": ["auto", "llm", "argos", "mymemory"], "description": "Движок перевода"},
                "path": {"type": "string", "description": "Путь к документу или аудио"},
                "file": {"type": "string", "description": "Путь к документу или аудио"},
                "output_path": {"type": "string", "description": "Куда сохранить переведённый документ"},
                "output_audio": {"type": "string", "description": "Куда сохранить переведённое аудио"},
                "play": {"type": "boolean", "description": "Озвучить переведённый текст"},
            },
            ["action"],
        ),
        f(
            "git",
            "Git, GitHub и GitLab: status (репозиторий в path/repo_dir), diff (staged, stat, "
            "name_only, target, file), log (limit), branches, branch_create (name, start, switch), "
            "checkout (target, create), branch_delete, commit (message, files, stage), pull, push "
            "(remote, branch), fetch, remotes, show (rev), stash (op, message, index), tag "
            "(op=list|create|delete, name, message), blame (file, start, end), merge (ref, abort), "
            "clone (url, dest, depth); save — сохранить токен GitHub/GitLab (provider, token — "
            "хранится в extra.json 600 и не выводится; base_url для GitLab, repo), remove "
            "(provider); PR/issue — pr_list, pr_view (number), pr_create (title, head, base, body), "
            "pr_review (number, event=approve|comment|request_changes, body), pr_merge (number, "
            "method=merge|squash|rebase), issue_list, issue_create (title, body, labels), "
            "issue_view (number). При отсутствии gh/glab используется REST API с сохранённым токеном.",
            {
                "action": {"type": "string", "enum": ["status", "diff", "log", "branches", "branch_create", "checkout", "branch_delete", "commit", "pull", "push", "fetch", "remotes", "show", "stash", "tag", "blame", "merge", "clone", "save", "remove", "pr_list", "pr_view", "pr_create", "pr_review", "pr_merge", "issue_list", "issue_create", "issue_view"], "description": "Действие"},
                "path": {"type": "string", "description": "Путь к локальному репозиторию"},
                "repo_dir": {"type": "string", "description": "Путь к локальному репозиторию"},
                "provider": {"type": "string", "enum": ["github", "gitlab"], "description": "Хостинг"},
                "token": {"type": "string", "description": "Токен GitHub/GitLab (не выводится)"},
                "base_url": {"type": "string", "description": "URL GitLab API (для self-hosted)"},
                "repo": {"type": "string", "description": "Репозиторий owner/name"},
                "message": {"type": "string", "description": "Сообщение коммита/тега/stash"},
                "files": {"type": "array", "items": {"type": "string"}, "description": "Файлы для git add"},
                "stage": {"type": "boolean", "description": "Индексировать изменения перед коммитом"},
                "staged": {"type": "boolean", "description": "diff по индексу"},
                "stat": {"type": "boolean", "description": "Краткая статистика diff"},
                "name_only": {"type": "boolean", "description": "Только имена файлов"},
                "target": {"type": "string", "description": "Ветка/ссылка/ref"},
                "ref": {"type": "string", "description": "Ссылка/ветка"},
                "file": {"type": "string", "description": "Файл для diff/blame"},
                "remote": {"type": "string", "description": "Имя remote"},
                "branch": {"type": "string", "description": "Имя ветки"},
                "name": {"type": "string", "description": "Имя ветки/тега"},
                "start": {"type": "string", "description": "Стартовая ветка или строка blame"},
                "end": {"type": "integer", "description": "Конечная строка blame"},
                "switch": {"type": "boolean", "description": "Переключиться на новую ветку"},
                "create": {"type": "boolean", "description": "Создать ветку при checkout"},
                "force": {"type": "boolean", "description": "Принудительное удаление"},
                "rebase": {"type": "boolean", "description": "pull --rebase"},
                "set_upstream": {"type": "boolean", "description": "push -u"},
                "rev": {"type": "string", "description": "Ревизия для show"},
                "op": {"type": "string", "description": "Поддействие для stash/tag"},
                "index": {"type": "integer", "description": "Индекс stash"},
                "tag": {"type": "string", "description": "Имя тега"},
                "url": {"type": "string", "description": "URL репозитория для clone"},
                "dest": {"type": "string", "description": "Папка назначения для clone"},
                "depth": {"type": "integer", "description": "Глубина clone"},
                "title": {"type": "string", "description": "Заголовок PR/issue"},
                "head": {"type": "string", "description": "Ветка-источник PR"},
                "base": {"type": "string", "description": "Целевая ветка PR"},
                "body": {"type": "string", "description": "Описание/комментарий/ревью"},
                "number": {"type": "string", "description": "Номер PR/issue"},
                "state": {"type": "string", "description": "Фильтр состояния PR/issue"},
                "event": {"type": "string", "description": "Вердикт ревью: approve, comment, request_changes"},
                "method": {"type": "string", "description": "Метод слияния PR"},
                "labels": {"type": "array", "items": {"type": "string"}, "description": "Метки issue"},
                "abort": {"type": "boolean", "description": "Отменить merge"},
                "limit": {"type": "integer", "description": "Количество записей"},
                "max_chars": {"type": "integer", "description": "Максимум символов вывода"},
            },
            ["action"],
        ),
        f(
            "dev",
            "Сборка, тесты, линтеры и базы данных: detect — определить проект и подсказать "
            "команды (path/cwd); build, test, lint, format — запустить соответствующую команду "
            "(command — переопределить, extra_args, timeout); run — выполнить произвольную "
            "команду (command, cwd, timeout); save_db — сохранить подключение к БД (engine "
            "sqlite|postgres|mysql, name, path для sqlite; host, port, database, user, password — "
            "пароль хранится в extra.json 600 и не выводится), remove_db, list_dbs; db_tables, "
            "db_schema (table), sql — выполнить SQL-запрос (query, params, connection или "
            "path/engine, limit, timeout).",
            {
                "action": {"type": "string", "enum": ["detect", "build", "test", "lint", "format", "run", "sql", "db_tables", "db_schema", "save_db", "remove_db", "list_dbs"], "description": "Действие"},
                "path": {"type": "string", "description": "Папка проекта или файл SQLite"},
                "cwd": {"type": "string", "description": "Рабочая папка проекта"},
                "command": {"type": "string", "description": "Команда (переопределить или для run)"},
                "extra_args": {"type": "string", "description": "Доп. аргументы к команде"},
                "timeout": {"type": "integer", "description": "Таймаут в секундах"},
                "query": {"type": "string", "description": "SQL-запрос"},
                "params": {"type": "array", "items": {}, "description": "Параметры SQL-запроса"},
                "connection": {"type": "string", "description": "Имя сохранённого подключения или новое имя"},
                "name": {"type": "string", "description": "Имя подключения"},
                "engine": {"type": "string", "enum": ["sqlite", "postgres", "mysql"], "description": "СУБД"},
                "host": {"type": "string", "description": "Хост БД"},
                "port": {"type": "integer", "description": "Порт БД"},
                "database": {"type": "string", "description": "Имя базы данных"},
                "user": {"type": "string", "description": "Пользователь БД"},
                "password": {"type": "string", "description": "Пароль БД (не выводится)"},
                "schema": {"type": "string", "description": "Схема PostgreSQL"},
                "table": {"type": "string", "description": "Таблица для db_schema"},
                "limit": {"type": "integer", "description": "Максимум строк результата"},
            },
            ["action"],
        ),
        f(
            "http",
            "HTTP-запросы, вебхуки, API и JSON: request/get/post/put/patch/delete/head/options "
            "(url, method, params, headers, json/form/body/data, bearer или username+password, "
            "api — сохранённый пресет, timeout, follow_redirects, insecure, max_chars, save_to); "
            "api_save (name, base_url, token/api_key — хранится в extra.json 600 и не выводится, "
            "auth_type=bearer|basic, headers), api_list, api_remove; webhook — отправить POST "
            "(url, payload, event, secret — подпись HMAC X-Ornit-Signature); webhook_start — "
            "локальный приём на 127.0.0.1 (port=8790, path=/hook, secret, max_events), "
            "webhook_events (limit, event, clear), webhook_stop, webhook_status; json_get/json_set "
            "(json или file, pointer, value), json_validate, json_format, json_merge (other); "
            "status.",
            {
                "action": {"type": "string", "enum": ["request", "get", "post", "put", "patch", "delete", "head", "options", "webhook", "webhook_start", "webhook_stop", "webhook_events", "webhook_status", "api_save", "api_remove", "api_list", "json_get", "json_set", "json_validate", "json_format", "json_merge", "status"], "description": "Действие"},
                "url": {"type": "string", "description": "URL запроса/вебхука"},
                "method": {"type": "string", "description": "HTTP-метод"},
                "params": {"type": "object", "description": "Query-параметры"},
                "headers": {"type": "object", "description": "HTTP-заголовки"},
                "json": {"type": "object", "description": "JSON-тело запроса или JSON-документ для json_*"},
                "form": {"type": "object", "description": "Форма application/x-www-form-urlencoded"},
                "body": {"type": "string", "description": "Текстовое тело запроса"},
                "bearer": {"type": "string", "description": "Bearer-токен (не выводится)"},
                "token": {"type": "string", "description": "Токен API-пресета (не выводится)"},
                "username": {"type": "string", "description": "Логин Basic-авторизации"},
                "password": {"type": "string", "description": "Пароль Basic-авторизации (не выводится)"},
                "api": {"type": "string", "description": "Имя сохранённого API-пресета"},
                "name": {"type": "string", "description": "Имя API-пресета"},
                "base_url": {"type": "string", "description": "Базовый URL API-пресета"},
                "auth_type": {"type": "string", "enum": ["bearer", "basic"], "description": "Тип авторизации пресета"},
                "timeout": {"type": "integer", "description": "Таймаут в секундах"},
                "max_chars": {"type": "integer", "description": "Максимум символов ответа"},
                "follow_redirects": {"type": "boolean", "description": "Следовать редиректам"},
                "insecure": {"type": "boolean", "description": "Не проверять TLS-сертификат"},
                "save_to": {"type": "string", "description": "Сохранить ответ/JSON в файл"},
                "event": {"type": "string", "description": "Имя события вебхука"},
                "payload": {"type": "object", "description": "Данные вебхука"},
                "secret": {"type": "string", "description": "Секрет HMAC для вебхука (не выводится)"},
                "port": {"type": "integer", "description": "Порт локального приёма вебхуков"},
                "path": {"type": "string", "description": "Путь приёма вебхуков или файл JSON"},
                "max_events": {"type": "integer", "description": "Размер очереди событий"},
                "clear": {"type": "boolean", "description": "Очистить события после чтения"},
                "pointer": {"type": "string", "description": "Путь JSON, например user.name или items[0]"},
                "value": {"type": "string", "description": "Новое значение для json_set"},
                "other": {"type": "object", "description": "Второй JSON для json_merge"},
                "compact": {"type": "boolean", "description": "Компактный JSON"},
                "file": {"type": "string", "description": "Файл JSON"},
                "limit": {"type": "integer", "description": "Лимит событий"},
            },
            ["action"],
        ),
        f(
            "automation",
            "Правила и макросы «когда X — сделай Y», планировщик, cron, systemd и автозапуск: "
            "status/rules; add (name, when/trigger — cron '*/5 * * * *', daily '09:00' + days, "
            "interval '10m', once '2026-01-31 09:00', event 'backup_done', file path, manual; "
            "actions/do — список действий: command, tool (name, args), notify (title, text), "
            "speak, http, macro, backup; enabled); get, update, enable, disable, delete, run (id), "
            "emit_event (event, payload), history; macro_add (name, actions, description), "
            "macro_list, macro_get, macro_delete, run_macro (name, params); scheduler_status, "
            "start_scheduler, stop_scheduler, tick; timer_install (id, calendar — systemd user "
            "таймер), timer_remove, timer_status; cron_install (id, cron), cron_remove, "
            "cron_status; autostart_add (name, command или rule/macro), autostart_remove, "
            "autostart_list. Правила хранятся в extra.json 600, секреты в действиях не выводятся.",
            {
                "action": {"type": "string", "enum": ["status", "rules", "add", "get", "update", "enable", "disable", "delete", "run", "emit_event", "macro_add", "macro_list", "macro_get", "macro_delete", "run_macro", "scheduler_status", "start_scheduler", "stop_scheduler", "tick", "timer_install", "timer_remove", "timer_status", "cron_install", "cron_remove", "cron_status", "autostart_add", "autostart_remove", "autostart_list", "history"], "description": "Действие"},
                "id": {"type": "string", "description": "id правила"},
                "rule": {"type": "string", "description": "id или имя правила"},
                "name": {"type": "string", "description": "Имя правила/макроса/автозапуска"},
                "title": {"type": "string", "description": "Название правила/автозапуска"},
                "when": {"type": "string", "description": "Условие запуска: cron, 'daily 09:00', 'every 10m', 'event:имя', 'file:/путь', manual"},
                "trigger": {"type": "object", "description": "Триггер объектом: {type, cron|seconds|time|weekdays|at|event|path, watch}"},
                "cron": {"type": "string", "description": "Cron-выражение из 5 полей"},
                "every": {"type": "string", "description": "Интервал, например 30s, 5m, 2h"},
                "time": {"type": "string", "description": "Время ЧЧ:ММ для daily"},
                "days": {"type": "array", "items": {"type": "string"}, "description": "Дни недели для daily (пн..вс или 0..6)"},
                "at": {"type": "string", "description": "Дата-время для once"},
                "event": {"type": "string", "description": "Имя события"},
                "path": {"type": "string", "description": "Файл для наблюдения"},
                "actions": {"type": "array", "items": {}, "description": "Список действий правила/макроса"},
                "do": {"type": "string", "description": "Одно действие строкой или JSON"},
                "enabled": {"type": "boolean", "description": "Включено ли правило"},
                "macro": {"type": "string", "description": "Имя макроса"},
                "params": {"type": "object", "description": "Параметры макроса ({{имя}})"},
                "payload": {"type": "object", "description": "Данные события"},
                "description": {"type": "string", "description": "Описание макроса"},
                "calendar": {"type": "string", "description": "OnCalendar для systemd"},
                "timer": {"type": "string", "description": "Имя systemd-таймера"},
                "command": {"type": "string", "description": "Команда для автозапуска"},
                "limit": {"type": "integer", "description": "Лимит истории"},
            },
            ["action"],
        ),
        f(
            "backup",
            "Бэкапы и синхронизация папок: status; save_job (name, source, destination — "
            "локальный путь или user@host:/path для rsync, mode=backup|sync, format=tar.gz|folder, "
            "exclude, keep — ротация, delete/mirror, direction=push|pull|two_way), list_jobs, "
            "get_job, remove_job; run/backup — создать снапшот (имя задания или source+destination, "
            "dry_run, keep, format); sync — синхронизировать папки; list_snapshots (job, limit); "
            "restore (job или snapshot, target, overwrite, dry_run); verify (job или snapshot — "
            "проверка целостности и контрольных сумм); prune (job, keep); delete_snapshot. "
            "Снапшоты tar.gz с манифестом SHA-256; восстановление защищено от path traversal.",
            {
                "action": {"type": "string", "enum": ["status", "save_job", "list_jobs", "get_job", "remove_job", "run", "backup", "sync", "list_snapshots", "restore", "verify", "prune", "delete_snapshot"], "description": "Действие"},
                "name": {"type": "string", "description": "Имя задания"},
                "job": {"type": "string", "description": "Имя задания"},
                "source": {"type": "string", "description": "Источник"},
                "destination": {"type": "string", "description": "Назначение"},
                "mode": {"type": "string", "enum": ["backup", "sync"], "description": "Режим"},
                "format": {"type": "string", "enum": ["tar.gz", "folder"], "description": "Формат снапшота"},
                "exclude": {"type": "array", "items": {"type": "string"}, "description": "Шаблоны исключений"},
                "keep": {"type": "integer", "description": "Сколько снапшотов хранить"},
                "delete": {"type": "boolean", "description": "Удалять лишние файлы при sync"},
                "direction": {"type": "string", "enum": ["push", "pull", "two_way"], "description": "Направление синхронизации"},
                "dry_run": {"type": "boolean", "description": "Только показать, что будет сделано"},
                "snapshot": {"type": "string", "description": "Путь к снапшоту"},
                "target": {"type": "string", "description": "Куда восстановить"},
                "overwrite": {"type": "boolean", "description": "Перезаписать при восстановлении"},
                "limit": {"type": "integer", "description": "Лимит списка"},
            },
            ["action"],
        ),
        f(
            "vault",
            "Сейф паролей и 2FA (AES-256-GCM + PBKDF2): init — создать сейф с мастер-паролем "
            "(master_password, минимум 8 символов; не сохраняется и не выводится); unlock "
            "(master_password), lock, change_password (old_password, new_password); add — "
            "добавить запись (name/title, username, password или generate=true + length/symbols, "
            "url, notes, tags, folder, totp_secret или totp_uri для 2FA); update/save; list/search "
            "(query, tag, folder); get — показать запись (пароль замаскирован, копируется в буфер "
            "обмена; copy=false — без копирования); copy — скопировать поле (field=password|username|"
            "url|notes|totp) в буфер обмена; otp — текущий TOTP-код (copy=true — в буфер); delete; "
            "generate — сгенерировать пароль в буфер обмена (не возвращается); export — "
            "зашифрованная копия сейфа (path); import — слить зашифрованный сейф (path, "
            "import_password); audit — проверка слабых/повторяющихся паролей. Пароли и TOTP-секреты "
            "никогда не возвращаются в ответах — только в буфер обмена; мастер-пароль восстановить "
            "нельзя.",
            {
                "action": {"type": "string", "enum": ["status", "init", "unlock", "lock", "change_password", "add", "save", "update", "list", "search", "get", "copy", "otp", "delete", "generate", "export", "import", "audit"], "description": "Действие"},
                "id": {"type": "string", "description": "id записи"},
                "name": {"type": "string", "description": "Название записи"},
                "title": {"type": "string", "description": "Название записи"},
                "username": {"type": "string", "description": "Логин/email"},
                "password": {"type": "string", "description": "Пароль записи (для add/update) или пароль импортируемого сейфа"},
                "generate": {"type": "boolean", "description": "Сгенерировать пароль (копируется в буфер)"},
                "length": {"type": "integer", "description": "Длина генерируемого пароля (8–256)"},
                "symbols": {"type": "boolean", "description": "Символы в пароле"},
                "digits": {"type": "boolean", "description": "Цифры в пароле"},
                "upper": {"type": "boolean", "description": "Заглавные буквы в пароле"},
                "lower": {"type": "boolean", "description": "Строчные буквы в пароле"},
                "url": {"type": "string", "description": "Сайт"},
                "notes": {"type": "string", "description": "Заметки"},
                "tags": {"type": "array", "items": {"type": "string"}, "description": "Теги"},
                "folder": {"type": "string", "description": "Папка/группа"},
                "totp_secret": {"type": "string", "description": "Base32-секрет TOTP (не выводится)"},
                "totp_uri": {"type": "string", "description": "otpauth:// URI для 2FA"},
                "totp_issuer": {"type": "string", "description": "Издатель 2FA"},
                "totp_account": {"type": "string", "description": "Аккаунт 2FA"},
                "totp_digits": {"type": "integer", "description": "Цифр в коде (6–8)"},
                "totp_period": {"type": "integer", "description": "Период кода, с"},
                "totp_algorithm": {"type": "string", "enum": ["SHA1", "SHA256", "SHA512"], "description": "Алгоритм TOTP"},
                "clear_password": {"type": "boolean", "description": "Очистить пароль записи"},
                "clear_totp": {"type": "boolean", "description": "Удалить TOTP у записи"},
                "master_password": {"type": "string", "description": "Мастер-пароль (init/unlock; не выводится и не сохраняется)"},
                "old_password": {"type": "string", "description": "Текущий мастер-пароль (change_password)"},
                "new_password": {"type": "string", "description": "Новый мастер-пароль (change_password)"},
                "import_password": {"type": "string", "description": "Мастер-пароль импортируемого сейфа"},
                "field": {"type": "string", "enum": ["password", "username", "url", "notes", "totp"], "description": "Какое поле копировать/показать"},
                "copy": {"type": "boolean", "description": "Копировать ли значение в буфер обмена"},
                "query": {"type": "string", "description": "Поиск по записям"},
                "tag": {"type": "string", "description": "Фильтр по тегу"},
                "limit": {"type": "integer", "description": "Максимум записей"},
                "path": {"type": "string", "description": "Путь для export/import"},
                "source": {"type": "string", "description": "Файл зашифрованного сейфа для import"},
            },
            ["action"],
        ),
    ]


def action_label(name: str, args: dict) -> str:
    args = args if isinstance(args, dict) else {}
    a = str(args.get("action") or "").strip().lower()
    if name == "memory":
        labels = {
            "add": "запоминаю", "remember": "запоминаю", "save": "запоминаю",
            "learn": "запоминаю", "upsert": "запоминаю",
            "prefer": "запоминаю предпочтение", "preference": "запоминаю предпочтение",
            "preferences": "смотрю предпочтения", "prefs": "смотрю предпочтения",
            "list": "смотрю память", "all": "смотрю память", "show": "смотрю память",
            "get": "смотрю факт", "update": "обновляю факт", "edit": "обновляю факт",
            "delete": "удаляю из памяти", "remove": "удаляю из памяти",
            "forget": "удаляю из памяти", "clear": "очищаю память", "wipe": "очищаю память",
            "search": "ищу в памяти и истории", "find": "ищу в памяти и истории",
            "query": "ищу в памяти и истории", "stats": "смотрю статистику памяти",
            "status": "смотрю статистику памяти",
        }
        return labels.get(a, "работаю с памятью")
    if name == "voice":
        labels = {
            "status": "смотрю настройки голоса", "current": "смотрю настройки голоса",
            "config": "смотрю настройки голоса", "voices": "смотрю доступные голоса",
            "list": "смотрю доступные голоса", "set": "меняю настройки голоса",
            "save": "меняю настройки голоса", "choose": "выбираю голос",
            "reset": "сбрасываю настройки голоса", "speak": "озвучиваю",
            "say": "озвучиваю", "notify": "озвучиваю уведомление",
            "preview": "проверяю голос",
        }
        return labels.get(a, "работаю с голосом")
    if name == "transcribe":
        labels = {
            "status": "проверяю транскрибацию", "info": "проверяю транскрибацию",
            "transcribe": "распознаю аудио", "audio": "распознаю аудио",
            "file": "распознаю аудио", "stt": "распознаю аудио",
            "meeting": "расшифровываю встречу", "meet": "расшифровываю встречу",
            "protocol": "составляю протокол встречи", "summary": "составляю протокол встречи",
            "minutes": "составляю протокол встречи",
        }
        return labels.get(a, "работаю с аудио")
    if name == "translate":
        labels = {
            "status": "проверяю перевод", "info": "проверяю перевод",
            "languages": "смотрю языки", "detect": "определяю язык",
            "text": "перевожу текст", "translate": "перевожу текст",
            "document": "перевожу документ", "file": "перевожу документ",
            "audio": "перевожу аудио", "voice": "перевожу аудио",
        }
        return labels.get(a, "перевожу")
    if name == "git":
        labels = {
            "status": "смотрю состояние репозитория", "diff": "смотрю изменения",
            "changes": "смотрю изменения", "log": "смотрю историю коммитов",
            "commits": "смотрю историю коммитов", "branches": "смотрю ветки",
            "branch_create": "создаю ветку", "checkout": "переключаю ветку",
            "switch": "переключаю ветку", "branch_delete": "удаляю ветку",
            "commit": "делаю коммит", "pull": "получаю изменения", "push": "отправляю изменения",
            "fetch": "обновляю данные remote", "remotes": "смотрю remote",
            "show": "смотрю коммит", "stash": "работаю со stash", "tag": "работаю с тегами",
            "blame": "смотрю историю файла", "merge": "сливаю ветки", "clone": "клонирую репозиторий",
            "save": "сохраняю токен git-хостинга", "remove": "удаляю токен git-хостинга",
            "pr_list": "смотрю pull requests", "pr_view": "открываю pull request",
            "pr_create": "создаю pull request", "pr_review": "проверяю pull request",
            "pr_merge": "сливаю pull request", "issue_list": "смотрю issues",
            "issue_create": "создаю issue", "issue_view": "открываю issue",
        }
        return labels.get(a, "работаю с git")
    if name == "dev":
        labels = {
            "detect": "определяю проект", "status": "определяю проект",
            "info": "определяю проект", "build": "собираю проект", "test": "запускаю тесты",
            "lint": "проверяю линтером", "format": "форматирую код", "check": "проверяю проект",
            "run": "запускаю команду", "exec": "запускаю команду", "command": "запускаю команду",
            "sql": "выполняю SQL-запрос", "query": "выполняю SQL-запрос",
            "db_query": "выполняю SQL-запрос", "db_tables": "смотрю таблицы БД",
            "tables": "смотрю таблицы БД", "db_schema": "смотрю схему БД",
            "schema": "смотрю схему БД", "save_db": "сохраняю подключение к БД",
            "db_save": "сохраняю подключение к БД", "remove_db": "удаляю подключение к БД",
            "db_remove": "удаляю подключение к БД", "list_dbs": "смотрю подключения к БД",
            "db_list": "смотрю подключения к БД",
        }
        return labels.get(a, "работаю с проектом")
    if name == "http":
        if a in ("get", "post", "put", "patch", "delete", "head", "options", "request", "fetch", "api_call", "http"):
            return "отправляю HTTP-запрос"
        if a in ("webhook", "webhook_send", "hook_send"):
            return "отправляю вебхук"
        labels = {
            "webhook_start": "запускаю приём вебхуков", "webhook_listen": "запускаю приём вебхуков",
            "webhook_stop": "останавливаю приём вебхуков", "webhook_events": "смотрю события вебхуков",
            "webhook_status": "смотрю статус вебхуков", "status": "смотрю настройки HTTP",
            "api_save": "сохраняю API-пресет", "save": "сохраняю API-пресет",
            "api_remove": "удаляю API-пресет", "remove": "удаляю API-пресет",
            "api_list": "смотрю API-пресеты", "apis": "смотрю API-пресеты",
            "json_get": "читаю JSON", "json_set": "изменяю JSON", "json_validate": "проверяю JSON",
            "json_format": "форматирую JSON", "json_merge": "объединяю JSON",
        }
        return labels.get(a, "работаю с HTTP")
    if name == "automation":
        labels = {
            "status": "смотрю правила и планировщик", "info": "смотрю правила и планировщик",
            "rules": "смотрю правила", "list": "смотрю правила и макросы",
            "add": "добавляю правило", "create": "добавляю правило",
            "update": "обновляю правило", "save": "сохраняю правило",
            "get": "смотрю правило", "enable": "включаю правило", "disable": "выключаю правило",
            "delete": "удаляю правило", "remove": "удаляю правило", "run": "выполняю правило",
            "emit_event": "отправляю событие", "event": "отправляю событие",
            "macro_add": "сохраняю макрос", "macro_list": "смотрю макросы",
            "macro_get": "смотрю макрос", "macro_delete": "удаляю макрос",
            "run_macro": "выполняю макрос", "scheduler_status": "смотрю статус планировщика",
            "start_scheduler": "запускаю планировщик", "stop_scheduler": "останавливаю планировщик",
            "tick": "проверяю правила", "timer_install": "устанавливаю systemd-таймер",
            "timer_remove": "удаляю systemd-таймер", "timer_status": "смотрю systemd-таймеры",
            "cron_install": "устанавливаю cron-задачу", "cron_remove": "удаляю cron-задачу",
            "cron_status": "смотрю cron-задачи", "autostart_add": "добавляю автозапуск",
            "autostart_remove": "удаляю автозапуск", "autostart_list": "смотрю автозапуск",
            "history": "смотрю историю запусков",
        }
        return labels.get(a, "работаю с правилами")
    if name == "backup":
        labels = {
            "status": "смотрю бэкапы", "info": "смотрю бэкапы",
            "save_job": "сохраняю задание бэкапа", "add_job": "сохраняю задание бэкапа",
            "list_jobs": "смотрю задания бэкапов", "get_job": "смотрю задание бэкапа",
            "remove_job": "удаляю задание бэкапа", "run": "делаю бэкап",
            "backup": "делаю бэкап", "sync": "синхронизирую папки",
            "snapshot": "создаю снапшот", "list_snapshots": "смотрю снапшоты",
            "restore": "восстанавливаю из бэкапа", "verify": "проверяю бэкап",
            "prune": "чищу старые бэкапы", "delete_snapshot": "удаляю снапшот",
        }
        return labels.get(a, "работаю с бэкапами")
    if name == "vault":
        labels = {
            "status": "смотрю сейф", "info": "смотрю сейф", "init": "создаю сейф",
            "unlock": "разблокирую сейф", "lock": "блокирую сейф",
            "change_password": "меняю мастер-пароль", "add": "сохраняю в сейф",
            "save": "сохраняю в сейф", "update": "обновляю запись в сейфе",
            "list": "смотрю записи сейфа", "search": "ищу в сейфе",
            "get": "достаю запись из сейфа", "copy": "копирую из сейфа в буфер обмена",
            "otp": "генерирую 2FA-код", "delete": "удаляю запись из сейфа",
            "generate": "генерирую пароль", "export": "экспортирую зашифрованный сейф",
            "import": "импортирую зашифрованный сейф", "audit": "проверяю надёжность паролей",
        }
        return labels.get(a, "работаю с сейфом")
    return f"инструмент {name}"


def execute_tool(name: str, args: dict | None = None) -> dict:
    args = args if isinstance(args, dict) else {}
    fn = _EXECUTORS.get(name)
    if fn is None:
        return {"ok": False, "error": f"неизвестный инструмент: {name}"}
    try:
        res = fn(args)
        return res if isinstance(res, dict) else {"ok": True, "result": res}
    except SystemToolError as e:
        msg = str(e)
        try:
            secrets = list(find_secret_values(load_config())) + list(all_secrets())
            msg = redact(msg, secrets)
        except Exception:
            pass
        return {"ok": False, "error": msg}
    except Exception as e:
        msg = str(e)
        try:
            secrets = list(find_secret_values(load_config())) + list(all_secrets())
            msg = redact(msg, secrets)
        except Exception:
            pass
        return {"ok": False, "error": f"ошибка инструмента {name}: {msg}"}
