use std::sync::{
    Arc,
    mpsc::{self, Receiver, Sender},
};

use eframe::egui::{Context, Key, Modifiers};
use tokio::{runtime::Handle, sync::oneshot, task::JoinHandle};
use tokio_util::sync::CancellationToken;

use crate::{
    accounts::{DevicePrompt, MusicCode, Pending, Provider, Registration},
    audio::{self, Devices, WakePhase},
    desktop::ActionReport,
    local,
    model::{self, Client, Delta, Summary},
    screen::ScreenAccess,
    storage::{Chat, MAX_CONTEXT, MIN_CONTEXT, Role, Settings, Store},
};

mod appearance;
mod interface;
mod music;
mod settings;

enum Event {
    Delta(Delta),
    Answer(anyhow::Result<Option<Summary>>),
    Recognizing,
    Recorded(anyhow::Result<String>),
    WakePhase(u64, WakePhase),
    Wake(u64, anyhow::Result<String>),
    AudioError(String),
    LocalModels(anyhow::Result<Vec<String>>),
    ApiModels(anyhow::Result<Vec<String>>),
    Devices(anyhow::Result<(Devices, Devices)>),
    ScreenOpened(anyhow::Result<Arc<ScreenAccess>>),
    ScreenClosed(Arc<ScreenAccess>),
    Reminders(Vec<String>),
    TvPaired(anyhow::Result<()>),
    AccountDone(anyhow::Result<()>),
    AccountCode(DevicePrompt),
    MusicCode(MusicCode),
    MusicAccountDone(anyhow::Result<()>),
    GithubProfileSaved(anyhow::Result<String>),
    VkReady(anyhow::Result<Pending>),
    MusicResult(String),
}

#[derive(Clone)]
struct Events {
    sender: Sender<Event>,
    context: Context,
}

impl Events {
    fn send(&self, event: Event) {
        if self.sender.send(event).is_ok() {
            self.context.request_repaint();
        }
    }
}

pub struct App {
    store: Store,
    chat: Chat,
    runtime: Handle,
    client: Client,
    inbox: Receiver<Event>,
    events: Events,
    composer: String,
    answer: String,
    thoughts: String,
    actions: Vec<ActionReport>,
    action_in_progress: Option<&'static str>,
    show_thoughts: bool,
    notice: String,
    generation: Option<oneshot::Sender<()>>,
    generating: bool,
    recording: bool,
    stop_recording: Option<oneshot::Sender<()>>,
    speaker: Option<JoinHandle<()>>,
    wake: Option<JoinHandle<()>>,
    wake_id: u64,
    wake_phase: WakePhase,
    wake_failed: bool,
    screen_pending: Option<CancellationToken>,
    screen_access: Option<Arc<ScreenAccess>>,
    draft: Option<Settings>,
    settings_page: settings::Page,
    connections: settings::Connections,
    local_models: Vec<String>,
    api_models: Vec<String>,
    inputs: Devices,
    outputs: Devices,
    tv_pairing: bool,
    delete_chat: Option<String>,
}

impl App {
    pub fn new(
        cc: &eframe::CreationContext<'_>,
        store: Store,
        runtime: Handle,
        client: Client,
    ) -> Self {
        appearance::install(&cc.egui_ctx);
        let (sender, inbox) = mpsc::channel();
        let chat = store.chats.first().cloned().unwrap_or_default();
        let app = Self {
            store,
            chat,
            runtime,
            client,
            inbox,
            events: Events {
                sender,
                context: cc.egui_ctx.clone(),
            },
            composer: String::new(),
            answer: String::new(),
            thoughts: String::new(),
            actions: Vec::new(),
            action_in_progress: None,
            show_thoughts: false,
            notice: String::new(),
            generation: None,
            generating: false,
            recording: false,
            stop_recording: None,
            speaker: None,
            wake: None,
            wake_id: 0,
            wake_phase: WakePhase::Waiting,
            wake_failed: false,
            screen_pending: None,
            screen_access: None,
            draft: None,
            settings_page: settings::Page::Model,
            connections: settings::Connections::default(),
            local_models: Vec::new(),
            api_models: Vec::new(),
            inputs: Vec::new(),
            outputs: Vec::new(),
            tv_pairing: false,
            delete_chat: None,
        };
        app.refresh_models();
        let tools = app.client.tools.clone();
        let events = app.events.clone();
        app.runtime.spawn(async move {
            let mut timer = tokio::time::interval(std::time::Duration::from_secs(1));
            loop {
                timer.tick().await;
                if let Ok(due) = tools.reminders_due().await
                    && !due.is_empty()
                {
                    events.send(Event::Reminders(due));
                }
            }
        });
        app
    }

    fn busy(&self) -> bool {
        self.generating || self.recording
    }

    fn notice(&mut self, error: anyhow::Error) {
        self.notice = error.to_string();
    }

    fn refresh_models(&self) {
        let events = self.events.clone();
        self.runtime.spawn_blocking(move || {
            events.send(Event::LocalModels(local::models()));
        });
    }

    fn refresh_api_models(&self, settings: Settings) {
        let client = self.client.clone();
        let events = self.events.clone();
        self.runtime.spawn(async move {
            events.send(Event::ApiModels(client.api_models(&settings).await));
        });
    }

    fn refresh_devices(&self) {
        let events = self.events.clone();
        self.runtime.spawn(async move {
            let (inputs, outputs) =
                tokio::join!(audio::devices("sources"), audio::devices("sinks"));
            events.send(Event::Devices(
                inputs.and_then(|inputs| outputs.map(|outputs| (inputs, outputs))),
            ));
        });
    }

    fn pair_tv(&mut self) {
        self.tv_pairing = true;
        let tools = self.client.tools.clone();
        let events = self.events.clone();
        self.runtime.spawn(async move {
            events.send(Event::TvPaired(tools.pair_tv().await));
        });
    }

    fn connect_account(&mut self, provider: Provider, registration: Registration) {
        self.notice.clear();
        let stop = CancellationToken::new();
        self.connections.running = Some(stop.clone());
        let accounts = self.client.tools.accounts.clone();
        let events = self.events.clone();
        self.runtime.spawn(async move {
            if provider == Provider::Vk {
                let result = tokio::select! {
                    biased;
                    _ = stop.cancelled() => Err(anyhow::anyhow!("Привязка отменена")),
                    result = accounts.begin_vk(registration) => result,
                };
                events.send(Event::VkReady(result));
            } else {
                events.send(Event::AccountDone(
                    accounts.connect(provider, registration, stop).await,
                ));
            }
        });
    }

    fn connect_account_by_code(&mut self, provider: Provider) {
        let registration = match self.client.tools.accounts.registration(provider) {
            Ok(registration) => registration,
            Err(error) => {
                self.notice(error);
                return;
            }
        };
        self.notice.clear();
        let stop = CancellationToken::new();
        self.connections.running = Some(stop.clone());
        let accounts = self.client.tools.accounts.clone();
        let events = self.events.clone();
        self.runtime.spawn(async move {
            let result = accounts
                .connect_device(provider, registration, stop, |prompt| {
                    events.send(Event::AccountCode(prompt));
                })
                .await;
            events.send(Event::AccountDone(result));
        });
    }

    fn finish_vk(&mut self, pending: Pending, callback: String) {
        let stop = CancellationToken::new();
        self.connections.running = Some(stop.clone());
        let accounts = self.client.tools.accounts.clone();
        let events = self.events.clone();
        self.runtime.spawn(async move {
            let result = tokio::select! {
                biased;
                _ = stop.cancelled() => Err(anyhow::anyhow!("Привязка отменена")),
                result = accounts.finish_vk(pending, &callback) => result,
            };
            events.send(Event::AccountDone(result));
        });
    }

    fn refresh_accounts(&mut self) {
        if let Err(error) = self.connections.refresh(&self.client.tools.accounts) {
            self.notice(error);
        }
    }

    fn save_github_profile(&mut self, input: String) {
        self.connections.saving_github = true;
        self.notice = "Проверяю профиль GitHub…".into();
        let accounts = self.client.tools.accounts.clone();
        let events = self.events.clone();
        self.runtime.spawn(async move {
            events.send(Event::GithubProfileSaved(
                accounts.save_github_profile(&input).await,
            ));
        });
    }

    fn music_control(&self, action: &'static str, track: String) {
        let tools = self.client.tools.clone();
        let events = self.events.clone();
        self.runtime.spawn(async move {
            let args = serde_json::json!({"action":action,"track":track}).to_string();
            let outcome = tools.execute("music", &args, None, true).await;
            events.send(Event::MusicResult(outcome.report.detail));
        });
    }

    fn open_chat(&mut self, chat: Chat) {
        self.chat = chat;
        self.composer.clear();
        self.thoughts.clear();
        self.notice.clear();
        self.stop_speech();
    }

    fn send(&mut self, text: String) {
        if self.busy() || text.trim().is_empty() {
            return;
        }
        if let Some(cleaned) = without_login_links(&text) {
            self.composer = cleaned;
            self.notice = "Сообщение не отправлено. Ссылка для входа удалена. Аккаунты подключаются в настройках.".into();
            return;
        }
        self.notice.clear();
        self.stop_speech();
        self.stop_wake();
        self.thoughts.clear();
        self.answer.clear();
        let mut chat = self.chat.clone();
        chat.push(Role::User, text, None, Vec::new());
        if let Err(error) = self.store.save_chat(&chat) {
            self.notice(error);
            return;
        }
        self.chat = chat;
        self.composer.clear();
        self.generating = true;
        let messages = self.chat.messages.clone();
        let settings = self.store.settings.clone();
        let screen = self.screen_access.clone();
        let client = self.client.clone();
        let events = self.events.clone();
        let (stop, cancel) = oneshot::channel();
        self.generation = Some(stop);
        self.runtime.spawn(async move {
            let result = tokio::select! {
                biased;
                _ = cancel => Ok(None),
                done = client.chat(&settings, &messages, screen, |delta| events.send(Event::Delta(delta))) => done.map(Some),
            };
            events.send(Event::Answer(result));
        });
    }

    fn finish(&mut self, result: anyhow::Result<Option<Summary>>) {
        self.generation = None;
        self.generating = false;
        let text = std::mem::take(&mut self.answer);
        let mut actions = std::mem::take(&mut self.actions);
        if let Some(title) = self.action_in_progress.take() {
            actions.push(ActionReport {
                title: title.into(),
                detail: "Запрос остановлен, результат действия неизвестен".into(),
                ok: false,
                files: Vec::new(),
                links: Vec::new(),
            });
        }
        let speak = matches!(&result, Ok(Some(_))) && self.store.settings.tts_enabled;
        let stats = match result {
            Ok(Some(summary)) => {
                self.chat.context_used = summary.context_used;
                Some(summary.stats)
            }
            Ok(None) => None,
            Err(error) => {
                self.notice(error);
                None
            }
        };
        if !text.trim().is_empty() || !actions.is_empty() {
            self.chat
                .push(Role::Assistant, text.clone(), stats, actions);
            if let Err(error) = self.store.save_chat(&self.chat) {
                self.notice(error);
            }
            if speak && !text.trim().is_empty() {
                let settings = self.store.settings.clone();
                let events = self.events.clone();
                self.speaker = Some(self.runtime.spawn(async move {
                    if let Err(error) = audio::speak(&text, &settings).await {
                        events.send(Event::AudioError(error.to_string()));
                    }
                    events.context.request_repaint();
                }));
            }
        }
    }

    fn stop_speech(&mut self) {
        if let Some(task) = self.speaker.take() {
            task.abort();
        }
    }

    fn stop_wake(&mut self) {
        if let Some(task) = self.wake.take() {
            task.abort();
            self.wake_id = self.wake_id.wrapping_add(1);
        }
        self.wake_phase = WakePhase::Waiting;
    }

    fn set_wake_enabled(&mut self, enabled: bool) {
        if !enabled {
            self.stop_wake();
            self.store.settings.wake_enabled = false;
        }
        let mut settings = self.store.settings.clone();
        settings.wake_enabled = enabled;
        match self.store.save_settings(settings) {
            Ok(()) => {
                self.wake_failed = false;
                self.notice.clear();
            }
            Err(error) => self.notice(error),
        }
    }

    fn listen_for_wake(&mut self) {
        if self.busy()
            || self.speaker.is_some()
            || self.draft.is_some()
            || self.screen_pending.is_some()
            || self.wake_failed
            || self.wake.is_some()
            || !self.store.settings.wake_enabled
        {
            return;
        }
        let id = self.wake_id;
        let events = self.events.clone();
        let settings = self.store.settings.clone();
        self.wake = Some(self.runtime.spawn(async move {
            let result = audio::wait_for_wake(&settings, |phase| {
                events.send(Event::WakePhase(id, phase));
            })
            .await;
            events.send(Event::Wake(id, result));
        }));
    }

    fn record_or_stop(&mut self) {
        if let Some(stop) = self.generation.take() {
            let _ = stop.send(());
            self.stop_screen();
        } else if let Some(stop) = self.stop_recording.take() {
            let _ = stop.send(());
        } else if !self.busy() {
            self.stop_speech();
            self.stop_wake();
            self.notice.clear();
            self.recording = true;
            let (stop, receiver) = oneshot::channel();
            self.stop_recording = Some(stop);
            let settings = self.store.settings.clone();
            let events = self.events.clone();
            self.runtime.spawn(async move {
                let result = audio::record(&settings, receiver, || {
                    events.send(Event::Recognizing);
                })
                .await;
                events.send(Event::Recorded(result));
            });
        }
    }

    fn toggle_screen(&mut self) {
        if self.screen_access.is_some() || self.screen_pending.is_some() {
            self.stop_screen();
        } else if !self.busy() {
            self.notice.clear();
            self.stop_wake();
            let stop = CancellationToken::new();
            self.screen_pending = Some(stop.clone());
            let events = self.events.clone();
            let client = self.client.clone();
            let settings = self.store.settings.clone();
            self.runtime.spawn(async move {
                events.send(Event::ScreenOpened(
                    client.enable_screen(&settings, stop).await,
                ));
            });
        }
    }

    fn stop_screen(&mut self) {
        if let Some(stop) = &self.screen_pending {
            stop.cancel();
        }
        if let Some(access) = self.screen_access.take() {
            access.revoke();
            if let Some(stop) = self.generation.take() {
                let _ = stop.send(());
            }
        }
    }

    fn finish_screen_request(&mut self, result: anyhow::Result<Arc<ScreenAccess>>) {
        let cancelled = self
            .screen_pending
            .take()
            .is_some_and(|stop| stop.is_cancelled());
        match result {
            Ok(access) => {
                if cancelled {
                    access.revoke();
                } else {
                    self.screen_access = Some(access.clone());
                }
                let events = self.events.clone();
                self.runtime.spawn(async move {
                    access.watch().await;
                    events.send(Event::ScreenClosed(access));
                });
            }
            Err(error) if !cancelled => self.notice(error),
            Err(_) => {}
        }
    }

    fn apply_events(&mut self) {
        while let Ok(event) = self.inbox.try_recv() {
            match event {
                Event::Delta(Delta::Answer(chunk)) => self.answer.push_str(&chunk),
                Event::Delta(Delta::Thought(chunk)) => self.thoughts.push_str(&chunk),
                Event::Delta(Delta::ClearAnswer) => self.answer.clear(),
                Event::Delta(Delta::ActionStarted(title)) => self.action_in_progress = Some(title),
                Event::Delta(Delta::ActionDone(report)) => {
                    self.action_in_progress = None;
                    self.actions.push(report);
                }
                Event::Answer(result) => self.finish(result),
                Event::Recognizing => self.stop_recording = None,
                Event::Recorded(result) => {
                    self.recording = false;
                    self.stop_recording = None;
                    match result {
                        Ok(text) if text.is_empty() => self.notice = "Речь не распознана".into(),
                        Ok(text) => self.send(text),
                        Err(error) => self.notice(error),
                    }
                }
                Event::WakePhase(id, phase) if id == self.wake_id => self.wake_phase = phase,
                Event::Wake(id, result) if id == self.wake_id => {
                    self.wake = None;
                    self.wake_phase = WakePhase::Waiting;
                    match result {
                        Ok(text) if text.is_empty() => {
                            self.notice = "Команда не распознана. Снова скажите «Орнит».".into();
                        }
                        Ok(text) => self.send(text),
                        Err(error) => {
                            self.wake_failed = true;
                            self.notice(error);
                        }
                    }
                }
                Event::Wake(..) | Event::WakePhase(..) => {}
                Event::AudioError(error) => self.notice = error,
                Event::MusicResult(result) => self.notice = result,
                Event::MusicCode(code) => self.show_music_code(code),
                Event::MusicAccountDone(result) => self.finish_music_account(result),
                Event::Reminders(due) => self.notice = format!("Напоминания: {}", due.join(" · ")),
                Event::TvPaired(result) => {
                    self.tv_pairing = false;
                    match result {
                        Ok(()) => self.notice = "Chromecast «Мансарда» привязан".into(),
                        Err(error) => self.notice(error),
                    }
                }
                Event::AccountDone(result) => {
                    self.connections.running = None;
                    self.connections.device = None;
                    match result {
                        Ok(()) => {
                            self.notice = "Аккаунт подключён".into();
                            self.refresh_accounts();
                        }
                        Err(error) => self.notice(error),
                    }
                }
                Event::AccountCode(prompt) => {
                    if self
                        .connections
                        .running
                        .as_ref()
                        .is_some_and(|stop| !stop.is_cancelled())
                    {
                        self.connections.device = Some(prompt);
                    }
                }
                Event::GithubProfileSaved(result) => {
                    self.connections.saving_github = false;
                    match result {
                        Ok(login) => {
                            self.notice = format!("Публичный профиль @{login} запомнен");
                            self.refresh_accounts();
                        }
                        Err(error) => self.notice(error),
                    }
                }
                Event::VkReady(result) => {
                    self.connections.running = None;
                    match result {
                        Ok(pending) => {
                            self.connections.vk = Some(pending);
                            self.notice =
                                "Завершите вход и вставьте адрес возврата только в поле VK ID"
                                    .into();
                        }
                        Err(error) => self.notice(error),
                    }
                }
                Event::LocalModels(Ok(models)) => self.local_models = models,
                Event::ApiModels(Ok(models)) => self.api_models = models,
                Event::Devices(Ok((inputs, outputs))) => {
                    self.inputs = inputs;
                    self.outputs = outputs;
                }
                Event::ScreenOpened(result) => self.finish_screen_request(result),
                Event::ScreenClosed(access) => {
                    if self
                        .screen_access
                        .as_ref()
                        .is_some_and(|current| Arc::ptr_eq(current, &access))
                    {
                        self.stop_screen();
                        self.notice = "Доступ к экрану завершён".into();
                    }
                }
                Event::LocalModels(Err(error))
                | Event::ApiModels(Err(error))
                | Event::Devices(Err(error)) => self.notice(error),
            }
        }
        if self.speaker.as_ref().is_some_and(JoinHandle::is_finished) {
            self.speaker = None;
        }
    }

    fn open_settings(&mut self) {
        self.stop_wake();
        self.draft = Some(self.store.settings.clone());
        self.settings_page = settings::Page::Model;
        self.refresh_devices();
    }

    fn save_settings(&mut self, mut settings: Settings) -> anyhow::Result<()> {
        settings.model = settings.model.trim().to_owned();
        anyhow::ensure!(!settings.model.is_empty(), "Укажите модель");
        settings.num_ctx = settings.num_ctx.clamp(MIN_CONTEXT, MAX_CONTEXT);
        settings.api_base_url = settings.api_base_url.trim().to_owned();
        if !settings.api_base_url.is_empty() || settings.model.starts_with("api:") {
            model::endpoint(&settings.api_base_url, "models")?;
        }
        if let Some(name) = settings.model.strip_prefix("api:") {
            anyhow::ensure!(!name.trim().is_empty(), "Укажите имя API-модели после api:");
        }
        let model_changed = self.store.settings.model != settings.model;
        self.store.save_settings(settings)?;
        if model_changed {
            self.stop_screen();
        }
        self.wake_failed = false;
        Ok(())
    }

    fn dialogs(&mut self, ctx: &Context) {
        if let Some(id) = self.delete_chat.clone() {
            settings::confirm(
                ctx,
                "Удалить диалог?",
                "Диалог будет удалён из истории Rust-версии.",
                |accepted| {
                    self.delete_chat = None;
                    if accepted && !self.busy() {
                        match self.store.delete_chat(&id) {
                            Ok(()) if id == self.chat.id => self
                                .open_chat(self.store.chats.first().cloned().unwrap_or_default()),
                            Ok(()) => {}
                            Err(error) => self.notice(error),
                        }
                    }
                },
            );
        }
    }
}

impl eframe::App for App {
    fn update(&mut self, ctx: &Context, _frame: &mut eframe::Frame) {
        self.apply_events();
        let capture = self.draft.is_none() && self.delete_chat.is_none();
        if capture {
            if ctx.input_mut(|input| input.consume_key(Modifiers::CTRL, Key::Space)) {
                self.record_or_stop();
            }
            if !self.busy() && ctx.input_mut(|input| input.consume_key(Modifiers::CTRL, Key::R)) {
                self.open_chat(Chat::default());
                ctx.memory_mut(|memory| memory.request_focus(interface::composer_id()));
            }
            if ctx.input(|input| input.key_pressed(Key::Escape)) {
                self.stop_speech();
                self.stop_screen();
                if self.generating || self.recording {
                    self.record_or_stop();
                } else if self.wake.is_some() {
                    self.set_wake_enabled(false);
                }
            }
        }
        self.sidebar(ctx);
        self.header(ctx);
        self.footer(ctx);
        self.feed(ctx);
        self.settings_window(ctx);
        if self.draft.is_none() || self.settings_page != settings::Page::Connections {
            self.connections.music.cancel_login();
        }
        self.dialogs(ctx);
        self.listen_for_wake();
        if self.speaker.is_some() {
            ctx.request_repaint_after(std::time::Duration::from_millis(250));
        }
    }
}

fn without_login_links(text: &str) -> Option<String> {
    if !text.contains("://") {
        return None;
    }
    let mut removed = false;
    let cleaned = text
        .split_inclusive(char::is_whitespace)
        .map(|part| {
            if part.contains("://") {
                let lower = part.to_ascii_lowercase();
                if lower.contains("access_token=")
                    || lower.contains("refresh_token=")
                    || (lower.contains("state=")
                        && (lower.contains("?code=") || lower.contains("&code=")))
                {
                    removed = true;
                    return &part[part.trim_end().len()..];
                }
            }
            part
        })
        .collect();
    removed.then_some(cleaned)
}

#[cfg(test)]
mod tests {
    use super::without_login_links;

    #[test]
    fn oauth_redirects_do_not_belong_in_chat_history() {
        assert_eq!(
            without_login_links("адрес https://music.yandex.ru/#access_token=sample\nтекст")
                .as_deref(),
            Some("адрес \nтекст")
        );
        assert_eq!(
            without_login_links("http://localhost/?state=demo&code=sample").as_deref(),
            Some("")
        );
        assert!(without_login_links("Открой https://music.yandex.ru/").is_none());
    }
}
