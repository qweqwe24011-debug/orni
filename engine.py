#!/usr/bin/env python3
"""Headless-движок голосового ассистента для Flutter-интерфейса.

Запускает тот же VoiceAssistantController и HTTP API на 127.0.0.1:8765,
но без GTK. Flutter-приложение общается с ним по HTTP и SSE (/api/events).
"""
from __future__ import annotations

import os
import signal
import sys
import threading

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from backend import NUM_CTX, PORT, VoiceAssistantController, make_server  # noqa: E402


def main() -> int:
    controller = VoiceAssistantController(emit=lambda _event, _payload: None)
    port = int(os.environ.get("VOICE_ASSISTANT_PORT", str(PORT)) or PORT)
    try:
        server = make_server(controller, port)
    except OSError as e:
        print(
            f"Не удалось занять порт {port} — похоже, приложение уже запущено: {e}",
            file=sys.stderr,
            flush=True,
        )
        try:
            controller.shutdown()
        except Exception:
            pass
        return 1
    threading.Thread(target=server.serve_forever, name="http-api", daemon=True).start()
    print(
        f"ENGINE_READY http://127.0.0.1:{port} model={controller.model} ctx={controller.context_max}",
        file=sys.stderr,
        flush=True,
    )

    stop = threading.Event()

    def _on_signal(_signum, _frame):
        stop.set()

    signal.signal(signal.SIGINT, _on_signal)
    signal.signal(signal.SIGTERM, _on_signal)
    while not stop.is_set():
        stop.wait(0.5)

    try:
        server.shutdown()
        server.server_close()
    except Exception:
        pass
    try:
        controller.shutdown()
    except Exception:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
