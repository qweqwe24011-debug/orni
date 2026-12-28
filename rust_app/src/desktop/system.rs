use std::{
    collections::{BTreeMap, VecDeque},
    fs,
    sync::{Arc, Mutex},
    time::Duration,
};

use anyhow::{Context, Result, ensure};
use serde::Deserialize;
use serde_json::{Value, json};
use tokio::process::Command;

use super::{ToolResult, bounded_output, decode, home, schema};

pub fn schemas() -> [Value; 2] {
    [
        schema(
            "system_load",
            "Измерить загрузку CPU, RAM, GPU и диска домашней папки. Найти процессы с наибольшей загрузкой CPU и расходом RAM.",
            json!({}),
            &[],
        ),
        schema(
            "system_logs",
            "Посмотреть свежие типы ошибок. Для llama.cpp укажи model; для системы system, для COSMIC desktop, для PipeWire audio. Возвращает безопасную сводку, без сырых строк журнала.",
            json!({"source":{"type":"string","enum":["model","system","desktop","audio"]}}),
            &["source"],
        ),
    ]
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Empty {}

pub async fn load(args: &str) -> ToolResult {
    let _: Empty = decode(args)?;
    let (processes, gpu, disk) = tokio::join!(
        tokio::task::spawn_blocking(cpu_load),
        gpu_load(),
        home_disk(),
    );
    let (cpu, top_cpu, top_memory) = processes??;
    let meminfo =
        fs::read_to_string("/proc/meminfo").context("Не удалось измерить оперативную память")?;
    let memory = |field: &str| {
        meminfo.lines().find_map(|line| {
            line.strip_prefix(field)?
                .split_whitespace()
                .next()?
                .parse::<u64>()
                .ok()
        })
    };
    let total = memory("MemTotal:").unwrap_or(0);
    let available = memory("MemAvailable:").unwrap_or(0);
    let used = total.saturating_sub(available);
    let vram = if gpu.is_empty() {
        String::new()
    } else {
        format!(
            " · VRAM: {} МиБ",
            gpu.iter()
                .filter_map(|gpu| gpu["memory_used_mib"].as_u64())
                .sum::<u64>()
        )
    };
    let disk_label = disk
        .as_ref()
        .and_then(|disk| disk["used_percent"].as_u64())
        .map(|percent| format!(" · диск: {percent}% занят"))
        .unwrap_or_default();
    Ok((
        format!(
            "CPU: {cpu:.0}% · RAM: {:.1}/{:.1} ГиБ{vram}{disk_label}",
            used as f64 / 1048576.0,
            total as f64 / 1048576.0
        ),
        json!({"cpu_percent":cpu,"memory_mib":{"used":used/1024,"total":total/1024,"available":available/1024},
            "gpus":gpu,"home_disk":disk,"top_memory_processes":top_memory,"top_cpu_processes":top_cpu}),
    ))
}

fn cpu_ticks() -> Result<(u64, u64)> {
    let data = fs::read_to_string("/proc/stat")?;
    let cpu: Vec<u64> = data
        .lines()
        .next()
        .unwrap_or_default()
        .split_whitespace()
        .skip(1)
        .take(8)
        .filter_map(|field| field.parse().ok())
        .collect();
    ensure!(cpu.len() == 8, "Не удалось измерить CPU");
    Ok((cpu.iter().sum(), cpu[3] + cpu[4]))
}

fn cpu_load() -> Result<(f64, Vec<Value>, Vec<Value>)> {
    let a = cpu_ticks()?;
    let before = processes();
    std::thread::sleep(Duration::from_millis(250));
    let b = cpu_ticks()?;
    let after = processes();
    let total = b.0.saturating_sub(a.0);
    let busy = total.saturating_sub(b.1.saturating_sub(a.1));
    let percent = |ticks| 100.0 * ticks as f64 / total.max(1) as f64;
    let mut active: Vec<_> = after
        .values()
        .filter_map(|process| {
            let previous = before.get(&process.pid)?;
            let ticks = process.ticks.checked_sub(previous.ticks)?;
            (process.started == previous.started && ticks > 0).then_some((ticks, process))
        })
        .collect();
    active.sort_unstable_by_key(|(ticks, _)| std::cmp::Reverse(*ticks));
    let top_cpu = active.into_iter().take(8)
        .map(|(ticks, process)| json!({"name":process.name,"pid":process.pid,"cpu_percent":percent(ticks)})).collect();
    let mut memory: Vec<_> = after.into_values().collect();
    memory.sort_unstable_by_key(|process| std::cmp::Reverse(process.rss_kib));
    let top_memory = memory
        .into_iter()
        .take(8)
        .map(
            |process| json!({"name":process.name,"pid":process.pid,"rss_mib":process.rss_kib/1024}),
        )
        .collect();
    Ok((percent(busy), top_cpu, top_memory))
}

async fn gpu_load() -> Vec<Value> {
    let mut command = Command::new("nvidia-smi");
    command.args([
        "--query-gpu=name,utilization.gpu,memory.used,memory.total",
        "--format=csv,noheader,nounits",
    ]);
    let bytes = bounded_output(command, Duration::from_secs(3), 8192)
        .await
        .unwrap_or_default();
    String::from_utf8_lossy(&bytes).lines().filter_map(|line| {
        let [name, usage, used, total] = line.split(',').map(str::trim).collect::<Vec<_>>().try_into().ok()?;
        Some(json!({"name":name,"usage_percent":usage.parse::<u64>().ok(),"memory_used_mib":used.parse::<u64>().ok(),
            "memory_total_mib":total.parse::<u64>().ok()}))
    }).collect()
}

async fn home_disk() -> Option<Value> {
    let mut command = Command::new("df");
    command.env("LC_ALL", "C").args(["-Pk", "--"]).arg(home());
    let bytes = bounded_output(command, Duration::from_secs(2), 8192)
        .await
        .ok()?;
    let text = String::from_utf8_lossy(&bytes);
    let fields: Vec<_> = text.lines().nth(1)?.split_whitespace().take(5).collect();
    Some(
        json!({"total_mib":fields.get(1)?.parse::<u64>().ok()? / 1024,
        "available_mib":fields.get(3)?.parse::<u64>().ok()? / 1024,
        "used_percent":fields.get(4)?.trim_end_matches('%').parse::<u64>().ok()?}),
    )
}

struct Process {
    pid: u32,
    name: String,
    ticks: u64,
    started: u64,
    rss_kib: u64,
}

fn processes() -> BTreeMap<u32, Process> {
    let Ok(entries) = fs::read_dir("/proc") else {
        return BTreeMap::new();
    };
    entries
        .filter_map(|entry| {
            let entry = entry.ok()?;
            let pid = entry.file_name().to_str()?.parse::<u32>().ok()?;
            let path = entry.path();
            let status = fs::read_to_string(path.join("status")).ok()?;
            let stat = fs::read_to_string(path.join("stat")).ok()?;
            let (_, fields) = stat.rsplit_once(") ")?;
            // After the closing parenthesis, the fields start at field 3 (state).
            let fields: Vec<_> = fields.split_whitespace().take(20).collect();
            let value = |field: usize| fields.get(field - 3)?.parse::<u64>().ok();
            let name = status
                .lines()
                .find_map(|line| line.strip_prefix("Name:"))?
                .trim()
                .to_owned();
            let rss_kib = status
                .lines()
                .find_map(|line| line.strip_prefix("VmRSS:"))?
                .split_whitespace()
                .next()?
                .parse::<u64>()
                .ok()?;
            Some((
                pid,
                Process {
                    pid,
                    name,
                    ticks: value(14)?.saturating_add(value(15)?),
                    started: value(22)?,
                    rss_kib,
                },
            ))
        })
        .collect()
}

#[derive(Clone, Default)]
pub struct ModelLogs(Arc<Mutex<VecDeque<&'static str>>>);

impl ModelLogs {
    pub fn observe(&self, line: &str) {
        if let Some(label) = classify(line)
            && let Ok(mut logs) = self.0.lock()
        {
            if logs.len() >= 30 {
                logs.pop_front();
            }
            if logs.back().copied() != Some(label) {
                logs.push_back(label);
            }
        }
    }

    pub async fn recent(&self, args: &str) -> ToolResult {
        let args: Logs = decode(args)?;
        let mut counts = BTreeMap::new();
        let seen = if matches!(args.source, Source::Model) {
            let logs = self
                .0
                .lock()
                .map_err(|_| anyhow::anyhow!("Журнал модели недоступен"))?;
            for label in logs.iter().copied() {
                *counts.entry(label).or_insert(0) += 1;
            }
            logs.len()
        } else {
            let mut command = Command::new("journalctl");
            command.args([
                "-b",
                "-n",
                "60",
                "-p",
                "warning",
                "-o",
                "json",
                "--no-pager",
            ]);
            match args.source {
                Source::System => {
                    command.arg("-k");
                }
                Source::Desktop => {
                    command.args(["--user", "_COMM=cosmic-comp"]);
                }
                Source::Audio => {
                    command.args([
                        "--user",
                        "-u",
                        "pipewire.service",
                        "-u",
                        "pipewire-pulse.service",
                        "-u",
                        "wireplumber.service",
                    ]);
                }
                Source::Model => {}
            }
            let bytes = bounded_output(command, Duration::from_secs(4), 512 * 1024)
                .await
                .context("Журнал недоступен текущему пользователю")?;
            let mut found = 0;
            for line in String::from_utf8_lossy(&bytes).lines() {
                if let Ok(value) = serde_json::from_str::<Value>(line) {
                    found += 1;
                    if let Some(label) = value["MESSAGE"].as_str().and_then(classify) {
                        *counts.entry(label).or_insert(0) += 1;
                    }
                }
            }
            found
        };
        let summary = if seen == 0 {
            "Свежих доступных ошибок не найдено".to_owned()
        } else if counts.is_empty() {
            format!("Просмотрено записей: {seen} · тип ошибок не распознан")
        } else {
            counts.keys().copied().collect::<Vec<_>>().join(" · ")
        };
        Ok((summary, json!({"matched":counts,"entries":seen})))
    }
}

fn classify(line: &str) -> Option<&'static str> {
    let lower = line.to_ascii_lowercase();
    let has = |variants: &[&str]| variants.iter().any(|needle| lower.contains(needle));
    if has(&[
        "out of memory",
        "cuda malloc",
        "cudamalloc",
        "failed to allocate",
        "oom-kill",
        "not enough memory",
    ]) {
        Some(if has(&["cuda", "vram"]) {
            "Нехватка видеопамяти"
        } else {
            "Нехватка памяти"
        })
    } else if has(&[
        "unknown model architecture",
        "error loading model",
        "failed to load model",
        "invalid gguf",
    ]) {
        Some("Модель не загрузилась: проверьте GGUF и версию llama.cpp")
    } else if has(&[
        "context size",
        "context length",
        "context window",
        "prompt is too long",
    ]) {
        Some("Проблема с длиной контекста")
    } else if has(&["permission denied", "access denied", "eacces"]) {
        Some("Отказано в доступе")
    } else if has(&["no space left", "enospc"]) {
        Some("Закончилось место на диске")
    } else if has(&["segfault", "segmentation fault", "core dumped"]) {
        Some("Процесс аварийно завершился")
    } else if has(&[
        "device disconnected",
        "device lost",
        "connection reset",
        "broken pipe",
    ]) {
        Some("Потеряно соединение с устройством или процессом")
    } else if has(&["timed out", "timeout"]) {
        Some("Превышено время ожидания")
    } else {
        None
    }
}

pub fn hide_secret_lines(text: &str) -> String {
    text.lines()
        .map(|line| {
            let lower = line.to_lowercase();
            if [
                "пароль",
                "password",
                "api_key",
                "api key",
                "токен",
                "token",
                "secret",
                "private key",
                "bearer ",
            ]
            .iter()
            .any(|marker| lower.contains(marker))
            {
                "[строка скрыта]"
            } else {
                line
            }
        })
        .collect::<Vec<_>>()
        .join("\n")
}

#[derive(Deserialize)]
#[serde(rename_all = "snake_case")]
enum Source {
    Model,
    System,
    Desktop,
    Audio,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Logs {
    source: Source,
}
