mod accounts;
mod app;
mod audio;
mod desktop;
mod local;
mod model;
mod screen;
mod storage;

fn main() -> anyhow::Result<()> {
    let store = storage::Store::open()?;
    let runtime = tokio::runtime::Builder::new_multi_thread()
        .enable_all()
        .build()?;
    let client = model::Client::new(store.root())?;
    let options = eframe::NativeOptions {
        viewport: eframe::egui::ViewportBuilder::default()
            .with_inner_size([1100.0, 720.0])
            .with_min_inner_size([720.0, 480.0]),
        ..Default::default()
    };
    eframe::run_native(
        "Орнит — голосовой ассистент",
        options,
        Box::new(|cc| {
            Ok(Box::new(app::App::new(
                cc,
                store,
                runtime.handle().clone(),
                client,
            )))
        }),
    )
    .map_err(|error| anyhow::anyhow!("{error}"))
}
