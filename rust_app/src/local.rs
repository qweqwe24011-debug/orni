use std::{
    fs, io,
    os::unix::fs::PermissionsExt,
    path::{Path, PathBuf},
    process::Stdio,
    sync::Arc,
    time::Duration,
};

use anyhow::{Context, Result, ensure};
use reqwest::Url;
use tempfile::TempDir;
use tokio::{
    io::{AsyncBufReadExt, BufReader},
    process::{Child, Command},
    sync::Mutex,
    time::{sleep, timeout},
};

use crate::{
    desktop::ModelLogs,
    storage::{Settings, home},
};

pub const CHAT_URL: &str = "http://localhost/v1/chat/completions";
const LOAD_TIMEOUT: Duration = Duration::from_secs(180);

#[derive(Clone)]
pub struct Local {
    running: Arc<Mutex<Option<Running>>>,
    logs: ModelLogs,
}

#[derive(PartialEq)]
struct Launch {
    model: String,
    context: u32,
    batch: u32,
    think: bool,
}

struct Running {
    launch: Launch,
    child: Child,
    http: reqwest::Client,
    _runtime: TempDir,
}

pub fn models_dir() -> PathBuf {
    std::env::var_os("ORNIT_MODELS_DIR")
        .map(PathBuf::from)
        .unwrap_or_else(|| {
            std::env::var_os("XDG_DATA_HOME")
                .map(PathBuf::from)
                .unwrap_or_else(|| home().join(".local/share"))
                .join("ornit/models")
        })
}

pub fn models() -> Result<Vec<String>> {
    let dir = models_dir();
    fs::create_dir_all(&dir).context("Не удалось открыть папку моделей GGUF")?;
    let mut models = Vec::new();
    for file in fs::read_dir(dir)? {
        let path = file?.path();
        if let Some(name) = path
            .file_name()
            .and_then(|name| name.to_str())
            .and_then(|name| name.strip_suffix(".gguf"))
            .filter(|name| {
                !name.ends_with(".mmproj") && !name.starts_with('.') && !name.starts_with("api:")
            })
            && path.is_file()
        {
            models.push(name.to_owned());
        }
    }
    models.sort_unstable();
    Ok(models)
}

fn model_paths(model: &str) -> Result<(PathBuf, Option<PathBuf>)> {
    ensure!(
        !model.starts_with('.')
            && !model.ends_with(".mmproj")
            && Path::new(model)
                .file_name()
                .is_some_and(|name| name == model),
        "Выберите модель GGUF из списка"
    );
    let dir = models_dir();
    let weights = dir.join(format!("{model}.gguf"));
    ensure!(
        weights.is_file(),
        "Модель «{model}» не найдена в папке GGUF"
    );
    let projector = dir.join(format!("{model}.mmproj.gguf"));
    Ok((weights, projector.is_file().then_some(projector)))
}

pub fn supports_vision(model: &str) -> Result<bool> {
    Ok(model_paths(model)?.1.is_some())
}

pub fn open_models_folder() -> Result<()> {
    let dir = models_dir();
    fs::create_dir_all(&dir).context("Не удалось открыть папку моделей GGUF")?;
    let uri = Url::from_directory_path(dir.canonicalize()?)
        .map_err(|_| anyhow::anyhow!("Некорректный путь к папке моделей"))?;
    gio::AppInfo::launch_default_for_uri(uri.as_str(), None::<&gio::AppLaunchContext>)?;
    Ok(())
}

impl Local {
    pub fn new(logs: ModelLogs) -> Self {
        Self {
            running: Arc::new(Mutex::new(None)),
            logs,
        }
    }

    pub async fn client(&self, settings: &Settings, model: &str) -> Result<reqwest::Client> {
        let launch = Launch {
            model: model.to_owned(),
            context: settings.num_ctx,
            batch: settings.llama_batch_size,
            think: settings.think,
        };
        let mut active = self.running.lock().await;
        if let Some(running) = active.as_mut()
            && running.launch == launch
            && running.child.try_wait()?.is_none()
        {
            return Ok(running.http.clone());
        }
        if let Some(mut previous) = active.take() {
            previous
                .child
                .kill()
                .await
                .context("Не удалось остановить предыдущую модель")?;
        }
        let running = Running::start(launch, self.logs.clone()).await?;
        let http = running.http.clone();
        *active = Some(running);
        Ok(http)
    }
}

impl Running {
    async fn start(launch: Launch, logs: ModelLogs) -> Result<Self> {
        let (weights, projector) = model_paths(&launch.model)?;
        let runtime = tempfile::Builder::new()
            .prefix("ornit-llama-")
            .permissions(fs::Permissions::from_mode(0o700))
            .tempdir()?;
        let socket = runtime.path().join("llama.sock");
        let http = reqwest::Client::builder()
            .unix_socket(socket.as_path())
            .no_proxy()
            .redirect(reqwest::redirect::Policy::none())
            .timeout(Duration::from_secs(600))
            .build()?;
        let mut command = server_command()?;
        let parent = std::process::id() as libc::pid_t;
        // Kill the inference process even if the desktop process exits without running Drop.
        // SAFETY: the hook only calls async-signal-safe system calls before exec.
        unsafe {
            command.pre_exec(move || {
                if libc::prctl(libc::PR_SET_PDEATHSIG, libc::SIGTERM, 0, 0, 0) != 0 {
                    return Err(io::Error::last_os_error());
                }
                if libc::getppid() != parent {
                    return Err(io::Error::from_raw_os_error(libc::ECANCELED));
                }
                Ok(())
            });
        }
        command
            .arg("--model")
            .arg(weights)
            .arg("--host")
            .arg(&socket)
            .args([
                "--ctx-size",
                &launch.context.to_string(),
                "--alias",
                &launch.model,
            ])
            .args(["--parallel", "1", "--no-kv-offload", "--fit-target", "512"])
            .args([
                "--reasoning-format",
                "deepseek",
                "--reasoning",
                if launch.think { "auto" } else { "off" },
            ])
            .args(["--no-webui", "--log-verbosity", "2"]);
        if launch.batch > 0 {
            command.args([
                "--batch-size",
                &launch.batch.to_string(),
                "--ubatch-size",
                &launch.batch.min(512).to_string(),
            ]);
        }
        if let Some(projector) = projector {
            command.arg("--mmproj").arg(projector);
        }
        let mut child = command
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::piped())
            .kill_on_drop(true)
            .spawn()
            .context("Не удалось запустить llama-server. Проверьте установку llama.cpp")?;
        if let Some(stderr) = child.stderr.take() {
            tokio::spawn(async move {
                let mut lines = BufReader::new(stderr).lines();
                while let Ok(Some(line)) = lines.next_line().await {
                    logs.observe(&line);
                }
            });
        }
        timeout(LOAD_TIMEOUT, async {
            loop {
                ensure!(
                    child.try_wait()?.is_none(),
                    "llama-server не загрузил модель «{}». Проверьте GGUF, контекст и доступную память",
                    launch.model
                );
                if http.get("http://localhost/health").timeout(Duration::from_secs(1)).send()
                    .await.is_ok_and(|response| response.status().is_success())
                {
                    return Ok::<_, anyhow::Error>(());
                }
                sleep(Duration::from_millis(250)).await;
            }
        }).await.context("llama-server не завершил загрузку модели вовремя")??;
        Ok(Self {
            launch,
            child,
            http,
            _runtime: runtime,
        })
    }
}

fn server_command() -> Result<Command> {
    let bundled = home().join(".local/opt/llama.cpp/llama-server");
    let program = std::env::var_os("ORNIT_LLAMA_SERVER")
        .map(PathBuf::from)
        .unwrap_or_else(|| {
            if bundled.is_file() {
                bundled
            } else {
                PathBuf::from("llama-server")
            }
        });
    let mut command = Command::new(&program);
    for (name, _) in std::env::vars_os() {
        if name.to_string_lossy().starts_with("LLAMA_ARG_") || name == "LLAMA_API_KEY" {
            command.env_remove(name);
        }
    }
    if let Some(dir) = program.parent().filter(|dir| !dir.as_os_str().is_empty()) {
        let existing = std::env::var_os("LD_LIBRARY_PATH").unwrap_or_default();
        let libraries = std::iter::once(dir.to_owned())
            .chain(std::env::split_paths(&existing).filter(|path| !path.as_os_str().is_empty()));
        command.env("LD_LIBRARY_PATH", std::env::join_paths(libraries)?);
    }
    Ok(command)
}
