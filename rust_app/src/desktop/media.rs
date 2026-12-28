use std::{
    cell::RefCell,
    io::{Read, Write},
    path::Path,
    rc::Rc,
    thread,
    time::{Duration, Instant},
};

use anyhow::{Context, Result, bail, ensure};
use gio::{
    AppInfo, AppLaunchContext, Cancellable, NetworkAddress, SocketClient, TlsCertificate,
    TlsCertificateFlags, TlsClientConnection, prelude::*,
};
use prost::Message;
use serde::Deserialize;
use serde_json::{Value, json};
use tokio::{process::Command, time::timeout};

use super::{ToolResult, bounded_output, decode, schema};

pub fn schemas() -> [Value; 2] {
    [
        schema(
            "music",
            "Открыть VK Музыку, Яндекс Музыку, YouTube или YouTube Music в браузере. Status, pause и resume работают с уже выбранным треком в открытом плеере MPRIS. Не ищет и не загружает треки.",
            json!({"action":{"type":"string","enum":["open","status","pause","resume"]},
                "service":{"type":"string","enum":["vk","yandex","youtube","youtube_music"]},
                "player":{"type":"string","description":"Точный ID открытого плеера из ответа status"}}),
            &["action"],
        ),
        schema(
            "tv",
            "Управлять зарегистрированным Chromecast «Мансарда»: статус, громкость, выключение/включение звука, пауза или продолжение текущей трансляции. Не запускает новую трансляцию.",
            json!({"action":{"type":"string","enum":["status","volume","mute","unmute","pause","resume"]},
                "percent":{"type":"integer","minimum":0,"maximum":100}}),
            &["action"],
        ),
    ]
}

#[derive(Deserialize)]
#[serde(rename_all = "snake_case")]
enum MusicAction {
    Open,
    Status,
    Pause,
    Resume,
}

#[derive(Deserialize)]
#[serde(rename_all = "snake_case")]
enum Service {
    Vk,
    Yandex,
    Youtube,
    YoutubeMusic,
}

impl Service {
    fn page(&self) -> (&'static str, &'static str) {
        match self {
            Self::Vk => ("VK Музыка", "https://vk.com/music"),
            Self::Yandex => ("Яндекс Музыка", "https://music.yandex.ru/"),
            Self::Youtube => ("YouTube", "https://www.youtube.com/"),
            Self::YoutubeMusic => ("YouTube Music", "https://music.youtube.com/"),
        }
    }
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Music {
    action: MusicAction,
    service: Option<Service>,
    player: Option<String>,
}

pub async fn music(raw: &str) -> ToolResult {
    let args: Music = decode(raw)?;
    if matches!(args.action, MusicAction::Open) {
        let (name, url) = args.service.context("Выберите музыкальный сервис")?.page();
        tokio::task::spawn_blocking(move || {
            AppInfo::launch_default_for_uri(url, None::<&AppLaunchContext>)
        })
        .await?
        .context("Не удалось открыть браузер")?;
        return Ok((
            format!("Открытие «{name}» передано браузеру"),
            json!({"service":name}),
        ));
    }
    let players = player_list().await?;
    if matches!(args.action, MusicAction::Status) && args.player.is_none() {
        let mut data = Vec::new();
        for player in players.into_iter().take(8) {
            if let Ok(status) = player_command(&player, "status").await {
                data.push(json!({"id":player,"status":status}));
            }
        }
        return Ok((
            format!("Доступно открытых плееров: {}", data.len()),
            json!({"players":data}),
        ));
    }
    let chosen = if let Some(id) = args.player.as_deref() {
        players
            .iter()
            .find(|player| player.as_str() == id)
            .context("Открытый плеер с таким ID не найден")?
    } else {
        ensure!(
            players.len() == 1,
            "Проверьте статус и укажите ID нужного открытого плеера"
        );
        &players[0]
    };
    let current = player_command(chosen, "status").await?;
    let expected = match args.action {
        MusicAction::Pause => Some(("pause", "Paused")),
        MusicAction::Resume => Some(("play", "Playing")),
        MusicAction::Status => None,
        MusicAction::Open => unreachable!(),
    };
    let status = if let Some((command, expected)) = expected {
        if current != expected {
            ensure!(
                matches!(current.as_str(), "Paused" | "Playing"),
                "Сначала выберите трек в плеере"
            );
            player_command(chosen, command).await?;
        }
        let result = player_command(chosen, "status").await?;
        ensure!(
            result == expected,
            "Плеер ещё не подтвердил состояние: {result}"
        );
        result
    } else {
        current
    };
    let label = match status.as_str() {
        "Playing" => "Воспроизведение",
        "Paused" => "Пауза",
        _ => "Воспроизведение остановлено",
    };
    Ok((label.into(), json!({"player":chosen,"status":status})))
}

async fn player_list() -> Result<Vec<String>> {
    let mut command = Command::new("playerctl");
    command.arg("--list-all").kill_on_drop(true);
    let bytes = match timeout(Duration::from_secs(2), command.output())
        .await
        .context("playerctl не ответил")?
    {
        Ok(output) if output.status.success() => output.stdout,
        Ok(output) if String::from_utf8_lossy(&output.stderr).contains("No players found") => {
            return Ok(Vec::new());
        }
        _ => bail!("Не удалось запустить playerctl"),
    };
    Ok(String::from_utf8_lossy(&bytes)
        .lines()
        .map(str::trim)
        .filter(|name| {
            !name.is_empty()
                && name.len() <= 160
                && !name.starts_with('-')
                && name
                    .chars()
                    .all(|c| c.is_ascii_alphanumeric() || "_-.".contains(c))
        })
        .map(str::to_owned)
        .collect())
}

async fn player_command(player: &str, operation: &str) -> Result<String> {
    let mut command = Command::new("playerctl");
    command.args(["--player", player, operation]);
    let result = bounded_output(command, Duration::from_secs(2), 1024).await?;
    Ok(String::from_utf8_lossy(&result).trim().to_owned())
}

const HOST: &str = "192.168.1.126";
const CREDENTIAL_FILE: &str = "mansarda.pem";
const RECEIVER: &str = "receiver-0";
const SENDER: &str = "sender-0";
const CONNECTION: &str = "urn:x-cast:com.google.cast.tp.connection";
const HEARTBEAT: &str = "urn:x-cast:com.google.cast.tp.heartbeat";
const RECEIVER_MEDIA: &str = "urn:x-cast:com.google.cast.media";
const RECEIVER_CONTROL: &str = "urn:x-cast:com.google.cast.receiver";

pub async fn pair_tv(config: &Path) -> Result<()> {
    let path = config.join(CREDENTIAL_FILE);
    timeout(
        Duration::from_secs(15),
        tokio::task::spawn_blocking(move || {
            let io = tv_connection()?;
            let observed = Rc::new(RefCell::new(None));
            let callback = observed.clone();
            io.connect_accept_certificate(move |_, cert, errors| {
                let pairing = TlsCertificateFlags::UNKNOWN_CA | TlsCertificateFlags::BAD_IDENTITY;
                if (errors - pairing).is_empty() {
                    callback.replace(Some(cert.clone()));
                }
                false
            });
            let cert = if io.handshake(Cancellable::NONE).is_ok() {
                io.peer_certificate()
            } else {
                observed.take()
            }
            .context("Не удалось получить действующий сертификат «Мансарды»")?;
            let pem = cert
                .certificate_pem()
                .context("У телевизора нет сертификата в PEM")?;
            let mut staged =
                tempfile::NamedTempFile::new_in(path.parent().context("Нет папки настроек")?)?;
            staged.write_all(pem.as_bytes())?;
            staged.as_file().sync_all()?;
            Cast::connect(staged.path())?.receiver_status()?;
            staged.persist(path)?;
            Ok(())
        }),
    )
    .await
    .context("Привязка телевизора не завершилась вовремя")??
}

fn tv_connection() -> Result<TlsClientConnection> {
    let socket = SocketClient::new();
    socket.set_enable_proxy(false);
    socket.set_timeout(3);
    let identity = NetworkAddress::new(HOST, 8009);
    let stream = SocketClientExt::connect(&socket, &identity, Cancellable::NONE)
        .context("Chromecast недоступен в локальной сети")?;
    Ok(TlsClientConnection::new(&stream, Some(&identity))?)
}

#[derive(Deserialize)]
#[serde(rename_all = "snake_case")]
enum TvAction {
    Status,
    Volume,
    Mute,
    Unmute,
    Pause,
    Resume,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Tv {
    action: TvAction,
    percent: Option<u8>,
}

pub async fn tv(raw: &str, config: &Path) -> ToolResult {
    let args: Tv = decode(raw)?;
    let expected_level = if matches!(args.action, TvAction::Volume) {
        Some(
            args.percent
                .filter(|&x| x <= 100)
                .context("Укажите громкость от 0 до 100")?,
        )
    } else {
        None
    };
    let pin = config.join(CREDENTIAL_FILE);
    timeout(
        Duration::from_secs(16),
        tokio::task::spawn_blocking(move || {
            let mut cast = Cast::connect(&pin)?;
            let expected_mute = match args.action {
                TvAction::Mute => Some(true),
                TvAction::Unmute => Some(false),
                _ => None,
            };
            if let Some(level) = expected_level {
                cast.request(
                    RECEIVER,
                    RECEIVER_CONTROL,
                    json!({"type":"SET_VOLUME","volume":{"level":f32::from(level)/100.0}}),
                    "RECEIVER_STATUS",
                )?;
            } else if let Some(muted) = expected_mute {
                cast.request(
                    RECEIVER,
                    RECEIVER_CONTROL,
                    json!({"type":"SET_VOLUME","volume":{"muted":muted}}),
                    "RECEIVER_STATUS",
                )?;
            }

            let mut state = cast.receiver_status()?;
            for _ in 0..3 {
                if state.matches(expected_level, expected_mute) {
                    break;
                }
                thread::sleep(Duration::from_millis(200));
                state = cast.receiver_status()?;
            }
            ensure!(
                state.matches(expected_level, expected_mute),
                "Телевизор не подтвердил изменение громкости"
            );
            let (volume, muted) = (state.volume, state.muted);
            let app = state.status["applications"]
                .as_array()
                .and_then(|apps| apps.first());
            let mut player = None;
            let wants_playback = matches!(args.action, TvAction::Pause | TvAction::Resume);
            if wants_playback {
                let transport = app
                    .and_then(|app| app["transportId"].as_str())
                    .context("На телевизоре нет активной трансляции")?;
                cast.send(transport, CONNECTION, &json!({"type":"CONNECT"}))?;
                let media = cast.request(
                    transport,
                    RECEIVER_MEDIA,
                    json!({"type":"GET_STATUS"}),
                    "MEDIA_STATUS",
                )?;
                let session = media["status"]
                    .as_array()
                    .and_then(|rows| rows.first())
                    .and_then(|row| row["mediaSessionId"].as_i64())
                    .context("У телевизора нет выбранного медиа")?;
                let (command, expected) = if matches!(args.action, TvAction::Pause) {
                    ("PAUSE", "PAUSED")
                } else {
                    ("PLAY", "PLAYING")
                };
                let result = cast.request(
                    transport,
                    RECEIVER_MEDIA,
                    json!({"type":command,"mediaSessionId":session}),
                    "MEDIA_STATUS",
                )?;
                player = result["status"]
                    .as_array()
                    .and_then(|rows| rows.first())
                    .and_then(|row| row["playerState"].as_str())
                    .map(str::to_owned);
                ensure!(
                    player.as_deref() == Some(expected),
                    "Телевизор не подтвердил состояние воспроизведения"
                );
            }
            let detail = if let Some(player) = &player {
                format!(
                    "Мансарда: {}",
                    if player == "PAUSED" {
                        "пауза"
                    } else {
                        "воспроизведение"
                    }
                )
            } else if let Some(percent) = volume {
                format!(
                    "Мансарда: громкость {percent}%{}",
                    if muted == Some(true) {
                        " · звук выключен"
                    } else {
                        ""
                    }
                )
            } else {
                "Мансарда: Chromecast на связи".into()
            };
            Ok((
                detail,
                json!({"device":"Мансарда","volume_percent":volume,"muted":muted,
            "app":app.and_then(|app|app["displayName"].as_str()),"state":player}),
            ))
        }),
    )
    .await
    .context("Телевизор не ответил вовремя")?
    .context("Не удалось завершить запрос Chromecast")?
}

#[derive(Clone, PartialEq, Message)]
struct Envelope {
    #[prost(int32, required, tag = "1")]
    protocol_version: i32,
    #[prost(string, required, tag = "2")]
    source_id: String,
    #[prost(string, required, tag = "3")]
    destination_id: String,
    #[prost(string, required, tag = "4")]
    namespace: String,
    #[prost(int32, required, tag = "5")]
    payload_type: i32,
    #[prost(string, optional, tag = "6")]
    payload_utf8: Option<String>,
}

struct Cast {
    io: TlsClientConnection,
    request_id: u32,
}

struct ReceiverStatus {
    volume: Option<u8>,
    muted: Option<bool>,
    status: Value,
}

impl ReceiverStatus {
    fn matches(&self, volume: Option<u8>, mute: Option<bool>) -> bool {
        volume.is_none_or(|level| Some(level) == self.volume)
            && mute.is_none_or(|muted| Some(muted) == self.muted)
    }
}

impl Cast {
    fn connect(pin: &Path) -> Result<Self> {
        let pinned = TlsCertificate::from_file(pin)
            .context("Нет сохранённого сертификата телевизора «Мансарда»")?;
        let io = tv_connection()?;
        let expected = pinned.clone();
        io.connect_accept_certificate(move |_, presented, errors| {
            // A registered Cast receiver uses a self-signed certificate with a device name.
            // Trust only the exact paired certificate; all other validation errors still fail.
            let pairing = TlsCertificateFlags::UNKNOWN_CA | TlsCertificateFlags::BAD_IDENTITY;
            (errors - pairing).is_empty() && presented.is_same(&expected)
        });
        io.handshake(Cancellable::NONE)
            .context("Сертификат «Мансарды» не совпал или истёк. Откройте Настройки → Звук и голос → Привязать ТВ")?;
        ensure!(
            io.peer_certificate()
                .is_some_and(|cert| cert.is_same(&pinned)),
            "Сертификат телевизора изменился"
        );
        let cast = Self { io, request_id: 0 };
        cast.send(RECEIVER, CONNECTION, &json!({"type":"CONNECT"}))?;
        Ok(cast)
    }

    fn send(&self, to: &str, namespace: &str, payload: &Value) -> Result<()> {
        let frame = Envelope {
            protocol_version: 0,
            source_id: SENDER.into(),
            destination_id: to.into(),
            namespace: namespace.into(),
            payload_type: 0,
            payload_utf8: Some(payload.to_string()),
        }
        .encode_to_vec();
        let mut output = self.io.output_stream().into_write();
        output.write_all(&(frame.len() as u32).to_be_bytes())?;
        output.write_all(&frame)?;
        output.flush()?;
        Ok(())
    }

    fn request(
        &mut self,
        to: &str,
        namespace: &str,
        mut body: Value,
        expected: &str,
    ) -> Result<Value> {
        self.request_id += 1;
        body["requestId"] = json!(self.request_id);
        self.send(to, namespace, &body)?;
        let now = Instant::now();
        let mut input = self.io.input_stream().into_read();
        while now.elapsed() < Duration::from_secs(4) {
            let mut size = [0; 4];
            input
                .read_exact(&mut size)
                .context("Chromecast не прислал ответ")?;
            let size = u32::from_be_bytes(size) as usize;
            ensure!(
                (1..=128 * 1024).contains(&size),
                "Некорректная длина ответа Chromecast"
            );
            let mut frame = vec![0; size];
            input.read_exact(&mut frame)?;
            let frame = Envelope::decode(&frame[..])?;
            let Some(text) = frame.payload_utf8 else {
                continue;
            };
            let payload: Value = serde_json::from_str(&text)?;
            if frame.namespace == HEARTBEAT && payload["type"] == "PING" {
                self.send(&frame.source_id, HEARTBEAT, &json!({"type":"PONG"}))?;
            } else if frame.namespace == namespace && payload["requestId"] == self.request_id {
                ensure!(payload["type"] == expected, "Chromecast отклонил действие");
                return Ok(payload);
            }
        }
        bail!("Chromecast не подтвердил действие вовремя")
    }

    fn receiver_status(&mut self) -> Result<ReceiverStatus> {
        let mut reply = self.request(
            RECEIVER,
            RECEIVER_CONTROL,
            json!({"type":"GET_STATUS"}),
            "RECEIVER_STATUS",
        )?;
        let status = reply["status"].take();
        let volume = &status["volume"];
        Ok(ReceiverStatus {
            volume: volume["level"]
                .as_f64()
                .filter(|level| (0.0..=1.0).contains(level))
                .map(|level| (level * 100.0).round() as u8),
            muted: volume["muted"].as_bool(),
            status,
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[tokio::test]
    #[ignore = "requires registered Chromecast in the local network"]
    async fn reads_registered_receiver() {
        let dir = crate::storage::home().join(".config/ornit-rust");
        let (_, result) = tv(r#"{"action":"status"}"#, &dir).await.unwrap();
        assert_eq!(result["device"], "Мансарда");
        let percent = result["volume_percent"].as_u64().unwrap();
        let (_, confirmed) = tv(
            &json!({"action":"volume","percent":percent}).to_string(),
            &dir,
        )
        .await
        .unwrap();
        assert_eq!(confirmed["volume_percent"], percent);
    }
}
