use std::{
    collections::VecDeque,
    f32::consts::TAU,
    future::pending,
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
const FRAME_MS: usize = 30;
const FRAME_BYTES: usize = SAMPLE_RATE as usize * 2 * FRAME_MS / 1000;
const MIN_BYTES: usize = SAMPLE_RATE as usize / 2;
const PRE_ROLL: usize = 11;
const CALIBRATION: usize = 7;
const CONTINUATION: usize = 3;
const INPUT_TIMEOUT: Duration = Duration::from_secs(4);
const STT_MODEL: &str = "handy-computer/gigaam-v3-e2e-rnnt-gguf/gigaam-v3-e2e-rnnt-Q8_0.gguf";
const WAKE_VARIANTS: &[&str] = &[
    "орнид",
    "орник",
    "арнит",
    "арнид",
    "арбит",
    "орбит",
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
    cmd.args([
        "--raw",
        "--format=s16le",
        "--channels=1",
        "--rate=16000",
        "--latency-msec=40",
    ])
    .stdout(Stdio::piped())
    .stderr(Stdio::null())
    .kill_on_drop(true)
    .spawn()
    .context("Не удалось запустить parec")
}

pub async fn record(
    settings: &Settings,
    stop: oneshot::Receiver<()>,
    on_recognizing: impl FnOnce(),
) -> Result<String> {
    let pcm = voice_segment(settings, Capture::Manual, Some(stop)).await?;
    if pcm.len() >= MIN_BYTES {
        on_recognizing();
    }
    transcribe(pcm).await
}

#[derive(Clone, Copy)]
pub enum WakePhase {
    Waiting,
    Checking,
    Activated,
    Question,
    Recognizing,
}

pub async fn wait_for_wake(
    settings: &Settings,
    mut on_phase: impl FnMut(WakePhase),
) -> Result<String> {
    let keyword = var_or("VOICE_ASSISTANT_WAKE_WORD", "орнит")
        .trim()
        .to_lowercase();
    loop {
        let pcm = voice_segment(settings, Capture::Wake, None).await?;
        if pcm.len() < MIN_BYTES {
            continue;
        }
        on_phase(WakePhase::Checking);
        let text = transcribe(pcm).await?;
        if let Some(question) = wake_question(&text, &keyword) {
            on_phase(WakePhase::Activated);
            // Ошибка динамика не должна блокировать микрофон или отменять активацию.
            let _ = timeout(Duration::from_millis(1700), play_chime(settings)).await;
            if !question.is_empty() {
                return Ok(question.into());
            }
            on_phase(WakePhase::Question);
            let pcm = voice_segment(settings, Capture::Question, None).await?;
            if pcm.len() >= MIN_BYTES {
                on_phase(WakePhase::Recognizing);
            }
            return transcribe(pcm).await;
        }
        on_phase(WakePhase::Waiting);
    }
}

fn wake_question<'a>(text: &'a str, keyword: &str) -> Option<&'a str> {
    let (mut token, mut rest) = first_word(text);
    if matches!(token.as_str(), "эй" | "привет" | "слушай" | "алё" | "алло") {
        (token, rest) = first_word(rest);
    }
    if !token.is_empty()
        && (token == keyword || (keyword == "орнит" && WAKE_VARIANTS.contains(&token.as_str())))
    {
        Some(rest.trim_end())
    } else {
        None
    }
}

fn first_word(text: &str) -> (String, &str) {
    let text = text.trim_start_matches(|c: char| !c.is_alphanumeric());
    let end = text
        .find(|c: char| !c.is_alphanumeric())
        .unwrap_or(text.len());
    (
        text[..end].to_lowercase(),
        text[end..].trim_start_matches(|c: char| !c.is_alphanumeric()),
    )
}

#[derive(Clone, Copy, PartialEq)]
enum Capture {
    Wake,
    Question,
    Manual,
}

struct Speech {
    mode: Capture,
    pre: VecDeque<[u8; FRAME_BYTES]>,
    pcm: Vec<u8>,
    manual_before_speech: Vec<u8>,
    warmup: [f64; CALIBRATION],
    frames: usize,
    noise: f64,
    loud_run: usize,
    voiced: usize,
    quiet: usize,
}

impl Speech {
    fn new(mode: Capture) -> Self {
        Self {
            mode,
            pre: VecDeque::with_capacity(PRE_ROLL),
            pcm: Vec::new(),
            manual_before_speech: Vec::new(),
            warmup: [0.0; CALIBRATION],
            frames: 0,
            noise: 35.0,
            loud_run: 0,
            voiced: 0,
            quiet: 0,
        }
    }

    fn push(&mut self, frame: [u8; FRAME_BYTES]) -> bool {
        self.frames += 1;
        let rms = frame_level(&frame);
        if self.pcm.is_empty() {
            if self.mode == Capture::Manual {
                self.manual_before_speech.extend_from_slice(&frame);
            }
            if self.pre.len() == PRE_ROLL {
                self.pre.pop_front();
            }
            self.pre.push_back(frame);
            if self.frames <= CALIBRATION {
                self.warmup[self.frames - 1] = rms;
                if self.frames == CALIBRATION {
                    let mut sorted = self.warmup;
                    sorted.sort_by(f64::total_cmp);
                    self.noise = sorted[1].clamp(4.0, 2500.0);
                    let threshold = self.entry_level();
                    if self
                        .warmup
                        .windows(2)
                        .any(|pair| pair.iter().all(|&level| level >= threshold))
                    {
                        self.start();
                    }
                }
                return false;
            }
            if rms >= self.entry_level() {
                self.loud_run += 1;
                if self.loud_run >= 2 {
                    self.start();
                }
            } else {
                self.loud_run = 0;
                let drift = if rms < self.noise { 0.17 } else { 0.035 };
                self.noise = (self.noise * (1.0 - drift) + rms * drift).clamp(4.0, 2500.0);
            }
            let wait_frames = match self.mode {
                Capture::Wake => usize::MAX,
                Capture::Question => 8_000 / FRAME_MS,
                Capture::Manual => 12_000 / FRAME_MS,
            };
            return self.pcm.is_empty() && self.frames >= wait_frames;
        }
        self.pcm.extend_from_slice(&frame);
        if rms >= (self.noise * 1.35 + 8.0).max(15.0) {
            self.voiced += 1;
            self.loud_run += 1;
        } else {
            self.loud_run = 0;
        }
        if self.loud_run >= CONTINUATION {
            self.quiet = 0;
        } else {
            self.quiet += 1;
        }
        let (silence_frames, max_frames) = match self.mode {
            Capture::Wake if self.voiced < 24 => (22, 300),
            Capture::Wake => (40, 300),
            Capture::Question | Capture::Manual => (45, 1000),
        };
        self.quiet >= silence_frames || self.pcm.len() >= max_frames * FRAME_BYTES
    }

    fn entry_level(&self) -> f64 {
        (self.noise * 1.75 + 12.0).max(24.0)
    }

    fn start(&mut self) {
        self.pcm = self.pre.drain(..).flatten().collect();
        self.manual_before_speech.clear();
        self.voiced = 2;
        self.loud_run = 0;
    }

    fn finish(self, explicit_stop: bool) -> Vec<u8> {
        if self.voiced >= 4 || (explicit_stop && !self.pcm.is_empty()) {
            self.pcm
        } else if explicit_stop {
            self.manual_before_speech
        } else {
            Vec::new()
        }
    }
}

fn frame_level(frame: &[u8; FRAME_BYTES]) -> f64 {
    let (sum, squared) =
        frame
            .as_chunks::<2>()
            .0
            .iter()
            .fold((0.0, 0.0), |(sum, squared), &sample| {
                let sample = f64::from(i16::from_le_bytes(sample));
                (sum + sample, squared + sample * sample)
            });
    let n = (FRAME_BYTES / 2) as f64;
    (squared / n - (sum / n).powi(2)).max(0.0).sqrt()
}

async fn voice_segment(
    settings: &Settings,
    mode: Capture,
    mut stop: Option<oneshot::Receiver<()>>,
) -> Result<Vec<u8>> {
    let mut child = recorder(settings)?;
    let mut stream = child.stdout.take().context("Нет потока микрофона")?;
    let mut speech = Speech::new(mode);
    loop {
        let mut frame = [0u8; FRAME_BYTES];
        tokio::select! {
            biased;
            _ = async {
                match &mut stop {
                    Some(stop) => { let _ = stop.await; }
                    None => pending::<()>().await,
                }
            } => return Ok(speech.finish(true)),
            result = timeout(INPUT_TIMEOUT, stream.read_exact(&mut frame)) => {
                let result = result.context("Микрофон не отдаёт звук")?;
                if let Err(error) = result {
                    // При закрытии источника в середине фразы сохраним уже услышанное.
                    let audio = speech.finish(false);
                    if !audio.is_empty() && error.kind() == std::io::ErrorKind::UnexpectedEof {
                        return Ok(audio);
                    }
                    return Err(error).context("Микрофон отключился");
                }
                if speech.push(frame) {
                    return Ok(speech.finish(false));
                }
            }
        }
    }
}

async fn transcribe(mut pcm: Vec<u8>) -> Result<String> {
    if pcm.len() < MIN_BYTES {
        return Ok(String::new());
    }
    pcm.truncate(pcm.len() / 2 * 2);
    normalize_voice(&mut pcm);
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

fn normalize_voice(pcm: &mut [u8]) {
    let samples = pcm.as_chunks_mut::<2>().0;
    let peak = samples
        .iter()
        .map(|&sample| i16::from_le_bytes(sample).unsigned_abs())
        .max()
        .unwrap_or(0);
    if peak > 0 && peak < 15_000 {
        let gain = (15_000.0 / f32::from(peak)).min(32.0);
        for sample in samples {
            *sample = ((f32::from(i16::from_le_bytes(*sample)) * gain) as i16).to_le_bytes();
        }
    }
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
        assert_eq!(wake_question("Эй, Орнит!", "орнит"), Some(""));
        assert_eq!(
            wake_question("Орник, открой браузер.", "орнит"),
            Some("открой браузер.")
        );
        assert_eq!(
            wake_question("Арбит, открой браузер", "орнит"),
            Some("открой браузер")
        );
        assert_eq!(wake_question("Арбит, открой браузер", "компьютер"), None);
    }

    fn frame(amplitude: i16) -> [u8; FRAME_BYTES] {
        let mut frame = [0u8; FRAME_BYTES];
        for (index, sample) in frame.as_chunks_mut::<2>().0.iter_mut().enumerate() {
            let value = if index % 2 == 0 {
                amplitude
            } else {
                -amplitude
            };
            *sample = (value + 20).to_le_bytes();
        }
        frame
    }

    #[test]
    fn quiet_speech_is_detected_and_recording_ends_on_silence() {
        for (mode, pause_frames) in [(Capture::Wake, 22), (Capture::Manual, 45)] {
            let mut speech = Speech::new(mode);
            for _ in 0..15 {
                assert!(!speech.push(frame(55)));
            }
            for _ in 0..15 {
                assert!(!speech.push(frame(125)));
            }
            for _ in 1..pause_frames {
                assert!(!speech.push(frame(55)));
            }
            assert!(speech.push(frame(55)));
            assert!(speech.finish(false).len() >= MIN_BYTES);
        }
    }

    #[test]
    fn question_expires_without_speech_and_manual_stop_preserves_quiet_recording() {
        let mut question = Speech::new(Capture::Question);
        for _ in 1..8_000 / FRAME_MS {
            assert!(!question.push(frame(100)));
        }
        assert!(question.push(frame(100)));
        assert!(question.finish(false).is_empty());

        let mut manual = Speech::new(Capture::Manual);
        for _ in 0..20 {
            assert!(!manual.push(frame(80)));
        }
        assert_eq!(manual.finish(true).len(), 20 * FRAME_BYTES);
    }
}
