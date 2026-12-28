use std::{
    path::{Path, PathBuf},
    process::Stdio,
    time::{Duration, Instant},
};

use anyhow::{Context, Result, bail, ensure};
use gio::{AppInfo, AppLaunchContext, prelude::AppInfoExt};
use serde::{Deserialize, Serialize, de::DeserializeOwned};
use serde_json::{Value, json};
use tokio::{io::AsyncReadExt, process::Command, time::timeout};
use walkdir::WalkDir;

use crate::{accounts::Accounts, screen::ScreenAccess, storage::home};

mod automation;
pub mod catalog;
mod documents;
mod media;
mod player;
mod system;
mod windows;
pub use system::ModelLogs;

#[derive(Clone)]
pub struct Tools {
    automation: automation::Automation,
    pub model_logs: system::ModelLogs,
    pub accounts: Accounts,
    player: player::Player,
    config: PathBuf,
}

impl Tools {
    pub fn new(config: &Path) -> Result<Self> {
        Ok(Self {
            automation: automation::Automation::new(config.join("automation.json")),
            model_logs: system::ModelLogs::default(),
            accounts: Accounts::new(config)?,
            player: player::Player::default(),
            config: config.to_owned(),
        })
    }

    pub async fn reminders_due(&self) -> Result<Vec<String>> {
        self.automation.deliver_due().await
    }

    pub async fn pair_tv(&self) -> Result<()> {
        media::pair_tv(&self.config).await
    }

    pub fn open_music_folder(&self) -> Result<()> {
        player::open_folder()
    }

    pub async fn execute(
        &self,
        name: &str,
        arguments: &str,
        screen: Option<&ScreenAccess>,
        local: bool,
    ) -> Outcome {
        if name == "scenario" {
            return self.automation.scenario(arguments, self, screen).await;
        }
        if matches!(name, "account_status" | "github_read" | "youtube_search") {
            return Outcome::from_result(
                title(name),
                self.accounts.execute(name, arguments, local).await,
            );
        }
        Outcome::from_result(title(name), self.run(name, arguments, screen).await)
    }

    async fn run(&self, name: &str, args: &str, screen: Option<&ScreenAccess>) -> ToolResult {
        match name {
            "open_app" => start_app(args).await,
            "find_files" => find_files(args).await,
            "system_audio" => system_audio(args).await,
            "list_windows" | "focus_window" | "layout_window" => {
                windows::execute(name, args, screen).await
            }
            "system_load" => system::load(args).await,
            "system_logs" => self.model_logs.recent(args).await,
            "find_text" => documents::find(args).await,
            "image_ocr" => documents::ocr(args, screen).await,
            "reminder" => self.automation.reminder(args),
            "music" => self.player.execute(args).await,
            "tv" => media::tv(args, &self.config).await,
            _ => bail!("Такой инструмент недоступен"),
        }
    }
}

type ToolResult = Result<(String, Value)>;

async fn bounded_output(mut command: Command, time: Duration, limit: u64) -> Result<Vec<u8>> {
    timeout(time, async {
        let mut child = command
            .stdin(Stdio::null())
            .stdout(Stdio::piped())
            .stderr(Stdio::null())
            .kill_on_drop(true)
            .spawn()
            .context("Не удалось запустить системную программу")?;
        let mut output = Vec::new();
        child
            .stdout
            .take()
            .context("Нет потока результатов")?
            .take(limit + 1)
            .read_to_end(&mut output)
            .await?;
        ensure!(
            output.len() as u64 <= limit,
            "Вывод программы слишком большой"
        );
        ensure!(
            child.wait().await?.success(),
            "Системная программа вернула ошибку"
        );
        Ok(output)
    })
    .await
    .context("Системная программа не ответила вовремя")?
}

#[derive(Clone, Deserialize, Serialize)]
pub struct ActionReport {
    pub title: String,
    pub detail: String,
    pub ok: bool,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub files: Vec<String>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub links: Vec<ResultLink>,
}

#[derive(Clone, Deserialize, Serialize)]
pub struct ResultLink {
    pub title: String,
    pub url: String,
}

impl ResultLink {
    pub fn safe_url(&self) -> Option<&str> {
        let url = reqwest::Url::parse(&self.url).ok()?;
        (url.scheme() == "https"
            && matches!(url.host_str(), Some("www.youtube.com" | "github.com"))
            && url.port().is_none()
            && url.username().is_empty()
            && url.password().is_none())
        .then_some(self.url.as_str())
    }
}

pub struct Outcome {
    pub report: ActionReport,
    pub result: Value,
}

pub fn schemas() -> Vec<Value> {
    let mut schemas = vec![
        schema(
            "open_app",
            "Запустить установленное приложение на компьютере. Используй имя из меню или desktop ID. \
             Для браузера по умолчанию передай «браузер», для файлового менеджера — «файловый менеджер».",
            json!({"app": {"type": "string", "description": "Например: Firefox, org.gnome.Calculator, браузер"}}),
            &["app"],
        ),
        schema(
            "find_files",
            "Найти файлы по части имени, включая расширение, в выбранной папке. \
             Разбивай описания на понятные слова из имени. Содержимое файлов не читается.",
            json!({
                "query": {"type": "string", "description": "Имя, часть имени или расширение, например «отчёт pdf»"},
                "directory": {"type": "string", "enum": ["downloads", "documents", "desktop", "workspace"],
                    "description": "Загрузки, Документы, Рабочий стол или папка Орнита. По умолчанию — Загрузки."}
            }),
            &["query"],
        ),
        schema(
            "system_audio",
            "Проверить или изменить звук компьютера на системном устройстве вывода. \
             Для установки минимума используй set с percent=0, для отключения звука — mute.",
            json!({
                "action": {"type": "string", "enum": ["get", "set", "mute", "unmute"]},
                "percent": {"type": "integer", "minimum": 0, "maximum": 100, "description": "Обязательно для set"}
            }),
            &["action"],
        ),
    ];
    schemas.extend(windows::schemas());
    schemas.extend(system::schemas());
    schemas.extend(documents::schemas());
    schemas.extend(automation::schemas());
    schemas.extend(media::schemas());
    schemas.push(player::schema());
    schemas
}

pub(crate) fn schema(name: &str, description: &str, properties: Value, required: &[&str]) -> Value {
    json!({
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": properties,
                "required": required,
                "additionalProperties": false,
            }
        }
    })
}

pub fn title(name: &str) -> &'static str {
    catalog::registry()
        .get(name)
        .map_or("Действие", |tool| tool.title)
}

impl Outcome {
    pub(crate) fn from_result(title: &'static str, result: Result<(String, Value)>) -> Self {
        let (report, result) = match result {
            Ok((detail, data)) => {
                let links = data["links"]
                    .as_array()
                    .into_iter()
                    .flatten()
                    .filter_map(|link| serde_json::from_value::<ResultLink>(link.clone()).ok())
                    .filter(|link| link.safe_url().is_some())
                    .take(10)
                    .collect();
                let files = data["files"]
                    .as_array()
                    .into_iter()
                    .flatten()
                    .filter_map(|file| file.as_str().map(str::to_owned))
                    .collect();
                (
                    ActionReport {
                        title: title.into(),
                        detail,
                        ok: true,
                        files,
                        links,
                    },
                    json!({"ok": true, "data": data}),
                )
            }
            Err(error) => {
                let detail = error.to_string();
                let result = json!({"ok": false, "error": detail});
                (
                    ActionReport {
                        title: title.into(),
                        detail,
                        ok: false,
                        files: Vec::new(),
                        links: Vec::new(),
                    },
                    result,
                )
            }
        };
        Self { report, result }
    }
}

pub(crate) fn decode<T: DeserializeOwned>(args: &str) -> Result<T> {
    serde_json::from_str(args).map_err(|_| anyhow::anyhow!("Переданы неверные параметры действия"))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct AppArgs {
    app: String,
}

async fn start_app(args: &str) -> Result<(String, Value)> {
    let args: AppArgs = decode(args)?;
    let query = normalize(&args.app);
    ensure!(
        !query.is_empty() && query.chars().count() <= 180,
        "Укажите имя приложения"
    );
    tokio::task::spawn_blocking(move || {
        let mut files = Vec::new();
        let app = match query.as_str() {
            "браузер" | "browser" | "веб браузер" | "веб-браузер" => {
                AppInfo::default_for_uri_scheme("https")
                    .or_else(|| AppInfo::default_for_uri_scheme("http"))
                    .context("Системный браузер не настроен")?
            }
            "файлы" | "файловый менеджер" | "file manager" | "проводник" => {
                files.push(gio::File::for_path(home()));
                AppInfo::default_for_type("inode/directory", false)
                    .context("Файловый менеджер не настроен")?
            }
            _ => installed_app(&query)?,
        };
        let label = app.display_name().to_string();
        app.launch(&files, None::<&AppLaunchContext>)
            .context("Система отклонила запуск приложения")?;
        Ok((
            format!("Запуск «{label}» передан системе"),
            json!({"app": label, "id": app.id().map(|id| id.to_string()), "status": "launch_requested"}),
        ))
    }).await.context("Не удалось завершить поиск приложения")?
}

fn installed_app(query: &str) -> Result<AppInfo> {
    let query = query.strip_suffix(".desktop").unwrap_or(query);
    let mut matches: Vec<_> = AppInfo::all()
        .into_iter()
        .filter_map(|app| {
            let id = app.id().map(|s| normalize(&s)).unwrap_or_default();
            let rank = if id.strip_suffix(".desktop").unwrap_or(&id) == query {
                4
            } else if !app.should_show() {
                return None;
            } else {
                let label = normalize(&app.display_name());
                let name = normalize(&app.name());
                if label == query || name == query {
                    3
                } else if label.starts_with(query) || name.starts_with(query) {
                    2
                } else if label.contains(query) || name.contains(query) {
                    1
                } else {
                    return None;
                }
            };
            Some((rank, app))
        })
        .collect();
    matches.sort_by(|(left, a), (right, b)| {
        right
            .cmp(left)
            .then_with(|| a.display_name().cmp(&b.display_name()))
    });
    let Some((rank, app)) = matches.first() else {
        bail!("Установленное приложение не найдено");
    };
    let options: Vec<_> = matches
        .iter()
        .take_while(|(score, _)| score == rank)
        .take(5)
        .map(|(_, item)| item.id().unwrap_or_else(|| item.display_name()))
        .collect();
    if options.len() > 1 {
        bail!(
            "Подходит несколько приложений: {}. Уточните имя",
            options.join(", ")
        );
    }
    Ok(app.clone())
}

#[derive(Default, Deserialize)]
#[serde(rename_all = "snake_case")]
enum Directory {
    #[default]
    Downloads,
    Documents,
    Desktop,
    Workspace,
}

impl Directory {
    fn path(self) -> PathBuf {
        use gio::glib::{UserDirectory, user_special_dir};
        let (special, fallback) = match self {
            Self::Downloads => (UserDirectory::Downloads, "Downloads"),
            Self::Documents => (UserDirectory::Documents, "Documents"),
            Self::Desktop => (UserDirectory::Desktop, "Desktop"),
            Self::Workspace => {
                return std::env::var_os("VOICE_ASSISTANT_WORKSPACE")
                    .map(PathBuf::from)
                    .unwrap_or_else(|| home().join("ornit-workspace"));
            }
        };
        user_special_dir(special).unwrap_or_else(|| home().join(fallback))
    }
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct FindArgs {
    query: String,
    #[serde(default)]
    directory: Directory,
}

const MAX_RESULTS: usize = 20;
const MAX_VISITED: usize = 50_000;

async fn find_files(args: &str) -> Result<(String, Value)> {
    let args: FindArgs = decode(args)?;
    let query = normalize(&args.query);
    ensure!(
        !query.is_empty() && query.chars().count() <= 200,
        "Укажите часть имени файла"
    );
    let path = args.directory.path();
    tokio::task::spawn_blocking(move || search(&path, &query))
        .await
        .context("Не удалось завершить поиск файлов")?
}

fn search(root: &Path, query: &str) -> Result<(String, Value)> {
    ensure!(root.is_dir(), "Выбранная папка не найдена");
    let root = root.canonicalize().context("Выбранная папка недоступна")?;
    ensure!(
        root != home().canonicalize().unwrap_or_else(|_| home()) && root.parent().is_some(),
        "Для поиска нужна отдельная папка, а не весь домашний каталог"
    );
    let filters: Vec<_> = query.split_whitespace().collect();
    let mut paths = Vec::new();
    let mut limited = false;
    let mut skipped = 0;
    let started = Instant::now();
    let scan = WalkDir::new(&root)
        .max_depth(12)
        .follow_links(false)
        .sort_by_file_name()
        .into_iter()
        .filter_entry(|entry| {
            entry.depth() == 0 || !entry.file_name().to_string_lossy().starts_with('.')
        });
    for (index, entry) in scan.enumerate() {
        if index >= MAX_VISITED || started.elapsed() > Duration::from_secs(4) {
            limited = true;
            break;
        }
        let Ok(entry) = entry else {
            skipped += 1;
            continue;
        };
        if entry.file_type().is_file() {
            let name = normalize(&entry.file_name().to_string_lossy());
            if filters.iter().all(|word| name.contains(word)) {
                if paths.len() == MAX_RESULTS {
                    limited = true;
                    break;
                }
                paths.push(entry.into_path().to_string_lossy().into_owned());
            }
        }
    }
    let detail = if limited {
        format!("Найдено файлов: {} · поиск ограничен", paths.len())
    } else if skipped > 0 {
        format!("Найдено файлов: {} · часть папок недоступна", paths.len())
    } else if paths.is_empty() {
        "Совпадений не найдено".into()
    } else {
        format!("Найдено файлов: {}", paths.len())
    };
    Ok((
        detail,
        json!({"files": paths, "directory": root.to_string_lossy(), "limited": limited, "unreadable": skipped}),
    ))
}

fn normalize(value: &str) -> String {
    value.trim().to_lowercase().replace('ё', "е")
}

#[derive(Deserialize)]
#[serde(rename_all = "snake_case")]
enum AudioAction {
    Get,
    Set,
    Mute,
    Unmute,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct AudioArgs {
    action: AudioAction,
    percent: Option<u8>,
}

async fn system_audio(args: &str) -> Result<(String, Value)> {
    let args: AudioArgs = decode(args)?;
    let percent = match args.action {
        AudioAction::Set => Some(
            args.percent
                .filter(|percent| *percent <= 100)
                .context("Укажите громкость от 0 до 100")?,
        ),
        _ => None,
    };
    let sink = pactl(["get-default-sink"]).await?;
    let sink = sink.trim();
    ensure!(
        !sink.is_empty() && !sink.starts_with('-') && !sink.chars().any(char::is_whitespace),
        "Системное устройство вывода не определено"
    );

    let muted_target = match args.action {
        AudioAction::Get | AudioAction::Set => None,
        AudioAction::Mute => Some(true),
        AudioAction::Unmute => Some(false),
    };
    if let Some(percent) = percent {
        let value = format!("{percent}%");
        pactl(["set-sink-volume", sink, &value]).await?;
    }
    if let Some(mute) = muted_target {
        pactl(["set-sink-mute", sink, if mute { "1" } else { "0" }]).await?;
    }
    let state = audio_state(sink).await;
    let state = if percent.is_some() || muted_target.is_some() {
        state.context("Команда отправлена, но подтвердить состояние звука не удалось")?
    } else {
        state?
    };
    let levels = state.levels();
    if let Some(expected) = percent.map(u64::from) {
        ensure!(
            state.min_percent == expected && state.max_percent == expected,
            "Запрошено {expected}%, устройство сообщает {levels}"
        );
    }
    if let Some(expected) = muted_target {
        ensure!(
            state.muted == expected,
            "Устройство не подтвердило изменение режима звука"
        );
    }
    let detail = if state.muted {
        format!("Звук выключен · уровень {levels}")
    } else {
        format!("Громкость: {levels}")
    };
    Ok((
        detail,
        json!({
            "volume_percent": state.max_percent, "min_channel_percent": state.min_percent,
            "muted": state.muted, "output": "system_default"
        }),
    ))
}

struct AudioState {
    min_percent: u64,
    max_percent: u64,
    muted: bool,
}

impl AudioState {
    fn levels(&self) -> String {
        if self.min_percent == self.max_percent {
            format!("{}%", self.max_percent)
        } else {
            format!("{}–{}% по каналам", self.min_percent, self.max_percent)
        }
    }
}

async fn audio_state(sink: &str) -> Result<AudioState> {
    let data = pactl(["--format=json", "list", "sinks"]).await?;
    let sinks: Vec<Value> = serde_json::from_str(&data).context("Некорректное состояние звука")?;
    let output = sinks
        .iter()
        .find(|row| row["name"] == sink)
        .context("Устройство вывода больше недоступно")?;
    parse_audio_state(output)
}

fn parse_audio_state(output: &Value) -> Result<AudioState> {
    let channels = output["volume"]
        .as_object()
        .filter(|channels| !channels.is_empty())
        .context("Устройство не вернуло громкость")?;
    let mut min_percent = u64::MAX;
    let mut max_percent = 0;
    for channel in channels.values() {
        let raw = channel["value"]
            .as_u64()
            .and_then(|value| u32::try_from(value).ok())
            .context("Устройство не вернуло громкость канала")?;
        // В PulseAudio нормальная громкость одного канала равна 65536.
        let percent = (u64::from(raw) * 100 + 32768) / 65536;
        min_percent = min_percent.min(percent);
        max_percent = max_percent.max(percent);
    }
    let muted = output["mute"]
        .as_bool()
        .context("Устройство не вернуло режим звука")?;
    Ok(AudioState {
        min_percent,
        max_percent,
        muted,
    })
}

async fn pactl<const N: usize>(args: [&str; N]) -> Result<String> {
    let output = timeout(
        Duration::from_secs(4),
        Command::new("pactl")
            .args(args)
            .env("LC_ALL", "C")
            .stdin(Stdio::null())
            .stderr(Stdio::null())
            .kill_on_drop(true)
            .output(),
    )
    .await
    .context("Аудиосервер не ответил")?
    .context("Не удалось запустить pactl")?;
    ensure!(output.status.success(), "Аудиосервер не принял команду");
    String::from_utf8(output.stdout).context("Некорректный ответ аудиосервера")
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::{fs, os::unix::fs::symlink};

    #[test]
    fn searches_unicode_names_and_skips_hidden_files_and_links() {
        let fixture = tempfile::tempdir().unwrap();
        let outside = tempfile::tempdir().unwrap();
        let directory = fixture.path().join("Папка");
        fs::create_dir(&directory).unwrap();
        fs::write(directory.join("Отчёт за июнь.PDF"), b"").unwrap();
        fs::write(fixture.path().join(".отчет.pdf"), b"").unwrap();
        fs::write(outside.path().join("отчёт.pdf"), b"").unwrap();
        symlink(outside.path(), fixture.path().join("link")).unwrap();
        let (_, result) = search(fixture.path(), "отчет pdf").unwrap();
        let files = result["files"].as_array().unwrap();
        assert_eq!(files.len(), 1);
        assert!(files[0].as_str().unwrap().ends_with("Отчёт за июнь.PDF"));
    }

    #[tokio::test]
    async fn invalid_sound_request_is_rejected_before_accessing_pulse() {
        let config = tempfile::tempdir().unwrap();
        let report = Tools::new(config.path())
            .unwrap()
            .execute(
                "system_audio",
                r#"{"action":"set","percent":101}"#,
                None,
                true,
            )
            .await;
        assert!(!report.report.ok);
        assert!(report.report.detail.contains("от 0 до 100"));
    }

    #[test]
    fn volume_readback_reports_both_ends_of_the_channel_range() {
        let actual = parse_audio_state(&json!({"mute": false, "volume": {
            "front-left": {"value": 19661},
            "front-right": {"value": 13107}
        }}))
        .unwrap();
        assert_eq!(actual.min_percent, 20);
        assert_eq!(actual.max_percent, 30);
        assert_eq!(actual.levels(), "20–30% по каналам");
    }
}
