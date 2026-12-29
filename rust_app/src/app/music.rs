use std::time::{Duration, Instant};

use eframe::egui::{self, Context, OpenUrl, TextEdit, Ui};
use tokio_util::sync::CancellationToken;

use super::{
    App, Event,
    appearance::{MUTED, SURFACE, TEXT, card, emphasis, primary_button, regular, rule},
};
use crate::accounts::{Accounts, MusicCode, MusicProfile};

#[derive(Default)]
pub(super) struct Music {
    profiles: Vec<MusicProfile>,
    adding: bool,
    owner: String,
    task: Option<Task>,
}

enum Task {
    SignIn {
        stop: CancellationToken,
        open_browser: bool,
        prompt: Option<MusicCode>,
    },
    Check,
}

impl Music {
    pub(super) fn refresh(&mut self, accounts: &Accounts) -> anyhow::Result<()> {
        self.profiles = accounts.music_profiles()?;
        Ok(())
    }

    pub(super) fn busy(&self) -> bool {
        self.task.is_some()
    }

    pub(super) fn cancel_login(&mut self) {
        if let Some(Task::SignIn { stop, prompt, .. }) = &mut self.task {
            stop.cancel();
            *prompt = None;
        }
    }
}

impl App {
    fn start_music_login(&mut self, open_browser: bool) {
        self.notice.clear();
        let music = &mut self.connections.music;
        let stop = CancellationToken::new();
        music.task = Some(Task::SignIn {
            stop: stop.clone(),
            open_browser,
            prompt: None,
        });
        let owner = music.owner.trim().to_owned();
        let accounts = self.client.tools.accounts.clone();
        let events = self.events.clone();
        self.runtime.spawn(async move {
            let result = accounts
                .connect_music(&owner, stop, |code| {
                    events.send(Event::MusicCode(code));
                })
                .await;
            events.send(Event::MusicAccountDone(result));
        });
    }

    pub(super) fn show_music_code(&mut self, code: MusicCode) {
        if let Some(Task::SignIn {
            stop,
            open_browser,
            prompt,
        }) = &mut self.connections.music.task
            && !stop.is_cancelled()
        {
            if *open_browser {
                copy_and_open(&self.events.context, &code);
            }
            *prompt = Some(code);
        }
    }

    fn check_music_login(&mut self, uid: i64) {
        self.notice.clear();
        self.connections.music.task = Some(Task::Check);
        let accounts = self.client.tools.accounts.clone();
        let events = self.events.clone();
        self.runtime.spawn(async move {
            let result = accounts.check_music_account(Some(uid)).await.map(|_| ());
            events.send(Event::MusicAccountDone(result));
        });
    }

    pub(super) fn finish_music_account(&mut self, result: anyhow::Result<()>) {
        let music = &mut self.connections.music;
        let task = music.task.take();
        match result {
            Ok(()) => {
                music.adding = false;
                music.owner.clear();
                self.notice = match task {
                    Some(Task::Check) => "Яндекс Музыка: аккаунт подтверждён",
                    _ => "Яндекс Музыка подключена",
                }
                .into();
                self.refresh_accounts();
            }
            Err(error) => self.notice(error),
        }
    }

    pub(super) fn music_card(&mut self, ui: &mut Ui) {
        card(SURFACE, 10, 11).show(ui, |ui| {
            ui.set_width(ui.available_width());
            ui.label(emphasis("Яндекс Музыка", 15.0));
            let music = &mut self.connections.music;
            match &music.task {
                Some(Task::Check) => {
                    ui.label(regular("Проверяю аккаунт…", 13.0, TEXT));
                }
                Some(Task::SignIn {
                    stop,
                    prompt,
                    open_browser,
                }) => {
                    if stop.is_cancelled() {
                        ui.label(regular("Отменяю вход…", 13.0, TEXT));
                        return;
                    }
                    if let Some(code) = prompt {
                        show_prompt(ui, code, *open_browser);
                    } else {
                        ui.label(regular("Получаю одноразовый код…", 13.0, TEXT));
                    }
                    if ui.button("Отменить вход").clicked() {
                        music.cancel_login();
                    }
                }
                None if music.profiles.is_empty() || music.adding => {
                    self.music_login_buttons(ui);
                }
                None => {
                    for (i, profile) in music.profiles.clone().iter().enumerate() {
                        if i > 0 {
                            rule(ui);
                        }
                        self.music_profile_row(ui, profile, i == 0);
                    }
                    if ui.button("Добавить аккаунт").clicked() {
                        self.connections.music.adding = true;
                        self.notice.clear();
                    }
                }
            }
        });
    }

    fn music_login_buttons(&mut self, ui: &mut Ui) {
        ui.label(regular(
            "«Открыть Яндекс» скопирует одноразовый код. Вставьте его на странице Яндекса (Ctrl+V) и подтвердите вход.",
            13.0, TEXT,
        ));
        ui.add(
            TextEdit::singleline(&mut self.connections.music.owner)
                .char_limit(60)
                .desired_width(ui.available_width())
                .margin(egui::Margin::symmetric(9, 7))
                .hint_text("Имя владельца (необязательно)"),
        );
        ui.horizontal_wrapped(|ui| {
            if primary_button(ui, "Открыть Яндекс").clicked() {
                self.start_music_login(true);
            }
            if ui
                .button("Войти по коду")
                .on_hover_text("Подтвердить вход на телефоне или другом устройстве")
                .clicked()
            {
                self.start_music_login(false);
            }
            if self.connections.music.adding && ui.button("Назад").clicked() {
                self.connections.music.adding = false;
                self.connections.music.owner.clear();
            }
        });
        ui.label(regular(
            "Неофициальное подключение. Проверьте права на странице Яндекса: они могут включать платежи. «Орнит» проверяет профиль и Плюс, покупок не совершает.",
            11.0, MUTED,
        ));
    }

    fn music_profile_row(&mut self, ui: &mut Ui, profile: &MusicProfile, primary: bool) {
        ui.label(emphasis(&profile.name, 14.0));
        let mut details = Vec::new();
        if !profile.login.is_empty() && profile.login != profile.name {
            details.push(profile.login.as_str());
        }
        details.push(match profile.plus {
            Some(true) => "Плюс",
            Some(false) => "Без Плюса",
            None => "Подписка неизвестна",
        });
        if primary {
            details.push("Основной");
        }
        ui.label(regular(details.join(" · "), 12.0, MUTED));
        ui.horizontal_wrapped(|ui| {
            if ui.button("Проверить аккаунт").clicked() {
                self.check_music_login(profile.uid);
            }
            let accounts = &self.client.tools.accounts;
            let result = if !primary && ui.button("Сделать основным").clicked() {
                accounts.select_music_account(profile.uid)
            } else if ui.button("Отключить на этом ПК").clicked() {
                accounts.disconnect_music(profile.uid)
            } else {
                return;
            };
            match result {
                Ok(()) => {
                    self.notice.clear();
                    self.refresh_accounts();
                }
                Err(error) => self.notice(error),
            }
        });
    }
}

fn copy_and_open(ctx: &Context, prompt: &MusicCode) {
    ctx.copy_text(prompt.code.clone());
    ctx.open_url(OpenUrl::new_tab(MusicCode::PAGE));
}

fn show_prompt(ui: &mut Ui, prompt: &MusicCode, opened: bool) {
    let remaining = prompt.expires.saturating_duration_since(Instant::now());
    if remaining.is_zero() {
        ui.label(regular("Ожидаю ответ Яндекса…", 13.0, TEXT));
        return;
    }
    ui.ctx().request_repaint_after(Duration::from_secs(1));
    ui.label(regular(
        if opened {
            "Код скопирован. Вставьте его на странице Яндекса (Ctrl+V) и подтвердите доступ."
        } else {
            "На телефоне или компьютере откройте страницу Яндекса и введите этот код."
        },
        13.0,
        TEXT,
    ));
    ui.hyperlink_to("oauth.yandex.ru/device", MusicCode::PAGE);
    ui.horizontal_wrapped(|ui| {
        ui.label(emphasis(&prompt.code, 22.0));
        let seconds = remaining.as_secs() + 1;
        ui.label(regular(
            format!("Осталось {}:{:02}", seconds / 60, seconds % 60),
            12.0,
            MUTED,
        ));
    });
    ui.horizontal_wrapped(|ui| {
        if primary_button(ui, "Скопировать код и открыть Яндекс").clicked()
        {
            copy_and_open(ui.ctx(), prompt);
        }
        if ui.button("Скопировать код").clicked() {
            ui.ctx().copy_text(prompt.code.clone());
        }
    });
    ui.label(regular("После подтверждения аккаунт появится здесь автоматически. Ссылку из браузера копировать не нужно.", 12.0, MUTED));
}
