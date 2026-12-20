#!/bin/bash
# Запуск голосового ассистента
cd "$(dirname "$0")" || exit 1
exec python3 app.py
