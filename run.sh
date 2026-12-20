#!/bin/bash
# Запуск голосового ассистента
# Сейчас используется Mistral 8B (Ministral 3 8B). У модели нет режима
# размышлений, поэтому think выключен. Вернуть прежнюю модель:
#   OLLAMA_MODEL=ornith-1.5:9b VOICE_ASSISTANT_THINK=1 ./run.sh
cd "$(dirname "$0")" || exit 1
export OLLAMA_MODEL="${OLLAMA_MODEL:-ministral-3:8b}"
export VOICE_ASSISTANT_THINK="${VOICE_ASSISTANT_THINK:-0}"
exec python3 app.py
