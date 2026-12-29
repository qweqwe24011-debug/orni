# Голосовой ассистент

«Орнит» — настольный ассистент на Rust с локальными моделями llama.cpp. Для
запуска используйте `./run.sh` или пункт меню «Орнит». Ниже также описана
предыдущая реализация на Flutter и Python.

### Возможности предыдущей реализации

Локальный голосовой чат с интерфейсом на **Flutter** (Linux desktop, строго монохромная
тёмно-серая тема): **Handy + GigaAM v3** (распознавание речи) → **Ollama** (модель
выбирается в окне «Настройки»: `ministral-3:8b`, `ornith-1.5:9b`, `mimo-v2.6:9b` и другие) →
озвучка ответов **Piper** (голос Ирина). Работает локально: Ollama на `127.0.0.1:11434`,
GigaAM v3 и Piper на CPU. Опционально — **веб-поиск** через MCP-сервер `web-search-plus-mcp`
(по умолчанию выключен; при включении поисковые запросы уходят во внешний сервис) и
**внешний OpenAI-совместимый API** (базовый URL вида `https://plusvibeapi.ru/v1` + API-ключ):
его модели доступны в том же списке выбора с префиксом `api:`.

Ассистент умеет работать с **файлами** (основная папка `~/ornit-workspace` и любые другие пути),
**запускать Python-скрипты и команды терминала**, **смотреть картинки и скриншоты**, **распознавать
текст (OCR)** с фото и сканов, **читать и создавать документы** (PDF, DOCX, XLSX, PPTX, CSV, ODT),
**работать с архивами** (zip, tar, 7z) и **системным буфером обмена** (чтение, запись, история) —
всё выполняется сразу, без подтверждений, а также **узнавать время компьютера** и **видеть, что
делает пользователь** (активное окно и открытые приложения). Дополнительно ассистент ведёт
**долгосрочную память**, настраивает **голос TTS**, **транскрибирует встречи и переводит
текст/документы/аудио**, работает с **Git/GitHub/GitLab**, **сборкой/тестами/SQL**, **HTTP/вебхуками/JSON**,
**правилами и макросами** (cron/systemd/автозапуск), **бэкапами/синхронизацией** и **сейфом паролей/2FA**.

## Запуск

```bash
./run.sh
```

### Настольная версия на Rust

```bash
./run.sh --rust
```

`rust_app/` — отдельная настольная версия на Rust (eframe, Linux, Rust 1.89+).
Локальные модели запускаются напрямую через `llama-server` (llama.cpp).
«Орнит» запускает его при первом запросе и общается через закрытый Unix-сокет.
Внешний OpenAI-совместимый API доступен отдельно.
Уже перенесены текстовый диалог с потоковым выводом, история, настройки модели,
работа со списком моделей, ручная запись через Handy/GigaAM, выбор устройств
PulseAudio/PipeWire, ключевое слово «Орнит» и озвучка готовых ответов через Piper.
Ключевое слово включается переключателем «Фоновое прослушивание» под полем
чата. Скажите «Орнит» и команду одной фразой или дождитесь сигнала и скажите
команду отдельно. После паузы приложение отправит распознанную команду и
вернётся к ожиданию ключевого слова. Переключатель или `Esc` во время ожидания
выключает фоновое прослушивание. `Ctrl+Space` запускает или останавливает
ручную запись, которая также завершается по паузе. `Ctrl+R` открывает новый
диалог. Для голосовых функций нужны
`parec`, `pactl`, `paplay`, Handy и Piper с голосом; для кириллицы рекомендуется
установить Noto Sans (`fonts-noto-core` в Debian/Ubuntu).
Для сборки интеграции с меню Linux нужен GIO (`libglib2.0-dev` и `pkg-config`
в Debian/Ubuntu).

Для локального чата нужен `llama-server` с поддержкой Unix-сокетов и GGUF выбранной
модели. «Орнит» ищет сервер по `ORNIT_LLAMA_SERVER`, затем в
`~/.local/opt/llama.cpp/llama-server` и в `PATH`. В настройках модели кнопка
«Папка моделей» открывает `$XDG_DATA_HOME/ornit/models` (по умолчанию
`~/.local/share/ornit/models`, альтернатива — `ORNIT_MODELS_DIR`). Поместите туда
`имя.gguf` и при необходимости `имя.mmproj.gguf`; имя модели в списке — имя
файла без расширения. После добавления нажмите «Обновить».

KV-кэш хранится в RAM (`--no-kv-offload`), а llama.cpp загружает слои в VRAM по
наличию свободной памяти. Контекст и пакет токенов выбираются в настройках модели.
Пакет `0` использует значение llama.cpp; меньший пакет, например `128`, помогает
уменьшить расход памяти при большом контексте.

В Rust-чате можно попросить «открой браузер», «найди отчёт PDF в Загрузках»
или «поставь громкость компьютера на 30%». Доступны запуск установленных
приложений, поиск по именам файлов в Загрузках, Документах, на Рабочем столе
и в папке Орнита, а также чтение громкости, установка 0–100% и mute/unmute
с проверкой состояния аудиосервера. Действия и их результаты отображаются
в чате. Для голосовых и текстовых команд нужна модель с вызовом инструментов;
модели без этой поддержки работают как обычный чат.

**Инструменты рабочего стола.** «Орнит» перечисляет окна COSMIC, переключается
на выбранное окно, разворачивает его и восстанавливает размер. Чтобы разместить
окно слева или справа, сначала предоставьте доступ кнопкой «Экран» на мониторе
с этим окном; используется стандартное сочетание COSMIC `Super+Shift+←/→`.
Если сочетание изменено или композитор не подтвердил раскладку, приложение
сообщит об этом.

Поиск по содержимому проверяет текстовые файлы, PDF, DOCX и ODT, возвращает
совпавшие пути и работает в стандартных папках. Для PDF нужен `pdftotext`
(`poppler-utils`), для офисных документов — `unzip`.
Распознавание текста в изображении или на выбранном экране использует локальный
Tesseract с языками `rus` и `eng`. Нагрузка читается из Linux и `nvidia-smi`;
диагностика показывает категории ошибок llama.cpp и системного журнала.

Напоминания и сценарии сохраняются в `automation.json` с правами `600`.
«Напомни через 10 минут сделать перерыв» создаёт локальное уведомление; если
приложение закрыто, просроченное напоминание появится при запуске. «Сохрани
сценарий “Работа”: открой Firefox и выставь системную громкость 30%», затем
«Запусти сценарий “Работа”» выполняет сохранённые шаги по порядку. Если шаг не
подтверждён, последующие шаги не выполняются.

**Карта инструментов.** В **Настройки → Инструменты** виден весь каталог.
Перед запросом «Орнит» подбирает группы по словам пользователя. Для составной
команды могут быть выбраны несколько групп. Если соответствия нет, доступен
полный перечень разрешённых инструментов. Модель может запросить следующую
группу через `find_tools`.

**Музыка и ТВ.** В **Настройки → Подключения → Папка музыки** можно добавить свои
аудиофайлы. По команде «Включи трек …» «Орнит» запускает mpv без браузера и
без отдельного окна. Для установки используются `mpv` из `PATH`,
`~/.local/opt/ornit-mpv/mpv` или `ORNIT_MPV`. Папка по умолчанию —
`~/.local/share/ornit/music`; другую локальную библиотеку можно указать через
`ORNIT_MUSIC_DIR`. Вход в VK ID или Яндекс ID сам по себе не даёт доступа к
музыкальным потокам этих сервисов. Chromecast «Мансарда»
поддерживает чтение состояния, громкость, выключение звука и управление
текущей трансляцией. Если сертификат телевизора изменился, подтвердите привязку
в **Настройки → Звук и голос → Привязать ТВ**.

**Аккаунты и YouTube.** В **Настройки → Подключения → Разовая настройка OAuth**
зарегистрируйте OAuth-клиент в кабинете провайдера и сохраните выданные данные
в «Орните». При следующих входах заново вводить их не нужно. Для Яндекс ID и
GitHub доступен **«Войти по коду»**: откройте указанную официальную страницу,
введите временный код и подтвердите доступ. «Орнит» завершит вход
автоматически. Для входа в браузере используется OAuth с PKCE.

| Провайдер | Регистрация | Что доступно |
| --- | --- | --- |
| Google | OAuth-клиент типа **Desktop app**, включённый YouTube Data API v3. Для тестового проекта добавьте свой аккаунт в список тестировщиков. | Поиск публичных видео; доступ YouTube только на чтение. |
| GitHub | **OAuth App**, callback `http://127.0.0.1:8766/oauth/callback`. Для входа по коду включите **Enable Device Flow**; при таком входе достаточно Client ID. | Свои публичные репозитории и открытые задачи публичного репозитория в режиме чтения. |
| Яндекс ID | Приложение для авторизации пользователей с правом `login:info`, callback `http://127.0.0.1:8766/oauth/callback`. Для входа по коду при разовой настройке нужен Client Secret приложения. | Подтверждение профиля Яндекс ID. |
| VK ID | Web-приложение с базовым доменом `localhost`, доверенным redirect URL `http://localhost` и правом `vkid.personal_info`. | Подтверждение профиля. После входа вставьте **адрес возврата** из браузера в скрытое поле VK ID в «Орните», не в чат. |

Для поиска публичных видео без входа в Google можно сохранить ключ проекта
YouTube Data API v3 в той же вкладке. «Орнит» показывает названия и ссылки,
не загружает видео или аудио. Данные для входа сохраняются в `accounts.json`
с правами `600`, модели не получают токены и секреты. Отключение аккаунта
удаляет токены, а настройка OAuth-клиента остаётся для следующего входа.
Доступ приложения на стороне сервиса управляется в настройках самого аккаунта.

**Экран и ввод.** Нажмите «Экран» в шапке «Орнита», подтвердите доступ
в системном окне и выберите один монитор. Оставьте нужное окно видимым и
попросите посмотреть, нажать, прокрутить или ввести текст. `Esc` или повторное
нажатие «Экран» завершает сессию. Захват работает через ScreenCast/RemoteDesktop
и PipeWire; требуются `gst-launch-1.0`, `pipewiresrc` и `jpegenc` (в Debian/Ubuntu
это `gstreamer1.0-tools`, `gstreamer1.0-pipewire` и `gstreamer1.0-plugins-good`).
Кадры отправляются только локальной модели llama.cpp через Unix-сокет
с поддержкой изображений и инструментов. История хранит результаты действий,
а не сами кадры. Отчёт о щелчке или вводе означает отправку события через портал;
результат в интерфейсе можно проверить новым кадром.

При первом запуске Rust-версия читает `settings.json` и `chats.json` из
`~/.config/voice-assistant/` (или путей `VOICE_ASSISTANT_SETTINGS` и
`VOICE_ASSISTANT_CHATS`) и работает со своей копией в
`$XDG_CONFIG_HOME/ornit-rust` (по умолчанию `~/.config/ornit-rust/`).
Для отдельного тестового профиля задайте `ORNIT_RUST_CONFIG`.
Настройки сохраняются локально с правами `600`, поле API-ключа замаскировано.

Другие инструменты, включая управление ТВ, веб-поиск, глобальную горячую
клавишу и внешний HTTP/SSE API, пока доступны в версии Flutter + Python.

### Предыдущая версия Flutter + Python

`./run.sh --legacy` запускает собранное Flutter-приложение
(`flutter_app/build/linux/x64/release/bundle/voice_assistant`). Flutter-клиент сам поднимает
headless-движок `engine.py` на `127.0.0.1:8765` (или `VOICE_ASSISTANT_PORT`), если тот ещё не
отвечает, и общается с ним по HTTP и SSE (`/api/events`). Если движок уже запущен, приложение
просто подключается к нему. При закрытии окна движок, запущенный приложением, останавливается
вместе с Handy и фоновыми процессами.

Переменная `OLLAMA_MODEL` в `run.sh` задаёт лишь запасную модель (`ministral-3:8b`), а активная
модель выбирается в окне **«Настройки»**: выбор сохраняется в
`~/.config/voice-assistant/settings.json` и имеет приоритет над `OLLAMA_MODEL`. Размышления
включаются автоматически для моделей с поддержкой reasoning (`mimo-v2.6:9b`,
`ornith-1.5:9b`) и не отправляются моделям без неё (`ministral-3:8b`). Отключить размышления
для всех моделей можно через `VOICE_ASSISTANT_THINK=0`.

Если Flutter-приложение ещё не собрано, `run.sh` попробует собрать его через `flutter` из `PATH`
(или из переменной `FLUTTER=/path/to/flutter`). Вручную:

```bash
cd flutter_app
flutter pub get
flutter build linux --release
```

Или «Голосовой ассистент» в меню приложений.

## Управление

- **Голосом (wake word «Орнит»)** — приложение постоянно слушает микрофон (VAD + GigaAM v3):
  - «Орнит» → звучит короткий «дзинь» (подтверждение активации), ассистент переходит в
    режим записи вопроса (подпись «Слушаю вопрос…»), задайте вопрос, и после паузы он уйдёт модели;
  - «Орнит, вопрос» одной фразой → звучит «дзинь», вопрос сразу отправляется модели.
  - Фразы без слова «Орнит» игнорируются. Пока модель думает или отвечает, wake word не слушается.
- **Правый Ctrl** — начать запись / остановить запись / остановить ответ.
  - Когда окно в фокусе — обрабатывается самим окном.
  - Глобально (в любом приложении) — через пользовательский ярлык COSMIC
    (`Control_R` → `rctrl-toggle.sh` → `POST /api/toggle?source=rctrl`), его добавляет `install.sh`.
- **Круглая кнопка** в нижней панели:
  - в покое — начать запись;
  - во время записи — остановить запись и отправить распознанный текст модели;
  - пока модель думает/отвечает — остановить генерацию (частичный ответ сохраняется в истории).
- **Настройки** (кнопка с ползунками в шапке Flutter-окна) — выбор установленной модели Ollama
  или подключённой модели внешнего API из списка (например, `mimo-v2.6:9b`, `ministral-3:8b`,
  `ornith-1.5:9b`, `api:deepseek-v4-flash-0731:free`) и установка новой модели по имени из
  библиотеки Ollama (поле «Установить модель», ссылка на каталог
  `https://ollama.com/search` открывается в браузере). Загрузка идёт в
  фоне с прогрессом; после установки модель появляется в списке. У каждой модели в списке
  показан её максимальный контекст (для Ollama — из `/api/show`, для API — из метаданных
  провайдера); установленные модели Ollama можно удалить значком корзины с подтверждением
  «Удалить? Да / Нет» (если удалена активная модель, приложение само выберет другую).
  В карточке «Размер контекста» можно задать своё значение (1024–4 000 000, быстрые пресеты
  до 4 000 000) — оно сохраняется в `settings.json` (`num_ctx`) и применяется к следующим
  запросам. Значение проверяется по максимуму активной модели: например, для модели с
  контекстом 262 144 токена большее число не сохранится, а для API-модели с поддержкой
  4 000 000 можно выставить 4 миллиона. При переключении на модель с меньшим максимумом
  контекст автоматически ограничивается. В карточке «Звук: микрофон и динамик» выбираются устройства PipeWire/PulseAudio:
  микрофон перезапускает захват `parec` сразу, динамик используется для `paplay` (озвучка Piper и
  сигнал «дзинь»); кнопка «Проверить звук» проигрывает «дзинь» на выбранный динамик.
  В карточке «Внешний API» можно
  указать базовый URL (`.../v1`) и API-ключ — приложение проверит подключение через `/models` и
  добавит модели сервиса в список выбора. Ключ хранится только в
  `~/.config/voice-assistant/settings.json` (права `600`) и никогда не возвращается в HTTP-ответах
  (только маска вида `sk-pv-…d883`). Выбор модели сохраняется в
  `~/.config/voice-assistant/settings.json`. Для новых моделей, требующих свежую Ollama, если
  установлена локальная сборка `~/.local/opt/ollama/bin/ollama`, приложение само поднимает её
  на `127.0.0.1:11435` и использует для загрузки/запуска таких моделей; остальные модели
  остаются на системной службе `127.0.0.1:11434`.
- **Мысли: вкл / выкл** (кнопка вверху) — показывать размышления модели с поддержкой reasoning
  (`mimo-v2.6:9b`, `ornith-1.5:9b`) в компактной панели над ответом. В свёрнутом виде панель
  занимает одну строку с последними мыслями; клик по строке раскрывает полный текст (до ~5 строк
  с прокруткой), после завершения ответа панель снова сворачивается, оставляя место диалогу.
  Размышления не озвучиваются и не
  попадают в текст ответа; контекст при этом расходуется чуть быстрее. Запрос `think` включается
  автоматически, если модель умеет размышлять (`VOICE_ASSISTANT_THINK=1`); для моделей без
  reasoning (например, `ministral-3:8b`) он не отправляется.
- **Веб: вкл / выкл** (кнопка вверху) — разрешить модели самой вызывать инструмент `web_search`
  через `web-search-plus-mcp`. Модель решает сама: для новостей, цен и других свежих данных она
  вызывает поиск, а для обычных вопросов, вычислений и общих знаний отвечает сразу, без поиска.
  Для типовых, хорошо известных задач (игры вроде Pong/Snake/Tetris, калькуляторы, простые
  скрипты, сайты, шаблоны) модель сначала ищет готовый код или решение в интернете; если нашла
  подходящее — сохраняет его через `web_fetch` (со страницы с блоками кода берётся самый большой
  блок; для файлов `.py`/`.js`/`.html`/`.sh` и т.п. код пишется в файл сразу), проверяет
  запуском и при необходимости адаптирует, а если не нашла — пишет с нуля. Готовый код модель
  записывает в файл и не выводит его текстом в ответе.
  Пока идёт веб-поиск, подпись показывает «Ищу в интернете…», а в панели размышлений — запрос.
  Найденные фрагменты возвращаются модели как результат инструмента; она отвечает своими словами
  (URL и списки источников в ответ не выводятся и в историю не пишутся). Без ключей используется
  публичный провайдер Keenable (`KEENABLE_ALLOW_PUBLIC=1`); если заданы ключи других провайдеров
  (`SERPER_API_KEY`, `TAVILY_API_KEY` и т.п.), `web-search-plus-mcp` использует их. Выбор
  запоминается в `~/.config/voice-assistant/settings.json`. По умолчанию выключен
  (`VOICE_ASSISTANT_WEB=0`).
- **Руки и локальный контекст** — модель `ornith-1.5:9b` сама вызывает инструменты (Ollama tools):
  - **Файлы и папки**: основная рабочая папка `~/ornit-workspace` (меняется через
    `VOICE_ASSISTANT_WORKSPACE`) доступна свободно. Инструменты: `list_files` (список, рекурсивно),
    `read_file` (чтение, по строкам/с лимитом), `write_file` (создать/перезаписать/дописать),
    `make_dir`, `move_path` (переименовать/переместить), `delete_path` (файл; папку — только с
    `recursive=true`). Примеры: «Создай в рабочей папке файл заметка.txt с текстом…», «Прочитай
    заметка.txt», «Перечисли файлы», «Переименуй…», «Удали…».
  - **Другие папки и файлы.** Доступны любые пути: относительные считаются от рабочей папки,
    абсолютные (`~/...`, `/home/...` и т.п.) можно передавать в любое место. Разрешения у
    пользователя не запрашиваются, действие выполняется сразу.
  - **Python и терминал — сразу, без подтверждения.** Инструменты:
    - `run_python` — выполнить Python-код (`code`) или `.py`-файл (`path`, с аргументами `args`,
      рабочей папкой `cwd` и таймаутом `timeout`, по умолчанию 60 с, максимум 300 с);
    - `run_command` — выполнить команду терминала через `bash -c` (неинтерактивно, без ввода
      с клавиатуры; `stdin` закрыт) в рабочей папке или в `cwd`.
    Карточки подтверждения и голосового «Да/Нет» больше нет: модель просто вызывает инструмент,
    и он выполняется. Старые ответы «подтверди запуск» без вызова инструмента не передаются
    модели из истории, а если модель всё же просит подтверждение текстом или выдумывает
    результат вместо вызова инструмента, ответ отбрасывается и запрос повторяется с требованием
    вызвать инструмент. Для новых программ модель сначала сохраняет код через `write_file`,
    а запускает файл коротким вызовом `run_python(path)`.
    Вывод (stdout+stderr) ограничивается 12 000 символов, код возврата, таймаут и признак
    обрезки возвращаются модели. Круг, `Esc`, новый вопрос или сброс останавливают процесс
    (вместе с дочерними процессами). Примеры: «Запусти калькулятор из папки Тест», «Посчитай
    в Python …», «Покажи в терминале …».
  - **Картинки, скриншоты и OCR**: `read_image` — посмотреть изображение (PNG, JPEG, WEBP, GIF, BMP,
    TIFF) и описать его или ответить на вопрос (`question`); `ocr_image` — распознать весь текст с
    фото/скана и при `save_to` сохранить его в файл; `take_screenshot` — сделать скриншот всего
    экрана (`mode=screen`), фрагмента (`mode=region` с `x`, `y`, `width`, `height`) или
    интерактивно выбрать окно/область в интерфейсе COSMIC (`mode=interactive`). Снимки сохраняются
    в `~/ornit-workspace/screenshots/` (или по указанному `path`). При `analyze=true` (и `question`)
    скриншот сразу анализируется моделью зрения. Изображения отправляются в Ollama `/api/chat`
    (`images: [base64]`); если текущая модель не поддерживает зрение или не смогла обработать
    картинку (например, не хватило VRAM), автоматически пробуются другие установленные модели с
    capability `vision` (например, `mimo-v2.6:9b`, `ministral-3:8b`). PDF без текстового слоя
    читается так: `document` подскажет, что это скан, страницу можно сконвертировать в PNG
    (`pdftoppm`) и распознать через `ocr_image`.
  - **Документы**: `document` — `read` (PDF через `pdftotext`, DOCX/XLSX/PPTX, ODT/ODS/ODP, CSV/TSV,
    TXT/MD, HTML, RTF; для PDF можно указать `pages`), `create` (из Markdown/HTML/CSV/текста в
    `txt`, `md`, `html`, `pdf`, `docx`, `odt`, `rtf`, `xlsx`, `ods`; таблицы Markdown
    преобразуются в XLSX), `convert` (например `md → pdf/docx`, `docx → pdf`, `odt → docx`,
    `csv ↔ xlsx`, `pdf → txt`), `merge` (объединить несколько PDF в один) и `split` (разбить PDF
    на отдельные страницы или извлечь указанные страницы `pages="1-3,5"`). Создание PDF/DOCX/ODF и
    конвертация выполняются через `soffice --headless` (LibreOffice) с отдельным временным
    профилем; PDF объединяются/разделяются через `pdfunite`/`pdfseparate` (poppler-utils).
  - **Архивы**: `archive` — `list` (показать содержимое), `extract` (распаковать в `output_dir`,
    по умолчанию `~/ornit-workspace/<имя архива>`), `create` (упаковать файлы/папки из `paths` в
    `output_path`; формат определяется расширением). Поддерживаются zip, tar, tar.gz, tar.bz2,
    tar.xz, 7z; чтение и распаковка rar (через `7z`). ZIP и tar пишутся/читаются стандартной
    библиотекой Python с защитой от path traversal (`../` и абсолютные пути в архиве
    отклоняются), 7z/rar — через `7z`.
  - **Буфер обмена**: `clipboard` — `get` (прочитать текущий текст), `set` (записать `text`),
    `history` (история копирований, `limit`) и `clear` (очистить историю). На Wayland используется
    `wl-copy`/`wl-paste` (wl-clipboard), история хранится в
    `~/.cache/voice-assistant/clipboard_history.json` (до 100 записей); фоновый watcher
    `wl-paste --watch` запускается при старте приложения и запоминает скопированный текст. На
    X11 есть запасной путь через `xclip`/`xsel`/Tk.
  - **Время**: `get_time` — дата, время, день недели и часовой пояс с этого компьютера; текущее время
    также подставляется в системный промпт каждого запроса.
  - **Планировщик и личные дела** — данные хранятся локально в
    `~/.config/voice-assistant/organizer.json` (права 600; путь меняется через
    `VOICE_ASSISTANT_ORGANIZER`), фоновый поток проверяет сроки каждые 0.3 с. При срабатывании
    показывается системное уведомление (`notify-send`, запасной путь — `gdbus` +
    `org.freedesktop.Notifications`), проигрывается звук (короткий «дзинь» или сигнал тревоги) и
    выполняется голосовая озвучка через Piper (даже если озвучка ответов выключена); в
    Flutter-интерфейсе уведомление показывается баннером, а по SSE приходит событие `notification`.
    Внешние уведомления можно отключить переменной `VOICE_ASSISTANT_NOTIFY=0`. Инструменты:
    - `alarm` — будильники: разовые на дату/время и повторяющиеся по дням недели
      (`repeat_days` 0=пн…6=вс, `repeat=daily/weekdays/weekends/weekly`), подпись, звук и голос;
      действия `create/list/update/snooze/dismiss/toggle/delete/clear`.
    - `timer` — таймер обратного отсчёта (`minutes`/`seconds`/`duration`) и Помодоро
      (`kind=pomodoro`, `work_minutes`, `break_minutes`, `long_break_minutes`, `rounds`):
      `start/list/pause/resume/add/cancel`; Помодоро сам переключает работу, короткий и длинный
      перерывы.
    - `stopwatch` — секундомер с кругами: `start/pause/resume/stop/lap/reset/status/delete`.
    - `reminder` — напоминания на время (`at`) или через N минут (`in_minutes`), повторяющиеся
      (`repeat=daily/weekly/monthly/yearly/weekdays`, `interval_minutes` или `repeat="every 30m"`),
      отложить (`snooze`) и выполнить (`dismiss`); `create/list/update/snooze/dismiss/delete/clear`.
    - `calendar` — локальный календарь и встречи: `create/update/move/delete`, просмотр
      `day`/`week`/`list`, напоминания о встречах заранее (`reminder_minutes`, по умолчанию за
      10 минут), поиск свободного окна `free_slots` (`duration_minutes`, `work_start`/`work_end`,
      `days`, `skip_weekends`), экспорт/импорт ICS (`export_ics`/`import_ics`). Внешние календари:
      Google Calendar (секретная `.ics`-ссылка), CalDAV (`url`, `username`, `password`) и любые
      ICS-ссылки — `calendars_add`, `calendars`, `calendars_remove`, `sync`; внешние события
      доступны только для чтения, кэшируются (TTL 5 минут) и раскрывают повторы RRULE (FREQ,
      INTERVAL, COUNT, UNTIL, BYDAY).
    - `todo` — список дел: задачи с приоритетом (`high/medium/normal/low`), дедлайном, проектом,
      заметками и повторами; `add/list/update/done/undone/snooze/delete/clear_done/clear`. При
      выполнении повторяющейся задачи создаётся следующая; список фильтруется по проекту,
      приоритету, `period=today/week/overdue`; о наступившем дедлайне приходит уведомление.
    - `notes` — заметки: `add/list/get/update/append/delete/clear`, поиск по тексту, заголовку и
      тегам (`query`); содержимое можно озвучить.
    - `shopping` — список покупок: `add` (одна или несколько позиций, количество), `list`
      (купить/куплено), `done/undone/remove/update/clear_bought/clear`.
    - `habits` — трекер привычек: `add/list/check/uncheck/history/update/delete`, цель раз в неделю,
      серия, выполнение за неделю и ежедневное напоминание (`remind_time`).
    - `goals` — трекер целей: `add/list/update/progress/complete/reopen/delete`, прогресс 0–100% или
      счётчик `target_value`/`current_value` с единицей измерения и дедлайном.
  - **Управление компьютером и медиа** (`system_tools.py`, всё выполняется сразу, без подтверждений):
    - `power` — питание: `poweroff`, `reboot`, `suspend`, `hibernate`, `lock`, `logout`,
      `cancel_shutdown`, `status`; задержка выключения/перезагрузки — `delay_minutes` (через
      `shutdown +N`). Используются `systemctl`/`logind`, запасной путь — `shutdown`/`loginctl`.
    - `media` — громкость (`volume_get/up/down/set`, `mute/unmute/mute_toggle`, `target=sink|source`,
      `step`, `value` 0–100; `wpctl` → `pactl` → `amixer`), яркость (`brightness_get/up/down/set`;
      `brightnessctl` → `light` → `xbacklight` → sysfs `/sys/class/backlight`) и медиаплеер через
      MPRIS (`player_status`, `players`, `play/pause/play_pause/next/previous/stop`, `playerctl`).
    - `apps` — приложения и окна: `list_apps` (поиск по `.desktop` из XDG и flatpak, `query`,
      `limit`), `launch` (по имени/`id`; `gtk-launch` → `gio` → прямой запуск), `kill_app`
      (по имени/`pid`, с защитой системных процессов и самого ассистента),
      `windows_list`/`window_next`/`window_activate`/`window_minimize`/`window_maximize`/
      `window_restore`/`window_close` (через `wmctrl`/`xdotool`; на COSMIC Wayland окна читаются
      помощником `active_window`, а действия с окнами ограничены).
    - `recording` — запись экрана (`start_screen`), звука системы/микрофона (`start_audio`,
      `source=system|mic|both`), диктофон (`start_voice`) и остановка/отмена (`stop` по `id`/`kind`/
      `all`, `cancel`, `status`). Форматы: WAV/MP3/OGG/M4A/FLAC и MP4/WebM; запись идёт через
      `ffmpeg` (x11grab, PulseAudio/PipeWire) в фоне, ограничивается `duration` (до 2 часов),
      файлы сохраняются в `~/ornit-workspace/recordings/`, состояние активных записей — в
      `~/.cache/voice-assistant/recordings.json`.
    - `system` — мониторинг ПК: `status` (CPU/ядра, RAM/swap, диски, батарея, температуры,
      uptime), `processes` (`query`, `sort`, `limit`), `kill_process` (по `pid`/`query`, `force`
      для SIGKILL, системные процессы защищены). Используется `psutil`, запасной путь — `/proc`.
    - `packages` — пакеты и обновления (`manager=auto|apt|flatpak`, `scope=user|system|all`):
      `search`, `list`, `install`, `remove` (`purge`, `delete_data`), `refresh`, `upgrade`
      (синоним `update`), `check_updates`, `clean` (`autoremove`). Для flatpak по умолчанию
      используется user-scope (если подключены пользовательские remotes), установка по
      человеческому имени ищет id через `flatpak search`. Привилегированные операции
      (`apt-get`, системный flatpak) выполняются через root / `sudo -n` / `pkexec` (только при
      наличии агента polkit в сеансе); без прав инструмент возвращает понятную ошибку.
    - `printer` — печать и сканирование: `printers` (принтеры, состояние, устройство, принтер по
      умолчанию), `print` (`file` из рабочей папки или любой путь, `printer`, `copies`, `sides`,
      `media`, `number_up`, `title`; `lp`/`lpr`), `jobs`, `cancel` (`job`, `printer` или все),
      `scanners` (`scanimage -L`), `scan` (`format=png|jpeg|tiff|pdf|pnm`, `resolution`, `mode`,
      `source`, `pages` для многостраничного сканирования). Сканы сохраняются в
      `~/ornit-workspace/scans/`.
  - **Сеть, устройства и умный дом** (`device_tools.py`, всё выполняется сразу, без подтверждений;
    пароли и токены хранятся только локально в `~/.config/voice-assistant/devices.json` с правами
    600 — путь меняется переменной `VOICE_ASSISTANT_DEVICES` — и никогда не возвращаются в ответах):
    - `network` — локальная сеть: `status` (интерфейсы, IPv4/MAC, скорость, шлюз, DNS, текущий
      Wi-Fi), `scan` (устройства в подсети: ARP/neighbors, ping-sweep, mDNS/Avahi, nmap/arp-scan при
      наличии, затем TCP-проверка; `subnet`, `timeout`, `limit`, `no_nmap`), `neighbors` (таблица
      ARP/соседей с именами и MAC), `ports` (`target`, `ports` — `22,80,443`, `1-1024` или
      `ssh,http,https`; `timeout`), `resolve` (`host` — IP/имя, обратное разрешение, mDNS).
    - `router` — роутеры **Keenetic** (RCI: challenge + MD5-авторизация) и **OpenWrt** (ubus
      JSON-RPC, запасной путь — SSH + `uci`): `save`, `status`, `clients` (`all`, `limit`), `wifi_list`,
      `wifi_on/wifi_off/wifi_toggle/wifi_restart`, `guest_on/guest_off` (`ssid`,
      `interface`/`guest_interface`), `reboot` (`delay` для OpenWrt), `remove`. Учётные данные —
      `type=keenetic|openwrt`, `url`/`host`, `username`, `password`, `insecure`, `transport`,
      `ssh_host/ssh_user/ssh_password/ssh_key/ssh_port`.
    - `ssh` — SSH/Telnet-подключение и выполнение команд: `hosts` (список сохранённых),
      `save` (`name`, `host` или `user@host`, `user`, `protocol=ssh|telnet`, `port`, `password` или
      `key`), `remove`, `run` (`name`/`host`, `command`, `stdin`, `timeout`), `test` (проверка
      доступности/входа). SSH — OpenSSH с временным `SSH_ASKPASS` (пароль не попадает в аргументы
      и удаляется после запуска); Telnet — встроенный клиент с обработкой IAC. Сохранённые хосты
      можно использовать и для OpenWrt.
    - `smarthome` — умный дом: `save`/`status`/`remove` для **Home Assistant** (`ha_url`,
      `ha_token`: REST API `/api/states`, `/api/services/*`), **MQTT** (`mqtt_host`, `mqtt_port`,
      `mqtt_username`, `mqtt_password`, `mqtt_tls`, `insecure`, встроенный MQTT-клиент) и
      **Zigbee2MQTT** (`zigbee_prefix`); действия `devices` (`domain`, `query`, `limit`), `get`,
      `turn_on`/`turn_off`/`toggle` (`entity_id`, `entities`), `set` (яркость `brightness` в %,
      `color_temp_k`/`color_temp`, `rgb_color`, `temperature`, `mode`, `position`, `volume`,
      `source`, `percentage`, `state`, `transition`), `service` (`domain`, `service`, `data`),
      `mqtt_publish` (`topic`, `payload`, `qos`, `retain`), `mqtt_subscribe` (`topic`, `count`,
      `timeout`), `zigbee_set` (`device`, `state`/`brightness`/…), `zigbee_get` (`device`).
    - `tv` — телевизоры и колонки: `discover` (SSDP/UPnP MediaRenderer и mDNS/Avahi Chromecast,
      AirPlay), `devices`, `save`/`remove`, `status`; DLNA/UPnP (`cast`/`play` с `url`/`uri`,
      `pause`, `stop`, `next`, `previous`, `seek`, `volume_get/set/up/down`, `mute/unmute`);
      Chromecast Cast v2 (`cast`, `play`, `pause`, `stop`, `next/previous` через очередь, `seek`,
      `volume_*`, `mute/unmute`, `status`, `key`); HDMI-CEC через `cec-client` (`cec_send`, `key`,
      `power_on/power_off`, `cec_device`); ИК-пульты через `irsend` (`ir_send`, `ir_list`,
      `remote`, `command`).
    - `bluetooth` — `status`, `devices` (`query`, `limit`), `scan` (`timeout`), `info` (`device`),
      `pair` (`connect=true`), `connect`, `disconnect`, `trust`/`untrust`, `remove`,
      `power_on`/`power_off`, `send` (`device`/`file` — OBEX через `bluetooth-sendto`/`obexftp`/
      `obexctl`), `receive` (`path` — приём файлов через `obexd`/`obexctl`), псевдонимы
      `save_alias`/`remove_alias`/`aliases` (имя ↔ MAC, чтобы говорить «наушники»). Принятые файлы
      по умолчанию сохраняются в `~/ornit-workspace/bluetooth/`.
    - `transfer` — передача файлов на телефон/ТВ/другой ПК и обратно: `backends` (какие способы
      доступны: `kdeconnect-cli`, `adb`, `smbclient`, `scp` и список устройств), `targets`,
      `save`/`remove` (`name`, `type=kdeconnect|adb|smb|scp`, `device_id`/`serial`, `host`, `share`,
      `user`/`username`, `password`, `domain`, `key`, `port`, `remote_dir`), `send` (`target`,
      `files` — файл/папка/список; KDE Connect только файлы, SMB только файлы, ADB/SCP — файлы и
      папки), `receive` (`target`, `remote`/`remote_path`, `dest`/`to`; KDE Connect не скачивает по
      команде — для него приём через «Поделиться» на телефоне, в `~/Downloads`). SMB-пароль
      передаётся `smbclient` через временный auth-файл 600 и удаляется после команды; SCP — через
      временный `SSH_ASKPASS`. Скачанные файлы по умолчанию сохраняются в `~/ornit-workspace/transfers/`
      (или в указанный `dest`/`path`).
  - **Коммуникации и интернет** (`comm_tools/`, всё выполняется сразу, без подтверждений; пароли,
    токены и API-ключи хранятся только локально в `~/.config/voice-assistant/comm.json` с правами
    600 — путь меняется переменной `VOICE_ASSISTANT_COMM` — и никогда не возвращаются в ответах):
    - `mail` — почта через **IMAP/SMTP**: `save`/`remove`/`accounts` (несколько аккаунтов; для
      gmail/yandex/mail.ru/outlook/rambler серверы подставляются автоматически, пароль приложения
      не выводится), `folders`, `list`/`search` (`folder`, `limit`, `unread`, `from`, `subject`,
      `query`, `since`/`before`), `read` (`uid`, `mark_seen`, `save_attachments` — вложения
      сохраняются в `~/ornit-workspace/mail`), `send` (`to`, `cc`, `bcc`, `subject`, `body`/`html`,
      `attachments`, копия в «Отправленные»), `draft` (черновик в папке Drafts, можно с вложениями),
      `send_draft`, `mark_read`/`mark_unread`, `delete` (в корзину или `permanent=true`).
      Поддерживаются русские алиасы папок («Входящие», «Отправленные», «Черновики», «Корзина»),
      MUTF-7 для не-ASCII папок и вложения до 25 МБ.
    - `messenger` — мессенджеры: **Telegram** (Bot API: `getMe`, `getUpdates` с сохранением offset,
      `sendMessage`), **Matrix** (Client-Server API: `whoami`, `joined_rooms`, имена комнат,
      `messages`, `send`; комната по id или имени) и **WhatsApp** (отправка через Cloud API —
      `cloud_token`, `phone_number_id`, либо локальный CLI `whatsapp-cli`/`wacli`/переменная
      `VOICE_ASSISTANT_WHATSAPP_CLI` для чатов, чтения и отправки). Действия: `status`, `save`
      (`messenger=telegram|matrix|whatsapp`, токены и адреса), `remove`, `chats`, `messages`/`read`
      (`chat`/`room`/`to`, `limit`), `send` (`to`/`chat`/`room`, `text`).
    - `phone` — звонки и SMS через телефон: **KDE Connect/GSConnect** (`kdeconnect-cli`: список
      устройств, отправка SMS `--send-sms`, `--ring`/`--ping`) и **ADB** (устройства, контакты через
      `content://com.android.contacts`, SMS через Termux API `termux-sms-list`/`termux-sms-send` или
      `content://sms`, звонок `am start` `CALL`/`DIAL`, черновик SMS в приложении телефона
      `composer=true`). Действия: `status`, `save` (`device_id` KDE Connect или `serial` ADB,
      `backend=auto|kdeconnect|termux|adb`), `remove`, `contacts` (`query`), `sms`/`sms_list`
      (`folder=inbox|sent|draft|all`, `query`, `limit`), `sms_send` (`to` — номер или имя контакта,
      `text`), `call`/`dial` (`to`), `ring` (найти телефон).
    - `browser` — управляемый браузер **Playwright + Chromium** (долгоживущая сессия, процессы не
      перезапускаются между действиями): `open` (`url`, `wait_until`, `timeout`, `links`,
      `screenshot`/`path`), `page` (текст и ссылки текущей страницы), `find` (`text` или
      `selector`), `click` (`selector` или `text`), `fill` (`fields` — по `selector`/`name`/`label`/
      `placeholder`; `submit=true` нажимает кнопку отправки), `download` (`selector` ссылки или
      `url`, `save_dir`, `filename` — по умолчанию в `~/ornit-workspace/browser/downloads`),
      `links`, `screenshot` (`path`, `full_page` — в `~/ornit-workspace/browser/screenshots`),
      `back`/`forward`/`reload`/`close`/`status`. Запрещены не-HTTP(S) схемы (`file://`, `ftp://`).
    - `web` — интернет без GUI: `search` (`query`, `limit` — через `web-search-plus-mcp`, запасной
      путь — разбор выдачи DuckDuckGo/Bing), `page` (`url` — заголовок, описание, текст без
      скриптов, ссылки, поля форм; `find`, `max_chars`, `links`, `save_to`), `youtube` (`url`/`id` —
      субтитры/транскрипт через `yt-dlp`, если установлен, иначе captionTracks страницы YouTube и
      `timedtext`; `lang=ru`, `max_chars`, автоматический экстрактивный конспект, `save_to`),
      `summarize` (`text` — краткий конспект текста).
    - `info` — полезная информация: `weather` (`city`/`lat`+`lon`, `days` 1–7 — Open-Meteo, запасной
      путь `wttr.in`), `news`/`rss` (RSS/Atom: своя `url` или сохранённые/стандартные ленты,
      `limit`, `query`), `currency` (курсы ЦБ РФ и open.er-api: `base=RUB`, `currencies=USD,EUR`,
      `amount`, `date=YYYY-MM-DD`), `route` (`origin`, `destination`, `mode=driving|walking|cycling`
      — OSRM + Nominatim, шаги и километры), `traffic` (`origin`+`destination` или `city` — TomTom
      при сохранённом `tomtom_key`, иначе оценка задержки по маршруту OSRM), `stops`
      (`location`/координаты, `radius` — остановки транспорта рядом через OpenStreetMap Overpass),
      `status`, `save` (`default_city`, `feeds`, `tomtom_key`), `remove`.
  - **Память, голос, транскрибация, перевод, разработка, автоматизация, бэкапы и сейф** (`extra_tools/`,
    всё выполняется сразу, без подтверждений; настройки хранятся локально в
    `~/.config/voice-assistant/extra.json` с правами 600 — путь меняется переменной
    `VOICE_ASSISTANT_EXTRA`, — а сейф — в зашифрованном `~/.config/voice-assistant/vault.enc`;
    пароли, токены и ключи никогда не возвращаются в ответах):
    - `memory` — долгосрочная память: `add`/`prefer` (запомнить факт или предпочтение: `text`,
      `category`, `tags`), `preferences`, `list`/`get`/`update`/`delete`/`clear` (очистка только с
      `confirm=true`), `stats` и `search` (`query`, `scope=all|memory|chats|files`, `path`, `limit`).
      Факты хранятся в `~/.config/voice-assistant/memory.json` (права 600, путь —
      `VOICE_ASSISTANT_MEMORY`) и автоматически подмешиваются в системный промпт; поиск идёт по
      смыслу/словам в памяти, истории чатов (`chats.json`) и текстовым файлам рабочей папки.
    - `voice` — голос TTS (Piper): `status`, `voices` (доступные `.onnx`-голоса), `set` (выбор голоса
      `voice`/`voice_id`, скорость `speed` или `length_scale` 0.3–3.3, громкость `volume` 0–1,
      `enabled` — озвучка ответов, `notify_voice`/`notify_sound` — голосовые и звуковые уведомления),
      `reset`, `speak`/`say` (`text`, `play`, `save_to`, `output_device`), `preview`. Настройки
      сохраняются в `settings.json` (`tts_model`/`tts_voice`, `tts_length_scale`, `tts_volume`,
      `tts_enabled`, `tts_notify_voice`, `tts_notify_sound`, `output_device`) и сразу
      подхватываются приложением: `backend.py` перезапускает конвейер Piper/paplay при смене голоса,
      скорости, громкости или частоты дискретизации. Флаги уведомлений применяются ко всем
      уведомлениям, кроме будильника, таймера и Помодоро.
    - `transcribe` — транскрибация аудио и встреч через Handy CLI (GigaAM) и `ffmpeg`: `status`,
      `transcribe` (`path`, `max_chars`, `save_to`), `meeting` (`path`, `title`, `speakers`,
      `diarize`, `min_gap`, `protocol=true`, `participants`, `date`, `save`, `output_dir`) и
      `protocol` (`text` или `path`). Разделение говорящих приблизительное — по паузам; протокол
      встречи (итоги, решения, задачи) составляет локальная LLM, при недоступности — экстрактивный
      fallback. Протоколы сохраняются в `~/ornit-workspace/meetings/`.
    - `translate` — перевод текста, документов и голоса: `status`, `languages`, `detect`, `text`
      (`text`, `to`, `from`, `engine=auto|llm|argos|mymemory`), `document` (`path`, `to`, `from`,
      `output_path`) и `audio` (`path`, `to`, `output_audio`, `play`). Основной движок — локальная
      LLM, запасные — Argos Translate и MyMemory; документы читаются/создаются через инструмент
      `document`, аудио проходит цепочку «транскрибация → перевод → озвучка».
    - `git` — Git, GitHub и GitLab: локальные операции `status`, `diff`, `log`, `branches`,
      `branch_create`, `checkout`, `branch_delete`, `commit`, `pull`, `push`, `fetch`, `remotes`,
      `show`, `stash`, `tag`, `blame`, `merge`, `clone` и работа с хостингами: `save`/`remove`
      (токен GitHub/GitLab хранится в `extra.json` 600 и не выводится; `base_url` — для
      self-hosted GitLab, `repo` — `owner/name`), `pr_list`, `pr_view`, `pr_create`, `pr_review`
      (`event=approve|comment|request_changes`), `pr_merge`, `issue_list`, `issue_create`,
      `issue_view`. Используются `gh`/`glab` CLI, а при их отсутствии — REST API с сохранённым
      токеном (GitHub Bearer / GitLab `PRIVATE-TOKEN`).
    - `dev` — сборка, тесты, линтеры и базы данных: `detect` (определяет проект по `Makefile`,
      `package.json`, `pyproject.toml`, `Cargo.toml`, `go.mod`, `pubspec.yaml`, `pom.xml`,
      `CMakeLists.txt` и др. и подсказывает команды), `build`/`test`/`lint`/`format`/`run`
      (`command`, `extra_args`, `cwd`, `timeout`), `save_db`/`remove_db`/`list_dbs` (SQLite —
      встроенный `sqlite3`; PostgreSQL/MySQL — через `psycopg2`/`pymysql` или `psql`/`mysql`;
      пароль БД хранится в `extra.json` 600 и не выводится), `db_tables`, `db_schema`, `sql`
      (`query`, `params`, `connection` или `engine`/`path`, `limit`, `timeout`).
    - `http` — HTTP-запросы, вебхуки, API-пресеты и JSON: `request`/`get`/`post`/`put`/`patch`/
      `delete`/`head`/`options` (`url`, `params`, `headers`, `json`/`form`/`body`, `bearer`,
      `username`+`password`, `api`, `timeout`, `follow_redirects`, `insecure`, `max_chars`,
      `save_to`), `api_save`/`api_list`/`api_remove` (токен пресета — в `extra.json` 600, не
      выводится), `webhook` (POST с подписью HMAC-SHA256 в `X-Ornit-Signature` и событием
      `X-Ornit-Event`), `webhook_start`/`webhook_events`/`webhook_stop`/`webhook_status` (локальный
      приём только на `127.0.0.1`, порт по умолчанию 8790, проверка токена/HMAC, лента событий) и
      `json_get`/`json_set` (пути вида `a.b[0]`), `json_validate`, `json_format`, `json_merge`.
    - `automation` — правила «когда X — сделай Y», макросы и планировщик: `add`/`update`/`rules`/
      `get`/`enable`/`disable`/`delete`/`run`/`history`, `emit_event`; триггеры `cron`, `interval`,
      `daily`, `once`, `event`, `file` (изменение/появление/исчезновение) и `manual`; действия
      `command`, `tool` (вызов любого инструмента ассистента), `notify`, `speak`, `http`, `macro`,
      `backup`; макросы `macro_add`/`macro_list`/`macro_get`/`macro_delete`/`run_macro` с
      подстановкой `{{параметр}}`. Фоновый планировщик запускается в `backend.py` (интервал
      `VOICE_ASSISTANT_AUTOMATION_TICK`, по умолчанию 5 с; отключается
      `VOICE_ASSISTANT_AUTOMATION_SCHEDULER=0`) и умеет вызывать уведомления приложения.
      Внешние расписания: `timer_install`/`timer_remove`/`timer_status` (user-таймеры systemd),
      `cron_install`/`cron_remove`/`cron_status` (`crontab`), `autostart_add`/`autostart_remove`/
      `autostart_list` (`~/.config/autostart/*.desktop`). Для cron/systemd доступен CLI:
      `python3 -m extra_tools.automation_tool --run-rule ID | --run-macro NAME | --tick`.
    - `backup` — бэкапы и синхронизация папок: `save_job`/`list_jobs`/`get_job`/`remove_job`
      (`source`, `destination` — локальный путь или `user@host:/path` для rsync, `mode=backup|sync`,
      `format=tar.gz|folder`, `exclude`, `keep` — ротация, `delete`/`mirror`, `direction=push|pull|
      two_way`), `run`/`backup` (снапшот с манифестом и контрольными суммами SHA-256, права 600),
      `sync` (rsync, при отсутствии — встроенное копирование; `two_way` требует `unison`),
      `list_snapshots`, `restore` (`target`, `overwrite`, `dry_run`), `verify`, `prune`,
      `delete_snapshot`. Восстановление защищено от path traversal (`../` и абсолютные пути в
      архиве отклоняются), назначение не может находиться внутри источника.
    - `vault` — менеджер паролей и 2FA (AES-256-GCM + PBKDF2-SHA256): `init` (мастер-пароль от 8
      символов, нигде не сохраняется), `unlock`, `lock`, `change_password`, `add`/`save`/`update`
      (`username`, `password` или `generate=true` + `length`/`symbols`/`digits`/`upper`/`lower`,
      `url`, `notes`, `tags`, `folder`, `totp_secret` или `totp_uri`), `list`/`search`, `get`
      (пароль замаскирован и копируется в буфер обмена; `copy=false` — без копирования), `copy`
      (`field=password|username|url|notes|totp`), `otp` (текущий TOTP-код, `copy=true` — в буфер),
      `delete`, `generate` (пароль только в буфер, не возвращается), `export`/`import` (только
      зашифрованные копии), `audit` (слабые/повторяющиеся пароли без вывода паролей и хэшей).
      Действует автоблокировка по простою (`VOICE_ASSISTANT_VAULT_TIMEOUT`, по умолчанию 300 с) и
      задержка после серии неверных мастер-паролей; пароли и TOTP-секреты никогда не возвращаются
      в ответах инструментов.
  - **Чем занят пользователь**: `get_user_activity` — активное приложение и заголовок окна, плюс
    список открытых окон. На COSMIC (Wayland) используется протокол `zcosmic_toplevel_info_v1`
    через маленький помощник `helpers/active_window.c`, который собирается автоматически при первом
    вызове (нужны `gcc` и `libwayland-client`). Если окно ассистента активно, показывается последнее
    активное другое окно. Сведения об окнах никуда не отправляются, только в локальную модель.
  - Пока выполняется инструмент, под подписью показывается строка вида «⚙ читаю файл …»; она не
    озвучивается. Результаты инструментов в историю чатов не сохраняются (только финальный ответ).
  - Если инструмент вернул ошибку (например, файл не найден), модель должна честно сообщить об этом.
- **Озвучка: вкл / выкл** (кнопка вверху) — читать ответы голосом Ирины по мере появления фраз
  во время печати. Пока ассистент говорит, слушатель микрофона на паузе (wake word не срабатывает
  от колонок) и в подписи показывается «Говорю…». Озвучка замолкает при новом вопросе, нажатии
  круга/правого Ctrl, сбросе или `Esc`. Выбор запоминается в `~/.config/voice-assistant/settings.json`.
  Голос, скорость, громкость и голосовые/звуковые уведомления меняются инструментом `voice`
  (`voice set …`); изменения сохраняются в `settings.json` и применяются без перезапуска
  приложения — при смене голоса/скорости/громкости конвейер Piper/paplay перезапускается, а
  флаги уведомлений учитываются при их показе (кроме будильника, таймера и Помодоро).
- **История чатов слева** — все диалоги сохраняются в `~/.config/voice-assistant/chats.json`:
  - клик по чату открывает его (вопросы, ответы и счётчик контекста восстанавливаются, модель
    помнит тот диалог);
  - `×` удаляет чат; при запуске открывается последний диалог;
  - **⟲ Новый диалог** (или `Ctrl+R`) начинает новый пустой чат, оставляя текущий в истории слева
    (раньше сброс стирал историю безвозвратно);
  - название чата — начало первого вопроса.
- `Esc` — остановить запись/ответ/озвучку.
- **Лента диалога** сохраняет все прошлые сообщения; новые ответы дописываются построчно.
  Если прокрутить ленту вверх во время ответа, автопрокрутка приостанавливается и не дёргает экран;
  при новом вопросе лента снова прокручивается вниз.
- В конце каждого ответа мелким шрифтом выводятся **скорость генерации** (`ток/с`) и **время на
  вопрос** (от отправки вопроса до готового ответа, включая веб-поиск и инструменты). Эти значения
  сохраняются в истории чата и показываются при повторном открытии диалога.
- **Внизу слева** — активная модель, «Контекст N / M · X%» (M — выбранный размер контекста) и
  полоска заполненности контекстного окна.

## Как это устроено

1. В режиме ожидания `backend.py` непрерывно читает микрофон (`parec`, 16 кГц моно) и по
   уровню громкости (VAD) вырезает фразы. Каждая фраза распознаётся через
   `handy --transcribe-file ... --json` (GigaAM v3, CPU, Q8_0). Если фраза начинается
   со слова «Орнит» (с учётом близких вариантов распознавания), проигрывается короткий
   сигнал «дзинь», текст после него отправляется в Ollama; если сказано только «Орнит» —
   включается запись вопроса.
   Короткая фраза-активатор завершается быстрее (пауза `VOICE_ASSISTANT_WAKE_WORD_SILENCE`),
   а одиночные щелчки и всплески фонового шума не сбрасывают отсчёт тишины, поэтому запись
   вопроса не «залипает».
2. Круг или правый Ctrl → бэкенд пишет ту же дорожку микрофона в режиме ручной записи;
   отпускание/повторное нажатие останавливает запись и запускает распознавание.
3. Если включена кнопка «Веб: вкл», в список инструментов модели добавляется `web_search`
   (когда веб-поиск выключен, инструмента нет). Модель сама решает, когда его вызвать. При вызове
   `web_tool.py` запускает MCP-сервер `web-search-plus-mcp` (JSON-RPC по stdio) и вызывает
   `web_search` (5 результатов); при `VOICE_ASSISTANT_WEB_EXTRACT>0` дополнительно читает верхние
   страницы через `web_extract`. Фрагменты ограничиваются по длине
   (`VOICE_ASSISTANT_WEB_CONTEXT_CHARS`) и возвращаются модели как результат инструмента
   `role=tool` вместе с текущей датой; в историю чата они не записываются. Поиск можно прервать
   кругом, `Esc` или новым вопросом — процесс MCP-сервера при этом завершается.
4. Бэкенд отправляет запрос в Ollama `/api/chat` (для API-моделей — в OpenAI-совместимый
   `/chat/completions`; `num_ctx` — выбранный пользователем размер контекста, по умолчанию
   `32768`; `think` — если модель поддерживает размышления) вместе со списком
   инструментов (`assistant_tools.py`, плюс `web_search` при включённом веб-поиске) и локальным
   контекстом (время, активное окно, путь к папке).
   При сетевой ошибке, таймауте, ошибке провайдера или пустом ответе запрос повторяется с
   задержкой (`VOICE_ASSISTANT_RETRY_ATTEMPTS`, по умолчанию 4 попытки); если модель так и не
   ответила, бэкенд переключается на следующую доступную модель (сначала того же провайдера,
   затем другого) и сообщает об этом в UI событием `notice`. Частичный ответ сбрасывается перед
   повтором, чтобы не дублировать текст.
   Если модель вернула `tool_calls`, бэкенд сразу выполняет инструменты (разрешения отключены).
   Результаты добавляются как сообщения `role=tool`, и
   запрос повторяется (до `VOICE_ASSISTANT_MAX_TOOL_ROUNDS` раундов, по умолчанию 8); затем стримит
   финальный ответ в Flutter-интерфейс (`flutter_app/`) через SSE-события `/api/events`.
   Токены размышлений (`message.thinking`) идут в панель «Размышления», готовый ответ
   (`message.content`) — в ленту диалога и в озвучку.
   По мере прихода текста `backend.py` режет его на готовые предложения и отправляет в Piper
   (один потоковый процесс `piper --output_raw` → `paplay`); предложения звучат по очереди,
   пока ответ ещё печатается. Piper прогревается заранее, пока модель «думает».
   Перед синтезом `clean_for_speech()` убирает markdown/HTML/эмодзи и заменяет спецсимволы
   русскими словами: `5 × 5 = 25` → «5 умножить на 5 равно 25», `10 / 2` → «10 разделить на 2»,
   `45%` → «45 процентов», `30°C` → «30 градусов Цельсия», `₽`/`$`/`€` → «рублей»/«долларов»/«евро»,
   `100–200` → «от 100 до 200», `№5` → «номер 5», `≈` → «примерно», `м/с` → «метров в секунду»
   и т.п., чтобы голос не читал «звёздочку», «косую черту» или «собаку».
5. Занятость контекста = `prompt_eval_count + eval_count` последнего ответа (0–`context_max`);
   при веб-поиске она заметно выше, потому что в контекст запроса входят найденные фрагменты.
6. Хук Handy `~/.local/share/com.pais.handy/hooks/transcription` (для ручной диктовки Handy)
   отправляет текст на `http://127.0.0.1:8765/api/transcription` и ничего не печатает;
   если приложение не запущено, хук возвращает текст обратно.

## Файлы

- `engine.py` — headless-точка входа движка для Flutter-клиента: `VoiceAssistantController` +
  локальный HTTP/SSE-сервер на `127.0.0.1:8765` (без GTK/Python-интерфейса).
- `flutter_app/` — Flutter-приложение (Linux desktop): окно 1240×800 (минимум 980×660),
  строго монохромная тёмно-серая тема; слева — бренд, «Новый диалог», история чатов, активная
  модель и индикатор контекста; справа — шапка с переключателями «Мысли», «Озвучка», «Веб» и
  «Настройки», сворачиваемая панель размышлений, лента диалога с markdown/кодом и статистикой,
  компактная нижняя панель со статусом, полем текстового ввода и кнопкой записи (подсказки
  клавиш — в подсказке при наведении). Клиент работает с
  движком по HTTP/SSE (`flutter_app/lib/services/`), сам запускает `engine.py` при
  необходимости (`lib/services/engine.dart`) и хранит состояние в `lib/store/assistant_store.dart`.
- `chat_store.py` — локальное JSON-хранилище истории чатов.
- `backend.py` — прослушивание микрофона/VAD, wake word, управление записью, потоковая генерация Ollama и внешнего API,
  инструмент веб-поиска, разбиение ответа на фразы и озвучка (Piper → paplay).
- `web_tool.py` — клиент MCP-сервера `web-search-plus-mcp` (`web_search`, `web_extract`);
  инструменты модели `web_search` и `web_fetch` (открыть ссылку и при желании сохранить код в файл).
- `assistant_tools.py` — инструменты ассистента: файлы и папки по любым путям (без разрешений),
  запуск Python и команд терминала (сразу, с ограничением вывода/таймаута), время, активное окно,
  скриншоты (`cosmic-screenshot` + `ffmpeg`), документы (PDF/DOCX/XLSX/PPTX/ODT/CSV, LibreOffice,
  poppler-utils), архивы (zip/tar/7z), буфер обмена (wl-clipboard и история копирований).
  Картинки и OCR (`read_image`, `ocr_image`, анализ скриншотов) выполняются в `backend.py` через
  зрячую модель Ollama.
- `organizer/` — планировщик и личное хранилище: `core.py` (JSON-хранилище, фоновый поток, `tick()`),
  `tools_schedule.py` (будильники, таймеры, Помодоро, секундомер, напоминания), `tools_calendar.py`
  (события, свободные слоты, напоминания о встречах, внешние календари), `tools_personal.py`
  (задачи, заметки, покупки, привычки, цели), `ics.py` (разбор/экспорт ICS, RRULE, CalDAV REPORT,
  Google/ICS-ссылки), `util.py` (даты, время, длительности, повторы).
- `system_tools.py` — системные инструменты 17–23: питание, громкость/яркость/медиаплеер,
  приложения и окна, запись экрана/звука/диктофон, мониторинг ПК и процессов, пакеты/обновления
  (apt/flatpak), печать и сканирование. Схемы и подписи действий подключаются в `assistant_tools.py`.
- `device_tools.py` — инструменты сети и устройств 24–30: сканирование локальной сети, управление
  роутером (Keenetic/OpenWrt), SSH/Telnet, умный дом (Home Assistant/MQTT/Zigbee2MQTT), ТВ и
  колонки (DLNA/Chromecast/IR/CEC), Bluetooth и передача файлов (KDE Connect/ADB/SMB/SCP).
  Схемы и подписи действий подключаются в `assistant_tools.py`.
- `comm_tools/` — инструменты коммуникаций и интернета 31–36: `_common.py` (локальный конфиг
  `comm.json` с правами 600, маскирование и поиск секретов, HTTP-клиент с таймаутами/лимитом
  размера, HTML-парсер), `mail_tool.py` (IMAP/SMTP, вложения, черновики, папки), `messenger_tool.py`
  (Telegram Bot API, Matrix, WhatsApp Cloud API/CLI), `phone_tool.py` (KDE Connect, ADB/Termux,
  SMS, звонки), `browser_tool.py` + `browser_runner.js` (Playwright/Chromium, сессия через
  stdin/stdout JSON), `web_page_tool.py` (поиск, парсинг страниц, YouTube-субтитры и конспект),
  `info_tool.py` (погода, RSS/новости, валюты, маршруты, пробки, остановки). Схемы и подписи
  действий подключаются в `assistant_tools.py`.
- `extra_tools/` — инструменты 37–45: `_common.py` (локальный конфиг `extra.json` 600,
  маскирование секретов, HTTP/LLM-помощники), `memory_tool.py` (долгосрочная память и поиск по
  чатам/файлам), `voice_tool.py` (голоса Piper, скорость, громкость, уведомления), `transcribe_tool.py`
  (транскрибация, разделение говорящих по паузам, протокол встречи), `translate_tool.py` (текст,
  документы, аудио), `git_tool.py` (git CLI, GitHub/GitLab CLI и REST), `dev_tool.py` (сборка,
  тесты, линтеры, SQLite/PostgreSQL/MySQL), `http_tool.py` (запросы, вебхуки, API-пресеты, JSON),
  `automation_tool.py` (правила, макросы, планировщик, systemd/cron/autostart), `backup_tool.py`
  (снапшоты tar.gz/folder, манифесты SHA-256, restore/verify/prune, rsync/builtin-синхронизация),
  `vault_tool.py` (AES-256-GCM/PBKDF2-сейф, TOTP, буфер обмена). Схемы и подписи действий
  подключаются в `assistant_tools.py`.
- `helpers/` — исходники и протокол Wayland-помощника `active_window` для COSMIC.
- `rctrl-toggle.sh` — команда для глобального ярлыка правого Ctrl в COSMIC.
- `hooks/transcription` — хук Handy.
- `install.sh` — установка/настройка Handy, GigaAM v3, Piper + голос Ирина, `web-search-plus-mcp`,
  хука и ярлыка правого Ctrl без root.
- `run.sh` — запуск Flutter-приложения (при необходимости собирает его и передаёт движку окружение).

### Внешние утилиты для новых инструментов

Используются системные или локально установленные в `~/.local/bin` программы (если чего-то нет,
инструмент вернёт понятную ошибку, остальные продолжат работать):

- `cosmic-screenshot` — скриншоты в COSMIC (Wayland);
- `ffmpeg` — обрезка области скриншота и подготовка изображений для модели зрения;
- `poppler-utils` — `pdftotext`, `pdfinfo`, `pdfunite`, `pdfseparate`, `pdftoppm`;
- `libreoffice` / `soffice` — создание и конвертация PDF/DOCX/ODT/RTF/XLSX/ODS;
- `7zip` (`7z`) — архивы .7z и .rar (локально: `~/.local/opt/7zip/7z` + обёртка `~/.local/bin/7z`);
- `wl-clipboard` (`wl-copy`, `wl-paste`) — буфер обмена и история в Wayland (локально:
  `~/.local/bin/wl-copy`, `~/.local/bin/wl-paste`); для X11 — `xclip`/`xsel` или Tk.
- для управления компьютером и медиа (17–23):
  - `systemctl`, `loginctl`, `shutdown` — питание, блокировка и завершение сеанса;
  - `wpctl` (PipeWire) или `pactl`/`amixer` — громкость и микрофон; `brightnessctl`/`light`/
    `xbacklight` или `/sys/class/backlight` — яркость; `playerctl` — медиаплееры (MPRIS);
  - `wmctrl`/`xdotool` — действия с окнами в X11/XWayland (на COSMIC Wayland — только чтение);
  - `ffmpeg` — запись экрана (`x11grab`), звука (PulseAudio/PipeWire) и диктофон;
  - `psutil` (или `/proc`) — мониторинг CPU/RAM/дисков/батареи/температур и процессов;
  - `apt-get`/`apt-cache`/`dpkg-query`/`apt` и `flatpak` — пакеты и обновления; `sudo`/`pkexec` —
    привилегированные операции (нужен беспарольный `sudo` или агент polkit в сеансе);
  - `lp`/`lpr`/`lpstat`/`cancel` (CUPS) — печать и очередь заданий; `scanimage` (SANE) — сканирование;
  - `gcc` + `libwayland-client` — помощник чтения окон COSMIC Wayland (`helpers/active_window.c`).
- для сети и устройств (24–30):
  - сеть: `ip`/`nmcli`, `arp`/`ip neigh`, `ping`, `avahi-browse`/`avahi-resolve` (mDNS);
    опционально `nmap` и `arp-scan` (если нет — встроенные ARP/ping/mDNS/TCP-проверки);
  - роутеры: ничего дополнительно не нужно для Keenetic (HTTP RCI) и OpenWrt (ubus JSON-RPC);
    для OpenWrt через SSH — `ssh` (OpenSSH) и `uci`/`wifi` на самом роутере;
  - SSH/Telnet: `ssh` (OpenSSH); встроенный Telnet-клиент;
  - умный дом: HTTP(S) до Home Assistant (`requests` или встроенный `urllib`), встроенный
    MQTT-клиент (TCP/TLS); Zigbee2MQTT работает поверх MQTT;
  - ТВ и колонки: `avahi-browse`/`avahi-resolve` и SSDP для обнаружения; для DLNA/Chromecast
    дополнительные утилиты не нужны; ИК — `irsend` (LIRC); HDMI-CEC — `cec-client`
    (`cec-utils`);
  - Bluetooth: `bluetoothctl` (BlueZ); передача файлов OBEX — `bluetooth-sendto`/`obexftp`/
    `obexctl`, приём — `obexd`/`obexctl`;
  - передача файлов: `kdeconnect-cli` (KDE Connect), `adb` (Android platform-tools),
    `smbclient` (Samba), `scp` (OpenSSH).
- для коммуникаций и интернета (31–36):
  - почта и мессенджеры: только HTTP(S)/IMAP/SMTP из стандартной библиотеки Python и `requests`
    (или встроенного `urllib`); для WhatsApp локально — `whatsapp-cli` или `wacli` (или путь в
    `VOICE_ASSISTANT_WHATSAPP_CLI`); Telegram и Matrix работают через Bot API / Client-Server API
    без дополнительных утилит;
  - телефон: `kdeconnect-cli` (KDE Connect/GSConnect; для SMS на телефоне должен быть включён
    соответствующий плагин) и/или `adb` (Android platform-tools; для SMS — Termux API
    `termux-sms-list`/`termux-sms-send` или доступ к `content://sms`; для контактов — доступ к
    `content://com.android.contacts`);
  - браузер: Node.js + пакет `playwright` (на хосте — системный `/usr/share/nodejs`, `NODE_PATH`)
    и установленный Chromium Playwright (`~/.cache/ms-playwright/chromium-*/chrome-linux*/chrome`);
    если Playwright не найден, `browser status` сообщает об этом, остальные инструменты работают;
  - YouTube: опционально `yt-dlp` (если нет — используются captionTracks страницы YouTube и
    `timedtext`); парсинг страниц и RSS/погода/валюты/маршруты/остановки дополнительных утилит не
    требуют; для пробок TomTom нужен ключ `tomtom_key` (сохраняется в `comm.json`).
- для памяти, голоса, транскрибации, перевода, разработки, автоматизации, бэкапов и сейфа (37–45):
  - `piper` + голоса `.onnx`/`.onnx.json` в `~/.local/share/piper-voices` (или
    `VOICE_ASSISTANT_VOICES_DIR`), `paplay` (PipeWire/PulseAudio) — озвучка и голосовые
    уведомления; `voice speak`/`preview` сохраняет WAV и при `play=true` проигрывает его;
  - `handy` с моделью GigaAM v3 и `ffmpeg` — транскрибация аудио/видео и встреч; модель задаётся
    `VOICE_ASSISTANT_STT_MODEL`, путь к Handy — `VOICE_ASSISTANT_HANDY`, путь к ffmpeg —
    `VOICE_ASSISTANT_FFMPEG`;
  - локальная Ollama или внешний API — перевод, протоколы встреч; дополнительно для перевода
    можно установить `argos-translate` (CLI) или использовать MyMemory (сеть) как запасной вариант;
  - `git` — локальные операции; опционально `gh`/`glab` для GitHub/GitLab (иначе REST API с
    токеном из `extra.json`); для сборки/тестов/линтеров — инструменты выбранного стека
    (`make`, `npm`, `pytest`, `cargo`, `go`, `flutter`, `mvn`, `gradle`, `cmake` и т.п.);
  - SQLite — встроенный модуль Python; PostgreSQL/MySQL — модули `psycopg2`/`pymysql` или
    CLI `psql`/`mysql`;
  - `tar`/`gzip` (встроенный `tarfile`), `rsync` — синхронизация (если нет — встроенное
    копирование), `unison` — только для `direction=two_way`; для запланированных правил —
    `systemctl` (user-таймеры), `crontab`, каталог `~/.config/autostart`; `notify-send`/`gdbus`
    для системных уведомлений (используются и планировщиком);
  - Python-модуль `cryptography` (AES-256-GCM/PBKDF2) — сейф паролей; буфер обмена — через
    `wl-copy`/`wl-paste` (или `xclip`/`xsel`/Tk), запись TOTP и генерация паролей дополнительных
    утилит не требуют.

### API бэкенда (localhost)

- `GET /api/events` — SSE-поток событий движка для Flutter-клиента (`answer_delta`, `answer_done`, `thinking_delta`, `tool`, `web_query`, `mode`, `rec_source`, `context`, `error`, `notice`, `notification`, `speaking`, `chats`, `chat_loaded`, `model`, `models_changed`, `api_config`, `model_pull`, `audio_devices`, `reset`). Событие `notification` содержит `kind` (`alarm`/`timer`/`pomodoro`/`reminder`/`meeting`/`todo`/`habit`), `title`, `text`, `speak`, `voice`, `sound`, `sound_kind`, `ref_id`, `created_at`.
- `GET /api/organizer` — снимок планировщика: активные будильники, таймеры (с оставшимся временем), напоминания, события на 7 дней, открытые задачи, ближайшие уведомления, привычки и цели.
- `GET /api/notifications?limit=50` — последние сработавшие уведомления планировщика (до 200).
- `GET /api/health` — состояние (`mode`, `rec_source`, `speaking`, `tts_enabled`, `think`, `web_enabled`, `web_available`, `api_configured`, `api_base_url`, `api_key` — маска, `context_used`, `context_max`, `input_device`, `output_device`, `workspace`, `chat_id`, `permission` — всегда `null`, разрешения отключены, …).
- `POST /api/context` `{"num_ctx": 65536}` — сохранить размер контекста (1024–4000000) в `settings.json` и применить к следующим запросам. Значение больше максимума активной модели отклоняется (`400` с указанием лимита модели). Ответ `{"ok": true, "context_max": 65536, "context_used": …}`, событие `context` рассылается всем клиентам.
- `GET /api/audio/devices` — список микрофонов и устройств вывода PipeWire/PulseAudio (`inputs`/`outputs` с `id`, `label`, `is_default`) и сохранённый выбор (`input_device`, `output_device`).
- `POST /api/audio` `{"input_device": "...", "output_device": "..."}` — сохранить и применить устройства; пустая строка возвращает «систему по умолчанию»; `test: true` дополнительно проигрывает «дзинь» на выбранный динамик. Микрофон перезапускает `parec` с `--device=<id>`, динамик передаётся в `paplay --device=<id>` и в сигнал активации. Ответ — актуальный список устройств, `400` — устройство не найдено.
- `POST /api/transcription` `{"text": "..."}` — отправить вопрос как распознанный текст.
- `POST /api/tts`, `POST /api/web` `{"enabled": true|false}` — переключить озвучку / веб-поиск.
- `GET /api/models` — установленные модели Ollama (системная + локальная), модели внешнего API
  (`api:<id>`) и активная модель. Для каждой модели возвращается `context_length` — максимальный
  контекст (для Ollama из `/api/show`, кэшируется по `modified_at`).
- `POST /api/model` `{"model": "mimo-v2.6:9b"}` — выбрать активную модель (для API-модели можно
  передать `api:<id>` или сам `<id>`, если он есть в списке API). Если у новой модели максимум
  контекста меньше текущего, `context_max` автоматически уменьшается до её лимита.
- `POST /api/models/delete` `{"model": "mimo-v2.6:9b"}` — удалить установленную модель Ollama
  (`DELETE /api/delete`). Модели внешнего API удалить нельзя (`400`). Если удаляется активная
  модель, бэкенд переключается на следующую доступную и возвращает
  `{"ok": true, "model": "...", "current": "...", "switched_to": "..."}`; рассылается событие
  `models_changed`.
- `GET /api/provider` — состояние внешнего API: `configured`, `base_url`, `api_key` (маска),
  `key_set`, `model`, `current`, `models` (кэш); сырой ключ не отдаётся.
- `POST /api/provider` `{"base_url": "https://plusvibeapi.ru/v1", "api_key": "sk-...",
  "model": "deepseek-v4-flash-0731:free", "select": true}` — сохранить базовый URL/ключ/модель
  (опущенные `base_url`/`api_key` сохраняются прежними), проверить подключение и получить список
  моделей через `GET {base_url}/models`. `fetch: false` — не запрашивать список. Ответ содержит
  `models_fetched` и `models_error` (если настройки сохранены, но список не получен).
  `400` — ошибка валидации. Пример:
  `curl -sS -X POST http://127.0.0.1:8765/api/provider -H 'Content-Type: application/json' -d '{"base_url":"https://plusvibeapi.ru/v1","api_key":"sk-...","select":true}'`.
  Модели вызываются через `POST {base_url}/chat/completions` (SSE-стрим, `tools`, `reasoning_content`).
- `POST /api/models/pull` `{"model": "mimo-v2.6:9b"}` — запустить фоновую загрузку модели из
  библиотеки Ollama (`202`; прогресс приходит событиями `model_pull`).
- `POST /api/models/upload` — импорт локального GGUF-файла в Ollama (`/api/blobs` + `/api/create`).
  Файл потоково пишется во временный файл и передаётся в локальную свежую Ollama (`11435`),
  если она доступна, иначе в системную (`11434`). Поддерживаются два формата запроса:
  - бинарное тело (`Content-Type: application/octet-stream`) + `?model=имя&filename=файл.gguf&select=1`
    (или заголовки `X-Model-Name`, `X-File-Name`, `X-Select-Model`);
  - `multipart/form-data` с полями `model`, `select` и одним или несколькими файлами `.gguf`
    (для sharded-модели — все части `*-00001-of-0000N.gguf` в одном запросе).

  `select=1` сразу делает модель активной. Ответ `200` с `{"ok": true, "model": "...", "files": […],
  "blobs": […], "size": …, "selected": …, "current": "..."}`; `400` — ошибка валидации, `409` — уже
  идёт другая загрузка/импорт, `502` — ошибка Ollama. Примеры:

  ```bash
  curl -sS -X POST "http://127.0.0.1:8765/api/models/upload?model=my-model:latest&filename=my-model.gguf&select=1" \
    -H "Content-Type: application/octet-stream" --data-binary @my-model.gguf

  curl -sS -X POST "http://127.0.0.1:8765/api/models/upload" \
    -F "model=my-model:latest" -F "select=1" -F "file=@my-model.gguf"
  ```

  В окне настроек UI есть карточка «Загрузить модель (GGUF)»: выбор файла (можно несколько частей)
  и необязательное имя модели.
- `POST /api/toggle`, `POST /api/reset`, `POST /api/stop_speaking` — круг/правый Ctrl, новый диалог и остановка озвучки.
- `GET /api/chat/current` — текущий чат с сообщениями и `context_used`.
- `POST /api/permission` — устарел: разрешения отключены, всегда `409`.
- `GET /api/chats`, `POST /api/chats/new|open|delete` — история чатов.

## Настройки (переменные окружения)

| Переменная | По умолчанию | Назначение |
|---|---|---|
| `OLLAMA_URL` | `http://127.0.0.1:11434` | адрес системной Ollama |
| `LOCAL_OLLAMA_URL` | `http://127.0.0.1:11435` | адрес локальной свежей Ollama для новых моделей |
| `LOCAL_OLLAMA_BIN` | `~/.local/opt/ollama/bin/ollama` | бинарник локальной Ollama (если есть, запускается автоматически) |
| `LOCAL_OLLAMA_MODELS` | `~/.local/share/ollama-local` | хранилище моделей локальной Ollama |
| `VOICE_ASSISTANT_API_BASE` | — | базовый URL внешнего API по умолчанию (перекрывается `api_base_url` из `settings.json`) |
| `VOICE_ASSISTANT_API_KEY` | — | API-ключ по умолчанию (перекрывается `api_key` из `settings.json`) |
| `VOICE_ASSISTANT_API_MODEL` | — | предпочитаемая модель API по умолчанию |
| `VOICE_ASSISTANT_API_TIMEOUT` | `600` | таймаут запроса `/chat/completions`, с |
| `VOICE_ASSISTANT_API_MODELS_TIMEOUT` | `20` | таймаут запроса списка моделей `/models`, с |
| `OLLAMA_MODEL` | `ministral-3:8b` (в `run.sh`; в коде — `ornith-1.5:9b`) | модель Ollama по умолчанию (если не выбрана в настройках) |
| `VOICE_ASSISTANT_NUM_CTX` | `32768` | размер контекста по умолчанию (`options.num_ctx`); перекрывается полем `num_ctx` в `settings.json` (окно настроек) |
| `VOICE_ASSISTANT_RETRY_ATTEMPTS` | `4` | число попыток на модель при сбое (1–10) |
| `VOICE_ASSISTANT_RETRY_DELAY` | `1.5` | базовая задержка перед повтором, с (растёт линейно: 1.5, 3.0, 4.5…) |
| `VOICE_ASSISTANT_THINK` | `1` | `0` — выключить размышления; при `1` `think` отправляется только моделям с поддержкой reasoning |
| `VOICE_ASSISTANT_WEB` | `0` | `1` — инструмент веб-поиска доступен модели по умолчанию (кнопка «Веб») |
| `VOICE_ASSISTANT_WEB_COUNT` | `5` | число результатов поиска (1–10) |
| `VOICE_ASSISTANT_WEB_EXTRACT` | `0` | сколько верхних страниц дочитывать через `web_extract` (0–3); увеличивает задержку |
| `VOICE_ASSISTANT_WEB_TIMEOUT` | `25` | таймаут поиска, с |
| `VOICE_ASSISTANT_WEB_EXTRACT_TIMEOUT` | `30` | таймаут чтения страниц, с |
| `VOICE_ASSISTANT_WEB_FETCH_TIMEOUT` | `60` | таймаут `web_fetch` (открыть страницу/скачать код), с |
| `VOICE_ASSISTANT_WEB_CONTEXT_CHARS` | `3600` | лимит символов результата веб-поиска, передаваемого модели |
| `VOICE_ASSISTANT_WEB_MCP` | `~/.local/bin/web-search-plus-mcp` | команда запуска MCP-сервера (если не найдена — `uvx web-search-plus-mcp`) |
| `VOICE_ASSISTANT_WORKSPACE` | `~/ornit-workspace` | основная рабочая папка ассистента (для относительных путей; другие пути тоже доступны) |
| `VOICE_ASSISTANT_MAX_TOOL_ROUNDS` | `8` | максимум раундов вызова инструментов на один вопрос (0–20) |
| `VOICE_ASSISTANT_CMD_TIMEOUT` | `60` | таймаут `run_python`/`run_command` по умолчанию, с (1–300) |
| `VOICE_ASSISTANT_PYTHON` | `python3` приложения | интерпретатор для `run_python` |
| `VOICE_ASSISTANT_DEBUG_TOOLS` | `0` | `1` — печатать в stderr вызовы и результаты инструментов |
| `VOICE_ASSISTANT_SYSTEM` | краткий ассистент на русском | системный промпт |
| `VOICE_ASSISTANT_PORT` | `8765` | локальный порт бэкенда/хука |
| `VOICE_ASSISTANT_WAKE_WORD` | `орнит` | слово-активатор |
| `VOICE_ASSISTANT_WAKE_TIMEOUT` | `10` | сколько ждать вопрос после слова «Орнит», с |
| `VOICE_ASSISTANT_WAKE_WORD_SILENCE` | `0.65` | пауза тишины для короткой фразы-активатора «Орнит» (до 0.8 с речи), с — чтобы интерфейс быстрее переключился на «Слушаю вопрос…» |
| `VOICE_ASSISTANT_VAD_SILENCE` | `2.0` | пауза тишины, завершающая фразу, с (увеличьте, если речь с длинными раздумьями обрывается) |
| `VOICE_ASSISTANT_DEBUG_AUDIO` | `0` | `1` — печатать в stderr события VAD (калибровка шума, начало/конец фразы) |
| `VOICE_ASSISTANT_TRANSCRIPTION_TIMEOUT` | `20` | таймаут ожидания распознавания, с |
| `VOICE_ASSISTANT_STT_MODEL` | `handy-computer/gigaam-...Q8_0.gguf` | id модели GigaAM для Handy CLI |
| `VOICE_ASSISTANT_TTS` | `1` | `0` — озвучка ответов выключена по умолчанию |
| `VOICE_ASSISTANT_PIPER` | `~/.local/bin/piper` | бинарник Piper |
| `VOICE_ASSISTANT_TTS_MODEL` | `~/.local/share/piper-voices/ru_RU-irina-medium.onnx` | голос Piper |
| `VOICE_ASSISTANT_TTS_LENGTH_SCALE` | `1.0` | скорость речи (меньше — быстрее) |
| `VOICE_ASSISTANT_SETTINGS` | `~/.config/voice-assistant/settings.json` | файл настроек (модель, `num_ctx`, `input_device`/`output_device`, переключатели озвучки и веб-поиска, параметры внешнего API, голос TTS: `tts_model`/`tts_voice`, `tts_length_scale`, `tts_volume`, `tts_enabled`, `tts_notify_voice`, `tts_notify_sound`) |
| `VOICE_ASSISTANT_CHATS` | `~/.config/voice-assistant/chats.json` | файл истории чатов |
| `VOICE_ASSISTANT_ORGANIZER` | `~/.config/voice-assistant/organizer.json` | файл планировщика и личных дел (будильники, таймеры, напоминания, календарь, задачи, заметки, покупки, привычки, цели) |
| `VOICE_ASSISTANT_NOTIFY` | `1` | `0` — не показывать системные уведомления рабочего стола (звук, озвучка и событие `notification` остаются) |
| `VOICE_ASSISTANT_DEVICES` | `~/.config/voice-assistant/devices.json` | файл настроек устройств (роутер, SSH/Telnet-хосты, умный дом, ТВ, цели передачи, псевдонимы Bluetooth; права 600, секреты не выводятся) |
| `VOICE_ASSISTANT_COMM` | `~/.config/voice-assistant/comm.json` | файл настроек коммуникаций (почтовые аккаунты, Telegram/Matrix/WhatsApp, телефон, город/ленты RSS/ключ TomTom; права 600, пароли и токены не выводятся) |
| `VOICE_ASSISTANT_WHATSAPP_CLI` | — | путь к локальному CLI WhatsApp (`whatsapp-cli`/`wacli`), если он не в `PATH` |
| `VOICE_ASSISTANT_EXTRA` | `~/.config/voice-assistant/extra.json` | локальный конфиг инструментов 37–45 (токены Git/API, подключения БД, правила, макросы, задания бэкапов; права 600, секреты не выводятся) |
| `VOICE_ASSISTANT_MEMORY` | `~/.config/voice-assistant/memory.json` | файл долгосрочной памяти (факты и предпочтения; права 600) |
| `VOICE_ASSISTANT_VAULT` | `~/.config/voice-assistant/vault.enc` | зашифрованный файл сейфа паролей и 2FA (AES-256-GCM/PBKDF2; права 600) |
| `VOICE_ASSISTANT_VAULT_TIMEOUT` | `300` | автоблокировка сейфа после простоя, с (0 — отключить) |
| `VOICE_ASSISTANT_VAULT_ITERATIONS` | `390000` | число итераций PBKDF2 для нового сейфа/смены мастер-пароля (10000–5000000) |
| `VOICE_ASSISTANT_VOICES_DIR` | `~/.local/share/piper-voices` | дополнительные каталоги голосов Piper через `:` (первый имеет приоритет для поиска имён) |
| `VOICE_ASSISTANT_HANDY` | `handy` из `PATH` или `~/.local/bin/handy` | бинарник Handy для транскрибации |
| `VOICE_ASSISTANT_FFMPEG` | `ffmpeg` из `PATH` | бинарник ffmpeg для подготовки аудио/видео к транскрибации |
| `VOICE_ASSISTANT_RSYNC` | `rsync` из `PATH` | бинарник rsync для синхронизации папок (если не найден — встроенное копирование) |
| `VOICE_ASSISTANT_AUTOMATION_SCHEDULER` | `1` | `0` — не запускать фоновый планировщик правил (ручной `tick`/CLI и systemd/cron продолжают работать) |
| `VOICE_ASSISTANT_AUTOMATION_TICK` | `5` | интервал проверки правил планировщиком, с (1–60) |
| `VOICE_ASSISTANT_SYSTEMD_DIR`, `VOICE_ASSISTANT_AUTOSTART_DIR`, `VOICE_ASSISTANT_SYSTEMCTL`, `VOICE_ASSISTANT_CRONTAB` | стандартные пути/утилиты | переопределение каталогов и бинарников для systemd-таймеров, cron и автозапуска (удобно для тестов и нестандартных окружений) |

### Контекст в RAM, модель целиком в GPU (для небольшой VRAM)

Ollama по умолчанию держит KV-кэш контекста в VRAM и при нехватке памяти часть слоёв модели
считает на CPU. Чтобы весь контекст (KV-кэш) хранился в оперативной памяти, а модель целиком
помещалась в GPU, службе `ollama` задаются переменные `LLAMA_ARG_KV_OFFLOAD=0` и
`LLAMA_ARG_FIT_TARGET=512` (уменьшает резерв VRAM, чтобы все слои влезли):

```bash
sudo mkdir -p /etc/systemd/system/ollama.service.d
printf '[Service]\nEnvironment="LLAMA_ARG_KV_OFFLOAD=0"\nEnvironment="LLAMA_ARG_FIT_TARGET=512"\n' \
  | sudo tee /etc/systemd/system/ollama.service.d/override.conf
sudo systemctl daemon-reload && sudo systemctl restart ollama
```

Проверка: `ollama ps` показывает `100% GPU`, а в `journalctl -u ollama` есть
`llama_kv_cache: CPU KV buffer size`. Временный запас VRAM при этом меньше (~0.5 ГБ), поэтому
при нехватке памяти Ollama сама оставит часть слоёв на CPU.

Благодаря KV-кэшу в RAM ассистент использует контекст **32 768 токенов**
(`VOICE_ASSISTANT_NUM_CTX`, по умолчанию `32768`): при этом KV-кэш занимает ~1 ГБ
оперативной памяти, а модель по-прежнему целиком находится в GPU. При нехватке RAM
размер можно вернуть к `16384` через переменную окружения.
