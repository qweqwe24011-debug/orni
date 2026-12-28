use eframe::egui::{
    self, Align, Button, Color32, Context, FontId, Id, Key, Label, Layout, Margin, Modifiers,
    ScrollArea, Sides, TextEdit, Ui, vec2,
};

use crate::{
    audio::WakePhase,
    desktop::ActionReport,
    storage::{Chat, Role, Stats},
};

use super::{
    App,
    appearance::{
        ACCENT, BORDER, CANVAS, Icon, MUTED, RAISED, SIDEBAR, SURFACE, TEXT, Tone, brand, card,
        centered, emphasis, hairline, icon_button, panel, regular, rule, signal_art,
    },
};

const CHAT_WIDTH: f32 = 732.0;

pub(super) fn composer_id() -> Id {
    Id::new("message-composer")
}

impl App {
    pub(super) fn sidebar(&mut self, ctx: &Context) {
        egui::SidePanel::left("history")
            .resizable(true)
            .default_width(232.0)
            .width_range(178.0..=300.0)
            .frame(panel(SIDEBAR, Margin::symmetric(14, 16)))
            .show(ctx, |ui| {
                egui::TopBottomPanel::bottom("current-model")
                    .frame(panel(SIDEBAR, Margin::same(0)))
                    .show_separator_line(false)
                    .show_inside(ui, |ui| self.model_card(ui));

                ui.horizontal(|ui| {
                    brand(ui, 36.0);
                    ui.vertical(|ui| {
                        ui.spacing_mut().item_spacing.y = 0.0;
                        ui.label(emphasis("Орнит", 19.0));
                        ui.label(regular("ГОЛОСОВОЙ АССИСТЕНТ", 9.0, MUTED));
                    });
                });
                ui.add_space(17.0);
                let mut new_chat = Button::new(emphasis("+  Новый диалог", 13.0))
                    .min_size(vec2(ui.available_width(), 36.0));
                if ui.available_width() > 188.0 {
                    new_chat = new_chat.shortcut_text("Ctrl+R");
                }
                if ui.add_enabled(!self.busy(), new_chat).clicked() {
                    self.open_chat(Chat::default());
                    ctx.memory_mut(|memory| memory.request_focus(composer_id()));
                }
                ui.add_space(12.0);
                Sides::new().show(
                    ui,
                    |ui| ui.label(regular("ИСТОРИЯ", 10.0, MUTED)),
                    |ui| ui.label(regular(self.store.chats.len().to_string(), 11.0, MUTED)),
                );

                let mut open = None;
                ui.add_enabled_ui(!self.busy(), |ui| {
                    ScrollArea::vertical()
                        .auto_shrink([false, false])
                        .show(ui, |ui| {
                            ui.spacing_mut().item_spacing.y = 3.0;
                            if self.store.chats.is_empty() {
                                ui.label(regular("Здесь появятся диалоги", 12.0, MUTED));
                            }
                            for chat in &self.store.chats {
                                ui.push_id(&chat.id, |ui| {
                                    let active = chat.id == self.chat.id;
                                    let fill = if active { RAISED } else { SIDEBAR };
                                    let (select, delete) = panel(fill, Margin::symmetric(4, 2))
                                        .corner_radius(8)
                                        .show(ui, |ui| {
                                            Sides::new().shrink_left().spacing(0.0).show(
                                                ui,
                                                |ui| {
                                                    let title = chat_title(chat, "Диалог");
                                                    ui.add(
                                                        Button::new((
                                                            regular(title, 13.0, TEXT),
                                                            egui::Atom::grow(),
                                                        ))
                                                        .truncate()
                                                        .min_size(vec2(ui.available_width(), 29.0))
                                                        .frame(false),
                                                    )
                                                    .on_hover_text(title)
                                                },
                                                |ui| {
                                                    icon_button(
                                                        ui,
                                                        Icon::Close,
                                                        "Удалить диалог",
                                                        Tone::Quiet,
                                                        24.0,
                                                        true,
                                                    )
                                                },
                                            )
                                        })
                                        .inner;
                                    if delete.clicked() {
                                        self.delete_chat = Some(chat.id.clone());
                                    }
                                    if select.clicked() {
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

    fn model_card(&mut self, ui: &mut Ui) {
        rule(ui);
        ui.add_space(5.0);
        let model = &self.store.settings.model;
        let (name, source) = model
            .strip_prefix("api:")
            .map_or((model.as_str(), "OLLAMA"), |name| (name, "ВНЕШНИЙ API"));
        let used = self.chat.context_used;
        let limit = self.store.settings.num_ctx;
        let response = card(SURFACE, 10, 10).show(ui, |ui| {
            ui.set_width(ui.available_width());
            ui.label(regular(source, 9.5, MUTED));
            ui.add(Label::new(emphasis(name, 12.0)).truncate())
                .on_hover_text(name);
            ui.add_space(2.0);
            Sides::new().height(13.0).show(
                ui,
                |ui| ui.label(regular("Контекст", 10.0, MUTED)),
                |ui| {
                    ui.label(regular(
                        format!("{} / {}", tokens(used), tokens(limit.into())),
                        10.0,
                        MUTED,
                    ))
                },
            );
            let (bar, _) =
                ui.allocate_exact_size(vec2(ui.available_width(), 3.0), egui::Sense::hover());
            ui.painter().rect_filled(bar, 2, BORDER);
            let fraction = (used as f64 / f64::from(limit.max(1))).clamp(0.0, 1.0) as f32;
            if fraction > 0.0 {
                ui.painter().rect_filled(
                    bar.with_max_x(bar.left() + bar.width() * fraction),
                    2,
                    MUTED,
                );
            }
        });
        if response
            .response
            .interact(egui::Sense::click())
            .on_hover_text("Настройки модели")
            .clicked()
        {
            self.open_settings();
        }
    }

    pub(super) fn header(&mut self, ctx: &Context) {
        egui::TopBottomPanel::top("top")
            .show_separator_line(true)
            .frame(panel(CANVAS, Margin::symmetric(23, 10)))
            .show(ctx, |ui| {
                let (_, (settings, thoughts, screen)) =
                    Sides::new().shrink_left().height(42.0).show(
                        ui,
                        |ui| {
                            ui.vertical(|ui| {
                                ui.spacing_mut().item_spacing.y = 0.0;
                                ui.label(regular("ДИАЛОГ", 9.5, MUTED));
                                let title = chat_title(&self.chat, "Новый диалог");
                                ui.add(Label::new(emphasis(title, 18.0)).truncate())
                                    .on_hover_text(title);
                            });
                        },
                        |ui| {
                            let settings =
                                icon_button(ui, Icon::Gear, "Настройки", Tone::Outline, 33.0, true);
                            let thoughts = ui
                                .add(
                                    Button::selectable(self.show_thoughts, "Мысли")
                                        .min_size(vec2(64.0, 33.0)),
                                )
                                .on_hover_text("Показать размышления модели");
                            let label = if self.screen_pending.is_some() {
                                "Доступ…"
                            } else if self.screen_access.is_some() {
                                "Экран: вкл"
                            } else {
                                "Экран"
                            };
                            let screen = ui
                                .add_enabled(
                                    !self.busy()
                                        || self.screen_access.is_some()
                                        || self.screen_pending.is_some(),
                                    Button::selectable(
                                        self.screen_access.is_some()
                                            || self.screen_pending.is_some(),
                                        label,
                                    )
                                    .min_size(vec2(60.0, 33.0)),
                                )
                                .on_hover_text(
                                    "Доступ к одному экрану, мыши и клавиатуре · Esc останавливает",
                                );
                            (settings.clicked(), thoughts.clicked(), screen.clicked())
                        },
                    );
                if settings {
                    self.open_settings();
                }
                if thoughts {
                    self.show_thoughts = !self.show_thoughts;
                }
                if screen {
                    self.toggle_screen();
                }
            });
    }

    pub(super) fn footer(&mut self, ctx: &Context) {
        egui::TopBottomPanel::bottom("composer")
            .show_separator_line(false)
            .frame(panel(CANVAS, Margin::symmetric(24, 12)))
            .show(ctx, |ui| {
                centered(ui, CHAT_WIDTH, |ui| {
                    if !self.notice.is_empty() {
                        let dismiss = card(SURFACE, 10, 8)
                            .show(ui, |ui| {
                                Sides::new()
                                    .shrink_left()
                                    .wrap()
                                    .show(
                                        ui,
                                        |ui| {
                                            ui.add(
                                                Label::new(regular(&self.notice, 12.0, TEXT))
                                                    .wrap(),
                                            )
                                        },
                                        |ui| {
                                            icon_button(
                                                ui,
                                                Icon::Close,
                                                "Скрыть сообщение",
                                                Tone::Quiet,
                                                23.0,
                                                true,
                                            )
                                        },
                                    )
                                    .1
                                    .clicked()
                            })
                            .inner;
                        if dismiss {
                            self.notice.clear();
                        }
                    }
                    self.input_row(ui, ctx);
                    self.status_row(ui);
                });
            });
    }

    fn input_row(&mut self, ui: &mut Ui, ctx: &Context) {
        let id = composer_id();
        let enter = ctx.memory(|memory| memory.has_focus(id))
            && ctx.input_mut(|input| {
                input.modifiers == Modifiers::NONE && input.consume_key(Modifiers::NONE, Key::Enter)
            });
        let voice_control = if self.generating {
            (Icon::Stop, "Остановить ответ · Esc")
        } else if self.stop_recording.is_some() {
            (Icon::Stop, "Остановить запись · Ctrl+Space")
        } else {
            (Icon::Mic, "Микрофон · Ctrl+Space")
        };
        let focused = ctx.memory(|memory| memory.has_focus(id));
        let mut frame = card(SURFACE, 14, 7);
        if focused {
            frame.stroke = hairline(Color32::from_gray(89));
        }
        frame.show(ui, |ui| {
            ui.horizontal(|ui| {
                let editor_width = (ui.available_width() - 86.0).max(64.0);
                ScrollArea::vertical()
                    .id_salt("composer-scroll")
                    .max_height(106.0)
                    .max_width(editor_width)
                    .auto_shrink([false, true])
                    .show(ui, |ui| {
                        ui.add(
                            TextEdit::multiline(&mut self.composer)
                                .id(id)
                                .frame(false)
                                .desired_rows(1)
                                .desired_width(editor_width - 16.0)
                                .min_size(vec2(editor_width, 34.0))
                                .margin(Margin::symmetric(8, 7))
                                .hint_text("Напишите сообщение…"),
                        );
                    });
                if icon_button(
                    ui,
                    voice_control.0,
                    voice_control.1,
                    Tone::Outline,
                    35.0,
                    !self.recording || self.stop_recording.is_some(),
                )
                .clicked()
                {
                    self.record_or_stop();
                }
                let can_send = !self.busy() && !self.composer.trim().is_empty();
                let send = icon_button(
                    ui,
                    Icon::Send,
                    "Отправить · Enter",
                    Tone::Primary,
                    35.0,
                    can_send,
                )
                .clicked();
                if can_send && (send || enter) {
                    self.send(self.composer.trim().to_owned());
                    ctx.memory_mut(|memory| memory.request_focus(id));
                }
            });
        });
    }

    fn status_row(&mut self, ui: &mut Ui) {
        let status = if let Some(action) = self.action_in_progress {
            action
        } else if self.generating {
            "Генерация ответа"
        } else if self.stop_recording.is_some() {
            "Идёт запись"
        } else if self.recording {
            "Распознавание речи"
        } else if self.speaker.is_some() {
            "Озвучивание"
        } else if self.screen_pending.is_some() {
            "Ожидание разрешения системы"
        } else if self.wake.is_some() {
            match self.wake_phase {
                WakePhase::Waiting => "Скажите «Орнит»",
                WakePhase::Checking => "Проверка ключевого слова",
                WakePhase::Activated => "«Орнит» услышал вас",
                WakePhase::Question => "Говорите команду",
                WakePhase::Recognizing => "Распознавание команды",
            }
        } else if self.store.settings.wake_enabled && self.wake_failed {
            "Прослушивание остановлено"
        } else {
            "Готов к диалогу"
        };
        let mut enabled = self.store.settings.wake_enabled;
        let (_, changed) = Sides::new().height(18.0).show(
            ui,
            |ui| {
                let (dot, _) = ui.allocate_exact_size(vec2(10.0, 12.0), egui::Sense::hover());
                let light = if self.busy() || self.speaker.is_some() || self.wake.is_some() {
                    ACCENT
                } else {
                    MUTED
                };
                ui.painter().circle_filled(dot.center(), 2.6, light);
                ui.label(regular(status, 11.0, MUTED));
            },
            |ui| {
                ui.checkbox(&mut enabled, "Фоновое прослушивание")
                    .on_hover_text("Ждать ключевое слово «Орнит» · Esc выключает прослушивание")
                    .changed()
            },
        );
        if changed {
            self.set_wake_enabled(enabled);
        }
    }

    pub(super) fn feed(&mut self, ctx: &Context) {
        egui::CentralPanel::default()
            .frame(panel(CANVAS, Margin::symmetric(23, 0)))
            .show(ctx, |ui| {
                if self.chat.messages.is_empty() {
                    self.welcome(ui, ctx);
                    return;
                }
                ScrollArea::vertical()
                    .id_salt(&self.chat.id)
                    .auto_shrink([false, false])
                    .stick_to_bottom(true)
                    .show(ui, |ui| {
                        centered(ui, CHAT_WIDTH, |ui| {
                            ui.add_space(17.0);
                            for (index, message) in self.chat.messages.iter().enumerate() {
                                ui.push_id(index, |ui| match message.role {
                                    Role::User => user_message(ui, &message.content),
                                    Role::Assistant => assistant_message(
                                        ui,
                                        &message.content,
                                        message.stats.as_ref(),
                                        &message.actions,
                                        false,
                                    ),
                                });
                                ui.add_space(13.0);
                            }
                            if self.show_thoughts && !self.thoughts.is_empty() {
                                card(SURFACE, 9, 9).show(ui, |ui| {
                                    egui::CollapsingHeader::new(emphasis("Размышления", 12.0))
                                        .default_open(true)
                                        .show(ui, |ui| body(ui, &self.thoughts, MUTED));
                                });
                            }
                            if self.generating || !self.answer.is_empty() {
                                assistant_message(
                                    ui,
                                    &self.answer,
                                    None,
                                    &self.actions,
                                    self.generating,
                                );
                            }
                            ui.add_space(10.0);
                        });
                    });
            });
    }

    fn welcome(&mut self, ui: &mut Ui, ctx: &Context) {
        ui.add_space(((ui.available_height() - 235.0) * 0.43).max(12.0));
        ui.vertical_centered(|ui| {
            signal_art(ui);
            ui.label(emphasis("С чего начнём?", 32.0));
            ui.label(regular(
                "Задайте вопрос голосом или напишите сообщение.",
                14.0,
                MUTED,
            ));
            ui.add_space(12.0);
            centered(ui, 278.0, |ui| {
                ui.horizontal(|ui| {
                    if ui
                        .add_sized([135.0, 33.0], Button::new("Написать"))
                        .clicked()
                    {
                        ctx.memory_mut(|memory| memory.request_focus(composer_id()));
                    }
                    if ui
                        .add_enabled(
                            !self.busy(),
                            Button::new("Голосовой ввод").min_size(vec2(135.0, 33.0)),
                        )
                        .clicked()
                    {
                        self.record_or_stop();
                    }
                });
            });
        });
    }
}

fn chat_title<'a>(chat: &'a Chat, fallback: &'a str) -> &'a str {
    if chat.title.is_empty() {
        fallback
    } else {
        &chat.title
    }
}

fn user_message(ui: &mut Ui, text: &str) {
    let full = ui.available_width();
    let width = full * 0.77;
    ui.allocate_ui_with_layout(vec2(full, 0.0), Layout::right_to_left(Align::Min), |ui| {
        ui.allocate_ui_with_layout(vec2(width, 0.0), Layout::top_down(Align::Max), |ui| {
            ui.label(regular("Вы", 11.0, MUTED));
            card(RAISED, 13, 12).show(ui, |ui| body(ui, text, TEXT));
        });
    });
}

fn assistant_message(
    ui: &mut Ui,
    text: &str,
    stats: Option<&Stats>,
    actions: &[ActionReport],
    streaming: bool,
) {
    ui.allocate_ui_with_layout(
        vec2(ui.available_width(), 30.0),
        Layout::left_to_right(Align::Min),
        |ui| {
            brand(ui, 30.0);
            ui.vertical(|ui| {
                let is_ready = !text.is_empty() && !streaming;
                Sides::new().height(24.0).shrink_left().show(
                    ui,
                    |ui| ui.label(emphasis("Орнит", 13.0)),
                    |ui| {
                        if is_ready
                            && icon_button(
                                ui,
                                Icon::Copy,
                                "Копировать ответ",
                                Tone::Quiet,
                                25.0,
                                true,
                            )
                            .clicked()
                        {
                            ui.ctx().copy_text(text.to_owned());
                        }
                    },
                );
                for action in actions {
                    card(SURFACE, 8, 8).show(ui, |ui| {
                        let caption = if action.ok {
                            "ПК · "
                        } else {
                            "ПК · Ошибка · "
                        };
                        ui.label(emphasis(format!("{caption}{}", action.title), 11.5));
                        ui.add(Label::new(regular(&action.detail, 12.0, MUTED)).wrap());
                        if !action.files.is_empty() {
                            egui::CollapsingHeader::new(regular("Пути к файлам", 12.0, TEXT)).show(
                                ui,
                                |ui| {
                                    for path in &action.files {
                                        ui.add(
                                            Label::new(regular(path, 12.0, TEXT))
                                                .wrap()
                                                .selectable(true),
                                        );
                                    }
                                },
                            );
                        }
                        for link in &action.links {
                            if let Some(url) = link.safe_url() {
                                ui.hyperlink_to(&link.title, url);
                            }
                        }
                    });
                }
                if text.is_empty() && streaming {
                    ui.horizontal(|ui| {
                        ui.add(egui::Spinner::new().size(13.0).color(MUTED));
                        ui.label(regular("Готовлю ответ…", 13.0, MUTED));
                    });
                } else if !text.is_empty() {
                    body(ui, text, TEXT);
                }
                if let Some(stats) = stats
                    && let Some(secs) = stats.elapsed_s
                {
                    let speed = stats
                        .tok_per_s
                        .map(|rate| format!("{rate:.1} ток/с  ·  "))
                        .unwrap_or_default();
                    ui.label(regular(format!("{speed}{secs:.1} с"), 10.5, MUTED));
                }
            });
        },
    );
}

fn body(ui: &mut Ui, text: &str, color: Color32) {
    let job = egui::text::LayoutJob::simple_format(
        text.to_owned(),
        egui::TextFormat {
            font_id: FontId::proportional(14.5),
            color,
            line_height: Some(22.0),
            ..Default::default()
        },
    );
    ui.add(Label::new(job).wrap().selectable(true));
}

fn tokens(value: u64) -> String {
    if value >= 1_000_000 {
        format!("{:.1} млн", value as f64 / 1_000_000.0)
    } else if value >= 1000 {
        format!("{} {:03}", value / 1000, value % 1000)
    } else {
        value.to_string()
    }
}
