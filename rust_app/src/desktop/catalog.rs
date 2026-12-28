use std::{
    collections::{BTreeMap, BTreeSet},
    sync::OnceLock,
};

use serde_json::{Value, json};

use super::schema;
use crate::{accounts, screen};

pub const DISCOVER: &str = "find_tools";

#[derive(Clone, Copy, PartialEq, Eq, Ord, PartialOrd)]
pub enum Group {
    Windows,
    Documents,
    Screen,
    System,
    Automation,
    Media,
    Web,
    Accounts,
}

impl Group {
    pub fn label(self) -> &'static str {
        match self {
            Self::Windows => "Приложения и окна",
            Self::Documents => "Файлы и текст",
            Self::Screen => "Экран и ввод",
            Self::System => "Система и диагностика",
            Self::Automation => "Напоминания и сценарии",
            Self::Media => "Звук, музыка и ТВ",
            Self::Web => "Видео",
            Self::Accounts => "Аккаунты",
        }
    }
}

pub struct Tool {
    pub id: String,
    pub title: &'static str,
    pub group: Group,
    pub definition: Value,
    keywords: &'static [&'static str],
}

#[derive(Clone, Copy)]
pub struct Availability {
    pub screen: bool,
    pub local: bool,
}

impl Tool {
    pub fn available(&self, access: Availability) -> bool {
        match self.group {
            Group::Screen => access.local && access.screen,
            Group::Accounts => access.local,
            _ => true,
        }
    }

    pub fn description(&self) -> &str {
        self.definition["function"]["description"]
            .as_str()
            .unwrap_or_default()
    }
}

pub fn registry() -> &'static BTreeMap<String, Tool> {
    static TOOLS: OnceLock<BTreeMap<String, Tool>> = OnceLock::new();
    TOOLS.get_or_init(|| {
        super::schemas()
            .into_iter()
            .chain(screen::schemas())
            .chain(accounts::schemas())
            .map(|definition| {
                let id = definition["function"]["name"]
                    .as_str()
                    .expect("tool name")
                    .to_owned();
                let (title, group, keywords) = metadata(&id);
                (
                    id.clone(),
                    Tool {
                        id,
                        title,
                        group,
                        definition,
                        keywords,
                    },
                )
            })
            .collect()
    })
}

pub fn discovery_schema() -> Value {
    schema(
        DISCOVER,
        "Найти инструменты, которых нет в текущем списке, по задаче пользователя. После ответа подходящие инструменты станут доступны. Сам инструмент действий не выполняет.",
        json!({"query":{"type":"string","description":"Кратко опиши нужное действие"}}),
        &["query"],
    )
}

pub fn select(query: &str, access: Availability) -> BTreeSet<String> {
    let groups = matching_groups(query, access);
    registry()
        .values()
        .filter(|tool| {
            tool.available(access) && (groups.is_empty() || groups.contains(&tool.group))
        })
        .map(|tool| tool.id.clone())
        .collect()
}

fn matching_groups(query: &str, access: Availability) -> BTreeSet<Group> {
    let words: Vec<_> = super::normalize(query)
        .split(|c: char| !c.is_alphanumeric() && c != '_')
        .filter(|word| !word.is_empty())
        .map(str::to_owned)
        .collect();
    let phrase = format!(" {} ", words.join(" "));
    registry()
        .values()
        .filter(|tool| {
            tool.available(access)
                && (words.contains(&tool.id)
                    || tool.keywords.iter().any(|keyword| {
                        if let Some(prefix) = keyword.strip_suffix('*') {
                            words.iter().any(|word| word.starts_with(prefix))
                        } else if keyword.contains(' ') {
                            phrase.contains(&format!(" {keyword} "))
                        } else {
                            words.iter().any(|word| word == keyword)
                        }
                    }))
        })
        .map(|tool| tool.group)
        .collect()
}

fn metadata(id: &str) -> (&'static str, Group, &'static [&'static str]) {
    use Group::*;
    match id {
        "open_app" => (
            "Запуск приложения",
            Windows,
            &[
                "приложен*",
                "браузер*",
                "открой",
                "терминал*",
                "firefox",
                "calculator",
                "калькулятор*",
            ],
        ),
        "list_windows" => (
            "Открытые окна",
            Windows,
            &["окн*", "окон*", "window*", "вкладк*"],
        ),
        "focus_window" => (
            "Переключение окна",
            Windows,
            &["переключ*", "фокус*", "active window"],
        ),
        "layout_window" => (
            "Размещение окна",
            Windows,
            &["слева", "справа", "разверн*", "расклад*", "maximize"],
        ),
        "find_files" => (
            "Поиск файлов",
            Documents,
            &[
                "файл*",
                "папк*",
                "загрузк*",
                "документ*",
                "workspace",
                "file*",
            ],
        ),
        "find_text" => (
            "Поиск по содержимому",
            Documents,
            &[
                "содержим*",
                "внутри",
                "фраз*",
                "pdf",
                "docx",
                "odt",
                "отчет*",
                "договор*",
            ],
        ),
        "image_ocr" => (
            "Распознавание текста",
            Documents,
            &[
                "прочита*",
                "распозна*",
                "ocr",
                "скан*",
                "текст на",
                "изображен*",
            ],
        ),
        "screen_look" => (
            "Просмотр экрана",
            Screen,
            &["экран*", "монитор*", "скрин*", "screenshot", "screen"],
        ),
        "screen_input" => (
            "Мышь и клавиатура",
            Screen,
            &["нажм*", "клик*", "прокрут*", "мыш*", "клавиш*", "введи"],
        ),
        "system_load" => (
            "Нагрузка ПК",
            System,
            &[
                "нагруз*",
                "памят*",
                "процессор*",
                "процесс*",
                "cpu",
                "gpu",
                "ram",
                "vram",
                "диск*",
            ],
        ),
        "system_logs" => (
            "Диагностика",
            System,
            &["ошибк*", "журнал*", "лог*", "упал*", "diagnostic*", "error"],
        ),
        "reminder" => (
            "Напоминание",
            Automation,
            &["напомн*", "напоминан*", "remind*", "таймер*", "будильник*"],
        ),
        "scenario" => (
            "Сценарий",
            Automation,
            &["сценар*", "макрос*", "рутин*", "scenario", "routine"],
        ),
        "system_audio" => (
            "Системный звук",
            Media,
            &["звук*", "громк*", "сделай тише", "mute", "volume"],
        ),
        "music" => (
            "Музыка в «Орните»",
            Media,
            &[
                "музык*",
                "трек*",
                "песн*",
                "плеер*",
                "пауз*",
                "аудио*",
                "music",
                "play",
                "resume",
            ],
        ),
        "tv" => (
            "Телевизор «Мансарда»",
            Media,
            &["телевизор*", "мансард*", "chromecast", "тв", "трансляц*"],
        ),
        "youtube_search" => (
            "Поиск видео на YouTube",
            Web,
            &["ютуб*", "youtube", "видео*", "ролик*"],
        ),
        "account_status" => (
            "Подключённые аккаунты",
            Accounts,
            &[
                "аккаунт*",
                "привяз*",
                "профил*",
                "яндекс*",
                "вк",
                "vk",
                "google",
                "гугл*",
            ],
        ),
        "github_read" => (
            "GitHub: репозитории и задачи",
            Accounts,
            &[
                "github",
                "гитхаб*",
                "репозитор*",
                "issue*",
                "pull request",
                "pr",
            ],
        ),
        _ => panic!("missing tool metadata: {id}"),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn selects_related_groups_and_respects_permissions() {
        let local = Availability {
            screen: true,
            local: true,
        };
        let selected = select("Найди договор PDF и поставь напоминание", local);
        assert!(selected.contains("find_text") && selected.contains("reminder"));
        assert!(!selected.contains("screen_input") && !selected.contains("tv"));
        let external = Availability {
            screen: false,
            local: false,
        };
        let selected = select("что-нибудь непонятное", external);
        assert!(selected.contains("open_app") && selected.contains("youtube_search"));
        assert!(!selected.contains("screen_look") && !selected.contains("github_read"));
    }
}
