#!/bin/sh
# Глобальный ярлык COSMIC: правый Ctrl -> переключить запись/ответ.
exec curl -s -m 2 -X POST "http://127.0.0.1:${VOICE_ASSISTANT_PORT:-8765}/api/toggle?source=rctrl" >/dev/null 2>&1
