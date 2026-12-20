#!/usr/bin/env python3
"""Голосовой ассистент: Handy (GigaAM v3) + ornith-1.5:9b (Ollama).

Запуск:  python3 app.py   (или ./run.sh)
"""
from __future__ import annotations

import os
import sys
import threading

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
# python3-gi-cairo без root: наложение пакета gi с модулем _gi_cairo
_OVERLAY = os.path.expanduser("~/.local/opt/pyoverlay")
if os.path.isdir(_OVERLAY):
    sys.path.insert(0, _OVERLAY)

import gi

gi.require_version("Gtk", "3.0")
from gi.repository import GLib, Gtk  # noqa: E402

from backend import NUM_CTX, PORT, VoiceAssistantController, make_server  # noqa: E402
from ui import AssistantWindow, install_css  # noqa: E402


def main() -> int:
    GLib.set_prgname("voice-assistant")
    GLib.set_application_name("Голосовой ассистент")
    Gtk.init(None)
    Gtk.Window.set_default_icon_name("audio-input-microphone")
    settings = Gtk.Settings.get_default()
    if settings is not None:
        settings.set_property("gtk-application-prefer-dark-theme", True)
    install_css()

    win = AssistantWindow()

    def emit(event: str, payload):
        GLib.idle_add(win.handle_event, event, payload)

    controller = VoiceAssistantController(emit=emit)
    win.controller = controller
    win.tts_enabled = controller.tts_enabled
    win._update_tts_button()
    win.web_enabled = controller.web_enabled
    win._update_web_button()
    win.set_chats({"chats": controller.chat_list(), "active": controller.chat_id})
    win.load_chat(controller.current_chat())
    win._set_context(controller.context_used, NUM_CTX)

    try:
        server = make_server(controller, PORT)
    except OSError as e:
        win.handle_event(
            "error",
            f"Не удалось занять порт {PORT} — похоже, приложение уже запущено.\n{e}",
        )
        server = None
    else:
        threading.Thread(target=server.serve_forever, daemon=True).start()
    win.server = server

    def on_destroy(*_):
        try:
            win.server.shutdown()
        except Exception:
            pass
        controller.shutdown()
        Gtk.main_quit()
        return False

    win.connect("destroy", on_destroy)
    win.show_all()
    win.context_max = NUM_CTX

    try:
        Gtk.main()
    except KeyboardInterrupt:
        controller.shutdown()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
