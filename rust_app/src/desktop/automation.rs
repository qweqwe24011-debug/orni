use std::{
    path::PathBuf,
    sync::{Arc, Mutex},
    time::Duration,
};

use anyhow::{Context, Result, bail, ensure};
use gio::glib::{DateTime, TimeZone, markup_escape_text};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use tokio::time::timeout;

use super::{Outcome, ToolResult, Tools, decode, normalize, schema, title};
use crate::{
    screen::ScreenAccess,
    storage::{read_json, write_json},
};

const MAX_REMINDERS: usize = 100;
const MAX_SCENARIOS: usize = 32;
const MAX_STEPS: usize = 6;
const SCENARIO_TOOLS: &[&str] = &[
    "open_app",
    "focus_window",
    "layout_window",
    "system_audio",
    "music",
    "tv",
];

pub fn schemas() -> [Value; 2] {
    [
        schema(
            "reminder",
            "Установить, перечислить или отменить локальные напоминания. Для относительного времени укажи after_minutes. Для даты укажи at (ISO 8601 с местным временем или смещением); action=now возвращает текущее время. Для cancel передай id из списка.",
            json!({"action":{"type":"string","enum":["add","list","cancel","now"]},"text":{"type":"string","maxLength":240},
                "after_minutes":{"type":"integer","minimum":1,"maximum":525600},"at":{"type":"string"},"id":{"type":"string"}}),
            &["action"],
        ),
        schema(
            "scenario",
            "Сохранить или запустить именованный сценарий по фразе; также list и remove. Для save передай до 6 шагов, только из перечисленных инструментов. Не заменяй существующий сценарий без просьбы пользователя.",
            json!({"action":{"type":"string","enum":["save","run","list","remove"]},"name":{"type":"string"},
                "replace":{"type":"boolean"},"steps":{"type":"array","maxItems":6,"items":{"type":"object",
                    "properties":{"tool":{"type":"string","enum":SCENARIO_TOOLS},"arguments":{"type":"object"}},
                    "required":["tool","arguments"],"additionalProperties":false}}}),
            &["action"],
        ),
    ]
}

#[derive(Clone)]
pub struct Automation {
    path: PathBuf,
    state: Arc<Mutex<Option<State>>>,
}

#[derive(Clone, Default, Deserialize, Serialize)]
#[serde(default)]
struct State {
    reminders: Vec<Reminder>,
    scenarios: Vec<Scenario>,
}

#[derive(Clone, Deserialize, Serialize)]
struct Reminder {
    id: String,
    text: String,
    due: i64,
}

#[derive(Clone, Deserialize, Serialize)]
struct Scenario {
    name: String,
    steps: Vec<Step>,
}

#[derive(Clone, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Step {
    tool: String,
    arguments: Value,
}

impl Automation {
    pub fn new(path: PathBuf) -> Self {
        Self {
            path,
            state: Arc::new(Mutex::new(None)),
        }
    }

    fn with_state<T>(&self, action: impl FnOnce(&mut State) -> Result<(T, bool)>) -> Result<T> {
        let mut guard = self
            .state
            .lock()
            .map_err(|_| anyhow::anyhow!("Хранилище сценариев недоступно"))?;
        if guard.is_none() {
            *guard = Some(read_json(&self.path)?.unwrap_or_default());
        }
        let mut next = guard
            .as_ref()
            .context("Хранилище сценариев недоступно")?
            .clone();
        let (result, changed) = action(&mut next)?;
        if changed {
            write_json(&self.path, &next)?;
            *guard = Some(next);
        }
        Ok(result)
    }

    pub fn reminder(&self, raw: &str) -> ToolResult {
        let args: ReminderRequest = decode(raw)?;
        let now = DateTime::now_local()?;
        match args.action {
            ReminderAction::Now => {
                let text = now.format("%Y-%m-%dT%H:%M:%S%:z")?.to_string();
                Ok((format!("Местное время: {text}"), json!({"now":text})))
            }
            ReminderAction::List => self.with_state(|state| {
                let items = state
                    .reminders
                    .iter()
                    .map(reminder_data)
                    .collect::<Result<Vec<_>>>()?;
                Ok((
                    (
                        format!("Напоминаний: {}", items.len()),
                        json!({"reminders":items}),
                    ),
                    false,
                ))
            }),
            ReminderAction::Add => {
                let text = nonempty(args.text, 240, "текст напоминания")?;
                let due = match (args.after_minutes, args.at.as_deref()) {
                    (Some(minutes @ 1..=525_600), None) => now.to_unix() + i64::from(minutes) * 60,
                    (None, Some(at)) => DateTime::from_iso8601(at, Some(&TimeZone::local()))
                        .context("Укажите дату и время в ISO 8601")?
                        .to_unix(),
                    _ => bail!("Укажите after_minutes от 1 до 525600 или дату at"),
                };
                ensure!(due > now.to_unix(), "Напоминание должно быть в будущем");
                let item = Reminder {
                    id: uuid::Uuid::new_v4().simple().to_string(),
                    text,
                    due,
                };
                let data = reminder_data(&item)?;
                let time = DateTime::from_unix_local(due)?.format("%d.%m.%Y %H:%M")?;
                self.with_state(|state| {
                    ensure!(
                        state.reminders.len() < MAX_REMINDERS,
                        "Достигнут лимит напоминаний"
                    );
                    state.reminders.push(item);
                    state.reminders.sort_by_key(|item| item.due);
                    Ok(((format!("Напоминание установлено на {time}"), data), true))
                })
            }
            ReminderAction::Cancel => {
                let id = nonempty(args.id, 36, "ID напоминания")?;
                self.with_state(|state| {
                    let index = state
                        .reminders
                        .iter()
                        .position(|item| item.id == id)
                        .context("Напоминание с таким ID не найдено")?;
                    state.reminders.remove(index);
                    Ok((("Напоминание отменено".into(), json!({"id":id})), true))
                })
            }
        }
    }

    pub async fn deliver_due(&self) -> Result<Vec<String>> {
        let now = DateTime::now_local()?.to_unix();
        let due = self.with_state(|state| {
            let mut due = Vec::new();
            state.reminders.retain(|item| {
                if item.due > now || due.len() >= 8 {
                    return true;
                }
                due.push(item.text.clone());
                false
            });
            let changed = !due.is_empty();
            Ok((due, changed))
        })?;
        if !due.is_empty() {
            let _ = timeout(Duration::from_secs(2), desktop_notification(&due)).await;
        }
        Ok(due)
    }

    pub async fn scenario(
        &self,
        args: &str,
        tools: &Tools,
        screen: Option<&ScreenAccess>,
    ) -> Outcome {
        let result = self.run_scenario(args, tools, screen).await;
        let partial = result
            .as_ref()
            .is_ok_and(|(_, value)| value["completed"] == false);
        let mut outcome = Outcome::from_result(title("scenario"), result);
        if partial {
            outcome.report.ok = false;
            outcome.result["ok"] = json!(false);
        }
        outcome
    }

    async fn run_scenario(
        &self,
        raw: &str,
        tools: &Tools,
        screen: Option<&ScreenAccess>,
    ) -> ToolResult {
        let args: ScenarioRequest = decode(raw)?;
        if matches!(args.action, ScenarioAction::List) {
            return self.with_state(|state| {
                let list: Vec<_> = state
                    .scenarios
                    .iter()
                    .map(|item| json!({"name":item.name,"steps":item.steps.len()}))
                    .collect();
                Ok((
                    (
                        format!("Сценариев: {}", list.len()),
                        json!({"scenarios":list}),
                    ),
                    false,
                ))
            });
        }
        let name = nonempty(args.name, 64, "имя сценария")?;
        let find = |state: &State| {
            state
                .scenarios
                .iter()
                .position(|item| normalize(&item.name) == normalize(&name))
        };
        match args.action {
            ScenarioAction::Save => {
                let steps = args.steps.context("Укажите шаги сценария")?;
                validate_steps(&steps)?;
                self.with_state(|state| {
                    let index = find(state);
                    ensure!(
                        index.is_some() || state.scenarios.len() < MAX_SCENARIOS,
                        "Достигнут лимит сценариев"
                    );
                    let scenario = Scenario {
                        name: name.clone(),
                        steps,
                    };
                    if let Some(index) = index {
                        ensure!(args.replace, "Сценарий с таким именем уже существует");
                        state.scenarios[index] = scenario;
                    } else {
                        state.scenarios.push(scenario);
                    }
                    Ok((
                        (format!("Сценарий «{name}» сохранён"), json!({"name":name})),
                        true,
                    ))
                })
            }
            ScenarioAction::Remove => self.with_state(|state| {
                let index = find(state).context("Сценарий не найден")?;
                state.scenarios.remove(index);
                Ok((
                    (format!("Сценарий «{name}» удалён"), json!({"name":name})),
                    true,
                ))
            }),
            ScenarioAction::Run => {
                let steps = self.with_state(|state| {
                    let index = find(state).context("Сценарий не найден")?;
                    Ok((state.scenarios[index].steps.clone(), false))
                })?;
                validate_steps(&steps)?;
                let length = steps.len();
                let mut reports = Vec::new();
                for step in steps {
                    let report = Outcome::from_result(
                        title(&step.tool),
                        tools
                            .run(&step.tool, &step.arguments.to_string(), screen)
                            .await,
                    )
                    .report;
                    let ok = report.ok;
                    reports.push(report);
                    if !ok {
                        break;
                    }
                }
                let done = reports.iter().filter(|report| report.ok).count();
                let detail = if done == length {
                    format!("Сценарий «{name}»: выполнено {done} из {length}")
                } else {
                    let failure = reports.last().context("Нет результата шага")?;
                    format!(
                        "Сценарий «{name}» остановлен после {done} из {length}: {}",
                        failure.detail
                    )
                };
                Ok((
                    detail,
                    json!({"name":name,"completed":done == length,"steps":reports}),
                ))
            }
            ScenarioAction::List => unreachable!(),
        }
    }
}

fn validate_steps(steps: &[Step]) -> Result<()> {
    ensure!(
        (1..=MAX_STEPS).contains(&steps.len()),
        "Нужен сценарий из 1–6 шагов"
    );
    ensure!(
        steps
            .iter()
            .all(|step| SCENARIO_TOOLS.contains(&step.tool.as_str())
                && step.arguments.is_object()
                && step.arguments.to_string().len() <= 1024),
        "В сценарии есть недопустимый инструмент или параметры"
    );
    Ok(())
}

fn reminder_data(item: &Reminder) -> Result<Value> {
    let due = DateTime::from_unix_local(item.due)?
        .format("%Y-%m-%dT%H:%M:%S%:z")?
        .to_string();
    Ok(json!({"id":item.id,"text":super::system::hide_secret_lines(&item.text),"at":due}))
}

fn nonempty(value: Option<String>, max: usize, description: &str) -> Result<String> {
    let value = value.unwrap_or_default();
    let trimmed = value.trim();
    ensure!(
        (1..=max).contains(&trimmed.chars().count()) && !trimmed.chars().any(char::is_control),
        "Укажите {description} (до {max} символов, одной строкой)"
    );
    Ok(trimmed.to_owned())
}

async fn desktop_notification(lines: &[String]) -> Result<()> {
    let connection = zbus::Connection::session().await?;
    let proxy = zbus::Proxy::new(
        &connection,
        "org.freedesktop.Notifications",
        "/org/freedesktop/Notifications",
        "org.freedesktop.Notifications",
    )
    .await?;
    let body = markup_escape_text(&lines.join("\n")).to_string();
    let hints: std::collections::HashMap<&str, zbus::zvariant::Value<'_>> = Default::default();
    let _: u32 = proxy
        .call(
            "Notify",
            &(
                "Орнит",
                0u32,
                "",
                "Напоминание",
                body,
                Vec::<String>::new(),
                hints,
                -1i32,
            ),
        )
        .await?;
    Ok(())
}

#[derive(Deserialize)]
#[serde(rename_all = "snake_case")]
enum ReminderAction {
    Add,
    List,
    Cancel,
    Now,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct ReminderRequest {
    action: ReminderAction,
    text: Option<String>,
    after_minutes: Option<u32>,
    at: Option<String>,
    id: Option<String>,
}

#[derive(Deserialize)]
#[serde(rename_all = "snake_case")]
enum ScenarioAction {
    Save,
    Run,
    List,
    Remove,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct ScenarioRequest {
    action: ScenarioAction,
    name: Option<String>,
    steps: Option<Vec<Step>>,
    #[serde(default)]
    replace: bool,
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn reminder_persists_with_private_permissions_and_can_be_cancelled() {
        use std::os::unix::fs::PermissionsExt;

        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("automation.json");
        let (_, saved) = Automation::new(path.clone())
            .reminder(r#"{"action":"add","text":"Проверка","after_minutes":1}"#)
            .unwrap();
        assert_eq!(path.metadata().unwrap().permissions().mode() & 0o777, 0o600);
        assert!(DateTime::from_iso8601(saved["at"].as_str().unwrap(), None).is_ok());
        let automation = Automation::new(path);
        let (_, listing) = automation.reminder(r#"{"action":"list"}"#).unwrap();
        assert_eq!(listing["reminders"][0]["id"], saved["id"]);
        automation
            .reminder(&json!({"action":"cancel","id":saved["id"]}).to_string())
            .unwrap();
        assert_eq!(
            automation.reminder(r#"{"action":"list"}"#).unwrap().1["reminders"],
            json!([])
        );
    }

    #[test]
    fn rejects_recursive_or_unregistered_scenario_steps() {
        for tool in ["scenario", "screen_input", "run_shell"] {
            assert!(
                validate_steps(&[Step {
                    tool: tool.into(),
                    arguments: json!({})
                }])
                .is_err()
            );
        }
    }
}
