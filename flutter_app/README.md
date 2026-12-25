# Голосовой ассистент — Flutter-интерфейс

Клиент для Linux desktop (Flutter 3.50+). Подключается к headless-движку `../engine.py`
по HTTP/SSE на `127.0.0.1:${VOICE_ASSISTANT_PORT:-8765}` и при необходимости запускает его сам.

Сборка и запуск из корня проекта:

```bash
./run.sh
```

Или вручную:

```bash
flutter pub get
flutter build linux --release
build/linux/x64/release/bundle/voice_assistant
```

Подробности об архитектуре, движке и настройках — в [../README.md](../README.md).
