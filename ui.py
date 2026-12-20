#!/usr/bin/env python3
"""GTK3-интерфейс голосового ассистента: окно 860×560.

Слева — история чатов, сверху справа — занятость контекста, в центре — круглая
кнопка записи, под ней — панель размышлений и блок с вопросом и ответом модели.
"""
from __future__ import annotations

import math
import re
import time

import cairo
import gi

gi.require_version("Gtk", "3.0")
from gi.repository import Gdk, GLib, Gtk, Pango  # noqa: E402

from backend import NUM_CTX  # noqa: E402

# ------------------------------------------------------------------ палитра
BG = "#0d0f14"
SURFACE = "#151a23"
SURFACE_BORDER = "#222938"
TEXT = "#e8edf6"
TEXT_DIM = "#8b95a9"
TEXT_MUTED = "#5f6b80"
ACCENT = "#3dd6c4"
AMBER = "#ffb547"
RED = "#ff6b5e"
VIOLET = "#8f7dff"

CAPTIONS = {
    "idle": "Скажите «Орнит» или нажмите круг",
    "recording": "Идёт запись… нажмите, чтобы остановить",
    "recording_wake": "Слушаю вопрос…",
    "waiting": "Распознаю речь…",
    "searching": "Ищу в интернете…",
    "thinking": "Думаю…",
    "permission": "Нужно разрешение — выберите в окне",
    "answering": "Отвечаю… нажмите, чтобы остановить",
    "speaking": "Говорю… круг — перебить, Esc — замолчать",
}
CAPTION_COLORS = {
    "idle": TEXT_DIM,
    "recording": "#ff9a90",
    "waiting": AMBER,
    "searching": "#8cc4ff",
    "thinking": "#b3a7ff",
    "permission": AMBER,
    "answering": "#6fe6d8",
    "speaking": "#6fe6d8",
}

CSS = """
window.assistant-window {
    background-color: #0d0f14;
    background-image: radial-gradient(circle at 50% -8%, #1a2438 0%, #10141d 48%, #0d0f14 78%);
}
label.caption {
    font-family: "Fira Sans", "Noto Sans", sans-serif;
    font-size: 12.5px;
}
button.ghost {
    background-color: transparent;
    background-image: none;
    border: 1px solid #222938;
    border-radius: 13px;
    box-shadow: none;
    text-shadow: none;
    color: #8993a7;
    font-family: "Fira Sans", "Noto Sans", sans-serif;
    font-size: 11.5px;
    padding: 5px 12px;
    min-height: 0;
    outline-color: transparent;
}
button.ghost:hover {
    color: #eef2f9;
    border-color: #3a4660;
    background-color: #161c28;
}
button.ghost:active {
    background-color: #1d2433;
}
button.ghost.tts-on {
    color: #6fe6d8;
    border-color: #27504d;
}
button.ghost.thoughts-on {
    color: #b3a7ff;
    border-color: #39346a;
}
button.ghost.web-on {
    color: #8cc4ff;
    border-color: #29466e;
}
label.thought-title {
    font-family: "Fira Sans", "Noto Sans", sans-serif;
    font-size: 8.6px;
    font-weight: bold;
    color: #7c86a6;
    letter-spacing: 1px;
}
scrolledwindow.thought-card {
    background-color: #10141c;
    border: 1px solid #1d2433;
    border-radius: 12px;
}
scrolledwindow.thought-card undershoot,
scrolledwindow.thought-card overshoot {
    background: none;
}
textview.thought-text,
textview.thought-text text {
    background-color: transparent;
    color: #8f9bb5;
    font-family: "Fira Sans", "Noto Sans", sans-serif;
    font-size: 11px;
}
label.notice {
    font-family: "Fira Sans", "Noto Sans", sans-serif;
    font-size: 11px;
}
label.tool-status {
    font-family: "Fira Sans", "Noto Sans", sans-serif;
    font-size: 11px;
    color: #8cc4ff;
    margin-bottom: 2px;
}
box.permission-card {
    background-color: #1a1710;
    border: 1px solid #4a3a1d;
    border-radius: 12px;
    padding: 7px 11px;
}
label.permission-title {
    font-family: "Fira Sans", "Noto Sans", sans-serif;
    font-size: 8.6px;
    font-weight: bold;
    color: #ffb547;
    letter-spacing: 1px;
}
label.permission-text {
    font-family: "Fira Sans", "Noto Sans", sans-serif;
    font-size: 11.5px;
    color: #e8edf6;
}
button.ghost.perm-allow {
    color: #6fe6d8;
    border-color: #27504d;
}
button.ghost.perm-allow:hover {
    color: #a5fff3;
    border-color: #3b7a75;
    background-color: #122321;
}
button.ghost.perm-folder {
    color: #b3c9ff;
    border-color: #2d3d5e;
}
button.ghost.perm-folder:hover {
    color: #dbe6ff;
    border-color: #455c8c;
    background-color: #141b2a;
}
button.ghost.perm-deny {
    color: #ff8d85;
    border-color: #4a2727;
}
button.ghost.perm-deny:hover {
    color: #ffb3ad;
    border-color: #703b3b;
    background-color: #241416;
}
box.sidebar {
    background-color: #0a0c11;
    border-right: 1px solid #1b2231;
}
label.sidebar-title {
    font-family: "Fira Sans", "Noto Sans", sans-serif;
    font-size: 9px;
    font-weight: bold;
    color: #66728c;
    letter-spacing: 1.2px;
}
label.sidebar-empty {
    font-family: "Fira Sans", "Noto Sans", sans-serif;
    font-size: 11px;
    color: #5f6b80;
}
button.chat-item {
    background-color: transparent;
    background-image: none;
    border: 1px solid transparent;
    border-radius: 10px;
    box-shadow: none;
    text-shadow: none;
    padding: 7px 9px;
    min-height: 0;
    outline-color: transparent;
}
button.chat-item:hover {
    background-color: #131925;
    border-color: #1f2838;
}
button.chat-item.chat-active {
    background-color: #172033;
    border-color: #2b3d5c;
}
label.chat-title {
    font-family: "Fira Sans", "Noto Sans", sans-serif;
    font-size: 11.8px;
    color: #c8d1e2;
}
button.chat-item.chat-active label.chat-title {
    color: #f1f4fa;
}
label.chat-time {
    font-family: "Fira Sans", "Noto Sans", sans-serif;
    font-size: 9.5px;
    color: #5d6980;
}
button.chat-del {
    background-color: transparent;
    background-image: none;
    border: 1px solid transparent;
    border-radius: 8px;
    box-shadow: none;
    text-shadow: none;
    color: #5d6980;
    font-size: 13px;
    padding: 2px 7px;
    min-height: 0;
    outline-color: transparent;
}
button.chat-del:hover {
    color: #ff8d85;
    background-color: #21151a;
    border-color: #3a2228;
}
scrolledwindow.sidebar-scroll,
scrolledwindow.sidebar-scroll viewport {
    background-color: transparent;
}
scrolledwindow.sidebar-scroll undershoot,
scrolledwindow.sidebar-scroll overshoot {
    background: none;
}
label.context-label {
    font-family: "Fira Sans", "Noto Sans", sans-serif;
    font-size: 12px;
    color: #808b9f;
}
scrolledwindow.answer-card {
    background-color: #141922;
    border: 1px solid #212836;
    border-radius: 18px;
}
scrolledwindow.answer-card undershoot,
scrolledwindow.answer-card overshoot {
    background: transparent;
}
scrolledwindow.answer-card viewport {
    background-color: transparent;
}
textview.answer-text,
textview.answer-text text {
    background-color: transparent;
    color: #dfe6f2;
    font-family: "Fira Sans", "Noto Sans", sans-serif;
}
scrollbar {
    background-color: transparent;
    border: none;
    box-shadow: none;
}
scrollbar slider {
    min-width: 4px;
    min-height: 30px;
    border-radius: 4px;
    background-color: #34405a;
    border: 2px solid transparent;
    background-clip: padding-box;
}
scrollbar trough {
    background-color: transparent;
}
"""


# ----------------------------------------------------------- рисование утилит
def _rr(cr: cairo.Context, x: float, y: float, w: float, h: float, r: float):
    r = min(r, w / 2, h / 2)
    cr.new_sub_path()
    cr.arc(x + w - r, y + r, r, -math.pi / 2, 0)
    cr.arc(x + w - r, y + h - r, r, 0, math.pi / 2)
    cr.arc(x + r, y + h - r, r, math.pi / 2, math.pi)
    cr.arc(x + r, y + r, r, math.pi, 3 * math.pi / 2)
    cr.close_path()


def _draw_mic(cr: cairo.Context, cx: float, cy: float, color, scale: float = 1.0):
    cr.save()
    cr.translate(cx, cy)
    cr.scale(scale, scale)
    r, g, b = color[0], color[1], color[2]
    a = color[3] if len(color) > 3 else 1.0
    cr.set_source_rgba(r, g, b, a)
    # капсула
    _rr(cr, -9.5, -34, 19, 27, 9.5)
    cr.fill()
    # дуга-держатель
    cr.set_line_width(3.2)
    cr.set_line_cap(cairo.LINE_CAP_ROUND)
    cr.arc(0, -15, 18, 0.12, math.pi - 0.12)
    cr.stroke()
    # ножка и основание
    cr.move_to(0, 3.3)
    cr.line_to(0, 21)
    cr.stroke()
    cr.move_to(-10, 21)
    cr.line_to(10, 21)
    cr.stroke()
    cr.restore()


class CircleButton(Gtk.DrawingArea):
    """Большая круглая кнопка: клик — старт/стоп записи или остановка ответа."""

    PALETTE = {
        "idle": ("#34405a", "#1d2432", "#3d4a66", (0.91, 0.93, 0.97)),
        "recording": ("#ff8072", "#d53024", "#ffa79d", (1.0, 1.0, 1.0)),
        "waiting": ("#ffc766", "#e08a16", "#ffd99a", (1.0, 1.0, 1.0)),
        "searching": ("#7cb7ff", "#2f6fd6", "#a9d1ff", (1.0, 1.0, 1.0)),
        "thinking": ("#9787ff", "#5a45e6", "#bdb1ff", (1.0, 1.0, 1.0)),
        "permission": ("#ffc766", "#c97a10", "#ffd99a", (1.0, 1.0, 1.0)),
        "answering": ("#3edcc8", "#0d9a8a", "#8bf2e5", (1.0, 1.0, 1.0)),
    }

    def __init__(self, on_click):
        super().__init__()
        self.on_click = on_click
        self.mode = "idle"
        self.hover = False
        self.pressed = False
        self.t0 = time.monotonic()
        self.set_size_request(178, 178)
        self.add_events(
            Gdk.EventMask.BUTTON_PRESS_MASK
            | Gdk.EventMask.BUTTON_RELEASE_MASK
            | Gdk.EventMask.ENTER_NOTIFY_MASK
            | Gdk.EventMask.LEAVE_NOTIFY_MASK
        )
        self.connect("draw", self._on_draw)
        self.connect("button-press-event", self._on_press)
        self.connect("button-release-event", self._on_release)
        self.connect("enter-notify-event", self._on_enter)
        self.connect("leave-notify-event", self._on_leave)
        self.connect("realize", self._on_realize)
        GLib.timeout_add(33, self._tick)

    def _on_realize(self, *_):
        win = self.get_window()
        if win is not None:
            win.set_cursor(Gdk.Cursor.new_from_name(self.get_display(), "pointer"))

    def set_mode(self, mode: str):
        if mode != self.mode:
            self.mode = mode
            self.queue_draw()

    def _tick(self):
        if self.mode != "idle" or self.pressed:
            self.queue_draw()
        return True

    def _on_enter(self, *_):
        self.hover = True
        self.queue_draw()
        return False

    def _on_leave(self, *_):
        self.hover = False
        self.queue_draw()
        return False

    def _on_press(self, _w, event):
        if event.button == 1:
            self.pressed = True
            self.queue_draw()
        return True

    def _on_release(self, _w, event):
        if event.button == 1 and self.pressed:
            self.pressed = False
            self.queue_draw()
            # клик засчитываем, если отпустили над кнопкой
            alloc = self.get_allocation()
            if 0 <= event.x <= alloc.width and 0 <= event.y <= alloc.height:
                if self.on_click:
                    self.on_click()
        return True

    def _on_draw(self, _w, cr: cairo.Context):
        alloc = self.get_allocation()
        W, H = alloc.width, alloc.height
        cx, cy = W / 2.0, H / 2.0
        t = time.monotonic() - self.t0
        top, bottom, border, icon = self.PALETTE[self.mode]
        R = 58.0
        if self.pressed:
            R -= 2.5

        if self.mode == "idle":
            if self.hover:
                border = "#5b93ff"
                top = "#3a4866"

        # внешнее свечение / пульс записи
        if self.mode == "recording":
            for i in range(3):
                phase = (t * 0.85 + i / 3.0) % 1.0
                rad = R + 9 + phase * 30
                cr.set_source_rgba(1.0, 0.36, 0.30, (1.0 - phase) * 0.38)
                cr.set_line_width(2.0)
                cr.arc(cx, cy, rad, 0, 2 * math.pi)
                cr.stroke()
            pulse = 0.5 + 0.5 * math.sin(t * 3.6)
            gr = cairo.RadialGradient(cx, cy, R - 4, cx, cy, R + 26)
            gr.add_color_stop_rgba(0, 1.0, 0.30, 0.24, 0.26 + 0.12 * pulse)
            gr.add_color_stop_rgba(1, 1.0, 0.30, 0.24, 0)
            cr.set_source(gr)
            cr.arc(cx, cy, R + 26, 0, 2 * math.pi)
            cr.fill()
        elif self.mode == "answering":
            pulse = 0.5 + 0.5 * math.sin(t * 2.4)
            gr = cairo.RadialGradient(cx, cy, R - 2, cx, cy, R + 20)
            gr.add_color_stop_rgba(0, 0.25, 0.86, 0.79, 0.10 + 0.08 * pulse)
            gr.add_color_stop_rgba(1, 0.25, 0.86, 0.79, 0)
            cr.set_source(gr)
            cr.arc(cx, cy, R + 20, 0, 2 * math.pi)
            cr.fill()

        # тело круга
        grad = cairo.RadialGradient(cx, cy - R * 0.42, 4, cx, cy, R * 1.15)
        grad.add_color_stop_rgb(0, *_hex(top))
        grad.add_color_stop_rgb(1, *_hex(bottom))
        cr.set_source(grad)
        cr.arc(cx, cy, R, 0, 2 * math.pi)
        cr.fill()

        # тонкий блик по верхней кромке
        cr.set_line_width(1.4)
        cr.set_source_rgba(1, 1, 1, 0.16 if self.mode == "idle" else 0.28)
        cr.arc(cx, cy, R - 0.9, math.pi * 1.08, math.pi * 1.92)
        cr.stroke()

        # обводка
        cr.set_line_width(1.6 if not self.hover or self.mode != "idle" else 2.2)
        cr.set_source_rgba(*_hex(border), 0.9 if self.hover and self.mode == "idle" else 0.55)
        cr.arc(cx, cy, R, 0, 2 * math.pi)
        cr.stroke()

        # вращающийся индикатор ожидания/раздумий
        if self.mode in ("waiting", "searching", "thinking", "permission"):
            ring_r = R + 12
            cr.set_line_width(4.0)
            cr.set_source_rgba(1, 1, 1, 0.09)
            cr.arc(cx, cy, ring_r, 0, 2 * math.pi)
            cr.stroke()
            cr.set_line_cap(cairo.LINE_CAP_ROUND)
            cr.set_source_rgba(*_hex(top), 1.0)
            a0 = (t * 5.2) % (2 * math.pi)
            cr.arc(cx, cy, ring_r, a0, a0 + 1.9)
            cr.stroke()
            cr.set_source_rgba(*_hex(top), 0.35)
            cr.arc(cx, cy, ring_r, a0 + 1.9, a0 + 3.4)
            cr.stroke()

        # иконка микрофона
        _draw_mic(cr, cx, cy, icon)
        return False


def _hex(color: str):
    color = color.lstrip("#")
    return tuple(int(color[i:i + 2], 16) / 255.0 for i in (0, 2, 4))


class ContextBar(Gtk.DrawingArea):
    """Тонкая полоска заполненности контекста."""

    def __init__(self):
        super().__init__()
        self.used = 0
        self.maximum = NUM_CTX
        self.set_size_request(150, 6)
        self.connect("draw", self._on_draw)

    def set_value(self, used: int, maximum: int):
        self.used = max(0, min(used, maximum))
        self.maximum = max(1, maximum)
        self.queue_draw()

    def _on_draw(self, _w, cr: cairo.Context):
        alloc = self.get_allocation()
        w, h = alloc.width, alloc.height
        y = (h - 4) / 2.0
        _rr(cr, 0, y, w, 4, 2)
        cr.set_source_rgba(*_hex("#232b3b"), 1.0)
        cr.fill()
        frac = self.used / self.maximum if self.maximum else 0.0
        if frac > 0:
            col = ACCENT if frac < 0.7 else (AMBER if frac < 0.9 else RED)
            fw = max(4.0, w * frac)
            _rr(cr, 0, y, min(fw, w), 4, 2)
            cr.set_source_rgba(*_hex(col), 1.0)
            cr.fill()
        return False


# ------------------------------------------------------- markdown -> GtkTextTag
INLINE_RE = re.compile(r"(\*\*[^*\n]+\*\*|`[^`\n]+`|\*[^*\n]+\*)")


class MarkdownRenderer:
    def __init__(self, buffer: Gtk.TextBuffer):
        self.buf = buffer
        self.tags = {}
        self.in_code = False
        self.code_lines: list[str] = []

    def make_tags(self):
        mk = self.buf.create_tag

        def tag(name, **props):
            try:
                t = mk(name, **props)
            except Exception:
                props.pop("paragraph_background", None)
                try:
                    t = mk(name, **props)
                except Exception:
                    t = mk(name)
            self.tags[name] = t
            return t

        tag("pad", size_points=24.0)
        tag("role", foreground="#74809a", weight=Pango.Weight.BOLD, size_points=8.4,
            pixels_above=2, pixels_below=1)
        tag("user", foreground="#f0f3fa", size_points=12.5, pixels_below=12)
        tag("body", foreground="#dfe6f2", size_points=12.0)
        tag("bold", weight=Pango.Weight.BOLD)
        tag("italic", style=Pango.Style.ITALIC)
        tag("inline_code", family="Fira Mono", size_points=10.5,
            foreground="#ffd9a0", background="#1d2533")
        try:
            tag("codeblock", family="Fira Mono", size_points=10.5,
                foreground="#cfe0ff", background="#0b0e15",
                paragraph_background="#0b0e15", pixels_above=4, pixels_below=4,
                left_margin=12, right_margin=12)
        except Exception:
            tag("codeblock", family="Fira Mono", size_points=10.5,
                foreground="#cfe0ff", background="#0b0e15")
        tag("h1", weight=Pango.Weight.BOLD, size_points=15.0, pixels_above=4, pixels_below=3)
        tag("h2", weight=Pango.Weight.BOLD, size_points=13.6, pixels_above=4, pixels_below=2)
        tag("h3", weight=Pango.Weight.BOLD, size_points=12.6, pixels_above=3, pixels_below=2)
        tag("li", left_margin=16, indent=-12)
        tag("bullet", foreground=ACCENT, weight=Pango.Weight.BOLD)
        tag("gap", size_points=5.0)
        tag("muted", foreground="#74809a", size_points=11.5)
        tag("meta", foreground="#67728a", size_points=9.4)
        tag("cursor", foreground=ACCENT, weight=Pango.Weight.BOLD, size_points=12.0)
        tag("placeholder_title", foreground="#b4bdd0", weight=Pango.Weight.BOLD, size_points=13.0)
        tag("error_title", foreground="#ff7b72", weight=Pango.Weight.BOLD, size_points=10.0,
            pixels_below=3)
        tag("error", foreground="#ff8d85", size_points=12.0)
        tag("rule", foreground="#34405a")

    def clear(self):
        self.buf.set_text("")
        self.reset_state()

    def reset_state(self):
        self.in_code = False
        self.code_lines = []

    def _insert(self, text: str, *names):
        if not text:
            return
        end = self.buf.get_end_iter()
        self.buf.insert_with_tags_by_name(end, text, *names)

    def insert_inline(self, text: str, base: tuple[str, ...]):
        pos = 0
        for m in INLINE_RE.finditer(text):
            if m.start() > pos:
                self._insert(text[pos:m.start()], *base)
            tok = m.group(0)
            if tok.startswith("**") and tok.endswith("**") and len(tok) > 4:
                self._insert(tok[2:-2], *base, "bold")
            elif tok.startswith("`") and tok.endswith("`") and len(tok) > 2:
                self._insert(tok[1:-1], "inline_code")
            elif tok.startswith("*") and tok.endswith("*") and len(tok) > 2:
                self._insert(tok[1:-1], *base, "italic")
            else:
                self._insert(tok, *base)
            pos = m.end()
        if pos < len(text):
            self._insert(text[pos:], *base)

    def _emit_code(self, lines: list[str]):
        code = "\n".join(lines).rstrip("\n")
        self._insert("\n", "gap")
        self._insert(code + "\n", "codeblock")
        self._insert("\n", "gap")

    def feed_line(self, line: str):
        """Обработать одну строку markdown (без символа перевода строки)."""
        if line.strip().startswith("```"):
            if not self.in_code:
                self.in_code = True
                self.code_lines = []
            else:
                self.in_code = False
                self._emit_code(self.code_lines)
                self.code_lines = []
            return
        if self.in_code:
            self.code_lines.append(line)
            return
        s = line.rstrip()
        if not s.strip():
            self._insert("\n", "gap")
            return
        m = re.match(r"^(#{1,6})\s+(.*)$", s)
        if m:
            level = min(len(m.group(1)), 3)
            content = re.sub(r"\*\*([^*]+)\*\*", r"\1", m.group(2)).strip()
            self._insert(content + "\n", f"h{level}")
            return
        m = re.match(r"^\s*[-*•]\s+(.*)$", s)
        if m:
            self._insert("•  ", "body", "bullet", "li")
            self.insert_inline(m.group(1), ("body", "li"))
            self._insert("\n", "body", "li")
            return
        m = re.match(r"^\s*(\d+[.)])\s+(.*)$", s)
        if m:
            self._insert(m.group(1) + "  ", "body", "bullet")
            self.insert_inline(m.group(2), ("body",))
            self._insert("\n", "body")
            return
        if re.match(r"^\s*([-*_]\s*){3,}$", s):
            self._insert("────────────\n", "rule")
            return
        if s.lstrip().startswith("|") and s.rstrip().endswith("|"):
            # простые markdown-таблицы оставляем моноширинными строками
            self._insert(s + "\n", "codeblock")
            return
        self.insert_inline(s, ("body",))
        self._insert("\n", "body")

    def finish(self):
        if self.in_code:
            self._emit_code(self.code_lines)
        self.reset_state()

    def render(self, text: str):
        self.reset_state()
        lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
        for line in lines:
            self.feed_line(line)
        self.finish()



# ------------------------------------------------------- панель размышлений
class ThoughtPanel:
    """Показывает текущие размышления модели (не озвучиваются, не попадают в ответ)."""

    def __init__(self):
        self._open = True
        self._suspended = False
        self._latest = ""
        self._consumed = 0
        self._scheduled = None

        self.revealer = Gtk.Revealer()
        self.revealer.set_transition_type(Gtk.RevealerTransitionType.SLIDE_DOWN)
        self.revealer.set_transition_duration(140)
        self.revealer.set_reveal_child(False)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        box.set_margin_bottom(6)
        title = Gtk.Label(label="РАЗМЫШЛЕНИЯ")
        title.set_halign(Gtk.Align.START)
        title.set_margin_start(4)
        title.get_style_context().add_class("thought-title")
        box.pack_start(title, False, False, 0)

        self.scrolled = Gtk.ScrolledWindow()
        self.scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.scrolled.set_overlay_scrolling(True)
        self.scrolled.set_propagate_natural_height(True)
        self.scrolled.set_min_content_height(66)
        self.scrolled.set_max_content_height(66)
        self.scrolled.set_vexpand(False)
        self.scrolled.get_style_context().add_class("thought-card")

        self.tv = Gtk.TextView()
        self.tv.set_editable(False)
        self.tv.set_cursor_visible(False)
        self.tv.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self.tv.set_left_margin(11)
        self.tv.set_right_margin(11)
        self.tv.set_top_margin(7)
        self.tv.set_bottom_margin(7)
        self.tv.set_can_focus(False)
        self.tv.set_pixels_above_lines(0)
        self.tv.set_pixels_inside_wrap(2)
        self.tv.get_style_context().add_class("thought-text")
        self.scrolled.add(self.tv)
        box.pack_start(self.scrolled, False, False, 0)

        self.revealer.add(box)
        self.buffer = self.tv.get_buffer()
        self.buffer.create_tag("thought", foreground="#8f9bb5", size_points=11.0)
        self.vadj = self.scrolled.get_vadjustment()

    def _cancel_timer(self):
        if self._scheduled is not None:
            try:
                GLib.source_remove(self._scheduled)
            except Exception:
                pass
            self._scheduled = None

    def _update_visibility(self):
        self.revealer.set_reveal_child(
            self._open and not self._suspended and bool(self._latest.strip())
        )

    def set_suspended(self, suspended: bool):
        """Временно скрыть панель (например, пока показан запрос разрешения)."""
        self._suspended = bool(suspended)
        self._update_visibility()

    def start(self):
        self._cancel_timer()
        self._latest = ""
        self._consumed = 0
        self.buffer.set_text("")
        self._update_visibility()

    def clear(self):
        self.start()

    def set_open(self, open_: bool):
        self._open = bool(open_)
        self._update_visibility()

    def feed(self, text: str):
        if not text:
            return
        self._latest = text
        if self._scheduled is None:
            self._scheduled = GLib.timeout_add(50, self._tick)

    def _tick(self):
        self._scheduled = None
        latest = self._latest or ""
        if len(latest) > self._consumed:
            new = latest[self._consumed:].replace("\r\n", "\n").replace("\r", "\n")
            self._consumed = len(latest)
            end = self.buffer.get_end_iter()
            self.buffer.insert_with_tags_by_name(end, new, "thought")
            GLib.idle_add(self._scroll_bottom)
        self._update_visibility()
        return False

    def _scroll_bottom(self):
        adj = self.vadj
        if adj.get_upper() > adj.get_page_size():
            adj.set_value(max(0.0, adj.get_upper() - adj.get_page_size()))
        return False


# ------------------------------------------------------------- блок с ответом
class AnswerView:
    """Лента диалога: прошлые сообщения остаются, ответ дописывается построчно."""

    def __init__(self):
        self.scrolled = Gtk.ScrolledWindow()
        self.scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.scrolled.set_overlay_scrolling(True)
        self.scrolled.set_vexpand(True)
        self.scrolled.set_hexpand(True)
        ctx = self.scrolled.get_style_context()
        ctx.add_class("answer-card")

        self.tv = Gtk.TextView()
        self.tv.set_editable(False)
        self.tv.set_cursor_visible(False)
        self.tv.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self.tv.set_left_margin(18)
        self.tv.set_right_margin(16)
        self.tv.set_top_margin(14)
        self.tv.set_bottom_margin(14)
        self.tv.set_pixels_inside_wrap(4)
        self.tv.set_pixels_above_lines(1)
        self.tv.get_style_context().add_class("answer-text")
        self.tv.set_can_focus(False)
        self.scrolled.add(self.tv)

        self.buffer = self.tv.get_buffer()
        self.md = MarkdownRenderer(self.buffer)
        self.md.make_tags()

        self.has_content = False
        self._stream: dict | None = None
        self._latest_answer = ""
        self._scheduled = None

        # Автопрокрутка только пока пользователь внизу ленты
        self._auto_scroll = True
        self._scroll_pending = False
        self._scrolling_prog = False
        self.vadj = self.scrolled.get_vadjustment()
        self.vadj.connect("value-changed", self._on_vadj_changed)

    # ---------------------------------------------------------- прокрутка
    def _on_vadj_changed(self, adj):
        if self._scrolling_prog:
            return
        bottom_limit = adj.get_upper() - adj.get_page_size()
        self._auto_scroll = adj.get_value() >= bottom_limit - 16

    def _scroll_to_bottom(self, force: bool = False):
        if force:
            self._auto_scroll = True
        if not self._auto_scroll or self._scroll_pending:
            return
        self._scroll_pending = True
        GLib.idle_add(self._do_scroll)

    def _do_scroll(self):
        self._scroll_pending = False
        if not self._auto_scroll:
            return False
        adj = self.vadj
        self._scrolling_prog = True
        adj.set_value(max(0.0, adj.get_upper() - adj.get_page_size()))
        self._scrolling_prog = False
        return False

    # ------------------------------------------------------------ API
    def show_placeholder(self):
        self._cancel_timer()
        self._stream = None
        self._latest_answer = ""
        self.has_content = False
        self.md.clear()
        md = self.md
        md._insert("\n\n\n", "pad")
        md._insert("Здесь появится ответ\n", "placeholder_title")
        md._insert("Нажмите на круг и задайте вопрос голосом", "muted")
        self._scroll_to_bottom(force=True)

    def clear_all(self):
        self.show_placeholder()

    def _insert_turn(self, user: str, assistant: str | None, stats: dict | None = None):
        md = self.md
        if not self.has_content:
            md.clear()
            self.has_content = True
        else:
            self._insert_separator()
        md._insert("ВЫ\n", "role")
        md._insert((user or "").strip() + "\n\n", "user")
        md._insert("ОТВЕТ\n", "role")
        if assistant:
            md.render(assistant)
            self._insert_stats(stats)
        else:
            md._insert("…\n", "muted")

    def _insert_stats(self, stats: dict | None):
        if not isinstance(stats, dict):
            return
        parts = []
        tok = stats.get("tok_per_s")
        if isinstance(tok, (int, float)) and not isinstance(tok, bool) and tok > 0:
            parts.append(f"Скорость: {tok:.1f} ток/с".replace(".", ","))
        elapsed = stats.get("elapsed_s")
        if isinstance(elapsed, (int, float)) and not isinstance(elapsed, bool) and elapsed >= 0:
            sec = float(elapsed)
            if sec >= 60:
                mins = int(sec // 60)
                time_str = f"{mins} мин {sec - mins * 60:.1f} с".replace(".", ",")
            else:
                time_str = f"{sec:.1f} с".replace(".", ",")
            parts.append(f"Время на вопрос: {time_str}")
        if not parts:
            return
        self.md._insert("\n", "gap")
        self.md._insert("  ·  ".join(parts) + "\n", "meta")

    def load_chat(self, messages: list[dict]):
        """Показать сохранённый диалог (без потоковой анимации)."""
        self._cancel_timer()
        self._stream = None
        self._latest_answer = ""
        self.has_content = False
        self.md.clear()
        pending_user: str | None = None
        any_turn = False
        for m in messages or []:
            role = m.get("role")
            content = (m.get("content") or "").strip()
            if not content:
                continue
            if role == "user":
                if pending_user is not None:
                    self._insert_turn(pending_user, None)
                    any_turn = True
                pending_user = content
            elif role == "assistant":
                stats = m.get("stats") if isinstance(m.get("stats"), dict) else None
                self._insert_turn(pending_user or "", content, stats)
                pending_user = None
                any_turn = True
        if pending_user is not None:
            self._insert_turn(pending_user, None)
            any_turn = True
        if not any_turn:
            self.show_placeholder()
            return
        self._scroll_to_bottom(force=True)

    def _insert_separator(self):
        if not self.has_content:
            return
        self.md._insert("\n", "gap")
        self.md._insert("─" * 44 + "\n", "rule")
        self.md._insert("\n", "gap")

    def _remove_placeholder(self, st: dict):
        ph = st.get("placeholder")
        if ph is None:
            return
        start = self.buffer.get_iter_at_offset(ph[0])
        end = self.buffer.get_iter_at_offset(ph[0] + ph[1])
        self.buffer.delete(start, end)
        st["placeholder"] = None

    def _remove_partial(self, st: dict | None = None):
        st = st or self._stream
        if st is None or not st["partial_rendered"]:
            return
        start = self.buffer.get_iter_at_offset(st["partial_offset"])
        end = self.buffer.get_end_iter()
        self.buffer.delete(start, end)
        st["partial_rendered"] = 0

    def _render_partial(self):
        """Показать ещё не завершённую последнюю строку ответа с курсором."""
        st = self._stream
        if st is None:
            return
        self._remove_partial(st)
        st["partial_offset"] = self.buffer.get_char_count()
        text = st["partial"]
        if text:
            if self.md.in_code:
                self.md._insert(text, "codeblock")
            else:
                self.md.insert_inline(text, ("body",))
        self.md._insert("▍", "cursor")
        st["partial_rendered"] = self.buffer.get_char_count() - st["partial_offset"]

    def _finish_stream(self):
        """Завершить активный поток: убрать курсор, дописать последнюю строку, закрыть код-блок."""
        st = self._stream
        if st is None:
            return
        if st["placeholder"] is not None:
            self._remove_placeholder(st)
        if st["partial_rendered"]:
            self._remove_partial(st)
        if st["partial"]:
            self.md.feed_line(st["partial"])
            st["partial"] = ""
        self.md.finish()
        self._stream = None

    def _schedule(self):
        if self._scheduled is None:
            self._scheduled = GLib.timeout_add(50, self._on_timer)

    def _cancel_timer(self):
        if self._scheduled is not None:
            try:
                GLib.source_remove(self._scheduled)
            except Exception:
                pass
            self._scheduled = None

    def _on_timer(self):
        self._scheduled = None
        self._apply_answer_delta()
        return False

    def _apply_answer_delta(self):
        st = self._stream
        if st is None:
            return
        text = self._latest_answer or ""
        if len(text) <= st["consumed"]:
            return
        new = text[st["consumed"]:]
        st["consumed"] = len(text)
        new = new.replace("\r\n", "\n").replace("\r", "\n")
        if st["placeholder"] is not None:
            self._remove_placeholder(st)
        data = st["partial"] + new
        md = self.md
        # Завершённые строки дописываем в буфер один раз (без перерисовки всего текста)
        while "\n" in data:
            if st["partial_rendered"]:
                self._remove_partial(st)
            line, data = data.split("\n", 1)
            md.feed_line(line)
        st["partial"] = data
        self._render_partial()
        self._scroll_to_bottom()

    def on_user_text(self, text: str):
        self._cancel_timer()
        if self._stream is not None:
            self._finish_stream()
        self._latest_answer = ""
        md = self.md
        if not self.has_content:
            md.clear()
            self.has_content = True
        else:
            self._insert_separator()
        md._insert("ВЫ\n", "role")
        md._insert(text.strip() + "\n\n", "user")
        md._insert("ОТВЕТ\n", "role")
        ph_offset = self.buffer.get_char_count()
        md._insert("…\n", "muted")
        self._stream = {
            "consumed": 0,
            "partial": "",
            "partial_offset": self.buffer.get_char_count(),
            "partial_rendered": 0,
            "placeholder": (ph_offset, 2),
        }
        self._scroll_to_bottom(force=True)

    def on_answer_delta(self, text: str):
        self._latest_answer = text
        self._schedule()

    def on_answer_done(self, payload: dict):
        self._cancel_timer()
        text = payload.get("text") or ""
        if self._stream is not None:
            self._latest_answer = text
            self._apply_answer_delta()
            self._finish_stream()
            if payload.get("stopped") and not text.strip():
                self.md._insert("Ответ остановлен.\n", "muted")
        self._insert_stats(payload.get("stats"))
        self._scroll_to_bottom()

    def show_error(self, message: str):
        self._cancel_timer()
        md = self.md
        st = self._stream
        if st is not None:
            # Ошибка во время ответа: сохраняем то, что уже успело прийти
            self._latest_answer = ""
            if st["placeholder"] is not None:
                self._remove_placeholder(st)
            if st["partial_rendered"]:
                self._remove_partial(st)
            if st["partial"]:
                md.feed_line(st["partial"])
                st["partial"] = ""
            md.finish()
            self._stream = None
            md._insert(message + "\n", "error")
        elif not self.has_content:
            md.clear()
            md._insert("\n\n", "pad")
            md._insert("ОШИБКА\n", "error_title")
            md._insert(message + "\n", "error")
            md._insert("\nНажмите на круг, чтобы попробовать снова.\n", "muted")
        else:
            # Не стираем историю: показываем ошибку в конце ленты
            self._insert_separator()
            md._insert("ОШИБКА\n", "error_title")
            md._insert(message + "\n", "error")
        self._scroll_to_bottom()


# ------------------------------------------------------------------- окно
class AssistantWindow(Gtk.Window):
    def __init__(self):
        super().__init__(title="Голосовой ассистент")
        self.get_style_context().add_class("assistant-window")
        self.set_default_size(860, 560)
        self.set_resizable(False)
        self.set_position(Gtk.WindowPosition.CENTER)
        try:
            self.set_icon_name("audio-input-microphone")
        except Exception:
            pass

        self.controller = None
        self.server = None
        self.mode = "idle"
        self.rec_source: str | None = None
        self.tts_enabled = True
        self.web_enabled = False
        self.speaking = False
        self.thoughts_open = True
        self._rctrl_down = False
        self._rctrl_candidate = False
        self.context_used = 0
        self.context_max = NUM_CTX
        self.chats: list[dict] = []
        self.active_chat_id: str | None = None
        self.permission_id: int | None = None

        outer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        self.add(outer)

        # ---- левая панель: история чатов
        sidebar = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        sidebar.get_style_context().add_class("sidebar")
        sidebar.set_size_request(206, -1)
        sidebar.set_margin_start(12)
        sidebar.set_margin_end(10)
        sidebar.set_margin_top(14)
        sidebar.set_margin_bottom(14)
        outer.pack_start(sidebar, False, False, 0)

        sb_title = Gtk.Label(label="ИСТОРИЯ ЧАТОВ")
        sb_title.set_halign(Gtk.Align.START)
        sb_title.set_margin_start(4)
        sb_title.get_style_context().add_class("sidebar-title")
        sidebar.pack_start(sb_title, False, False, 0)

        self.chat_scroll = Gtk.ScrolledWindow()
        self.chat_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.chat_scroll.set_overlay_scrolling(True)
        self.chat_scroll.set_vexpand(True)
        self.chat_scroll.set_hexpand(True)
        self.chat_scroll.get_style_context().add_class("sidebar-scroll")
        self.chat_list = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        self.chat_scroll.add(self.chat_list)
        sidebar.pack_start(self.chat_scroll, True, True, 0)

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        root.set_margin_start(18)
        root.set_margin_end(18)
        root.set_margin_top(12)
        root.set_margin_bottom(16)
        outer.pack_start(root, True, True, 0)

        # ---- верхняя строка: сброс слева, контекст справа
        topbar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.reset_btn = Gtk.Button(label="⟲  Новый диалог")
        self.reset_btn.set_relief(Gtk.ReliefStyle.NONE)
        self.reset_btn.set_can_focus(False)
        self.reset_btn.set_valign(Gtk.Align.CENTER)
        self.reset_btn.set_tooltip_text("Начать новый диалог (Ctrl+R); текущий останется в истории слева")
        self.reset_btn.get_style_context().add_class("ghost")
        self.reset_btn.connect("clicked", self._on_reset_clicked)
        topbar.pack_start(self.reset_btn, False, False, 0)

        self.tts_btn = Gtk.Button(label="Озвучка")
        self.tts_btn.set_relief(Gtk.ReliefStyle.NONE)
        self.tts_btn.set_can_focus(False)
        self.tts_btn.set_valign(Gtk.Align.CENTER)
        self.tts_btn.set_tooltip_text(
            "Озвучивать ответы (Piper, голос Ирина)\n"
            "Фразы читаются по мере появления во время ответа"
        )
        self.tts_btn.get_style_context().add_class("ghost")
        self.tts_btn.connect("clicked", self._on_tts_clicked)
        topbar.pack_start(self.tts_btn, False, False, 0)
        self._update_tts_button()

        self.thoughts_btn = Gtk.Button(label="Мысли: вкл")
        self.thoughts_btn.set_relief(Gtk.ReliefStyle.NONE)
        self.thoughts_btn.set_can_focus(False)
        self.thoughts_btn.set_valign(Gtk.Align.CENTER)
        self.thoughts_btn.set_tooltip_text(
            "Показывать размышления модели в окне\n"
            "Они не озвучиваются и не попадают в ответ"
        )
        self.thoughts_btn.get_style_context().add_class("ghost")
        self.thoughts_btn.connect("clicked", self._on_thoughts_clicked)
        topbar.pack_start(self.thoughts_btn, False, False, 0)
        self._update_thoughts_button()

        self.web_btn = Gtk.Button(label="Веб: выкл")
        self.web_btn.set_relief(Gtk.ReliefStyle.NONE)
        self.web_btn.set_can_focus(False)
        self.web_btn.set_valign(Gtk.Align.CENTER)
        self.web_btn.set_tooltip_text(
            "Разрешить модели самой искать в интернете через web-search-plus-mcp\n"
            "Она вызывает поиск, только когда нужны свежие данные; запрос уходит во внешний сервис"
        )
        self.web_btn.get_style_context().add_class("ghost")
        self.web_btn.connect("clicked", self._on_web_clicked)
        topbar.pack_start(self.web_btn, False, False, 0)
        self._update_web_button()

        ctx_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        ctx_box.set_valign(Gtk.Align.CENTER)
        self.context_label = Gtk.Label()
        self.context_label.set_use_markup(True)
        self.context_label.set_halign(Gtk.Align.END)
        self.context_label.get_style_context().add_class("context-label")
        self.context_bar = ContextBar()
        self.context_bar.set_halign(Gtk.Align.END)
        ctx_box.pack_start(self.context_label, False, False, 0)
        ctx_box.pack_start(self.context_bar, False, False, 0)
        topbar.pack_end(ctx_box, False, False, 0)
        root.pack_start(topbar, False, False, 0)

        # ---- центр: круглая кнопка + подпись
        center = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        center.set_halign(Gtk.Align.CENTER)
        self.circle = CircleButton(self._on_circle_clicked)
        self.circle.set_halign(Gtk.Align.CENTER)
        self.circle.set_tooltip_text(
            "Начать / остановить запись\n"
            "Голосом: «Орнит» или «Орнит, вопрос»\n"
            "Клавиша: правый Ctrl"
        )
        center.pack_start(self.circle, False, False, 0)
        self.caption = Gtk.Label()
        self.caption.set_use_markup(True)
        self.caption.set_halign(Gtk.Align.CENTER)
        self.caption.get_style_context().add_class("caption")
        self.caption.set_margin_top(0)
        self.caption.set_margin_bottom(8)
        center.pack_start(self.caption, False, False, 0)
        self.tool_status = Gtk.Label()
        self.tool_status.set_use_markup(True)
        self.tool_status.set_halign(Gtk.Align.CENTER)
        self.tool_status.set_line_wrap(True)
        self.tool_status.set_max_width_chars(70)
        self.tool_status.set_justify(Gtk.Justification.CENTER)
        self.tool_status.get_style_context().add_class("tool-status")
        self.tool_status.set_no_show_all(True)
        center.pack_start(self.tool_status, False, False, 0)
        self.notice = Gtk.Label()
        self.notice.set_use_markup(True)
        self.notice.set_halign(Gtk.Align.CENTER)
        self.notice.set_line_wrap(True)
        self.notice.set_max_width_chars(70)
        self.notice.set_justify(Gtk.Justification.CENTER)
        self.notice.get_style_context().add_class("notice")
        self.notice.set_no_show_all(True)
        center.pack_start(self.notice, False, False, 0)
        root.pack_start(center, False, False, 0)

        # ---- запрос разрешения на доступ к другим папкам
        self.permission_revealer = Gtk.Revealer()
        self.permission_revealer.set_transition_type(Gtk.RevealerTransitionType.SLIDE_DOWN)
        self.permission_revealer.set_transition_duration(140)
        self.permission_revealer.set_reveal_child(False)
        self.permission_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
        self.permission_card.get_style_context().add_class("permission-card")
        perm_title = Gtk.Label(label="НУЖНО РАЗРЕШЕНИЕ")
        perm_title.set_halign(Gtk.Align.START)
        perm_title.get_style_context().add_class("permission-title")
        self.permission_card.pack_start(perm_title, False, False, 0)
        self.permission_text = Gtk.Label()
        self.permission_text.set_use_markup(True)
        self.permission_text.set_halign(Gtk.Align.START)
        self.permission_text.set_xalign(0.0)
        self.permission_text.set_line_wrap(True)
        self.permission_text.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
        self.permission_text.set_max_width_chars(66)
        self.permission_text.set_justify(Gtk.Justification.LEFT)
        self.permission_text.get_style_context().add_class("permission-text")
        self.permission_scroll = Gtk.ScrolledWindow()
        self.permission_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.permission_scroll.set_overlay_scrolling(True)
        self.permission_scroll.set_propagate_natural_height(True)
        self.permission_scroll.set_max_content_height(132)
        self.permission_scroll.add(self.permission_text)
        self.permission_card.pack_start(self.permission_scroll, False, False, 0)
        perm_btns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        perm_btns.set_halign(Gtk.Align.END)
        self.perm_allow_btn = Gtk.Button(label="Разрешить")
        self.perm_allow_btn.set_relief(Gtk.ReliefStyle.NONE)
        self.perm_allow_btn.set_can_focus(False)
        self.perm_allow_btn.set_tooltip_text("Разрешить только это действие (один раз)")
        self.perm_allow_btn.get_style_context().add_class("ghost")
        self.perm_allow_btn.get_style_context().add_class("perm-allow")
        self.perm_allow_btn.connect("clicked", self._on_permission_clicked, "once")
        self.perm_folder_btn = Gtk.Button(label="Разрешить папку")
        self.perm_folder_btn.set_relief(Gtk.ReliefStyle.NONE)
        self.perm_folder_btn.set_can_focus(False)
        self.perm_folder_btn.get_style_context().add_class("ghost")
        self.perm_folder_btn.get_style_context().add_class("perm-folder")
        self.perm_folder_btn.connect("clicked", self._on_permission_clicked, "folder")
        self.perm_folder_btn.set_no_show_all(True)
        self.perm_folder_btn.hide()
        self.perm_deny_btn = Gtk.Button(label="Запретить")
        self.perm_deny_btn.set_relief(Gtk.ReliefStyle.NONE)
        self.perm_deny_btn.set_can_focus(False)
        self.perm_deny_btn.set_tooltip_text(
            "Запретить доступ; ассистент сообщит, что не может выполнить действие"
        )
        self.perm_deny_btn.get_style_context().add_class("ghost")
        self.perm_deny_btn.get_style_context().add_class("perm-deny")
        self.perm_deny_btn.connect("clicked", self._on_permission_clicked, "deny")
        perm_btns.pack_start(self.perm_allow_btn, False, False, 0)
        perm_btns.pack_start(self.perm_folder_btn, False, False, 0)
        perm_btns.pack_start(self.perm_deny_btn, False, False, 0)
        self.permission_card.pack_start(perm_btns, False, False, 0)
        self.permission_revealer.add(self.permission_card)
        root.pack_start(self.permission_revealer, False, False, 0)

        # ---- панель размышлений (видна, пока модель думает, и остаётся до нового вопроса)
        self.thought_panel = ThoughtPanel()
        root.pack_start(self.thought_panel.revealer, False, False, 0)

        # ---- блок ответа
        self.answer = AnswerView()
        root.pack_start(self.answer.scrolled, True, True, 0)

        self._set_context(0, NUM_CTX)
        self._update_caption()
        self.connect("key-press-event", self._on_key_press)
        self.connect("key-release-event", self._on_key_release)
        self.connect("delete-event", self._on_delete)

    # ------------------------------------------------------------ действия
    def _on_circle_clicked(self):
        if self.controller is not None:
            self.controller.toggle()

    def _on_reset_clicked(self, *_):
        if self.controller is not None:
            self.controller.reset()

    def _on_chat_clicked(self, _btn, chat_id: str):
        if self.controller is not None and chat_id != self.active_chat_id:
            self.controller.open_chat(chat_id)

    def _on_chat_delete(self, _btn, chat_id: str):
        if self.controller is not None:
            self.controller.delete_chat(chat_id)

    @staticmethod
    def _format_chat_time(ts: float) -> str:
        try:
            lt = time.localtime(float(ts))
            now = time.localtime()
            if (lt.tm_year, lt.tm_yday) == (now.tm_year, now.tm_yday):
                return time.strftime("%H:%M", lt)
            return time.strftime("%d.%m  %H:%M", lt)
        except Exception:
            return ""

    def set_chats(self, payload: dict):
        self.chats = list(payload.get("chats") or [])
        self.active_chat_id = payload.get("active") or self.active_chat_id
        for child in self.chat_list.get_children():
            self.chat_list.remove(child)
            child.destroy()
        if not self.chats:
            empty = Gtk.Label(label="Пока нет сохранённых чатов")
            empty.set_halign(Gtk.Align.START)
            empty.set_line_wrap(True)
            empty.set_max_width_chars(22)
            empty.set_margin_start(4)
            empty.set_margin_top(4)
            empty.get_style_context().add_class("sidebar-empty")
            self.chat_list.pack_start(empty, False, False, 0)
        for c in self.chats:
            cid = c.get("id") or ""
            title = c.get("title") or "Диалог"
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
            btn = Gtk.Button()
            btn.set_relief(Gtk.ReliefStyle.NONE)
            btn.set_can_focus(False)
            btn.set_hexpand(True)
            btn.set_tooltip_text(title)
            ctx = btn.get_style_context()
            ctx.add_class("chat-item")
            if cid == self.active_chat_id:
                ctx.add_class("chat-active")
            inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
            lbl = Gtk.Label(label=title)
            lbl.set_xalign(0.0)
            lbl.set_ellipsize(Pango.EllipsizeMode.END)
            lbl.set_max_width_chars(22)
            lbl.get_style_context().add_class("chat-title")
            tlabel = Gtk.Label(label=self._format_chat_time(c.get("updated_at") or 0))
            tlabel.set_xalign(0.0)
            tlabel.get_style_context().add_class("chat-time")
            inner.pack_start(lbl, False, False, 0)
            inner.pack_start(tlabel, False, False, 0)
            btn.add(inner)
            btn.connect("clicked", self._on_chat_clicked, cid)
            row.pack_start(btn, True, True, 0)

            del_btn = Gtk.Button(label="×")
            del_btn.set_relief(Gtk.ReliefStyle.NONE)
            del_btn.set_can_focus(False)
            del_btn.set_valign(Gtk.Align.CENTER)
            del_btn.set_tooltip_text("Удалить чат")
            del_btn.get_style_context().add_class("chat-del")
            del_btn.connect("clicked", self._on_chat_delete, cid)
            row.pack_start(del_btn, False, False, 0)
            self.chat_list.pack_start(row, False, False, 0)
        self.chat_list.show_all()

    def load_chat(self, chat: dict):
        self.active_chat_id = chat.get("id") or self.active_chat_id
        self._show_notice(None)
        self._show_permission(None)
        self.thought_panel.clear()
        self.answer.load_chat(chat.get("messages") or [])
        if self.chats:
            self.set_chats({"chats": self.chats, "active": self.active_chat_id})

    def _on_tts_clicked(self, *_):
        if self.controller is not None:
            self.controller.set_tts_enabled(not self.tts_enabled)

    def _update_tts_button(self):
        ctx = self.tts_btn.get_style_context()
        if self.tts_enabled:
            self.tts_btn.set_label("Озвучка: вкл")
            ctx.add_class("tts-on")
        else:
            self.tts_btn.set_label("Озвучка: выкл")
            ctx.remove_class("tts-on")

    def _on_web_clicked(self, *_):
        if self.controller is not None:
            self.controller.set_web_enabled(not self.web_enabled)

    def _update_web_button(self):
        ctx = self.web_btn.get_style_context()
        if self.web_enabled:
            self.web_btn.set_label("Веб: вкл")
            ctx.add_class("web-on")
        else:
            self.web_btn.set_label("Веб: выкл")
            ctx.remove_class("web-on")

    def _on_thoughts_clicked(self, *_):
        self.thoughts_open = not self.thoughts_open
        self.thought_panel.set_open(self.thoughts_open)
        self._update_thoughts_button()

    def _update_thoughts_button(self):
        ctx = self.thoughts_btn.get_style_context()
        if self.thoughts_open:
            self.thoughts_btn.set_label("Мысли: вкл")
            ctx.add_class("thoughts-on")
        else:
            self.thoughts_btn.set_label("Мысли: выкл")
            ctx.remove_class("thoughts-on")

    def _show_permission(self, info: dict | None):
        if not info:
            self.permission_id = None
            self.permission_revealer.set_reveal_child(False)
            self.thought_panel.set_suspended(False)
            return
        self.permission_id = info.get("id")
        action = str(info.get("action") or "Доступ к файлам")
        action = action[:1].upper() + action[1:]
        paths = [str(p) for p in (info.get("paths") or []) if p]
        folders = [str(f) for f in (info.get("folders") or []) if f]
        command = str(info.get("command") or "")
        can_folder = bool(info.get("can_grant_folder")) and bool(folders)
        lines = [
            f'<span foreground="#ffd79a" weight="bold">{GLib.markup_escape_text(action)}</span>'
        ]
        if command:
            cmd_disp, truncated = self._preview_command(command)
            lines.append(
                '<span foreground="#ffe9c7" font_family="Fira Mono" size="smaller">'
                f'{GLib.markup_escape_text(cmd_disp)}</span>'
            )
            if truncated:
                lines.append(
                    '<span foreground="#8b95a9" size="smaller">'
                    'Полный текст — в подсказке при наведении</span>'
                )
        for i, p in enumerate(paths):
            if i >= 4:
                lines.append(
                    '<span foreground="#8b95a9" size="smaller">'
                    f'… и ещё {len(paths) - i} пут.</span>'
                )
                break
            lines.append(
                '<span foreground="#ffe9c7" font_family="Fira Mono" size="smaller">'
                f'{GLib.markup_escape_text(p)}</span>'
            )
        if can_folder:
            lines.append(
                '<span foreground="#8b95a9" size="smaller">Папка до конца диалога: '
                f'{GLib.markup_escape_text(", ".join(folders))}</span>'
            )
        self.permission_text.set_markup("\n".join(lines))
        tip_parts = [action]
        if command:
            tip_parts.append(command)
        tip_parts.extend(paths)
        self.permission_text.set_tooltip_text("\n".join(tip_parts))
        if can_folder:
            self.perm_folder_btn.set_tooltip_text(
                "Разрешить доступ ко всей папке (и вложенным) до конца текущего диалога:\n"
                + "\n".join(folders)
            )
            self.perm_folder_btn.set_no_show_all(False)
            self.perm_folder_btn.show()
        else:
            self.perm_folder_btn.hide()
            self.perm_folder_btn.set_no_show_all(True)
        self.thought_panel.set_suspended(True)
        self.permission_revealer.set_reveal_child(True)

    @staticmethod
    def _preview_command(command: str, max_lines: int = 4, max_chars: int = 360):
        raw_lines = command.strip().splitlines()
        shown = []
        total = 0
        cut_line = False
        for line in raw_lines:
            if len(shown) >= max_lines:
                break
            line = line.rstrip()
            if len(line) > 160:
                line = line[:160].rstrip() + "…"
                cut_line = True
            if total + len(line) + 1 > max_chars:
                break
            shown.append(line)
            total += len(line) + 1
        text = "\n".join(shown)
        truncated = len(shown) < len(raw_lines) or cut_line
        if truncated:
            text += "\n…"
        return text, truncated

    def _on_permission_clicked(self, _btn, decision: str):
        pid = self.permission_id
        if pid is None or self.controller is None:
            return
        if self.controller.resolve_permission(pid, decision):
            self._show_permission(None)

    def _show_tool(self, message: str | None):
        if message:
            self.tool_status.set_markup(
                f'<span foreground="#8cc4ff">⚙ {GLib.markup_escape_text(message)}</span>'
            )
            self.tool_status.show()
        else:
            self.tool_status.hide()

    def _show_notice(self, message: str | None):
        if message:
            self.notice.set_markup(
                f'<span foreground="{AMBER}">{GLib.markup_escape_text(message)}</span>'
            )
            self.notice.show()
        else:
            self.notice.hide()

    def _on_key_press(self, _w, event):
        kv = event.keyval
        # Правый Ctrl: срабатывает на отпускание, если им не пользовались как модификатором
        if kv == Gdk.KEY_Control_R:
            if not self._rctrl_down:
                self._rctrl_down = True
                self._rctrl_candidate = True
            return False
        if self._rctrl_down:
            self._rctrl_candidate = False
        ctrl = bool(event.state & Gdk.ModifierType.CONTROL_MASK)
        if kv == Gdk.KEY_Escape:
            if self.controller is not None:
                if self.mode != "idle":
                    self.controller.toggle()
                elif self.speaking:
                    self.controller.stop_speaking()
            return True
        if ctrl and kv in (Gdk.KEY_r, Gdk.KEY_R):
            if self.controller is not None:
                self.controller.reset()
            return True
        return False

    def _on_key_release(self, _w, event):
        if event.keyval == Gdk.KEY_Control_R:
            toggle = self._rctrl_down and self._rctrl_candidate
            self._rctrl_down = False
            self._rctrl_candidate = False
            if toggle and self.controller is not None:
                self.controller.toggle(source="rctrl")
            return True
        return False

    def _on_delete(self, *_):
        # реальное завершение — в app.py по сигналу destroy
        return False

    # ----------------------------------------------------- события бэкенда
    def handle_event(self, event: str, payload) -> bool:
        if event == "mode":
            prev_mode = self.mode
            self.mode = payload
            self.circle.set_mode(payload)
            if payload == "thinking" and prev_mode != "permission":
                self.thought_panel.start()  # убрать статус веб-поиска перед мыслями
            if payload == "idle":
                self._show_tool(None)
                self._show_permission(None)
            self._update_caption()
        elif event == "rec_source":
            self.rec_source = payload
            self._update_caption()
        elif event == "chats":
            self.set_chats(payload)
        elif event == "chat_loaded":
            self.load_chat(payload)
        elif event == "user_text":
            self._show_notice(None)
            self._show_tool(None)
            self._show_permission(None)
            self.thought_panel.start()
            self.answer.on_user_text(payload)
        elif event == "tool":
            self._show_tool(str(payload) if payload else None)
        elif event == "permission_request":
            if isinstance(payload, dict):
                self._show_permission(payload)
                self.present()
        elif event == "permission_closed":
            if payload is None or str(payload) == str(self.permission_id):
                self._show_permission(None)
        elif event == "web_query":
            self.thought_panel.start()
            self.thought_panel.feed(f"Веб-поиск: {payload}")
        elif event == "thinking_delta":
            self.thought_panel.feed(payload)
        elif event == "answer_delta":
            self._show_tool(None)
            self.answer.on_answer_delta(payload)
        elif event == "answer_done":
            self._show_tool(None)
            self._show_permission(None)
            self.answer.on_answer_done(payload)
        elif event == "error":
            self._show_tool(None)
            self._show_permission(None)
            self.answer.show_error(payload)
        elif event == "context":
            used, maximum = payload
            self._set_context(used, maximum)
        elif event == "reset":
            self._show_notice(None)
            self._show_tool(None)
            self._show_permission(None)
            self.thought_panel.clear()
            self.answer.clear_all()
            self._set_context(0, self.context_max)
        elif event == "speaking":
            self.speaking = bool(payload)
            self._update_caption()
        elif event == "tts":
            self.tts_enabled = bool(payload)
            self._update_tts_button()
            if self.tts_enabled:
                self._show_notice(None)
        elif event == "web":
            self.web_enabled = bool(payload)
            self._update_web_button()
            if self.web_enabled:
                self._show_notice("Веб-поиск включён: запросы уходят в интернет")
            else:
                self._show_notice(None)
        elif event == "notice":
            self._show_notice(str(payload))
        return False

    def _set_context(self, used: int, maximum: int):
        self.context_used = used
        self.context_max = maximum
        pct = int(round(100.0 * used / maximum)) if maximum else 0
        self.context_label.set_markup(
            f'<span foreground="#7e899f">Контекст</span>  '
            f'<span foreground="#eef2f9" weight="bold">{used}</span>'
            f'<span foreground="#5d6880"> / {maximum}</span>'
            f'<span foreground="#5d6880">  ·  {pct}%</span>'
        )
        self.context_bar.set_value(used, maximum)

    def _update_caption(self):
        if self.mode == "recording" and self.rec_source == "wake":
            text, color = CAPTIONS["recording_wake"], CAPTION_COLORS["recording"]
        elif self.speaking and self.mode == "idle":
            text, color = CAPTIONS["speaking"], CAPTION_COLORS["speaking"]
        else:
            text = CAPTIONS.get(self.mode, "")
            color = CAPTION_COLORS.get(self.mode, TEXT_DIM)
        self.caption.set_markup(f'<span foreground="{color}">{GLib.markup_escape_text(text)}</span>')


def install_css():
    provider = Gtk.CssProvider()
    provider.load_from_data(CSS.encode("utf-8"))
    screen = Gdk.Screen.get_default()
    if screen is not None:
        Gtk.StyleContext.add_provider_for_screen(
            screen, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )
