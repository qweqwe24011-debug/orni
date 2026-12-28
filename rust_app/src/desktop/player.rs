use std::{
    fs::{self, Permissions},
    os::unix::fs::PermissionsExt,
    path::{Path, PathBuf},
    process::Stdio,
    sync::Arc,
    time::Duration,
};

use anyhow::{Context, Result, bail, ensure};
use gio::{AppInfo, AppLaunchContext};
use serde::Deserialize;
use serde_json::{Value, json};
use tokio::{
    io::{AsyncBufReadExt, AsyncReadExt, AsyncWriteExt, BufReader},
    net::UnixStream,
    process::{Child, Command},
    sync::Mutex,
    time::{sleep, timeout},
};
use walkdir::WalkDir;

use super::{ToolResult, decode, home, normalize};

pub fn schema() -> Value {
    super::schema(
        "music",
        "Встроенное воспроизведение из музыкальной папки «Орнита». search ищет название файла, play запускает выбранный трек, status/pause/resume/stop управляют им. Доступны только аудиофайлы, добавленные пользователем.",
        json!({"action":{"type":"string","enum":["search","play","status","pause","resume","stop"]},
            "track":{"type":"string","description":"Название файла или путь из результата search внутри музыкальной папки"}}),
        &["action"],
    )
}

#[derive(Clone, Default)]
pub struct Player(Arc<Mutex<Option<Playback>>>);

struct Playback {
    child: Child,
    runtime: tempfile::TempDir,
    track: String,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Request {
    action: Action,
    track: Option<String>,
}

#[derive(Deserialize)]
#[serde(rename_all = "snake_case")]
enum Action {
    Search,
    Play,
    Status,
    Pause,
    Resume,
    Stop,
}

impl Player {
    pub async fn execute(&self, args: &str) -> ToolResult {
        let args: Request = decode(args)?;
        let query = args.track.unwrap_or_default().trim().to_owned();
        ensure!(
            query.chars().count() <= 240,
            "Слишком длинное название трека"
        );
        if matches!(args.action, Action::Search | Action::Play) {
            let any_track = query.is_empty();
            let tracks = tokio::task::spawn_blocking(move || tracks(&query)).await??;
            if matches!(args.action, Action::Search) {
                let names: Vec<_> = tracks.into_iter().map(|(name, _)| name).collect();
                return Ok((
                    format!("В музыкальной папке найдено: {}", names.len()),
                    json!({"tracks":names}),
                ));
            }
            let (name, path) = match tracks.as_slice() {
                [] => bail!(
                    "В папке музыки нет такого трека. Добавьте аудиофайл: Настройки → Подключения → Папка музыки"
                ),
                [track] => track.clone(),
                [track, ..] if any_track => track.clone(),
                _ => bail!("Подходит несколько файлов. Укажите точное имя из результата поиска"),
            };
            let mut state = self.0.lock().await;
            if let Some(mut playing) = state.take() {
                playing.child.kill().await?;
            }
            let playback = Playback::start(name.clone(), &path).await?;
            *state = Some(playback);
            return Ok((
                format!("Воспроизводится «{name}»"),
                json!({"track":name,"status":"playing"}),
            ));
        }

        let mut state = self.0.lock().await;
        if let Some(playback) = state.as_mut()
            && (playback.child.try_wait()?.is_some() || playback.get("idle-active").await? == true)
        {
            *state = None;
        }
        let Some(playback) = state.as_mut() else {
            ensure!(
                matches!(args.action, Action::Status | Action::Stop),
                "Во встроенном плеере ничего не играет"
            );
            return Ok((
                "Во встроенном плеере ничего не играет".into(),
                json!({"status":"stopped"}),
            ));
        };
        if matches!(args.action, Action::Stop) {
            if let Some(mut playback) = state.take() {
                playback.child.kill().await?;
            }
            return Ok((
                "Воспроизведение остановлено".into(),
                json!({"status":"stopped"}),
            ));
        }
        let expected = match args.action {
            Action::Pause => Some(true),
            Action::Resume => Some(false),
            _ => None,
        };
        if let Some(pause) = expected {
            playback
                .call(json!(["set_property", "pause", pause]))
                .await?;
        }
        let paused = playback
            .get("pause")
            .await?
            .as_bool()
            .context("Не удалось прочитать состояние плеера")?;
        ensure!(
            expected.is_none_or(|expected| expected == paused),
            "Плеер не подтвердил действие"
        );
        let (detail, status) = if paused {
            ("Пауза", "paused")
        } else {
            ("Воспроизводится", "playing")
        };
        Ok((
            format!("{detail}: {}", playback.track),
            json!({"status":status,"track":playback.track}),
        ))
    }
}

fn library() -> Result<PathBuf> {
    let root = std::env::var_os("ORNIT_MUSIC_DIR")
        .map(PathBuf::from)
        .unwrap_or_else(|| {
            std::env::var_os("XDG_DATA_HOME")
                .map(PathBuf::from)
                .unwrap_or_else(|| home().join(".local/share"))
                .join("ornit/music")
        });
    fs::create_dir_all(&root).context("Не удалось открыть папку музыки")?;
    root.canonicalize().context("Папка музыки недоступна")
}

pub fn open_folder() -> Result<()> {
    let url = reqwest::Url::from_directory_path(library()?)
        .map_err(|_| anyhow::anyhow!("Некорректный путь к музыке"))?;
    AppInfo::launch_default_for_uri(url.as_str(), None::<&AppLaunchContext>)?;
    Ok(())
}

fn tracks(query: &str) -> Result<Vec<(String, PathBuf)>> {
    let root = library()?;
    let query = normalize(query);
    let mut found = Vec::new();
    for entry in WalkDir::new(&root)
        .max_depth(8)
        .follow_links(false)
        .sort_by_file_name()
        .into_iter()
        .filter_entry(|entry| {
            entry.depth() == 0 || !entry.file_name().to_string_lossy().starts_with('.')
        })
        .take(15_000)
        .flatten()
    {
        if !entry.file_type().is_file() {
            continue;
        }
        let path = entry.into_path();
        let Some(ext) = path.extension().and_then(|ext| ext.to_str()) else {
            continue;
        };
        if !matches!(
            ext.to_ascii_lowercase().as_str(),
            "mp3" | "flac" | "opus" | "ogg" | "wav" | "m4a" | "aac" | "aiff"
        ) {
            continue;
        }
        let Some(name) = path.strip_prefix(&root).ok().and_then(Path::to_str) else {
            continue;
        };
        if normalize(name) == query {
            return Ok(vec![(name.to_owned(), path)]);
        }
        if found.len() < 20 && normalize(name).contains(&query) {
            found.push((name.to_owned(), path));
        }
    }
    Ok(found)
}

impl Playback {
    async fn start(track: String, path: &Path) -> Result<Self> {
        let runtime = tempfile::Builder::new()
            .prefix("ornit-mpv-")
            .permissions(Permissions::from_mode(0o700))
            .tempdir()?;
        let socket = runtime.path().join("player.sock");
        let bundled = home().join(".local/opt/ornit-mpv");
        let mut command = if let Some(program) = std::env::var_os("ORNIT_MPV") {
            Command::new(program)
        } else if bundled.join("mpv").is_file() {
            let mut command = Command::new(bundled.join("mpv"));
            command.env("LD_LIBRARY_PATH", bundled.join("lib"));
            command
        } else {
            Command::new("mpv")
        };
        command
            .args([
                "--no-config",
                "--load-scripts=no",
                "--no-video",
                "--audio-display=no",
                "--no-terminal",
                "--idle=yes",
                "--ytdl=no",
                "--access-references=no",
                "--load-unsafe-playlists=no",
                "--demuxer-lavf-o=protocol_whitelist=file",
            ])
            .arg(format!("--input-ipc-server={}", socket.display()))
            .arg("--")
            .arg(path)
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .kill_on_drop(true);
        let parent = std::process::id() as libc::pid_t;
        // SAFETY: only async-signal-safe system calls run here, before exec.
        unsafe {
            command.pre_exec(move || {
                if libc::prctl(libc::PR_SET_PDEATHSIG, libc::SIGTERM, 0, 0, 0) != 0 {
                    return Err(std::io::Error::last_os_error());
                }
                if libc::getppid() != parent {
                    return Err(std::io::Error::from_raw_os_error(libc::ECANCELED));
                }
                Ok(())
            });
        }
        let child = command
            .spawn()
            .context("Не удалось запустить встроенный плеер mpv")?;
        let mut playback = Self {
            child,
            runtime,
            track,
        };
        timeout(Duration::from_secs(6), async {
            loop {
                ensure!(
                    playback.child.try_wait()?.is_none(),
                    "mpv не открыл аудиофайл"
                );
                if playback
                    .get("pause")
                    .await
                    .is_ok_and(|value| value == false)
                    && playback
                        .get("idle-active")
                        .await
                        .is_ok_and(|value| value == false)
                {
                    return Ok::<_, anyhow::Error>(());
                }
                sleep(Duration::from_millis(80)).await;
            }
        })
        .await
        .context(
            "Плеер не подтвердил начало воспроизведения. Проверьте файл и аудиоустройство",
        )??;
        Ok(playback)
    }

    async fn get(&self, property: &str) -> Result<Value> {
        self.call(json!(["get_property", property])).await
    }

    async fn call(&self, command: Value) -> Result<Value> {
        timeout(Duration::from_secs(1), async {
            let mut stream = UnixStream::connect(self.runtime.path().join("player.sock")).await?;
            let wire = json!({"command":command,"request_id":1}).to_string() + "\n";
            stream.write_all(wire.as_bytes()).await?;
            let mut lines = BufReader::new(stream.take(16_384)).lines();
            while let Some(line) = lines.next_line().await? {
                let value: Value = serde_json::from_str(&line)?;
                if value["request_id"] == 1 {
                    ensure!(value["error"] == "success", "Плеер не подтвердил команду");
                    return Ok(value["data"].clone());
                }
            }
            bail!("Плеер не ответил")
        })
        .await
        .context("Плеер не ответил вовремя")?
    }
}
