use std::sync::mpsc::{self, Receiver, Sender};

use eframe::egui::{
    self, Color32, Context, FontData, FontDefinitions, FontFamily, Key, Modifiers, RichText, Ui,
};
use tokio::{runtime::Handle, sync::oneshot, task::JoinHandle};

use crate::{
    audio::{self, Devices},
    model::{self, Client, Delta, Summary},
    storage::{Chat, MAX_CONTEXT, MIN_CONTEXT, Role, Settings, Store},
};

enum Event {
    Delta(Delta),
    Answer(anyhow::Result<Option<Summary>>),
    Recorded(anyhow::Result<String>),
    Wake(u64, anyhow::Result<String>),
    AudioError(String),
    LocalModels(anyhow::Result<Vec<String>>),
    ApiModels(anyhow::Result<Vec<String>>),
    ModelChanged(anyhow::Result<()>),
    Devices(anyhow::Result<(Devices, Devices)>),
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
    show_thoughts: bool,
    notice: String,
    generation: Option<oneshot::Sender<()>>,
    generating: bool,
    recording: bool,
    stop_recording: Option<oneshot::Sender<()>>,
    speaker: Option<JoinHandle<()>>,
    wake: Option<JoinHandle<()>>,
    wake_id: u64,
    wake_failed: bool,
    draft: Option<Settings>,
    local_models: Vec<String>,
    api_models: Vec<String>,
    inputs: Devices,
    outputs: Devices,
    pull_name: String,
    model_changing: bool,
    delete_chat: Option<String>,
    delete_model: Option<String>,
}

impl App {
    pub fn new(
        cc: &eframe::CreationContext<'_>,
        store: Store,
        runtime: Handle,
        client: Client,
    ) -> Self {
        set_theme(&cc.egui_ctx);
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
            show_thoughts: false,
            notice: String::new(),
            generation: None,
            generating: false,
            recording: false,
            stop_recording: None,
            speaker: None,
            wake: None,
            wake_id: 0,
            wake_failed: false,
            draft: None,
            local_models: Vec::new(),
            api_models: Vec::new(),
            inputs: Vec::new(),
            outputs: Vec::new(),
            pull_name: String::new(),
            model_changing: false,
            delete_chat: None,
            delete_model: None,
        };
        app.refresh_models();
        app
    }

    fn busy(&self) -> bool {
        self.generating || self.recording
    }

    fn notice(&mut self, error: anyhow::Error) {
        self.notice = error.to_string();
    }

    fn refresh_models(&self) {
        let client = self.client.clone();
        let events = self.events.clone();
        self.runtime.spawn(async move {
            events.send(Event::LocalModels(client.local_models().await));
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

    fn change_model_files(&mut self, model: String, delete: bool) {
        self.model_changing = true;
        let client = self.client.clone();
        let events = self.events.clone();
        self.runtime.spawn(async move {
            let result = if delete {
                client.delete(&model).await
            } else {
                client.pull(&model).await
            };
            events.send(Event::ModelChanged(result));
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
        self.notice.clear();
        self.stop_speech();
        self.stop_wake();
        self.thoughts.clear();
        self.answer.clear();
        let mut chat = self.chat.clone();
        chat.push(Role::User, text, None);
        if let Err(error) = self.store.save_chat(&chat) {
            self.notice(error);
            return;
        }
        self.chat = chat;
        self.composer.clear();
        self.generating = true;
        let messages = self.chat.messages.clone();
        let settings = self.store.settings.clone();
        let client = self.client.clone();
        let events = self.events.clone();
        let (stop, cancel) = oneshot::channel();
        self.generation = Some(stop);
        self.runtime.spawn(async move {
            let result = tokio::select! {
                biased;
                _ = cancel => Ok(None),
                done = client.chat(&settings, &messages, |delta| events.send(Event::Delta(delta))) => done.map(Some),
            };
            events.send(Event::Answer(result));
        });
    }

    fn finish(&mut self, result: anyhow::Result<Option<Summary>>) {
        self.generation = None;
        self.generating = false;
        let text = std::mem::take(&mut self.answer);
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
        if !text.trim().is_empty() {
            self.chat.push(Role::Assistant, text.clone(), stats);
            if let Err(error) = self.store.save_chat(&self.chat) {
                self.notice(error);
            }
            if speak {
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
    }

    fn listen_for_wake(&mut self) {
        if self.busy()
            || self.speaker.is_some()
            || self.draft.is_some()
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
            events.send(Event::Wake(id, audio::wait_for_wake(&settings).await));
        }));
    }

    fn record_or_stop(&mut self) {
        if let Some(stop) = self.generation.take() {
            let _ = stop.send(());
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
                events.send(Event::Recorded(audio::record(&settings, receiver).await));
            });
        }
    }

    fn apply_events(&mut self) {
        while let Ok(event) = self.inbox.try_recv() {
            match event {
                Event::Delta(Delta::Answer(chunk)) => self.answer.push_str(&chunk),
                Event::Delta(Delta::Thought(chunk)) => self.thoughts.push_str(&chunk),
                Event::Answer(result) => self.finish(result),
                Event::Recorded(result) => {
                    self.recording = false;
                    self.stop_recording = None;
                    match result {
                        Ok(text) if text.is_empty() => self.notice = "Речь не распознана".into(),
                        Ok(text) => self.send(text),
                        Err(error) => self.notice(error),
                    }
                }
                Event::Wake(id, result) if id == self.wake_id => {
                    self.wake = None;
                    match result {
                        Ok(text) => self.send(text),
                        Err(error) => {
                            self.wake_failed = true;
                            self.notice(error);
                        }
                    }
                }
                Event::Wake(..) => {}
                Event::AudioError(error) => self.notice = error,
                Event::LocalModels(Ok(models)) => self.local_models = models,
                Event::ApiModels(Ok(models)) => self.api_models = models,
                Event::Devices(Ok((inputs, outputs))) => {
                    self.inputs = inputs;
                    self.outputs = outputs;
                }
                Event::LocalModels(Err(error))
                | Event::ApiModels(Err(error))
                | Event::Devices(Err(error)) => self.notice(error),
                Event::ModelChanged(result) => {
                    self.model_changing = false;
                    match result {
                        Ok(()) => {
                            self.notice = "Список моделей обновлён".into();
                            self.refresh_models();
                        }
                        Err(error) => self.notice(error),
                    }
                }
            }
        }
        if self.speaker.as_ref().is_some_and(JoinHandle::is_finished) {
            self.speaker = None;
        }
    }

    fn open_settings(&mut self) {
        self.stop_wake();
        self.draft = Some(self.store.settings.clone());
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
        self.store.save_settings(settings)?;
        self.wake_failed = false;
        Ok(())
    }

    fn sidebar(&mut self, ctx: &Context) {
        egui::SidePanel::left("history")
            .resizable(true)
            .default_width(230.0)
            .show(ctx, |ui| {
                ui.heading("ОРНИТ");
                ui.label(RichText::new("Голосовой ассистент").weak());
                ui.separator();
                if ui
                    .add_enabled(!self.busy(), egui::Button::new("＋ Новый диалог"))
                    .clicked()
                {
                    self.open_chat(Chat::default());
                }
                ui.add_space(10.0);
                ui.label(RichText::new("ИСТОРИЯ").weak());
                let mut open = None;
                ui.add_enabled_ui(!self.busy(), |ui| {
                    egui::ScrollArea::vertical().show(ui, |ui| {
                        for chat in &self.store.chats {
                            ui.horizontal(|ui| {
                                if ui
                                    .small_button("×")
                                    .on_hover_text("Удалить диалог")
                                    .clicked()
                                {
                                    self.delete_chat = Some(chat.id.clone());
                                }
                                let title = if chat.title.is_empty() {
                                    "Диалог"
                                } else {
                                    &chat.title
                                };
                                if ui
                                    .selectable_label(chat.id == self.chat.id, title)
                                    .clicked()
                                {
                                    open = Some(chat.clone());
                                }
                            });
                        }
                    });
                });
                if let Some(chat) = open {
                    self.open_chat(chat);
                }
            });
    }

    fn header(&mut self, ctx: &Context) {
        egui::TopBottomPanel::top("top").show(ctx, |ui| {
            ui.horizontal_wrapped(|ui| {
                let title = if self.chat.title.is_empty() {
                    "Новый диалог"
                } else {
                    &self.chat.title
                };
                ui.heading(title);
                ui.separator();
                ui.label(RichText::new(&self.store.settings.model).weak());
                if ui.button("Настройки").clicked() {
                    self.open_settings();
                }
                ui.toggle_value(&mut self.show_thoughts, "Мысли");
            });
        });
    }

    fn footer(&mut self, ctx: &Context) {
        egui::TopBottomPanel::bottom("composer").show(ctx, |ui| {
            if !self.notice.is_empty() {
                ui.label(&self.notice);
            }
            let status = if self.generating {
                "Генерация ответа…"
            } else if self.stop_recording.is_some() {
                "Запись…"
            } else if self.recording {
                "Распознавание…"
            } else if self.speaker.is_some() {
                "Озвучивание…"
            } else if self.wake.is_some() {
                "Готов слушать · скажите «Орнит»"
            } else {
                "Готов"
            };
            ui.label(
                RichText::new(format!(
                    "{status}   ·   Контекст: {} / {}",
                    self.chat.context_used, self.store.settings.num_ctx
                ))
                .weak(),
            );
            ui.horizontal(|ui| {
                let label = if self.generating {
                    "Остановить ответ"
                } else if self.stop_recording.is_some() {
                    "Остановить запись"
                } else {
                    "Микрофон"
                };
                if ui
                    .add_enabled(
                        !self.recording || self.stop_recording.is_some(),
                        egui::Button::new(label),
                    )
                    .clicked()
                {
                    self.record_or_stop();
                }
                let response = ui.add_sized(
                    [(ui.available_width() - 100.0).max(40.0), 30.0],
                    egui::TextEdit::singleline(&mut self.composer).hint_text("Напишите сообщение…"),
                );
                let enter =
                    response.lost_focus() && ui.input(|input| input.key_pressed(Key::Enter));
                let clicked = ui
                    .add_enabled(!self.busy(), egui::Button::new("Отправить"))
                    .clicked();
                if !self.busy() && (enter || clicked) {
                    self.send(self.composer.trim().to_owned());
                    response.request_focus();
                }
            });
        });
    }

    fn feed(&self, ctx: &Context) {
        egui::CentralPanel::default().show(ctx, |ui| {
            egui::ScrollArea::vertical()
                .id_salt(&self.chat.id)
                .stick_to_bottom(true)
                .show(ui, |ui| {
                    for message in &self.chat.messages {
                        message_card(ui, message.role, &message.content);
                        if let Some(stats) = &message.stats
                            && let Some(secs) = stats.elapsed_s
                        {
                            let speed = stats
                                .tok_per_s
                                .map(|rate| format!("{rate:.1} ток/с · "))
                                .unwrap_or_default();
                            ui.label(RichText::new(format!("{speed}{secs:.1} с")).weak().small());
                        }
                        ui.add_space(12.0);
                    }
                    if self.show_thoughts && !self.thoughts.is_empty() {
                        egui::CollapsingHeader::new("Размышления")
                            .default_open(true)
                            .show(ui, |ui| {
                                ui.label(&self.thoughts);
                            });
                    }
                    if !self.answer.is_empty() {
                        message_card(ui, Role::Assistant, &self.answer);
                    }
                    if self.chat.messages.is_empty() {
                        ui.label("Начните диалог сообщением или кнопкой «Микрофон».");
                    }
                });
        });
    }

    fn settings_window(&mut self, ctx: &Context) {
        let Some(mut draft) = self.draft.take() else {
            return;
        };
        let mut opened = true;
        let mut apply = false;
        egui::Window::new("Настройки")
            .open(&mut opened)
            .default_width(520.0)
            .vscroll(true)
            .show(ctx, |ui| {
                ui.label("Активная модель");
                ui.text_edit_singleline(&mut draft.model);
                egui::ComboBox::from_label("Модели Ollama")
                    .selected_text("Выбрать")
                    .show_ui(ui, |ui| {
                        for model in &self.local_models {
                            ui.selectable_value(&mut draft.model, model.clone(), model);
                        }
                    });
                ui.horizontal(|ui| {
                    if ui.button("Обновить список").clicked() {
                        self.refresh_models();
                    }
                    if self.local_models.contains(&draft.model)
                        && ui
                            .add_enabled(
                                !self.model_changing && !self.busy(),
                                egui::Button::new("Удалить модель…"),
                            )
                            .clicked()
                    {
                        self.delete_model = Some(draft.model.clone());
                    }
                    ui.hyperlink_to("Каталог Ollama", "https://ollama.com/search");
                });
                ui.horizontal(|ui| {
                    ui.text_edit_singleline(&mut self.pull_name)
                        .on_hover_text("Имя модели в каталоге Ollama");
                    let name = self.pull_name.trim();
                    if ui
                        .add_enabled(
                            !self.model_changing && !name.is_empty(),
                            egui::Button::new("Загрузить"),
                        )
                        .clicked()
                    {
                        self.change_model_files(name.to_owned(), false);
                    }
                });
                if self.model_changing {
                    ui.label("Ollama выполняет операцию с моделью…");
                }
                ui.horizontal(|ui| {
                    ui.label("Контекст");
                    ui.add(
                        egui::DragValue::new(&mut draft.num_ctx).range(MIN_CONTEXT..=MAX_CONTEXT),
                    );
                    ui.checkbox(&mut draft.think, "Размышления в Ollama");
                });
                ui.separator();
                ui.label("OpenAI-совместимый API");
                ui.add(
                    egui::TextEdit::singleline(&mut draft.api_base_url)
                        .hint_text("Базовый URL, например https://example.com/v1"),
                );
                ui.add(
                    egui::TextEdit::singleline(&mut draft.api_key)
                        .password(true)
                        .hint_text("API-ключ"),
                );
                ui.horizontal(|ui| {
                    ui.add(
                        egui::TextEdit::singleline(&mut draft.api_model)
                            .hint_text("Имя API-модели"),
                    );
                    if ui.button("Выбрать").clicked() && !draft.api_model.trim().is_empty() {
                        draft.model = format!("api:{}", draft.api_model.trim());
                    }
                });
                if ui.button("Получить модели API").clicked() {
                    self.refresh_api_models(draft.clone());
                }
                if !self.api_models.is_empty() {
                    egui::ComboBox::from_label("Модели API")
                        .selected_text("Выбрать")
                        .show_ui(ui, |ui| {
                            for model in &self.api_models {
                                if ui
                                    .selectable_label(draft.api_model == *model, model)
                                    .clicked()
                                {
                                    draft.api_model = model.clone();
                                    draft.model = format!("api:{model}");
                                }
                            }
                        });
                }
                ui.separator();
                ui.checkbox(&mut draft.wake_enabled, "Слушать ключевое слово «Орнит»");
                ui.checkbox(&mut draft.tts_enabled, "Озвучивать ответы через Piper");
                device_selector(ui, "Микрофон", &self.inputs, &mut draft.input_device);
                device_selector(ui, "Динамик", &self.outputs, &mut draft.output_device);
                if ui.button("Обновить аудиоустройства").clicked() {
                    self.refresh_devices();
                }
                ui.label("Путь к голосу Piper (.onnx)");
                ui.text_edit_singleline(&mut draft.tts_model);
                ui.add(
                    egui::Slider::new(&mut draft.tts_length_scale, 0.3..=3.0)
                        .text("Длительность речи"),
                );
                ui.add(egui::Slider::new(&mut draft.tts_volume, 0.0..=1.0).text("Громкость"));
                if !self.notice.is_empty() {
                    ui.label(&self.notice);
                }
                apply = ui.button("Сохранить").clicked();
            });
        if apply {
            match self.save_settings(draft.clone()) {
                Ok(()) => {
                    if !self.store.settings.tts_enabled {
                        self.stop_speech();
                    }
                    return;
                }
                Err(error) => self.notice(error),
            }
        }
        if opened {
            self.draft = Some(draft);
        }
    }

    fn dialogs(&mut self, ctx: &Context) {
        if let Some(id) = self.delete_chat.clone() {
            confirm(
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
        if let Some(model) = self.delete_model.clone() {
            confirm(
                ctx,
                "Удалить модель?",
                &format!("Ollama удалит установленную модель «{model}»."),
                |accepted| {
                    self.delete_model = None;
                    if accepted && !self.busy() && !self.model_changing {
                        self.change_model_files(model.clone(), true);
                    }
                },
            );
        }
    }
}

impl eframe::App for App {
    fn update(&mut self, ctx: &Context, _frame: &mut eframe::Frame) {
        self.apply_events();
        let capture =
            self.draft.is_none() && self.delete_chat.is_none() && self.delete_model.is_none();
        if capture {
            if ctx.input_mut(|input| input.consume_key(Modifiers::CTRL, Key::Space)) {
                self.record_or_stop();
            }
            if !self.busy() && ctx.input_mut(|input| input.consume_key(Modifiers::CTRL, Key::R)) {
                self.open_chat(Chat::default());
            }
            if ctx.input(|input| input.key_pressed(Key::Escape)) {
                self.stop_speech();
                if self.generating || self.recording {
                    self.record_or_stop();
                }
            }
        }
        self.sidebar(ctx);
        self.header(ctx);
        self.footer(ctx);
        self.feed(ctx);
        self.settings_window(ctx);
        self.dialogs(ctx);
        self.listen_for_wake();
        if self.speaker.is_some() {
            ctx.request_repaint_after(std::time::Duration::from_millis(250));
        }
    }
}

fn device_selector(ui: &mut Ui, title: &str, devices: &Devices, active: &mut String) {
    let current = devices
        .iter()
        .find(|(id, _)| id == active)
        .map(|(_, label)| label.as_str())
        .unwrap_or_else(|| {
            if active.is_empty() {
                "Системное устройство"
            } else {
                active.as_str()
            }
        });
    egui::ComboBox::from_label(title)
        .selected_text(current)
        .show_ui(ui, |ui| {
            ui.selectable_value(active, String::new(), "Системное устройство");
            for (id, label) in devices {
                ui.selectable_value(active, id.clone(), label);
            }
        });
}

fn message_card(ui: &mut Ui, role: Role, content: &str) {
    let (label, gray) = match role {
        Role::User => ("Вы", 36),
        Role::Assistant => ("Орнит", 26),
    };
    egui::Frame::new()
        .fill(Color32::from_gray(gray))
        .corner_radius(8)
        .inner_margin(12)
        .show(ui, |ui| {
            ui.label(RichText::new(label).strong());
            ui.add(egui::Label::new(content).wrap().selectable(true));
        });
}

fn confirm(ctx: &Context, title: &str, text: &str, decide: impl FnOnce(bool)) {
    let mut answer = None;
    egui::Window::new(title)
        .collapsible(false)
        .resizable(false)
        .show(ctx, |ui| {
            ui.label(text);
            ui.horizontal(|ui| {
                if ui.button("Отмена").clicked() {
                    answer = Some(false);
                }
                if ui.button("Удалить").clicked() {
                    answer = Some(true);
                }
            });
        });
    if let Some(accepted) = answer {
        decide(accepted);
    }
}

fn set_theme(ctx: &Context) {
    let gray = Color32::from_gray;
    let mut visuals = egui::Visuals::dark();
    visuals.override_text_color = Some(gray(220));
    visuals.panel_fill = gray(17);
    visuals.window_fill = gray(25);
    visuals.extreme_bg_color = gray(12);
    visuals.selection.bg_fill = gray(64);
    visuals.selection.stroke.color = gray(225);
    visuals.hyperlink_color = gray(205);
    visuals.error_fg_color = gray(235);
    visuals.warn_fg_color = gray(195);
    ctx.set_visuals(visuals);
    let path = "/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf";
    if let Ok(bytes) = std::fs::read(path) {
        let mut fonts = FontDefinitions::default();
        fonts
            .font_data
            .insert("Noto Sans".into(), FontData::from_owned(bytes).into());
        fonts
            .families
            .entry(FontFamily::Proportional)
            .or_default()
            .insert(0, "Noto Sans".into());
        ctx.set_fonts(fonts);
    }
}
