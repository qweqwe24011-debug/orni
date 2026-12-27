#!/usr/bin/env python3
"""Инструменты коммуникаций и интернета (функции 31–36).

* mail — почта (IMAP/SMTP): аккаунты, папки, чтение, поиск, черновики, отправка, вложения;
* messenger — мессенджеры: Telegram (Bot API), Matrix (Client-Server API),
  WhatsApp (локальный CLI или Cloud API): чаты, чтение, отправка;
* phone — звонки и SMS через телефон: KDE Connect/GSConnect, ADB (+ Termux API),
  контакты, входящие/отправленные SMS, звонок, поиск телефона;
* browser — браузер (Playwright/Chromium): открыть страницу, найти текст, кликнуть,
  заполнить форму, скачать файл, ссылки, скриншот, история;
* web — веб-поиск, парсинг страниц (текст, ссылки, поля форм), конспект YouTube-видео
  по субтитрам/транскрипту, экстрактивный конспект текста;
* info — погода (Open-Meteo), новости/RSS, курсы валют (ЦБ РФ/open.er-api),
  маршруты и пробки (OSRM/TomTom), остановки транспорта (OpenStreetMap).

Пароли, токены и API-ключи хранятся только локально в ~/.config/voice-assistant/comm.json
(права 600; путь меняется переменной VOICE_ASSISTANT_COMM) и не возвращаются в ответах.
Все действия выполняются сразу, без подтверждения в приложении.
"""
from __future__ import annotations

from system_tools import SystemToolError

from ._common import (
    CommToolError,
    config_path,
    find_secret_values,
    load_config,
    redact,
)
from .mail_tool import tool_mail
from .messenger_tool import tool_messenger
from .phone_tool import tool_phone
from .browser_tool import tool_browser
from .web_page_tool import tool_web
from .info_tool import tool_info

TOOL_NAMES = ("mail", "messenger", "phone", "browser", "web", "info")

_EXECUTORS = {
    "mail": tool_mail,
    "messenger": tool_messenger,
    "phone": tool_phone,
    "browser": tool_browser,
    "web": tool_web,
    "info": tool_info,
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
            "mail",
            "Почта (IMAP/SMTP): чтение, поиск, черновики, отправка, вложения. "
            "action=save — сохранить аккаунт (name, email, password, imap_host/smtp_host или "
            "авто для gmail/yandex/mail.ru/outlook; пароль хранится локально в comm.json с правами 600 "
            "и не выводится), remove, accounts (список аккаунтов без паролей), folders (папки), "
            "list (письма в папке: folder, limit, unread, from, subject, since/before YYYY-MM-DD), "
            "search (query/from/subject/folder), read (uid/folder, mark_seen, save_attachments), "
            "send (to, cc, bcc, subject, body/html, attachments — пути к файлам, save_sent), "
            "draft (сохранить черновик), send_draft (uid черновика), mark_read, mark_unread, delete.",
            {
                "action": {"type": "string", "enum": ["save", "remove", "accounts", "folders", "list", "search", "read", "send", "draft", "send_draft", "mark_read", "mark_unread", "delete"], "description": "Действие"},
                "name": {"type": "string", "description": "Имя аккаунта (необязательно)"},
                "account": {"type": "string", "description": "Имя сохранённого аккаунта"},
                "email": {"type": "string", "description": "Адрес почты аккаунта"},
                "password": {"type": "string", "description": "Пароль приложения (не выводится в ответах)"},
                "username": {"type": "string", "description": "Логин IMAP/SMTP (по умолчанию email)"},
                "from_name": {"type": "string", "description": "Имя отправителя"},
                "imap_host": {"type": "string", "description": "Сервер IMAP"},
                "imap_port": {"type": "integer", "description": "Порт IMAP (993/143)"},
                "imap_ssl": {"type": "boolean", "description": "SSL для IMAP"},
                "smtp_host": {"type": "string", "description": "Сервер SMTP"},
                "smtp_port": {"type": "integer", "description": "Порт SMTP (465/587)"},
                "smtp_mode": {"type": "string", "enum": ["ssl", "starttls", "plain"], "description": "Шифрование SMTP"},
                "folder": {"type": "string", "description": "Папка: INBOX/Входящие, Sent, Drafts, Trash или своё имя"},
                "uid": {"type": "string", "description": "UID письма (из list/search)"},
                "limit": {"type": "integer", "description": "Сколько писем вернуть"},
                "unread": {"type": "boolean", "description": "Только непрочитанные"},
                "from": {"type": "string", "description": "Фильтр по отправителю"},
                "subject": {"type": "string", "description": "Фильтр по теме"},
                "query": {"type": "string", "description": "Поисковая фраза"},
                "since": {"type": "string", "description": "Письма с даты YYYY-MM-DD"},
                "before": {"type": "string", "description": "Письма до даты YYYY-MM-DD"},
                "to": {"type": "string", "description": "Получатели через запятую"},
                "cc": {"type": "string", "description": "Копия"},
                "bcc": {"type": "string", "description": "Скрытая копия"},
                "subject": {"type": "string", "description": "Тема письма"},
                "body": {"type": "string", "description": "Текст письма"},
                "html": {"type": "string", "description": "HTML-версия письма"},
                "attachments": {"type": "array", "items": {"type": "string"}, "description": "Пути к файлам-вложениям"},
                "mark_seen": {"type": "boolean", "description": "Пометить письмо прочитанным при чтении"},
                "save_attachments": {"type": "boolean", "description": "Сохранить вложения в ~/ornit-workspace/mail"},
                "save_sent": {"type": "boolean", "description": "Сохранять копию в «Отправленные» (по умолчанию да)"},
                "permanent": {"type": "boolean", "description": "Удалить без корзины"},
            },
            ["action"],
        ),
        f(
            "messenger",
            "Мессенджеры: Telegram (Bot API), Matrix (Client-Server API), WhatsApp (локальный CLI "
            "whatsapp-cli/wacli или Cloud API). action=status, save (messenger=telegram token=...; "
            "messenger=matrix homeserver=... access_token=...; messenger=whatsapp cloud_token=... "
            "phone_number_id=... — секреты хранятся в comm.json 600 и не выводятся), remove, "
            "chats (список чатов), messages/read (история чата: chat/room/to, limit), "
            "send (to/chat/room + text).",
            {
                "action": {"type": "string", "enum": ["status", "save", "remove", "chats", "messages", "send"], "description": "Действие"},
                "messenger": {"type": "string", "enum": ["telegram", "matrix", "whatsapp"], "description": "Мессенджер"},
                "token": {"type": "string", "description": "Токен Telegram-бота или Matrix access_token (не выводится)"},
                "access_token": {"type": "string", "description": "Токен Matrix"},
                "homeserver": {"type": "string", "description": "URL homeserver Matrix"},
                "user_id": {"type": "string", "description": "Matrix user_id (@user:server)"},
                "cloud_token": {"type": "string", "description": "Токен WhatsApp Cloud API (не выводится)"},
                "phone_number_id": {"type": "string", "description": "ID номера WhatsApp Cloud API"},
                "default_chat": {"type": "string", "description": "Чат Telegram по умолчанию (id или @username)"},
                "default_room": {"type": "string", "description": "Комната Matrix по умолчанию (!id:server или имя)"},
                "default_to": {"type": "string", "description": "Получатель WhatsApp по умолчанию"},
                "chat": {"type": "string", "description": "Чат/комната/получатель"},
                "room": {"type": "string", "description": "Комната Matrix"},
                "to": {"type": "string", "description": "Получатель"},
                "text": {"type": "string", "description": "Текст сообщения"},
                "limit": {"type": "integer", "description": "Количество чатов/сообщений"},
                "ack": {"type": "boolean", "description": "Telegram: сдвинуть offset, чтобы не читать те же сообщения"},
            },
            ["action"],
        ),
        f(
            "phone",
            "Звонки и SMS через телефон: KDE Connect/GSConnect (kdeconnect-cli) или ADB "
            "(+ Termux API для SMS). action=status (найденные телефоны и инструменты), "
            "save (device_id KDE Connect или serial ADB, backend=auto|kdeconnect|adb), remove, "
            "contacts (query/limit — контакты телефона через ADB), sms/sms_list (folder=inbox|sent|draft|all, "
            "query, limit, id), sms_send (to — номер или имя контакта, text; composer=true — открыть "
            "черновик SMS на телефоне), call (to, mode=call|dial), dial, ring (найти телефон — KDE Connect ping/ring).",
            {
                "action": {"type": "string", "enum": ["status", "save", "remove", "contacts", "sms_list", "sms_send", "call", "dial", "ring"], "description": "Действие"},
                "device_id": {"type": "string", "description": "ID устройства KDE Connect"},
                "serial": {"type": "string", "description": "Серийный номер ADB-устройства"},
                "backend": {"type": "string", "enum": ["auto", "kdeconnect", "termux", "adb"], "description": "Способ отправки SMS / подключения"},
                "to": {"type": "string", "description": "Номер телефона или имя контакта"},
                "text": {"type": "string", "description": "Текст SMS"},
                "query": {"type": "string", "description": "Поиск по контактам или SMS"},
                "folder": {"type": "string", "enum": ["inbox", "sent", "draft", "all"], "description": "Папка SMS"},
                "limit": {"type": "integer", "description": "Максимум записей"},
                "id": {"type": "string", "description": "ID SMS"},
                "mode": {"type": "string", "enum": ["call", "dial"], "description": "call — позвонить, dial — открыть набор номера"},
                "composer": {"type": "boolean", "description": "Открыть приложение SMS с готовым черновиком на телефоне"},
            },
            ["action"],
        ),
        f(
            "browser",
            "Браузер (Playwright + Chromium): open (url, screenshot — путь/true, links, wait_until, "
            "timeout), page (текст текущей страницы, links), find (text или selector), click "
            "(selector или text — текст ссылки/кнопки), fill (fields — список {selector|name|label|"
            "placeholder, value} или объект selector->value; submit — нажать кнопку отправки), "
            "download (selector ссылки или url, save_dir, filename — файл(ы) в ~/ornit-workspace/browser/downloads), "
            "links, screenshot (path, full_page), back, forward, reload, close, status.",
            {
                "action": {"type": "string", "enum": ["status", "open", "page", "find", "click", "fill", "download", "links", "screenshot", "back", "forward", "reload", "close"], "description": "Действие"},
                "url": {"type": "string", "description": "Адрес страницы (http/https)"},
                "selector": {"type": "string", "description": "CSS-селектор элемента/ссылки"},
                "text": {"type": "string", "description": "Текст для поиска или клика"},
                "query": {"type": "string", "description": "Что найти на странице"},
                "fields": {"type": "array", "items": {"type": "object"}, "description": "Поля формы: [{selector|name|label|placeholder, value}]"},
                "submit": {"type": "boolean", "description": "Нажать кнопку отправки формы после заполнения"},
                "save_dir": {"type": "string", "description": "Папка для скачанных файлов"},
                "filename": {"type": "string", "description": "Имя сохраняемого файла"},
                "screenshot": {"type": "boolean", "description": "Сделать скриншот после открытия"},
                "full_page": {"type": "boolean", "description": "Скриншот всей страницы"},
                "links": {"type": "boolean", "description": "Вернуть ссылки страницы"},
                "wait_until": {"type": "string", "enum": ["domcontentloaded", "load", "networkidle"], "description": "Событие ожидания загрузки"},
                "timeout": {"type": "integer", "description": "Таймаут в секундах"},
                "limit": {"type": "integer", "description": "Максимум ссылок/совпадений"},
                "path": {"type": "string", "description": "Путь для скриншота"},
            },
            ["action"],
        ),
        f(
            "web",
            "Интернет: search (query, limit — веб-поиск, использует web-search-plus-mcp и запасной HTTP-поиск), "
            "page (url — парсинг страницы: заголовок, описание, текст, ссылки, поля форм; find — поиск "
            "фрагмента по тексту, max_chars, links, save_to — сохранить текст в файл), "
            "youtube (url/id видео, lang=ru, max_chars — субтитры/транскрипт через yt-dlp или "
            "captionTracks YouTube + автоматический конспект, save_to), summarize (text — краткий конспект текста).",
            {
                "action": {"type": "string", "enum": ["search", "page", "youtube", "summarize"], "description": "Действие"},
                "query": {"type": "string", "description": "Поисковый запрос"},
                "url": {"type": "string", "description": "URL страницы или YouTube-видео"},
                "id": {"type": "string", "description": "ID YouTube-видео"},
                "lang": {"type": "string", "description": "Язык субтитров (ru, en...)"},
                "limit": {"type": "integer", "description": "Количество результатов поиска"},
                "find": {"type": "string", "description": "Найти фрагмент на странице"},
                "links": {"type": "boolean", "description": "Вернуть ссылки страницы"},
                "max_chars": {"type": "integer", "description": "Максимум символов текста/транскрипта"},
                "text": {"type": "string", "description": "Текст для конспекта"},
                "save_to": {"type": "string", "description": "Сохранить результат в файл"},
                "timeout": {"type": "integer", "description": "Таймаут в секундах"},
            },
            ["action"],
        ),
        f(
            "info",
            "Полезная информация: weather (city/days=3 — погода и прогноз, Open-Meteo), "
            "news/rss (новости из RSS/Atom: url конкретной ленты или сохранённых/стандартных, limit, "
            "query), currency (курсы валют: base=RUB, currencies=USD,EUR, amount, date YYYY-MM-DD — "
            "ЦБ РФ / open.er-api), route (origin, destination, mode=driving|walking|cycling — маршрут "
            "OSRM), traffic (origin+destination или city — пробки TomTom при сохранённом ключе, иначе "
            "оценка маршрута OSRM), stops (location/координаты, radius — остановки транспорта рядом, "
            "OpenStreetMap), status, save (default_city, feeds=[...], tomtom_key — ключи хранятся "
            "в comm.json 600 и не выводятся), remove.",
            {
                "action": {"type": "string", "enum": ["status", "save", "remove", "weather", "news", "rss", "currency", "route", "traffic", "stops"], "description": "Действие"},
                "city": {"type": "string", "description": "Город"},
                "default_city": {"type": "string", "description": "Город по умолчанию для погоды/пробок"},
                "location": {"type": "string", "description": "Место (адрес/город/координаты)"},
                "lat": {"type": "number", "description": "Широта"},
                "lon": {"type": "number", "description": "Долгота"},
                "days": {"type": "integer", "description": "Дней прогноза (1–7)"},
                "url": {"type": "string", "description": "URL RSS-ленты"},
                "feeds": {"type": "array", "items": {"type": "string"}, "description": "Список URL RSS-лент"},
                "query": {"type": "string", "description": "Поиск по новостям"},
                "limit": {"type": "integer", "description": "Максимум записей"},
                "base": {"type": "string", "description": "Базовая валюта (по умолчанию RUB)"},
                "currencies": {"type": "string", "description": "Валюты через запятую (USD,EUR,...)"},
                "amount": {"type": "number", "description": "Сумма для пересчёта"},
                "date": {"type": "string", "description": "Дата курса YYYY-MM-DD"},
                "origin": {"type": "string", "description": "Начало маршрута"},
                "destination": {"type": "string", "description": "Конец маршрута"},
                "mode": {"type": "string", "enum": ["driving", "walking", "cycling"], "description": "Вид транспорта"},
                "radius": {"type": "integer", "description": "Радиус поиска остановок, м"},
                "tomtom_key": {"type": "string", "description": "Ключ TomTom для пробок (не выводится)"},
                "what": {"type": "string", "description": "Что удалить из настроек (feeds, tomtom_key, city)"},
                "timeout": {"type": "integer", "description": "Таймаут в секундах"},
            },
            ["action"],
        ),
    ]


def action_label(name: str, args: dict) -> str:
    args = args if isinstance(args, dict) else {}
    a = str(args.get("action") or "").strip().lower()
    if name == "mail":
        labels = {
            "save": "сохраняю настройки почты", "add": "сохраняю настройки почты",
            "remove": "удаляю настройки почты", "delete_account": "удаляю настройки почты",
            "accounts": "смотрю почтовые аккаунты", "status": "смотрю почтовые аккаунты",
            "folders": "смотрю папки почты", "list": "читаю почту", "inbox": "читаю почту",
            "search": "ищу письма", "read": "открываю письмо", "send": "отправляю письмо",
            "draft": "сохраняю черновик", "save_draft": "сохраняю черновик",
            "send_draft": "отправляю черновик", "mark_read": "помечаю письмо прочитанным",
            "mark_unread": "помечаю письмо непрочитанным", "delete": "удаляю письмо",
        }
        return labels.get(a, "работаю с почтой")
    if name == "messenger":
        labels = {
            "status": "смотрю настройки мессенджеров", "save": "сохраняю настройки мессенджера",
            "remove": "удаляю настройки мессенджера", "chats": "смотрю чаты",
            "messages": "читаю сообщения", "read": "читаю сообщения", "send": "отправляю сообщение",
        }
        return labels.get(a, "работаю с мессенджером")
    if name == "phone":
        labels = {
            "status": "смотрю подключённые телефоны", "save": "сохраняю настройки телефона",
            "remove": "удаляю настройки телефона", "contacts": "смотрю контакты телефона",
            "sms_list": "читаю SMS", "sms": "читаю SMS", "sms_send": "отправляю SMS",
            "send_sms": "отправляю SMS", "call": "звоню", "dial": "открываю набор номера",
            "ring": "ищу телефон",
        }
        return labels.get(a, "управляю телефоном")
    if name == "browser":
        labels = {
            "status": "проверяю браузер", "open": "открываю страницу", "goto": "открываю страницу",
            "page": "читаю страницу", "text": "читаю страницу", "find": "ищу на странице",
            "click": "кликаю на странице", "fill": "заполняю форму", "form": "заполняю форму",
            "download": "скачиваю файл", "links": "смотрю ссылки", "screenshot": "делаю скриншот страницы",
            "back": "возвращаюсь назад", "forward": "перехожу вперёд", "reload": "обновляю страницу",
            "close": "закрываю браузер",
        }
        return labels.get(a, "работаю в браузере")
    if name == "web":
        labels = {
            "search": "ищу в интернете", "page": "читаю веб-страницу", "extract": "читаю веб-страницу",
            "fetch": "читаю веб-страницу", "open": "читаю веб-страницу",
            "youtube": "изучаю YouTube-видео", "transcript": "изучаю YouTube-видео",
            "summarize": "делаю конспект",
        }
        return labels.get(a, "работаю с интернетом")
    if name == "info":
        labels = {
            "status": "смотрю настройки информации", "save": "сохраняю настройки информации",
            "remove": "удаляю настройки информации", "weather": "смотрю погоду",
            "news": "смотрю новости", "rss": "читаю RSS-ленту", "currency": "смотрю курсы валют",
            "route": "строю маршрут", "traffic": "смотрю пробки", "stops": "ищу остановки транспорта",
        }
        return labels.get(a, "получаю информацию")
    return f"инструмент {name}"


def execute_tool(name: str, args: dict | None = None) -> dict:
    args = args if isinstance(args, dict) else {}
    fn = _EXECUTORS.get(name)
    if fn is None:
        return {"ok": False, "error": f"неизвестный инструмент коммуникаций: {name}"}
    try:
        res = fn(args)
        return res if isinstance(res, dict) else {"ok": True, "result": res}
    except SystemToolError as e:
        msg = str(e)
        try:
            msg = redact(msg, find_secret_values(load_config()))
        except Exception:
            pass
        return {"ok": False, "error": msg}
    except Exception as e:
        msg = str(e)
        try:
            msg = redact(msg, find_secret_values(load_config()))
        except Exception:
            pass
        return {"ok": False, "error": f"ошибка инструмента {name}: {msg}"}
