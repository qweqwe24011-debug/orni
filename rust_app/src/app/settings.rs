use eframe::egui::{
    self, Align, Button, Color32, ComboBox, Context, DragValue, Id, Layout, Modal, ScrollArea,
    Sides, Slider, TextEdit, Ui, vec2,
};

use crate::{
    audio::Devices,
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
                ui.horizontal(|ui| {
                    for (page, label) in [
                        (Page::Model, "Модель"),
                        (Page::Provider, "Внешний API"),
                        (Page::Audio, "Звук и голос"),
                    ] {
                        if ui
                            .add(
                                Button::selectable(self.settings_page == page, label)
                                    .min_size(vec2(95.0, 33.0)),
                            )
                            .clicked()
                        {
                            self.settings_page = page;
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
                    });
                rule(ui);
                if !self.notice.is_empty() {
                    ui.label(regular(&self.notice, 12.0, TEXT));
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
            Action::Continue if self.delete_model.is_none() && modal.should_close() => return,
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
                "Выберите установленную модель или введите её имя.",
            );
            field(ui, &mut draft.model, "Имя модели", false);
            ui.horizontal_wrapped(|ui| {
                ComboBox::from_id_salt("local-models")
                    .selected_text("Модели Ollama")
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
                if self.local_models.contains(&draft.model)
                    && ui
                        .add_enabled(
                            !self.model_changing && !self.busy(),
                            Button::new("Удалить…"),
                        )
                        .clicked()
                {
                    self.delete_model = Some(draft.model.clone());
                }
            });
            rule(ui);
            ui.horizontal_wrapped(|ui| {
                ui.label(emphasis("Контекст", 12.0));
                ui.add(DragValue::new(&mut draft.num_ctx).range(MIN_CONTEXT..=MAX_CONTEXT));
                ui.checkbox(&mut draft.think, "Размышления в Ollama");
            });
            ui.horizontal(|ui| {
                ui.label(regular("Пакет токенов Ollama", 12.0, MUTED));
                ui.add(DragValue::new(&mut draft.ollama_batch_size).range(0..=u32::MAX))
                    .on_hover_text(
                        "Меньший пакет может снизить расход видеопамяти при обработке запроса",
                    );
                ui.label(regular("0 — авто", 11.0, MUTED));
            });
        });
        card(SURFACE, 10, 11).show(ui, |ui| {
            ui.set_width(ui.available_width());
            Sides::new().show(
                ui,
                |ui| ui.label(emphasis("Загрузка модели", 14.0)),
                |ui| ui.hyperlink_to("Каталог Ollama ↗", "https://ollama.com/search"),
            );
            let can_load = !self.model_changing && !self.pull_name.trim().is_empty();
            let load = Sides::new()
                .shrink_left()
                .show(
                    ui,
                    |ui| field(ui, &mut self.pull_name, "Например: ornith-1.5:9b", false),
                    |ui| ui.add_enabled(can_load, Button::new("Загрузить")).clicked(),
                )
                .1;
            if load {
                self.change_model_files(self.pull_name.trim().to_owned(), false);
            }
            if self.model_changing {
                ui.horizontal(|ui| {
                    ui.add(egui::Spinner::new().size(12.0));
                    ui.label(regular("Ollama выполняет операцию с моделью…", 12.0, MUTED));
                });
            }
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

    fn audio_settings(&self, ui: &mut Ui, draft: &mut Settings) {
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
