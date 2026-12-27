#!/bin/bash
# Запуск голосового ассистента (Flutter-интерфейс + headless Python-движок).
# Активная модель выбирается в настройках и хранится в settings.json.
# Размышления включаются автоматически для моделей с их поддержкой.
cd "$(dirname "$0")" || exit 1
PROJECT_DIR="$PWD"

if [ "${1:-}" = "--rust" ]; then
    shift
    exec cargo run --release --locked --manifest-path "$PROJECT_DIR/rust_app/Cargo.toml" -- "$@"
fi

export OLLAMA_MODEL="${OLLAMA_MODEL:-ministral-3:8b}"
export VOICE_ASSISTANT_THINK="${VOICE_ASSISTANT_THINK:-1}"
export VOICE_ASSISTANT_NUM_CTX="${VOICE_ASSISTANT_NUM_CTX:-32768}"
export VOICE_ASSISTANT_PROJECT_DIR="$PROJECT_DIR"

case "$(uname -m)" in
    x86_64|amd64) FLUTTER_ARCH="x64" ;;
    aarch64|arm64) FLUTTER_ARCH="arm64" ;;
    *) FLUTTER_ARCH="$(uname -m)" ;;
esac
BUNDLE="$PROJECT_DIR/flutter_app/build/linux/$FLUTTER_ARCH/release/bundle"
BIN="$BUNDLE/voice_assistant"

if [ ! -x "$BIN" ]; then
    FLUTTER_BIN="${FLUTTER:-}"
    if [ -z "$FLUTTER_BIN" ]; then
        FLUTTER_BIN="$(command -v flutter 2>/dev/null || true)"
    fi
    if [ -n "$FLUTTER_BIN" ] && [ -x "$FLUTTER_BIN" ]; then
        echo "Сборка Flutter-приложения..." >&2
        (
            cd "$PROJECT_DIR/flutter_app" || exit 1
            "$FLUTTER_BIN" pub get && "$FLUTTER_BIN" build linux --release
        ) || exit 1
    fi
fi

if [ ! -x "$BIN" ]; then
    echo "Flutter-приложение не собрано: $BIN" >&2
    echo "Установите Flutter SDK и выполните:" >&2
    echo "  cd \"$PROJECT_DIR/flutter_app\" && flutter pub get && flutter build linux --release" >&2
    echo "Либо укажите путь к Flutter через переменную FLUTTER=/path/to/flutter." >&2
    exit 1
fi

# Flutter-клиент сам поднимает engine.py, если движок ещё не запущен.
exec "$BIN" "$@"
