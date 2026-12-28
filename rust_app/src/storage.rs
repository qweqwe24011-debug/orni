use std::{
    collections::HashSet,
    env,
    fs::{self, DirBuilder, File, OpenOptions},
    io::{self, BufReader, BufWriter, Write},
    os::unix::fs::{DirBuilderExt, OpenOptionsExt},
    path::{Path, PathBuf},
    time::{SystemTime, UNIX_EPOCH},
};

use anyhow::{Context, Result, ensure};
use serde::{Deserialize, Serialize, de::DeserializeOwned};
use tempfile::NamedTempFile;
use uuid::Uuid;

use crate::desktop::ActionReport;

pub const MIN_CONTEXT: u32 = 1024;
pub const MAX_CONTEXT: u32 = 4_000_000;
const MAX_CHATS: usize = 200;

#[derive(Clone, Deserialize, Serialize)]
#[serde(default)]
pub struct Settings {
    pub model: String,
    pub num_ctx: u32,
    #[serde(alias = "ollama_batch_size")]
    pub llama_batch_size: u32,
    pub think: bool,
    pub wake_enabled: bool,
    pub api_base_url: String,
    pub api_key: String,
    pub api_model: String,
    pub tts_enabled: bool,
    pub tts_model: String,
    pub tts_length_scale: f32,
    pub tts_volume: f32,
    pub input_device: String,
    pub output_device: String,
}

impl Default for Settings {
    fn default() -> Self {
        Self {
            model: var_or("ORNIT_MODEL", "ornith-1.5:9b"),
            num_ctx: env::var("VOICE_ASSISTANT_NUM_CTX")
                .ok()
                .and_then(|value| value.parse().ok())
                .unwrap_or(32_768)
                .clamp(MIN_CONTEXT, MAX_CONTEXT),
            llama_batch_size: 0,
            think: enabled("VOICE_ASSISTANT_THINK"),
            wake_enabled: false,
            api_base_url: var_or("VOICE_ASSISTANT_API_BASE", ""),
            api_key: var_or("VOICE_ASSISTANT_API_KEY", ""),
            api_model: var_or("VOICE_ASSISTANT_API_MODEL", ""),
            tts_enabled: enabled("VOICE_ASSISTANT_TTS"),
            tts_model: var_or(
                "VOICE_ASSISTANT_TTS_MODEL",
                &home()
                    .join(".local/share/piper-voices/ru_RU-irina-medium.onnx")
                    .to_string_lossy(),
            ),
            tts_length_scale: env::var("VOICE_ASSISTANT_TTS_LENGTH_SCALE")
                .ok()
                .and_then(|value| value.parse().ok())
                .unwrap_or(1.0),
            tts_volume: 1.0,
            input_device: String::new(),
            output_device: String::new(),
        }
    }
}

fn enabled(key: &str) -> bool {
    matches!(
        var_or(key, "1").to_lowercase().as_str(),
        "1" | "true" | "yes" | "on"
    )
}

pub fn var_or(key: &str, default: &str) -> String {
    env::var(key).unwrap_or_else(|_| default.to_owned())
}

pub fn home() -> PathBuf {
    env::var_os("HOME")
        .map(PathBuf::from)
        .unwrap_or_else(|| PathBuf::from("."))
}

#[derive(Clone, Copy, PartialEq, Deserialize, Serialize)]
#[serde(rename_all = "lowercase")]
pub enum Role {
    User,
    Assistant,
}

#[derive(Clone, Deserialize, Serialize)]
pub struct Message {
    pub role: Role,
    pub content: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub stats: Option<Stats>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub actions: Vec<ActionReport>,
}

#[derive(Clone, Default, Deserialize, Serialize)]
pub struct Stats {
    pub tok_per_s: Option<f64>,
    pub elapsed_s: Option<f64>,
    pub eval_count: Option<u64>,
}

#[derive(Clone, Deserialize, Serialize)]
#[serde(default)]
pub struct Chat {
    pub id: String,
    pub title: String,
    pub created_at: f64,
    pub updated_at: f64,
    pub messages: Vec<Message>,
    pub context_used: u64,
}

impl Default for Chat {
    fn default() -> Self {
        let now = now();
        Self {
            id: Uuid::new_v4().simple().to_string(),
            title: String::new(),
            created_at: now,
            updated_at: now,
            messages: Vec::new(),
            context_used: 0,
        }
    }
}

impl Chat {
    pub fn push(
        &mut self,
        role: Role,
        content: String,
        stats: Option<Stats>,
        actions: Vec<ActionReport>,
    ) {
        if self.title.is_empty() && role == Role::User {
            let title = content.split_whitespace().collect::<Vec<_>>().join(" ");
            self.title = title.chars().take(44).collect();
            if title.chars().count() > 44 {
                self.title.push('…');
            }
        }
        self.messages.push(Message {
            role,
            content,
            stats,
            actions,
        });
        self.updated_at = now();
    }
}

fn now() -> f64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_secs_f64()
}

#[derive(Deserialize)]
#[serde(untagged)]
enum SavedChats {
    Versioned { chats: Vec<Chat> },
    List(Vec<Chat>),
}

#[derive(Serialize)]
struct ChatFile<'a> {
    version: u8,
    chats: &'a [Chat],
}

pub struct Store {
    root: PathBuf,
    _lock: File,
    pub settings: Settings,
    pub chats: Vec<Chat>,
}

impl Store {
    pub fn root(&self) -> &Path {
        &self.root
    }

    pub fn open() -> Result<Self> {
        let root = env::var_os("ORNIT_RUST_CONFIG")
            .map(PathBuf::from)
            .unwrap_or_else(|| {
                let config = env::var_os("XDG_CONFIG_HOME")
                    .map(PathBuf::from)
                    .unwrap_or_else(|| home().join(".config"));
                config.join("ornit-rust")
            });
        let legacy = home().join(".config/voice-assistant");
        let old_settings = env::var_os("VOICE_ASSISTANT_SETTINGS")
            .map(PathBuf::from)
            .unwrap_or_else(|| legacy.join("settings.json"));
        let old_chats = env::var_os("VOICE_ASSISTANT_CHATS")
            .map(PathBuf::from)
            .unwrap_or_else(|| legacy.join("chats.json"));
        Self::open_at(root, &old_settings, &old_chats)
    }

    fn open_at(root: PathBuf, old_settings: &Path, old_chats: &Path) -> Result<Self> {
        DirBuilder::new()
            .recursive(true)
            .mode(0o700)
            .create(&root)
            .with_context(|| format!("Не удалось открыть каталог {}", root.display()))?;
        let root = fs::canonicalize(root)?;
        for path in [old_settings, old_chats] {
            let parent = path
                .parent()
                .filter(|p| !p.as_os_str().is_empty())
                .unwrap_or(Path::new("."));
            ensure!(
                !matches!(fs::canonicalize(parent), Ok(legacy) if legacy == root),
                "Для Rust-версии выберите отдельный каталог настроек"
            );
        }
        let lock = OpenOptions::new()
            .write(true)
            .create(true)
            .truncate(false)
            .mode(0o600)
            .open(root.join(".lock"))?;
        lock.try_lock().context("Этот профиль Орнита уже открыт")?;

        let settings_path = root.join("settings.json");
        let (settings, import_settings) = load_or_import(&settings_path, old_settings)?;
        let mut settings: Settings = settings.unwrap_or_default();
        settings.num_ctx = settings.num_ctx.clamp(MIN_CONTEXT, MAX_CONTEXT);
        if settings.model.trim().is_empty() {
            settings.model = Settings::default().model;
        }

        let chats_path = root.join("chats.json");
        let (saved, import_chats) = load_or_import(&chats_path, old_chats)?;
        let mut chats = match saved {
            Some(SavedChats::Versioned { chats }) | Some(SavedChats::List(chats)) => chats,
            None => Vec::new(),
        };
        sort_chats(&mut chats);
        let mut ids = HashSet::new();
        chats.retain(|chat| {
            !chat.id.is_empty() && !chat.messages.is_empty() && ids.insert(chat.id.clone())
        });
        chats.truncate(MAX_CHATS);

        if import_settings {
            write_json(&settings_path, &settings)?;
        }
        if import_chats {
            write_json(
                &chats_path,
                &ChatFile {
                    version: 1,
                    chats: &chats,
                },
            )?;
        }
        Ok(Self {
            root,
            _lock: lock,
            settings,
            chats,
        })
    }

    pub fn save_settings(&mut self, settings: Settings) -> Result<()> {
        write_json(&self.root.join("settings.json"), &settings)?;
        self.settings = settings;
        Ok(())
    }

    pub fn save_chat(&mut self, chat: &Chat) -> Result<()> {
        let mut chats = self.chats.clone();
        chats.retain(|saved| saved.id != chat.id);
        chats.push(chat.clone());
        sort_chats(&mut chats);
        chats.truncate(MAX_CHATS);
        self.save_chats(chats)
    }

    pub fn delete_chat(&mut self, id: &str) -> Result<()> {
        let mut chats = self.chats.clone();
        chats.retain(|chat| chat.id != id);
        self.save_chats(chats)
    }

    fn save_chats(&mut self, chats: Vec<Chat>) -> Result<()> {
        write_json(
            &self.root.join("chats.json"),
            &ChatFile {
                version: 1,
                chats: &chats,
            },
        )?;
        self.chats = chats;
        Ok(())
    }
}

fn sort_chats(chats: &mut [Chat]) {
    chats.sort_by(|left, right| right.updated_at.total_cmp(&left.updated_at));
}

fn load_or_import<T: DeserializeOwned>(local: &Path, legacy: &Path) -> Result<(Option<T>, bool)> {
    match read_json(local)? {
        Some(data) => Ok((Some(data), false)),
        None => Ok((read_json(legacy)?, true)),
    }
}

pub(crate) fn read_json<T: DeserializeOwned>(path: &Path) -> Result<Option<T>> {
    let file = match File::open(path) {
        Ok(file) => file,
        Err(error) if error.kind() == io::ErrorKind::NotFound => return Ok(None),
        Err(error) => {
            return Err(error).with_context(|| format!("Не удалось открыть {}", path.display()));
        }
    };
    // Сообщение парсера может содержать часть локального конфига. Не включаем его.
    serde_json::from_reader(BufReader::new(file))
        .map(Some)
        .map_err(|_| anyhow::anyhow!("Не удалось прочитать формат {}", path.display()))
}

pub(crate) fn write_json(path: &Path, value: &impl Serialize) -> Result<()> {
    let write = || -> Result<()> {
        let mut file = NamedTempFile::new_in(path.parent().context("Нет каталога для файла")?)?;
        {
            let mut output = BufWriter::new(file.as_file_mut());
            serde_json::to_writer_pretty(&mut output, value)?;
            output.write_all(b"\n")?;
            output.flush()?;
        }
        file.as_file().sync_all()?;
        file.persist(path)?;
        Ok(())
    };
    write().with_context(|| format!("Не удалось сохранить {}", path.display()))
}

#[cfg(test)]
mod tests {
    use std::os::unix::fs::PermissionsExt;

    use super::*;

    #[test]
    fn imports_once_and_saves_a_private_copy() {
        let temp = tempfile::tempdir().unwrap();
        let settings = temp.path().join("settings.json");
        let chats = temp.path().join("chats.json");
        let root = temp.path().join("rust");
        let legacy =
            r#"{"model":"old:local","num_ctx":131072,"api_key":"sample","tts_enabled":false}"#;
        fs::write(&settings, legacy).unwrap();
        fs::write(&chats, r#"{"version":1,"chats":[{"id":"legacy","messages":[{"role":"user","content":"Привет"}]}]}"#).unwrap();

        let mut store = Store::open_at(root.clone(), &settings, &chats).unwrap();
        assert_eq!(store.settings.model, "old:local");
        assert!(!store.settings.tts_enabled);
        assert_eq!(store.chats[0].messages[0].content, "Привет");
        assert!(Store::open_at(root.clone(), &settings, &chats).is_err());
        let mut newer = store.settings.clone();
        newer.model = "new:local".into();
        store.save_settings(newer).unwrap();
        store.delete_chat("legacy").unwrap();
        assert_eq!(fs::read_to_string(&settings).unwrap(), legacy);
        let mode = fs::metadata(root.join("settings.json"))
            .unwrap()
            .permissions()
            .mode();
        assert_eq!(mode & 0o777, 0o600);
        drop(store);

        let reopened = Store::open_at(root, &settings, &chats).unwrap();
        assert_eq!(reopened.settings.model, "new:local");
        assert!(reopened.chats.is_empty());
    }
}
