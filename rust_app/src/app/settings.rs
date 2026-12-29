use std::collections::BTreeMap;

use eframe::egui::{
    self, Align, Button, Color32, ComboBox, Context, DragValue, Id, Layout, Modal, ScrollArea,
    Sides, Slider, TextEdit, Ui, vec2,
};
use tokio_util::sync::CancellationToken;

use crate::{
    accounts::{Accounts, DevicePrompt, Pending, Provider, Registration},
    audio::Devices,
    desktop::catalog,
    local,
    storage::{MAX_CONTEXT, MIN_CONTEXT, Settings},
};

use super::{
    App,
    appearance::{
        Icon, MUTED, SIDEBAR, SURFACE, TEXT, Tone, card, emphasis, icon_button, primary_button,
        regular, rule,
    },
};

#[derive(Clone, Copy, PartialEq)]
pub(super) enum Page {
    Model,
    Provider,
    Audio,
    Connections,
    Tools,
}

pub(super) struct Connections {
    pub(super) music: super::music::Music,
    provider: Provider,
    registration: Registration,
    labels: BTreeMap<Provider, String>,
    registered: BTreeMap<Provider, bool>,
    github_profile: Option<String>,
    github_input: String,
    pub(super) saving_github: bool,
    youtube_key: String,
    youtube_saved: bool,
    vk_callback: String,
    pub(super) running: Option<CancellationToken>,
    pub(super) vk: Option<Pending>,
    pub(super) device: Option<DevicePrompt>,
    music_track: String,
    filter: String,
}

impl Default for Connections {
    fn default() -> Self {
        Self {
            music: Default::default(),
            provider: Provider::Google,
            registration: Registration::default(),
            labels: BTreeMap::new(),
            registered: BTreeMap::new(),
            github_profile: None,
            github_input: String::new(),
            saving_github: false,
            youtube_key: String::new(),
            youtube_saved: false,
            vk_callback: String::new(),
            running: None,
            vk: None,
            device: None,
            music_track: String::new(),
            filter: String::new(),
        }
    }
}

impl Connections {
    pub(super) fn refresh(&mut self, accounts: &Accounts) -> anyhow::Result<()> {
        self.music.refresh(accounts)?;
        self.labels = accounts.labels()?;
        self.registered = accounts.registrations()?;
        self.github_profile = accounts.github_profile()?;
        self.youtube_saved = accounts.youtube_key_present()?;
        Ok(())
    }
}

enum Action {
    Continue,
    Close,
    Save,
}

impl App {
    pub(super) fn settings_window(&mut self, ctx: &Context) {
        let Some(mut draft) = self.draft.take() else {
            return;
        };
        let height = (ctx.content_rect().height() - 203.0).clamp(155.0, 370.0);
        let modal = Modal::new(Id::new("ornit-settings"))
            .frame(card(SIDEBAR, 16, 18))
            .backdrop_color(Color32::from_black_alpha(165))
            .show(ctx, |ui| {
                ui.set_width((ctx.content_rect().width() - 72.0).clamp(320.0, 510.0));
                let close = Sides::new()
                    .height(32.0)
                    .show(
                        ui,
                        |ui| ui.label(emphasis("Настройки", 23.0)),
                        |ui| {
                            icon_button(
                                ui,
                                Icon::Close,
                                "Закрыть настройки",
                                Tone::Quiet,
                                29.0,
                                true,
                            )
                            .clicked()
                        },
                    )
                    .1;
                ui.horizontal_wrapped(|ui| {
                    for (page, label) in [
                        (Page::Model, "Модель"),
                        (Page::Provider, "Внешний API"),
                        (Page::Audio, "Звук и голос"),
                        (Page::Connections, "Подключения"),
                        (Page::Tools, "Инструменты"),
                    ] {
                        if ui
                            .add(
                                Button::selectable(self.settings_page == page, label)
                                    .min_size(vec2(78.0, 33.0)),
                            )
                            .clicked()
                        {
                            self.settings_page = page;
                            if page == Page::Connections {
                                self.refresh_accounts();
                            }
                        }
                    }
                });
                rule(ui);
                ScrollArea::vertical()
                    .id_salt(self.settings_page as u8)
                    .auto_shrink([false, false])
                    .max_height(height)
                    .show(ui, |ui| match self.settings_page {
                        Page::Model => self.model_settings(ui, &mut draft),
                        Page::Provider => self.provider_settings(ui, &mut draft),
                        Page::Audio => self.audio_settings(ui, &mut draft),
                        Page::Connections => self.connections_page(ui),
                        Page::Tools => self.tools_page(ui),
                    });
                rule(ui);
                if !self.notice.is_empty() {
                    ui.label(regular(&self.notice, 12.0, TEXT));
                }
                if self.settings_page == Page::Connections && self.connections.music.busy() {
                    return if close {
                        Action::Close
                    } else {
                        Action::Continue
                    };
                }
                ui.allocate_ui_with_layout(
                    vec2(ui.available_width(), 34.0),
                    Layout::right_to_left(Align::Center),
                    |ui| {
                        if primary_button(ui, "Сохранить").clicked() {
                            Action::Save
                        } else if ui.button("Отмена").clicked() || close {
                            Action::Close
                        } else {
                            Action::Continue
                        }
                    },
                )
                .inner
            });
        match modal.inner {
            Action::Save => match self.save_settings(draft.clone()) {
                Ok(()) => {
                    if !self.store.settings.tts_enabled {
                        self.stop_speech();
                    }
                    return;
                }
                Err(error) => self.notice(error),
            },
            Action::Close => return,
            Action::Continue if modal.should_close() => return,
            Action::Continue => {}
        }
        self.draft = Some(draft);
    }

    fn model_settings(&mut self, ui: &mut Ui, draft: &mut Settings) {
        card(SURFACE, 10, 11).show(ui, |ui| {
            ui.set_width(ui.available_width());
            section_label(
                ui,
                "Активная модель",
                "Выберите локальную модель llama.cpp или настройте внешний API.",
            );
            field(ui, &mut draft.model, "Имя модели", false);
            ui.horizontal_wrapped(|ui| {
                ComboBox::from_id_salt("local-models")
                    .selected_text("Модели GGUF")
                    .width(144.0)
                    .show_ui(ui, |ui| {
                        if self.local_models.is_empty() {
                            ui.label(regular("Модели не найдены", 12.0, MUTED));
                        }
                        for model in &self.local_models {
                            ui.selectable_value(&mut draft.model, model.clone(), model);
                        }
                    });
                if ui.button("Обновить").clicked() {
                    self.refresh_models();
                }
                if ui.button("Папка моделей").clicked()
                    && let Err(error) = local::open_models_folder()
                {
                    self.notice(error);
                }
            });
            rule(ui);
            ui.horizontal_wrapped(|ui| {
                ui.label(emphasis("Контекст", 12.0));
                ui.add(DragValue::new(&mut draft.num_ctx).range(MIN_CONTEXT..=MAX_CONTEXT));
                ui.checkbox(&mut draft.think, "Размышления");
            });
            ui.horizontal(|ui| {
                ui.label(regular("Пакет токенов llama.cpp", 12.0, MUTED));
                ui.add(DragValue::new(&mut draft.llama_batch_size).range(0..=u32::MAX))
                    .on_hover_text(
                        "Меньший пакет может снизить расход видеопамяти при обработке запроса",
                    );
                ui.label(regular("0 — авто", 11.0, MUTED));
            });
        });
        card(SURFACE, 10, 11).show(ui, |ui| {
            ui.set_width(ui.available_width());
            section_label(
                ui,
                "Добавление модели",
                "Поместите файл .gguf в папку моделей и обновите список. Для изображений добавьте проектор с тем же именем и суффиксом .mmproj.gguf.",
            );
        });
    }

    fn provider_settings(&self, ui: &mut Ui, draft: &mut Settings) {
        card(SURFACE, 10, 11).show(ui, |ui| {
            ui.set_width(ui.available_width());
            section_label(
                ui,
                "OpenAI-совместимый API",
                "Адрес сервера и ключ доступа.",
            );
            ui.label(regular("Базовый URL", 11.0, MUTED));
            field(ui, &mut draft.api_base_url, "https://example.com/v1", false);
            ui.label(regular("API-ключ", 11.0, MUTED));
            field(ui, &mut draft.api_key, "Введите ключ", true);
            rule(ui);
            ui.label(emphasis("Модель провайдера", 14.0));
            let select = Sides::new()
                .shrink_left()
                .show(
                    ui,
                    |ui| field(ui, &mut draft.api_model, "Имя API-модели", false),
                    |ui| ui.button("Выбрать в чате").clicked(),
                )
                .1;
            if select && !draft.api_model.trim().is_empty() {
                draft.model = format!("api:{}", draft.api_model.trim());
            }
            ui.horizontal_wrapped(|ui| {
                if ui.button("Получить список моделей").clicked() {
                    self.refresh_api_models(draft.clone());
                }
                if !self.api_models.is_empty() {
                    ComboBox::from_id_salt("api-models")
                        .selected_text("Модели провайдера")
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
            });
        });
    }

    fn audio_settings(&mut self, ui: &mut Ui, draft: &mut Settings) {
        card(SURFACE, 10, 11).show(ui, |ui| {
            ui.set_width(ui.available_width());
            let refresh = Sides::new()
                .show(
                    ui,
                    |ui| ui.label(emphasis("Аудиоустройства", 14.0)),
                    |ui| ui.button("Обновить").clicked(),
                )
                .1;
            if refresh {
                self.refresh_devices();
            }
            ui.columns(2, |columns| {
                device_selector(
                    &mut columns[0],
                    "Микрофон",
                    &self.inputs,
                    &mut draft.input_device,
                );
                device_selector(
                    &mut columns[1],
                    "Динамик",
                    &self.outputs,
                    &mut draft.output_device,
                );
            });
            ui.checkbox(&mut draft.wake_enabled, "Слушать ключевое слово «Орнит»");
        });
        card(SURFACE, 10, 11).show(ui, |ui| {
            ui.set_width(ui.available_width());
            ui.label(emphasis("Озвучка ответов", 14.0));
            ui.checkbox(&mut draft.tts_enabled, "Озвучивать ответы через Piper");
            ui.label(regular("Файл голоса", 11.0, MUTED));
            field(
                ui,
                &mut draft.tts_model,
                "Путь к голосу Piper (.onnx)",
                false,
            );
            ui.columns(2, |columns| {
                columns[0].label(regular("Длительность речи", 11.0, MUTED));
                columns[0].add(Slider::new(&mut draft.tts_length_scale, 0.3..=3.0));
                columns[1].label(regular("Громкость", 11.0, MUTED));
                columns[1].add(Slider::new(&mut draft.tts_volume, 0.0..=1.0));
            });
        });
        card(SURFACE, 10, 11).show(ui, |ui| {
            ui.set_width(ui.available_width());
            section_label(
                ui,
                "Chromecast «Мансарда»",
                "Подтвердите привязку, когда телевизор доступен в вашей локальной сети.",
            );
            if ui
                .add_enabled(!self.tv_pairing, Button::new("Привязать ТВ"))
                .clicked()
            {
                self.pair_tv();
            }
        });
    }

    fn connections_page(&mut self, ui: &mut Ui) {
        let other_pending = self.connections.running.is_some() || self.connections.vk.is_some();
        if !other_pending {
            self.music_card(ui);
            if self.connections.music.busy() {
                return;
            }
        }
        egui::CollapsingHeader::new("Другие сервисы: Google, GitHub, Яндекс ID и VK")
            .open(other_pending.then_some(true))
            .show_unindented(ui, |ui| self.other_accounts(ui));
        self.local_music_card(ui);
    }

    fn other_accounts(&mut self, ui: &mut Ui) {
        card(SURFACE, 10, 11).show(ui, |ui| {
            ui.set_width(ui.available_width());
            section_label(ui, "Аккаунты", "Выберите сервис и войдите на его официальной странице.");
            let pending = self.connections.running.is_some() || self.connections.vk.is_some();
            let previous = self.connections.provider;
            ui.add_enabled_ui(!pending, |ui| {
                ComboBox::from_id_salt("account-provider").selected_text(self.connections.provider.name()).show_ui(ui, |ui| {
                    for provider in Provider::ALL {
                        ui.selectable_value(&mut self.connections.provider, provider, provider.name());
                    }
                });
            });
            let provider = self.connections.provider;
            if previous != provider {
                self.connections.registration = Registration::default();
            }
            if provider == Provider::Github && !pending {
                self.github_public_profile(ui);
            }
            if let Some(name) = self.connections.labels.get(&provider) {
                ui.label(regular(format!("Подключён: {name}"), 12.0, TEXT));
                if ui.add_enabled(!pending, Button::new("Отвязать на этом ПК")).clicked() {
                    match self.client.tools.accounts.disconnect(provider) {
                        Ok(()) => {
                            self.notice = format!("{}: локальная привязка удалена", provider.name());
                            self.refresh_accounts();
                        }
                        Err(error) => self.notice(error),
                    }
                }
            }
            if let Some(device) = &self.connections.device {
                ui.label(regular(format!("Введите этот код на странице {}. Он действует несколько минут.", device.provider.name()), 12.0, MUTED));
                ui.horizontal_wrapped(|ui| {
                    ui.label(emphasis(&device.code, 19.0));
                    if ui.button("Скопировать код").clicked() {
                        ui.ctx().copy_text(device.code.clone());
                    }
                });
                ui.hyperlink_to("Открыть официальную страницу входа ↗", device.page);
                ui.label(regular("После подтверждения «Орнит» подключит аккаунт автоматически.", 12.0, MUTED));
            } else if self.connections.vk.is_some() {
                ui.label(regular("После входа в VK скопируйте адрес возврата localhost из браузера. Страница localhost может не открыться.", 12.0, MUTED));
                field(ui, &mut self.connections.vk_callback, "Адрес возврата VK ID", true);
                if ui.add_enabled(!self.connections.vk_callback.trim().is_empty(), Button::new("Завершить привязку")).clicked()
                    && let Some(pending) = self.connections.vk.take()
                {
                    let callback = std::mem::take(&mut self.connections.vk_callback);
                    self.finish_vk(pending, callback);
                }
            } else if self.connections.running.is_none() {
                if let Some(&has_secret) = self.connections.registered.get(&provider) {
                    ui.horizontal_wrapped(|ui| {
                        let browser = !provider.needs_secret() || has_secret;
                        if browser && ui.button("Войти").clicked() {
                            match self.client.tools.accounts.registration(provider) {
                                Ok(registration) => self.connect_account(provider, registration),
                                Err(error) => self.notice(error),
                            }
                        }
                        if provider.device_code_available(has_secret)
                            && ui.button(if browser { "Войти по коду" } else { "Войти" }).clicked()
                        {
                            self.connect_account_by_code(provider);
                        }
                    });
                } else {
                    ui.label(regular("Вход в аккаунт пока не настроен в этой сборке.", 12.0, MUTED));
                }
                egui::CollapsingHeader::new("Для разработчика")
                    .id_salt(("oauth-registration", provider.name()))
                    .show(ui, |ui| {
                        ui.hyperlink_to("Кабинет разработчика ↗", provider.developer_url());
                        ui.label(regular(format!("Callback для входа в браузере: {}", provider.redirect()), 11.0, MUTED));
                        if provider == Provider::Github {
                            ui.label(regular("Для входа по коду включите Device Flow в настройках OAuth App. Для этого способа Client Secret не нужен.", 11.0, MUTED));
                        } else if provider == Provider::Yandex {
                            ui.label(regular("Для входа по коду Яндекс требует Client Secret приложения.", 11.0, MUTED));
                        }
                        field(ui, &mut self.connections.registration.client_id, "Client ID", false);
                        if provider != Provider::Vk {
                            field(ui, &mut self.connections.registration.client_secret, "Client Secret", true);
                        }
                        let ready = !self.connections.registration.client_id.trim().is_empty();
                        if ui.add_enabled(ready, Button::new("Сохранить настройку")).clicked() {
                            let registration = std::mem::take(&mut self.connections.registration);
                            match self.client.tools.accounts.save_registration(provider, registration) {
                                Ok(()) => {
                                    self.notice = "Настройка сохранена. Теперь можно войти в аккаунт.".into();
                                    self.refresh_accounts();
                                    ui.ctx().request_repaint();
                                }
                                Err(error) => self.notice(error),
                            }
                        }
                    });
            }
            if pending && ui.button("Отменить вход").clicked() {
                if let Some(stop) = &self.connections.running {
                    stop.cancel();
                }
                self.connections.vk = None;
                self.connections.device = None;
                self.connections.vk_callback.clear();
                self.notice = "Привязка отменена".into();
            }
        });
        card(SURFACE, 10, 11).show(ui, |ui| {
            ui.set_width(ui.available_width());
            section_label(
                ui,
                "Поиск YouTube",
                "Для поиска видео подключите Google. Названия и ссылки появятся в чате.",
            );
            egui::CollapsingHeader::new("Настройка API для разработчика").show(ui, |ui| {
                field(
                    ui,
                    &mut self.connections.youtube_key,
                    "Ключ YouTube Data API",
                    true,
                );
                ui.horizontal_wrapped(|ui| {
                    if ui
                        .add_enabled(
                            !self.connections.youtube_key.trim().is_empty(),
                            Button::new("Сохранить ключ"),
                        )
                        .clicked()
                    {
                        let key = std::mem::take(&mut self.connections.youtube_key);
                        self.save_youtube_key(&key);
                    }
                    if self.connections.youtube_saved && ui.button("Удалить ключ").clicked()
                    {
                        self.save_youtube_key("");
                    }
                });
            });
        });
    }

    fn local_music_card(&mut self, ui: &mut Ui) {
        card(SURFACE, 10, 11).show(ui, |ui| {
            ui.set_width(ui.available_width());
            section_label(ui, "Встроенная музыка", "Добавьте свои аудиофайлы в папку. Воспроизведение управляется из «Орнита», без браузера.");
            if ui.button("Папка музыки").clicked()
                && let Err(error) = self.client.tools.open_music_folder()
            {
                self.notice(error);
            }
            field(ui, &mut self.connections.music_track, "Название файла", false);
            ui.horizontal_wrapped(|ui| {
                if ui.add_enabled(!self.connections.music_track.trim().is_empty(), Button::new("Играть")).clicked() {
                    self.music_control("play", self.connections.music_track.clone());
                }
                for (action, label) in [("pause", "Пауза"), ("resume", "Продолжить"), ("stop", "Стоп")] {
                    if ui.button(label).clicked() { self.music_control(action, String::new()); }
                }
            });
        });
    }

    fn github_public_profile(&mut self, ui: &mut Ui) {
        ui.label(regular(
            "Для открытых репозиториев и задач вход не нужен.",
            12.0,
            MUTED,
        ));
        if let Some(login) = &self.connections.github_profile {
            ui.label(regular(
                format!("Сохранён публичный профиль @{login}"),
                12.0,
                TEXT,
            ));
        }
        ui.add_enabled_ui(!self.connections.saving_github, |ui| {
            field(
                ui,
                &mut self.connections.github_input,
                "Ник или ссылка на профиль GitHub",
                false,
            );
            ui.horizontal_wrapped(|ui| {
                if ui
                    .add_enabled(
                        !self.connections.github_input.trim().is_empty(),
                        Button::new("Запомнить профиль"),
                    )
                    .clicked()
                {
                    let input = std::mem::take(&mut self.connections.github_input);
                    self.save_github_profile(input);
                }
                if self.connections.github_profile.is_some()
                    && ui.button("Забыть профиль").clicked()
                {
                    match self.client.tools.accounts.remove_github_profile() {
                        Ok(()) => {
                            self.notice = "Публичный профиль удалён из «Орнита»".into();
                            self.refresh_accounts();
                        }
                        Err(error) => self.notice(error),
                    }
                }
            });
        });
        rule(ui);
    }

    fn save_youtube_key(&mut self, key: &str) {
        match self.client.tools.accounts.set_youtube_key(key) {
            Ok(()) => {
                self.notice = if key.is_empty() {
                    "Ключ YouTube удалён"
                } else {
                    "Ключ YouTube сохранён"
                }
                .into();
                self.refresh_accounts();
            }
            Err(error) => self.notice(error),
        }
    }

    fn tools_page(&mut self, ui: &mut Ui) {
        field(ui, &mut self.connections.filter, "Найти инструмент", false);
        let query = self.connections.filter.trim().to_lowercase();
        let mut rows: Vec<_> = catalog::registry()
            .values()
            .filter(|tool| {
                query.is_empty()
                    || [tool.id.as_str(), tool.title, tool.group.label()]
                        .iter()
                        .any(|value| value.to_lowercase().contains(&query))
            })
            .collect();
        rows.sort_unstable_by_key(|tool| (tool.group, tool.title));
        let mut previous = None;
        for tool in rows {
            if previous != Some(tool.group) {
                ui.label(emphasis(tool.group.label(), 14.0));
                previous = Some(tool.group);
            }
            card(SURFACE, 8, 8).show(ui, |ui| {
                ui.set_width(ui.available_width());
                section_label(ui, tool.title, tool.description());
            });
        }
        if previous.is_none() {
            ui.label(regular("Инструменты не найдены", 12.0, MUTED));
        }
    }
}

fn section_label(ui: &mut Ui, title: &str, description: &str) {
    ui.vertical(|ui| {
        ui.spacing_mut().item_spacing.y = 1.0;
        ui.label(emphasis(title, 14.0));
        ui.label(regular(description, 12.0, MUTED));
    });
}

fn field(ui: &mut Ui, value: &mut String, hint: &str, secret: bool) {
    ui.add(
        TextEdit::singleline(value)
            .desired_width(ui.available_width())
            .margin(egui::Margin::symmetric(9, 7))
            .hint_text(hint)
            .password(secret),
    );
}

fn device_selector(ui: &mut Ui, title: &str, devices: &Devices, active: &mut String) {
    let current = devices.iter().find(|(id, _)| id == active).map_or_else(
        || {
            if active.is_empty() {
                "Системное устройство"
            } else {
                active.as_str()
            }
        },
        |(_, label)| label.as_str(),
    );
    ui.label(regular(title, 11.0, MUTED));
    ComboBox::from_id_salt(title)
        .selected_text(current)
        .truncate()
        .width(ui.available_width() - 12.0)
        .show_ui(ui, |ui| {
            ui.selectable_value(active, String::new(), "Системное устройство");
            for (id, label) in devices {
                ui.selectable_value(active, id.clone(), label);
            }
        });
}

pub(super) fn confirm(ctx: &Context, title: &str, text: &str, decide: impl FnOnce(bool)) {
    let modal = Modal::new(Id::new(("confirm", title)))
        .frame(card(SIDEBAR, 14, 18))
        .show(ctx, |ui| {
            ui.set_width(340.0);
            ui.label(emphasis(title, 20.0));
            ui.label(regular(text, 13.0, MUTED));
            ui.add_space(6.0);
            ui.allocate_ui_with_layout(
                vec2(ui.available_width(), 34.0),
                Layout::right_to_left(Align::Center),
                |ui| {
                    if primary_button(ui, "Удалить").clicked() {
                        Some(true)
                    } else if ui.button("Отмена").clicked() {
                        Some(false)
                    } else {
                        None
                    }
                },
            )
            .inner
        });
    if let Some(value) = modal.inner {
        decide(value);
    } else if modal.should_close() {
        decide(false);
    }
}
