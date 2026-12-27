use std::{
    f32::consts::TAU,
    io::Write,
    path::{Path, PathBuf},
    process::Stdio,
    time::Duration,
};

use anyhow::{Context, Result, bail, ensure};
use serde_json::Value;
use tempfile::{Builder, NamedTempFile};
use tokio::{
    io::{AsyncReadExt, AsyncWriteExt},
    process::{Child, Command},
    sync::oneshot,
    time::timeout,
};

use crate::storage::{Settings, home, var_or};

const SAMPLE_RATE: u32 = 16_000;
const FRAME_BYTES: usize = 960;
const MAX_BYTES: u64 = 60 * SAMPLE_RATE as u64 * 2;
const MIN_BYTES: usize = SAMPLE_RATE as usize / 2;
const STT_MODEL: &str = "handy-computer/gigaam-v3-e2e-rnnt-gguf/gigaam-v3-e2e-rnnt-Q8_0.gguf";
const WAKE_VARIANTS: &[&str] = &[
    "орнид",
    "арнит",
    "арнид",
    "орнет",
    "орнэт",
    "орни",
    "оринт",
    "орныт",
    "орнат",
    "ардит",
    "ордит",
    "арвит",
    "орвит",
    "арлит",
    "орлит",
    "онрит",
    "ornit",
    "hornit",
];

pub type Devices = Vec<(String, String)>;

pub async fn devices(kind: &str) -> Result<Devices> {
    let output = timeout(
        Duration::from_secs(3),
        Command::new("pactl")
            .args(["--format=json", "list", kind])
            .stderr(Stdio::null())
            .kill_on_drop(true)
            .output(),
    )
    .await
    .context("PipeWire/PulseAudio не ответил")?
    .context("Не удалось запустить pactl")?;
    ensure!(
        output.status.success(),
        "Не удалось получить список аудиоустройств"
    );
    let rows: Vec<Value> =
        serde_json::from_slice(&output.stdout).context("Некорректный ответ pactl")?;
    let mut devices = Vec::new();
    for row in rows {
        if let Some(id) = row["name"].as_str() {
            let label = row["description"]
                .as_str()
                .filter(|label| !label.is_empty() && *label != "(null)")
                .unwrap_or(id);
            devices.push((id.into(), label.into()));
        }
    }
    Ok(devices)
}

fn recorder(settings: &Settings) -> Result<Child> {
    let mut cmd = Command::new("parec");
    if !settings.input_device.is_empty() {
        cmd.arg(format!("--device={}", settings.input_device));
    }
    cmd.args(["--raw", "--format=s16le", "--channels=1", "--rate=16000"])
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .kill_on_drop(true)
        .spawn()
        .context("Не удалось запустить parec")
}

pub async fn record(settings: &Settings, stop: oneshot::Receiver<()>) -> Result<String> {
    let mut child = recorder(settings)?;
    let mut stream = child
        .stdout
        .take()
        .context("Нет потока микрофона")?
        .take(MAX_BYTES);
    let mut pcm = Vec::new();
    tokio::select! {
        result = stream.read_to_end(&mut pcm) => {
            result.context("Ошибка чтения микрофона")?;
        }
        _ = stop => {}
        _ = tokio::time::sleep(Duration::from_secs(60)) => {}
    }
    drop(child);
    ensure!(
        pcm.len() >= MIN_BYTES,
        "Запись слишком короткая или микрофон недоступен"
    );
    transcribe(pcm).await
}

pub async fn wait_for_wake(settings: &Settings) -> Result<String> {
    let keyword = var_or("VOICE_ASSISTANT_WAKE_WORD", "орнит").to_lowercase();
    loop {
        let pcm = voice_segment(settings, Duration::from_secs(60), 23).await?;
        let text = transcribe(pcm).await?;
        if let Some(question) = wake_question(&text, &keyword) {
            play_chime(settings).await?;
            if !question.is_empty() {
                return Ok(question.into());
            }
            let pcm = voice_segment(settings, Duration::from_secs(10), 45).await?;
            return transcribe(pcm).await;
        }
    }
}

fn wake_question<'a>(text: &'a str, keyword: &str) -> Option<&'a str> {
    let text = text.trim_start_matches(|c: char| !c.is_alphanumeric());
    let end = text
        .find(|c: char| !c.is_alphanumeric())
        .unwrap_or(text.len());
    let token = text[..end].to_lowercase();
    if token == keyword || (keyword == "орнит" && WAKE_VARIANTS.contains(&token.as_str())) {
        Some(
            text[end..]
                .trim_start_matches(|c: char| !c.is_alphanumeric())
                .trim_end(),
        )
    } else {
        None
    }
}

async fn voice_segment(
    settings: &Settings,
    max_wait: Duration,
    silence_limit: usize,
) -> Result<Vec<u8>> {
    let mut child = recorder(settings)?;
    let mut stream = child.stdout.take().context("Нет потока микрофона")?;
    let listen = async {
        let mut frame = [0u8; FRAME_BYTES];
        let mut pcm = Vec::new();
        let mut noise = 85.0;
        let mut voiced = 0;
        let mut silence = 0;
        loop {
            stream
                .read_exact(&mut frame)
                .await
                .context("Микрофон отключился")?;
            let sum = frame
                .as_chunks::<2>()
                .0
                .iter()
                .map(|&sample| {
                    let value = f64::from(i16::from_le_bytes(sample));
                    value * value
                })
                .sum::<f64>();
            let rms = (sum / (FRAME_BYTES / 2) as f64).sqrt();
            if rms >= f64::max(noise * 3.0, 230.0) {
                voiced += 1;
                silence = 0;
            } else if voiced < 3 {
                noise = noise * 0.97 + rms * 0.03;
                pcm.clear();
                voiced = 0;
                continue;
            } else {
                silence += 1;
            }
            pcm.extend_from_slice(&frame);
            if silence >= silence_limit || pcm.len() as u64 >= MAX_BYTES {
                return Ok(if voiced >= 5 { pcm } else { Vec::new() });
            }
        }
    };
    match timeout(max_wait, listen).await {
        Ok(result) => result,
        Err(_) => Ok(Vec::new()),
    }
}

async fn transcribe(mut pcm: Vec<u8>) -> Result<String> {
    if pcm.len() < MIN_BYTES {
        return Ok(String::new());
    }
    pcm.truncate(pcm.len() / 2 * 2);
    let wav = wav(&pcm)?;
    let output = timeout(
        Duration::from_secs(60),
        Command::new(executable("VOICE_ASSISTANT_HANDY", "handy"))
            .arg("--transcribe-file")
            .arg(wav.path())
            .arg("--model")
            .arg(var_or("VOICE_ASSISTANT_STT_MODEL", STT_MODEL))
            .arg("--json")
            .stderr(Stdio::null())
            .kill_on_drop(true)
            .output(),
    )
    .await
    .context("Handy не успел распознать запись")?
    .context("Не удалось запустить Handy")?;
    ensure!(output.status.success(), "Handy не смог распознать запись");
    for line in String::from_utf8_lossy(&output.stdout).lines().rev() {
        if let Ok(response) = serde_json::from_str::<Value>(line)
            && let Some(text) = response["text"].as_str()
        {
            return Ok(text.trim().to_owned());
        }
    }
    bail!("Handy не вернул расшифровку")
}

pub async fn speak(text: &str, settings: &Settings) -> Result<()> {
    let file = Builder::new().suffix(".wav").tempfile()?;
    let mut child = Command::new(executable("VOICE_ASSISTANT_PIPER", "piper"))
        .arg("-m")
        .arg(&settings.tts_model)
        .arg("-f")
        .arg(file.path())
        .args([
            "--length-scale",
            &settings.tts_length_scale.clamp(0.3, 3.0).to_string(),
        ])
        .args(["--volume", &settings.tts_volume.clamp(0.0, 1.0).to_string()])
        .stdin(Stdio::piped())
        .stderr(Stdio::null())
        .stdout(Stdio::null())
        .kill_on_drop(true)
        .spawn()
        .context("Не удалось запустить Piper")?;
    timeout(Duration::from_secs(180), async {
        let mut input = child.stdin.take().context("Нет входного потока Piper")?;
        input
            .write_all(text.as_bytes())
            .await
            .context("Ошибка записи в Piper")?;
        input.write_all(b"\n").await?;
        drop(input);
        ensure!(
            child.wait().await?.success(),
            "Piper не смог озвучить ответ"
        );
        Ok::<(), anyhow::Error>(())
    })
    .await
    .context("Piper не успел озвучить ответ")??;
    play(file.path(), &settings.output_device).await
}

pub async fn play_chime(settings: &Settings) -> Result<()> {
    let mut pcm = Vec::new();
    for index in 0..SAMPLE_RATE / 6 {
        let time = index as f32 / SAMPLE_RATE as f32;
        let envelope = (time * 400.0).min(1.0) * (1.0 - time * 6.0).powi(2);
        let value = (time * TAU * 1280.0).sin() * envelope * 4800.0;
        pcm.extend_from_slice(&(value as i16).to_le_bytes());
    }
    let file = wav(&pcm)?;
    play(file.path(), &settings.output_device).await
}

async fn play(path: &Path, device: &str) -> Result<()> {
    let mut cmd = Command::new(executable("VOICE_ASSISTANT_PAPLAY", "paplay"));
    if !device.is_empty() {
        cmd.arg(format!("--device={device}"));
    }
    let status = timeout(
        Duration::from_secs(180),
        cmd.arg(path)
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .kill_on_drop(true)
            .status(),
    )
    .await
    .context("Воспроизведение не завершилось вовремя")?
    .context("Не удалось запустить paplay")?;
    ensure!(status.success(), "Не удалось воспроизвести звук");
    Ok(())
}

fn wav(pcm: &[u8]) -> Result<NamedTempFile> {
    let len = pcm.len() as u32;
    let mut file = Builder::new().suffix(".wav").tempfile()?;
    file.write_all(b"RIFF")?;
    file.write_all(&(36 + len).to_le_bytes())?;
    file.write_all(b"WAVEfmt \x10\0\0\0\x01\0\x01\0")?;
    file.write_all(&SAMPLE_RATE.to_le_bytes())?;
    file.write_all(&(SAMPLE_RATE * 2).to_le_bytes())?;
    file.write_all(b"\x02\0\x10\0data")?;
    file.write_all(&len.to_le_bytes())?;
    file.write_all(pcm)?;
    file.flush()?;
    Ok(file)
}

fn executable(key: &str, name: &str) -> PathBuf {
    if let Some(path) = std::env::var_os(key) {
        return path.into();
    }
    let local = home().join(".local/bin").join(name);
    if local.is_file() {
        local
    } else {
        PathBuf::from(name)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn recognizes_wake_word_at_the_start_of_the_phrase() {
        assert_eq!(
            wake_question("Орнит, как дела?", "орнит"),
            Some("как дела?")
        );
        assert_eq!(wake_question("«Орнит!»", "орнит"), Some(""));
        assert_eq!(
            wake_question("Арнид. Проверка голоса.", "орнит"),
            Some("Проверка голоса.")
        );
        assert_eq!(wake_question("Орнитология", "орнит"), None);
        assert_eq!(wake_question("Что такое Орнит?", "орнит"), None);
    }
}
