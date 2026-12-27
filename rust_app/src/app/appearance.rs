use eframe::egui::{
    self, Button, Color32, Context, FontData, FontDefinitions, FontFamily, FontId, Frame, Painter,
    Pos2, Rect, Response, RichText, Stroke, StrokeKind, TextStyle, Ui, WidgetInfo, WidgetType,
    pos2, vec2,
};

pub(super) const CANVAS: Color32 = Color32::from_gray(17);
pub(super) const SIDEBAR: Color32 = Color32::from_gray(22);
pub(super) const SURFACE: Color32 = Color32::from_gray(28);
pub(super) const RAISED: Color32 = Color32::from_gray(35);
pub(super) const BORDER: Color32 = Color32::from_gray(47);
pub(super) const TEXT: Color32 = Color32::from_gray(234);
pub(super) const MUTED: Color32 = Color32::from_gray(154);
pub(super) const ACCENT: Color32 = Color32::from_gray(228);

pub(super) fn hairline(color: Color32) -> Stroke {
    Stroke::new(1.0_f32, color)
}

pub(super) fn regular(text: impl Into<String>, size: f32, color: Color32) -> RichText {
    RichText::new(text).size(size).color(color)
}

pub(super) fn emphasis(text: impl Into<String>, size: f32) -> RichText {
    regular(text, size, TEXT).family(semibold())
}

fn semibold() -> FontFamily {
    FontFamily::Name("semibold".into())
}

pub(super) fn install(ctx: &Context) {
    let mut fonts = FontDefinitions::default();
    let base = "/usr/share/fonts/truetype/noto/";
    if let Ok(bytes) = std::fs::read(format!("{base}NotoSans-Regular.ttf")) {
        fonts
            .font_data
            .insert("Noto Sans".into(), FontData::from_owned(bytes).into());
        fonts
            .families
            .entry(FontFamily::Proportional)
            .or_default()
            .insert(0, "Noto Sans".into());
    }
    let mut bold_fallbacks = fonts.families[&FontFamily::Proportional].clone();
    if let Ok(bytes) = std::fs::read(format!("{base}NotoSans-SemiBold.ttf")) {
        fonts.font_data.insert(
            "Noto Sans Semibold".into(),
            FontData::from_owned(bytes).into(),
        );
        bold_fallbacks.insert(0, "Noto Sans Semibold".into());
    }
    fonts.families.insert(semibold(), bold_fallbacks);
    ctx.set_fonts(fonts);

    let gray = Color32::from_gray;
    let mut style = (*ctx.style()).clone();
    style.text_styles.extend([
        (TextStyle::Small, FontId::proportional(11.0)),
        (TextStyle::Body, FontId::proportional(14.0)),
        (TextStyle::Button, FontId::proportional(13.0)),
        (TextStyle::Heading, FontId::new(22.0, semibold())),
    ]);
    style.spacing.item_spacing = vec2(8.0, 8.0);
    style.spacing.interact_size = vec2(40.0, 32.0);
    style.spacing.button_padding = vec2(11.0, 5.0);
    style.spacing.combo_width = 180.0;
    style.spacing.slider_rail_height = 5.0;
    style.spacing.scroll = egui::style::ScrollStyle::floating();
    style.url_in_tooltip = true;

    let mut visuals = egui::Visuals::dark();
    visuals.override_text_color = None;
    visuals.weak_text_color = Some(MUTED);
    visuals.panel_fill = CANVAS;
    visuals.window_fill = SURFACE;
    visuals.window_stroke = hairline(BORDER);
    visuals.window_corner_radius = 14.into();
    visuals.extreme_bg_color = gray(20);
    visuals.faint_bg_color = gray(24);
    visuals.code_bg_color = gray(24);
    visuals.selection.bg_fill = gray(67);
    visuals.selection.stroke = hairline(ACCENT);
    visuals.text_cursor.stroke.color = ACCENT;
    visuals.slider_trailing_fill = true;
    visuals.handle_shape = egui::style::HandleShape::Circle;
    visuals.hyperlink_color = gray(199);
    visuals.warn_fg_color = gray(206);
    visuals.error_fg_color = TEXT;
    for (widget, fill, edge, ink) in [
        (&mut visuals.widgets.noninteractive, CANVAS, BORDER, TEXT),
        (&mut visuals.widgets.inactive, SURFACE, BORDER, TEXT),
        (&mut visuals.widgets.hovered, gray(40), gray(82), TEXT),
        (&mut visuals.widgets.active, gray(49), gray(120), TEXT),
        (&mut visuals.widgets.open, RAISED, gray(75), TEXT),
    ] {
        widget.bg_fill = fill;
        widget.weak_bg_fill = fill;
        widget.bg_stroke = hairline(edge);
        widget.fg_stroke = hairline(ink);
        widget.corner_radius = 8.into();
        widget.expansion = 0.0;
    }
    visuals.widgets.inactive.bg_fill = BORDER;
    style.visuals = visuals;
    ctx.set_style(style);
}

pub(super) fn panel(fill: Color32, inset: egui::Margin) -> Frame {
    Frame::new().fill(fill).inner_margin(inset)
}

pub(super) fn card(fill: Color32, radius: u8, inset: i8) -> Frame {
    panel(fill, egui::Margin::same(inset))
        .corner_radius(radius)
        .stroke(hairline(BORDER))
}

pub(super) fn primary_button(ui: &mut Ui, text: &str) -> Response {
    ui.add(
        Button::new(RichText::new(text).color(CANVAS).family(semibold()))
            .fill(ACCENT)
            .stroke(Stroke::NONE)
            .corner_radius(8),
    )
}

pub(super) fn rule(ui: &mut Ui) {
    let (rect, _) = ui.allocate_exact_size(vec2(ui.available_width(), 1.0), egui::Sense::hover());
    ui.painter()
        .hline(rect.x_range(), rect.center().y, hairline(BORDER));
}

pub(super) fn centered<R>(ui: &mut Ui, max_width: f32, add: impl FnOnce(&mut Ui) -> R) -> R {
    let bounds = ui.available_rect_before_wrap();
    let width = bounds.width().min(max_width);
    let min = pos2(bounds.center().x - width / 2.0, bounds.top());
    ui.scope_builder(
        egui::UiBuilder::new().max_rect(Rect::from_min_max(
            min,
            pos2(min.x + width, bounds.bottom()),
        )),
        |ui| {
            ui.set_width(width);
            add(ui)
        },
    )
    .inner
}

pub(super) fn brand(ui: &mut Ui, size: f32) {
    let (rect, _) = ui.allocate_exact_size(vec2(size, size), egui::Sense::hover());
    brand_mark(ui.painter(), rect);
}

fn brand_mark(painter: &Painter, rect: Rect) {
    painter.rect(
        rect,
        rect.width() * 0.27,
        RAISED,
        hairline(Color32::from_gray(58)),
        StrokeKind::Inside,
    );
    let scale = rect.width() / 40.0;
    for (index, height) in [3.4, 7.1, 11.0, 7.1, 3.4].into_iter().enumerate() {
        let x = rect.center().x + (index as f32 - 2.0) * 4.0 * scale;
        let y = rect.center().y;
        painter.line_segment(
            [pos2(x, y - height * scale), pos2(x, y + height * scale)],
            Stroke::new(1.7 * scale, TEXT),
        );
    }
}

pub(super) fn signal_art(ui: &mut Ui) {
    let (rect, _) = ui.allocate_exact_size(vec2(278.0, 118.0), egui::Sense::hover());
    let center = rect.center();
    let painter = ui.painter();
    for (radius, gray) in [(39.0, 49), (49.0, 37), (58.0, 30)] {
        painter.circle_stroke(center, radius, hairline(Color32::from_gray(gray)));
    }
    for side in [-1.0, 1.0] {
        for (offset, height, gray) in [
            (63.0, 10.0, 58),
            (71.0, 19.0, 63),
            (79.0, 26.0, 68),
            (87.0, 15.0, 58),
            (95.0, 22.0, 54),
            (103.0, 12.0, 46),
            (111.0, 7.0, 40),
            (119.0, 3.0, 32),
        ] {
            let x = center.x + side * offset;
            painter.line_segment(
                [
                    pos2(x, center.y - height / 2.0),
                    pos2(x, center.y + height / 2.0),
                ],
                Stroke::new(1.4_f32, Color32::from_gray(gray)),
            );
        }
    }
    brand_mark(painter, Rect::from_center_size(center, vec2(57.0, 57.0)));
}

#[derive(Clone, Copy)]
pub(super) enum Icon {
    Close,
    Copy,
    Gear,
    Mic,
    Send,
    Stop,
}

#[derive(Clone, Copy)]
pub(super) enum Tone {
    Quiet,
    Outline,
    Primary,
}

pub(super) fn icon_button(
    ui: &mut Ui,
    icon: Icon,
    label: &str,
    tone: Tone,
    size: f32,
    enabled: bool,
) -> Response {
    let response = ui.add_enabled(
        enabled,
        Button::new("").frame(false).min_size(vec2(size, size)),
    );
    response.widget_info(|| WidgetInfo::labeled(WidgetType::Button, enabled, label));
    let active = response.hovered() || response.has_focus();
    let (fill, edge, ink) = match (tone, active, enabled) {
        (Tone::Primary, true, true) => (Color32::WHITE, Color32::WHITE, CANVAS),
        (Tone::Primary, false, true) => (ACCENT, ACCENT, CANVAS),
        (Tone::Primary, _, false) => (RAISED, BORDER, Color32::from_gray(105)),
        (Tone::Outline, true, _) | (Tone::Quiet, true, _) => (RAISED, MUTED, TEXT),
        (Tone::Outline, false, _) => (SURFACE, BORDER, MUTED),
        (Tone::Quiet, false, _) => (Color32::TRANSPARENT, Color32::TRANSPARENT, MUTED),
    };
    ui.painter()
        .rect(response.rect, 8, fill, hairline(edge), StrokeKind::Inside);
    paint_icon(ui.painter(), response.rect.center(), icon, ink);
    response.on_hover_text(label)
}

pub(super) fn paint_icon(painter: &Painter, center: Pos2, icon: Icon, ink: Color32) {
    let p = |x, y| center + vec2(x, y);
    let stroke = Stroke::new(1.55_f32, ink);
    let line = |start, end| painter.line_segment([start, end], stroke);
    let outline = |bounds, radius| {
        painter.rect_stroke(bounds, radius, stroke, StrokeKind::Middle);
    };
    match icon {
        Icon::Close => {
            line(p(-4.0, -4.0), p(4.0, 4.0));
            line(p(4.0, -4.0), p(-4.0, 4.0));
        }
        Icon::Copy => {
            outline(Rect::from_min_max(p(-3.0, -3.0), p(6.0, 6.0)), 2);
            painter.add(egui::Shape::line(
                vec![p(3.0, -6.0), p(-6.0, -6.0), p(-6.0, 3.0)],
                stroke,
            ));
        }
        Icon::Gear => {
            for (y, shift) in [(-5.0, -2.5), (0.0, 2.5), (5.0, -1.0)] {
                line(p(-6.0, y), p(6.0, y));
                painter.line_segment(
                    [p(shift, y - 2.0), p(shift, y + 2.0)],
                    Stroke::new(2.1_f32, ink),
                );
            }
        }
        Icon::Mic => {
            outline(Rect::from_min_max(p(-2.7, -7.0), p(2.7, 2.0)), 3);
            painter.add(egui::Shape::line(
                vec![
                    p(-5.5, -0.8),
                    p(-5.0, 2.8),
                    p(-2.8, 4.5),
                    p(0.0, 5.0),
                    p(2.8, 4.5),
                    p(5.0, 2.8),
                    p(5.5, -0.8),
                ],
                stroke,
            ));
            line(p(0.0, 5.0), p(0.0, 7.0));
        }
        Icon::Send => {
            line(p(0.0, -6.0), p(0.0, 6.0));
            line(p(-4.5, -1.4), p(0.0, -6.0));
            line(p(4.5, -1.4), p(0.0, -6.0));
        }
        Icon::Stop => {
            painter.rect_filled(Rect::from_center_size(center, vec2(9.0, 9.0)), 2, ink);
        }
    }
}
