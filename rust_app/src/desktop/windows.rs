use std::{collections::BTreeMap, thread, time::Duration};

use anyhow::{Context, Result, bail, ensure};
use cosmic_protocols::{
    toplevel_info::v1::client::{
        zcosmic_toplevel_handle_v1 as info_handle, zcosmic_toplevel_info_v1 as info,
    },
    toplevel_management::v1::client::zcosmic_toplevel_manager_v1 as manager,
};
use serde::Deserialize;
use serde_json::{Value, json};
use wayland_client::{
    Connection, Dispatch, Proxy, QueueHandle, delegate_noop, event_created_child,
    globals::registry_queue_init,
    protocol::{wl_output, wl_seat},
};
use wayland_protocols::ext::foreign_toplevel_list::v1::client::{
    ext_foreign_toplevel_handle_v1 as handle, ext_foreign_toplevel_list_v1 as list,
};

use super::{ToolResult, decode, normalize, schema};
use crate::screen::ScreenAccess;

pub fn schemas() -> [Value; 3] {
    [
        schema(
            "list_windows",
            "Показать открытые окна рабочего стола COSMIC: приложение, заголовок, идентификатор, активность.",
            json!({"query":{"type":"string","description":"Необязательная часть названия или ID приложения"}}),
            &[],
        ),
        schema(
            "focus_window",
            "Переключиться на открытое окно COSMIC, не запускать новое. Укажи ID из list_windows или точное название.",
            json!({"window":{"type":"string"}}),
            &["window"],
        ),
        schema(
            "layout_window",
            "Изменить размещение открытого окна COSMIC. Для left и right включи доступ к вводу кнопкой «Экран» и выбери монитор с этим окном.",
            json!({"window":{"type":"string"},"layout":{"type":"string","enum":["left","right","maximize","restore"]}}),
            &["window", "layout"],
        ),
    ]
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct ListArgs {
    query: Option<String>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct FocusArgs {
    window: String,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct LayoutArgs {
    window: String,
    layout: Layout,
}

#[derive(Clone, Copy, Deserialize)]
#[serde(rename_all = "snake_case")]
enum Layout {
    Left,
    Right,
    Maximize,
    Restore,
}

#[derive(Clone, Copy)]
enum Operation {
    Focus,
    Maximize,
    Restore,
}

#[derive(Clone, Copy)]
struct Geometry {
    output: u32,
    x: i32,
    width: i32,
}

#[derive(Default)]
struct Window {
    title: String,
    application: String,
    id: String,
    active: bool,
    state_received: bool,
    maximized: bool,
    minimized: bool,
    fullscreen: bool,
    control: Option<info_handle::ZcosmicToplevelHandleV1>,
    geometry: Vec<Geometry>,
}

impl Window {
    fn label(&self) -> &str {
        if self.title.is_empty() {
            &self.application
        } else {
            &self.title
        }
    }

    fn data(&self) -> Value {
        json!({"id":self.id, "title":short(self.label()), "app_id":short(&self.application),
            "active":self.active,"maximized":self.maximized})
    }
}

fn short(value: &str) -> String {
    super::system::hide_secret_lines(value)
        .chars()
        .filter(|c| !c.is_control())
        .take(160)
        .collect()
}

#[derive(Default)]
struct State {
    info: Option<info::ZcosmicToplevelInfoV1>,
    outputs: BTreeMap<u32, (i32, i32)>,
    windows: BTreeMap<u32, Window>,
}

impl Dispatch<list::ExtForeignToplevelListV1, ()> for State {
    fn event(
        state: &mut Self,
        _: &list::ExtForeignToplevelListV1,
        event: list::Event,
        _: &(),
        _: &Connection,
        qh: &QueueHandle<Self>,
    ) {
        if let list::Event::Toplevel { toplevel } = event {
            let key = toplevel.id().protocol_id();
            let control = state
                .info
                .as_ref()
                .map(|info| info.get_cosmic_toplevel(&toplevel, qh, key));
            state.windows.insert(
                key,
                Window {
                    control,
                    ..Default::default()
                },
            );
        }
    }
    event_created_child!(State, list::ExtForeignToplevelListV1, [
        0 => (handle::ExtForeignToplevelHandleV1, ())
    ]);
}

impl Dispatch<handle::ExtForeignToplevelHandleV1, ()> for State {
    fn event(
        state: &mut Self,
        target: &handle::ExtForeignToplevelHandleV1,
        event: handle::Event,
        _: &(),
        _: &Connection,
        _: &QueueHandle<Self>,
    ) {
        let key = target.id().protocol_id();
        if matches!(event, handle::Event::Closed) {
            state.windows.remove(&key);
            target.destroy();
        } else if let Some(window) = state.windows.get_mut(&key) {
            match event {
                handle::Event::Title { title } => window.title = title,
                handle::Event::AppId { app_id } => window.application = app_id,
                handle::Event::Identifier { identifier } => window.id = identifier,
                _ => {}
            }
        }
    }
}

impl Dispatch<info_handle::ZcosmicToplevelHandleV1, u32> for State {
    fn event(
        state: &mut Self,
        _: &info_handle::ZcosmicToplevelHandleV1,
        event: info_handle::Event,
        key: &u32,
        _: &Connection,
        _: &QueueHandle<Self>,
    ) {
        let Some(window) = state.windows.get_mut(key) else {
            return;
        };
        match event {
            info_handle::Event::State { state } => {
                let has = |flag| {
                    state
                        .as_chunks::<4>()
                        .0
                        .iter()
                        .any(|&bytes| u32::from_ne_bytes(bytes) == flag)
                };
                window.active = has(info_handle::State::Activated as u32);
                window.state_received = true;
                window.maximized = has(info_handle::State::Maximized as u32);
                window.minimized = has(info_handle::State::Minimized as u32);
                window.fullscreen = has(info_handle::State::Fullscreen as u32);
            }
            info_handle::Event::Geometry {
                output, x, width, ..
            } => {
                let key = output.id().protocol_id();
                window.geometry.retain(|geometry| geometry.output != key);
                window.geometry.push(Geometry {
                    output: key,
                    x,
                    width,
                });
            }
            info_handle::Event::OutputLeave { output } => {
                window
                    .geometry
                    .retain(|geometry| geometry.output != output.id().protocol_id());
            }
            _ => {}
        }
    }
}

impl Dispatch<wl_output::WlOutput, ()> for State {
    fn event(
        state: &mut Self,
        output: &wl_output::WlOutput,
        event: wl_output::Event,
        _: &(),
        _: &Connection,
        _: &QueueHandle<Self>,
    ) {
        if let wl_output::Event::Geometry { x, y, .. } = event {
            state.outputs.insert(output.id().protocol_id(), (x, y));
        }
    }
}

delegate_noop!(State: ignore info::ZcosmicToplevelInfoV1);
delegate_noop!(State: ignore manager::ZcosmicToplevelManagerV1);
delegate_noop!(State: ignore wl_seat::WlSeat);

impl
    Dispatch<
        wayland_client::protocol::wl_registry::WlRegistry,
        wayland_client::globals::GlobalListContents,
    > for State
{
    fn event(
        _: &mut Self,
        _: &wayland_client::protocol::wl_registry::WlRegistry,
        _: wayland_client::protocol::wl_registry::Event,
        _: &wayland_client::globals::GlobalListContents,
        _: &Connection,
        _: &QueueHandle<Self>,
    ) {
    }
}

struct Desktop {
    queue: wayland_client::EventQueue<State>,
    state: State,
    manager: Option<manager::ZcosmicToplevelManagerV1>,
    seat: Option<wl_seat::WlSeat>,
}

impl Desktop {
    fn connect() -> Result<Self> {
        let conn = Connection::connect_to_env().context("Сеанс Wayland недоступен")?;
        let (globals, mut queue) = registry_queue_init::<State>(&conn)?;
        let qh = queue.handle();
        let mut state = State {
            info: globals.bind(&qh, 2..=3, ()).ok(),
            ..State::default()
        };
        let _: list::ExtForeignToplevelListV1 = globals
            .bind(&qh, 1..=1, ())
            .context("Рабочий стол не предоставил список окон Wayland")?;
        let mut seat = None;
        for global in globals.contents().clone_list() {
            match global.interface.as_str() {
                "wl_output" => {
                    let _: wl_output::WlOutput =
                        globals
                            .registry()
                            .bind(global.name, global.version.min(4), &qh, ());
                }
                "wl_seat" if seat.is_none() => {
                    seat = Some(globals.registry().bind(global.name, 1, &qh, ()));
                }
                _ => {}
            }
        }
        let manager = globals.bind(&qh, 1..=4, ()).ok();
        queue.roundtrip(&mut state)?;
        // COSMIC sends the extension events on a later compositor refresh, not
        // during the request that creates the handles.
        for _ in 0..8 {
            queue.roundtrip(&mut state)?;
            if state
                .windows
                .values()
                .all(|window| window.control.is_none() || window.state_received)
            {
                break;
            }
            thread::sleep(Duration::from_millis(30));
        }
        Ok(Self {
            queue,
            state,
            manager,
            seat,
        })
    }

    fn select(&self, query: &str) -> Result<u32> {
        let query = normalize(query);
        ensure!(
            !query.is_empty() && query.chars().count() <= 240,
            "Укажите название окна или его ID"
        );
        let matches: Vec<_> = self
            .state
            .windows
            .iter()
            .filter_map(|(&key, window)| {
                let (app, title) = (normalize(&window.application), normalize(&window.title));
                if normalize(&window.id) == query {
                    Some((3, key))
                } else if app == query || title == query {
                    Some((2, key))
                } else if title.contains(&query) || app.contains(&query) {
                    Some((1, key))
                } else {
                    None
                }
            })
            .collect();
        let rank = matches
            .iter()
            .map(|(rank, _)| *rank)
            .max()
            .context("Открытое окно не найдено")?;
        let mut best = matches.into_iter().filter(|(score, _)| *score == rank);
        let (_, key) = best.next().context("Открытое окно не найдено")?;
        ensure!(
            best.next().is_none(),
            "Совпало несколько окон. Используйте точный ID из списка окон"
        );
        Ok(key)
    }

    fn action(&mut self, key: u32, operation: Operation) -> Result<()> {
        let window = self.state.windows.get(&key).context("Окно уже закрыто")?;
        let control = window
            .control
            .as_ref()
            .context("COSMIC не предоставил управление окном")?;
        let manager = self
            .manager
            .as_ref()
            .context("Управление окнами доступно в COSMIC")?;
        match operation {
            Operation::Focus => manager.activate(
                control,
                self.seat
                    .as_ref()
                    .context("В Wayland не найдены устройства ввода")?,
            ),
            Operation::Maximize => manager.set_maximized(control),
            Operation::Restore => {
                if window.fullscreen {
                    manager.unset_fullscreen(control);
                }
                manager.unset_maximized(control);
                manager.unset_minimized(control);
            }
        }
        for _ in 0..5 {
            self.queue.roundtrip(&mut self.state)?;
            let window = self.state.windows.get(&key).context("Окно уже закрыто")?;
            let confirmed = match operation {
                Operation::Focus => window.active,
                Operation::Maximize => window.maximized,
                Operation::Restore => !window.maximized && !window.minimized && !window.fullscreen,
            };
            if window.state_received && confirmed {
                return Ok(());
            }
            thread::sleep(Duration::from_millis(50));
        }
        bail!("COSMIC не подтвердил изменение состояния окна")
    }

    fn on_side(&self, key: u32, monitor: ((i32, i32), (i32, i32)), right: bool) -> Result<bool> {
        let (position, (width, _)) = monitor;
        let window = self.state.windows.get(&key).context("Окно уже закрыто")?;
        let geometry = window
            .geometry
            .iter()
            .find(|item| self.state.outputs.get(&item.output) == Some(&position))
            .context("Окно не на выбранном мониторе или COSMIC не сообщил его геометрию")?;
        let center_x = geometry.x + geometry.width / 2;
        let width_fits = i64::from(geometry.width) * 100 <= i64::from(width) * 65;
        Ok(width_fits
            && if right {
                center_x > width / 2
            } else {
                center_x < width / 2
            })
    }
}

async fn wayland<T: Send + 'static>(
    action: impl FnOnce(&mut Desktop) -> Result<T> + Send + 'static,
) -> Result<T> {
    tokio::time::timeout(
        Duration::from_secs(4),
        tokio::task::spawn_blocking(move || action(&mut Desktop::connect()?)),
    )
    .await
    .context("COSMIC не ответил вовремя")?
    .context("Не удалось выполнить запрос COSMIC")?
}

pub async fn execute(name: &str, raw: &str, screen: Option<&ScreenAccess>) -> ToolResult {
    match name {
        "list_windows" => {
            let args: ListArgs = decode(raw)?;
            let query = normalize(args.query.as_deref().unwrap_or_default());
            wayland(move |desktop| {
                let total = desktop.state.windows.len();
                let windows: Vec<_> = desktop
                    .state
                    .windows
                    .values()
                    .filter(|window| {
                        query.is_empty()
                            || normalize(window.label()).contains(&query)
                            || normalize(&window.application).contains(&query)
                    })
                    .take(30)
                    .map(Window::data)
                    .collect();
                Ok((
                    format!("Открытых окон в списке: {}", windows.len()),
                    json!({"windows":windows,"total":total}),
                ))
            })
            .await
        }
        "focus_window" => {
            let args: FocusArgs = decode(raw)?;
            window_action(args.window, Operation::Focus, "Активировано").await
        }
        _ => {
            let args: LayoutArgs = decode(raw)?;
            match args.layout {
                Layout::Maximize => {
                    window_action(args.window, Operation::Maximize, "Развёрнуто").await
                }
                Layout::Restore => {
                    window_action(args.window, Operation::Restore, "Восстановлено").await
                }
                Layout::Left | Layout::Right => {
                    let access = screen
                        .filter(|access| access.active())
                        .context("Сначала включите доступ кнопкой «Экран»")?;
                    let monitor = access
                        .monitor()
                        .context("Портал не сообщил расположение выбранного монитора")?;
                    let right = matches!(args.layout, Layout::Right);
                    let window = args.window;
                    let (id, already_placed) = wayland(move |desktop| {
                        let key = desktop.select(&window)?;
                        let placed = desktop.on_side(key, monitor, right)?;
                        let id = desktop.state.windows[&key].id.clone();
                        ensure!(!id.is_empty(), "COSMIC не сообщил ID окна");
                        if !placed {
                            desktop.action(key, Operation::Focus)?;
                        }
                        Ok((id, placed))
                    })
                    .await?;
                    if !already_placed {
                        access.snap_shortcut(right).await?;
                        tokio::time::sleep(Duration::from_millis(180)).await;
                    }
                    let data = wayland(move |desktop| {
                        let key = desktop.select(&id)?;
                        ensure!(desktop.on_side(key, monitor, right)?,
                            "COSMIC не подтвердил раскладку. Проверьте сочетание Super+Shift+стрелка и режим окон");
                        Ok(desktop.state.windows[&key].data())
                    }).await?;
                    let side = if right { "справа" } else { "слева" };
                    Ok((
                        format!("Окно расположено {side}"),
                        json!({"window":data,"side":side}),
                    ))
                }
            }
        }
    }
}

async fn window_action(query: String, operation: Operation, detail: &'static str) -> ToolResult {
    wayland(move |desktop| {
        let key = desktop.select(&query)?;
        desktop.action(key, operation)?;
        let window = &desktop.state.windows[&key];
        Ok((
            format!("{detail}: «{}»", short(window.label())),
            window.data(),
        ))
    })
    .await
}

#[cfg(test)]
mod tests {
    use super::*;

    #[tokio::test]
    #[ignore = "requires a running COSMIC desktop with an open window"]
    async fn reads_live_cosmic_windows() {
        let (_, data) = execute("list_windows", "{}", None).await.unwrap();
        let windows = data["windows"].as_array().unwrap();
        assert!(
            windows
                .iter()
                .any(|window| window["id"].as_str().is_some_and(|id| !id.is_empty()))
        );
        wayland(|desktop| {
            ensure!(
                desktop
                    .state
                    .windows
                    .values()
                    .any(|window| window.state_received && !window.geometry.is_empty()),
                "COSMIC не вернул геометрию окон"
            );
            if let Some((&key, _)) = desktop
                .state
                .windows
                .iter()
                .find(|(_, window)| window.active)
            {
                desktop.action(key, Operation::Focus)?;
            }
            Ok(())
        })
        .await
        .unwrap();
    }
}
