#!/bin/bash
# Установка/настройка голосового ассистента (локально, без root):
# Handy + GigaAM v3 (распознавание речи), Piper + голос Ирина (озвучка ответов),
# web-search-plus-mcp (веб-поиск).
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "$0")" && pwd)"
HANDY_DIR="$HOME/.local/opt/handy"
HANDY_BIN_DIR="$HOME/.local/bin"
APP_DATA="$HOME/.local/share/com.pais.handy"
MODEL_FILE="$APP_DATA/models/gigaam-v3-e2e-rnnt-Q8_0.gguf"
MODEL_URL="https://huggingface.co/handy-computer/gigaam-v3-e2e-rnnt-gguf/resolve/f719d70812344f4d0fb8c11c0887b190501a7465/gigaam-v3-e2e-rnnt-Q8_0.gguf"
MODEL_SHA="78d63b47723b7f8d78c6113a6ef983b5a86e2a86f6c273e1f5cb6967b1c4467a"
MODEL_ID="handy-computer/gigaam-v3-e2e-rnnt-gguf/gigaam-v3-e2e-rnnt-Q8_0.gguf"

echo "==> Проверка Flutter-интерфейса"
case "$(uname -m)" in
    x86_64|amd64) FLUTTER_ARCH="x64" ;;
    aarch64|arm64) FLUTTER_ARCH="arm64" ;;
    *) FLUTTER_ARCH="$(uname -m)" ;;
esac
FLUTTER_BUNDLE="$PROJECT_DIR/flutter_app/build/linux/$FLUTTER_ARCH/release/bundle"
if [ ! -x "$FLUTTER_BUNDLE/voice_assistant" ]; then
    if command -v flutter >/dev/null 2>&1; then
        echo "    собираю Flutter-приложение..."
        (cd "$PROJECT_DIR/flutter_app" && flutter pub get && flutter build linux --release) || \
            echo "    ВНИМАНИЕ: не удалось собрать Flutter-приложение"
    else
        echo "    ВНИМАНИЕ: Flutter-приложение ещё не собрано."
        echo "    Установите Flutter SDK и выполните:"
        echo "      cd \"$PROJECT_DIR/flutter_app\" && flutter pub get && flutter build linux --release"
    fi
else
    echo "    Flutter-приложение готово: $FLUTTER_BUNDLE/voice_assistant"
fi

echo "==> 1/8 Handy"
mkdir -p "$HANDY_DIR" "$HANDY_BIN_DIR"
if [ ! -x "$HANDY_DIR/usr/bin/handy" ]; then
    echo "    скачиваю Handy 0.10.3..."
    tmp="$(mktemp -d)"
    curl -fsSL -o "$tmp/handy.deb" \
        "https://github.com/cjpais/Handy/releases/download/v0.10.3/Handy_0.10.3_amd64.deb"
    dpkg-deb -x "$tmp/handy.deb" "$HANDY_DIR"
    rm -rf "$tmp"
fi
if ! ldconfig -p 2>/dev/null | grep -q "libgtk-layer-shell.so.0"; then
    if [ ! -e "$HANDY_DIR/usr/lib/x86_64-linux-gnu/libgtk-layer-shell.so.0" ]; then
        echo "    скачиваю libgtk-layer-shell0 (без root)..."
        tmp="$(mktemp -d)"
        (cd "$tmp" && apt-get download libgtk-layer-shell0 >/dev/null 2>&1)
        dpkg-deb -x "$tmp"/libgtk-layer-shell0*.deb "$HANDY_DIR"
        rm -rf "$tmp"
    fi
fi
cat > "$HANDY_BIN_DIR/handy" <<'WRAP'
#!/bin/sh
DIR="$HOME/.local/opt/handy"
export LD_LIBRARY_PATH="$DIR/usr/lib/Handy:$DIR/usr/lib/x86_64-linux-gnu${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
exec "$DIR/usr/bin/handy" "$@"
WRAP
chmod +x "$HANDY_BIN_DIR/handy"

echo "==> 2/8 Модель GigaAM v3 E2E-RNN-T (Q8_0)"
mkdir -p "$APP_DATA/models" "$APP_DATA/hooks"
if [ ! -f "$MODEL_FILE" ]; then
    echo "    скачиваю gigaam-v3-e2e-rnnt-Q8_0.gguf (~261 МБ)..."
    curl -fsSL -o "$MODEL_FILE.part" "$MODEL_URL"
    mv "$MODEL_FILE.part" "$MODEL_FILE"
fi
if ! echo "$MODEL_SHA  $MODEL_FILE" | sha256sum -c --status 2>/dev/null; then
    echo "    ВНИМАНИЕ: sha256 модели не совпал, перекачиваю"
    rm -f "$MODEL_FILE"
    curl -fsSL -o "$MODEL_FILE.part" "$MODEL_URL"
    mv "$MODEL_FILE.part" "$MODEL_FILE"
    echo "$MODEL_SHA  $MODEL_FILE" | sha256sum -c --
fi

echo "==> 3/8 Настройки Handy"
if [ ! -f "$APP_DATA/settings_store.json" ]; then
    # первый запуск создаёт дефолтный settings_store.json
    "$HANDY_BIN_DIR/handy" --start-hidden >/dev/null 2>&1 &
    for _ in $(seq 1 50); do
        [ -f "$APP_DATA/settings_store.json" ] && break
        sleep 0.1
    done
    sleep 1
    pkill -x handy 2>/dev/null || true
    sleep 0.5
fi
python3 - "$APP_DATA/settings_store.json" "$MODEL_ID" <<'PY'
import json, sys
path, model_id = sys.argv[1], sys.argv[2]
d = json.load(open(path))
s = d.setdefault("settings", {})
s.update({
    "selected_model": model_id,
    "onboarding_completed": True,
    "transcribe_accelerator": "cpu",   # 223M модель на CPU: ~25x realtime, не ест VRAM
    "keyboard_implementation": "none",  # не перехватываем глобальные горячие клавиши
    "paste_method": "none",             # текст забирает наш хук, а не буфер обмена
    "update_checks_enabled": False,
    "start_hidden": True,
    "overlay_style": "none",
})
json.dump(d, open(path, "w"), ensure_ascii=False, indent=2)
PY

echo "==> 4/8 Озвучка Piper + голос Ирина"
PIPER_VENV="$HOME/.local/opt/piper-venv"
VOICES_DIR="$HOME/.local/share/piper-voices"
VOICE_NAME="ru_RU-irina-medium"
VOICE_ONNX="$VOICES_DIR/$VOICE_NAME.onnx"
VOICE_JSON="$VOICES_DIR/$VOICE_NAME.onnx.json"
VOICE_URL="https://huggingface.co/rhasspy/piper-voices/resolve/main/ru/ru_RU/irina/medium"
VOICE_SHA="4b728cb782e535c3042df35a7f29c08a720e72ceb3ad681d5bc786db4011fadd"
if [ ! -x "$PIPER_VENV/bin/piper" ]; then
    echo "    ставлю piper-tts в $PIPER_VENV..."
    if [ -x "$HOME/.local/bin/uv" ]; then
        "$HOME/.local/bin/uv" venv -q "$PIPER_VENV" --python python3
        "$HOME/.local/bin/uv" pip install -q --python "$PIPER_VENV/bin/python" piper-tts
    else
        python3 -m venv "$PIPER_VENV"
        "$PIPER_VENV/bin/pip" install -q piper-tts
    fi
fi
cat > "$HANDY_BIN_DIR/piper" <<WRAP
#!/bin/sh
exec "$PIPER_VENV/bin/piper" "\$@"
WRAP
chmod +x "$HANDY_BIN_DIR/piper"
mkdir -p "$VOICES_DIR"
if [ ! -f "$VOICE_ONNX" ] || ! echo "$VOICE_SHA  $VOICE_ONNX" | sha256sum -c --status 2>/dev/null; then
    echo "    скачиваю голос Ирина (~60 МБ)..."
    curl -fsSL -o "$VOICE_ONNX.part" "$VOICE_URL/$VOICE_NAME.onnx"
    mv "$VOICE_ONNX.part" "$VOICE_ONNX"
    echo "$VOICE_SHA  $VOICE_ONNX" | sha256sum -c --
fi
if [ ! -f "$VOICE_JSON" ]; then
    curl -fsSL -o "$VOICE_JSON" "$VOICE_URL/$VOICE_NAME.onnx.json"
fi
if ! printf "Проверка.\n" | "$HANDY_BIN_DIR/piper" -m "$VOICE_ONNX" -f /dev/null -q 2>/dev/null; then
    echo "    ВНИМАНИЕ: проверка синтеза Piper не прошла"
fi

echo "==> 5/8 Веб-поиск web-search-plus-mcp и помощник активного окна"
WEB_MCP_BIN="$HANDY_BIN_DIR/web-search-plus-mcp"
if [ ! -x "$WEB_MCP_BIN" ]; then
    if [ -x "$HOME/.local/bin/uv" ]; then
        echo "    ставлю web-search-plus-mcp (uv tool)..."
        "$HOME/.local/bin/uv" tool install -q web-search-plus-mcp || \
            echo "    ВНИМАНИЕ: не удалось установить web-search-plus-mcp"
    else
        echo "    ВНИМАНИЕ: uv не найден — веб-поиск будет недоступен"
    fi
fi
if [ -x "$WEB_MCP_BIN" ]; then
    if ! KEENABLE_ALLOW_PUBLIC=1 "$WEB_MCP_BIN" status >/dev/null 2>&1; then
        echo "    ВНИМАНИЕ: проверка web-search-plus-mcp не прошла"
    fi
else
    echo "    ВНИМАНИЕ: web-search-plus-mcp не установлен — кнопка «Веб» будет отвечать ошибкой"
fi
if python3 -c "import sys; sys.path.insert(0, '$PROJECT_DIR'); import assistant_tools as t; print('    помощник активного окна:', 'готов' if t._compile_helper() else 'недоступен (нужны gcc и libwayland-client)')" 2>/dev/null; then :; fi

echo "==> 6/8 Хук транскрипции"
cp "$PROJECT_DIR/hooks/transcription" "$APP_DATA/hooks/transcription"
chmod +x "$APP_DATA/hooks/transcription" "$PROJECT_DIR/hooks/transcription" \
    "$PROJECT_DIR/run.sh" "$PROJECT_DIR/engine.py" "$PROJECT_DIR/rctrl-toggle.sh"

echo "==> 7/8 Ярлык в меню приложений"
mkdir -p "$HOME/.local/share/applications"
cat > "$HOME/.local/share/applications/voice-assistant.desktop" <<DESK
[Desktop Entry]
Type=Application
Name=Голосовой ассистент
Comment=Голосовой ассистент (Flutter): Handy + GigaAM v3, Ollama и внешний API
Exec=$PROJECT_DIR/run.sh
Icon=audio-input-microphone
Terminal=false
Categories=AudioVideo;Audio;Utility;
StartupWMClass=ru.ornit.voice_assistant
DESK
chmod +x "$HOME/.local/share/applications/voice-assistant.desktop" 2>/dev/null || true

echo "==> 8/8 Глобальный правый Ctrl (COSMIC)"
SHORTCUTS_DIR="$HOME/.config/cosmic/com.system76.CosmicSettings.Shortcuts/v1"
if [ -d "$SHORTCUTS_DIR" ]; then
    python3 - "$SHORTCUTS_DIR/custom" "$PROJECT_DIR/rctrl-toggle.sh" <<'PY'
import os, shutil, sys
path, script = sys.argv[1], sys.argv[2]
text = ""
if os.path.exists(path):
    text = open(path, encoding="utf-8").read()
if "Control_R" not in text:
    if os.path.exists(path):
        shutil.copy2(path, path + ".bak")
    entry = (
        "\n    (\n        modifiers: [],\n        key: \"Control_R\",\n"
        f"    ): Spawn(\"{script}\"),\n"
    )
    body = text.rstrip()
    if body.endswith("}"):
        body = body[:-1].rstrip() + "\n" + entry + "}\n"
    else:
        body = "{\n" + entry + "}\n"
    open(path, "w", encoding="utf-8").write(body)
PY
else
    echo "    конфиг COSMIC Shortcuts не найден — пропускаю (правый Ctrl будет работать, когда окно в фокусе)"
fi

echo "Готово. Запуск: $PROJECT_DIR/run.sh  (или 'Голосовой ассистент' в меню приложений)"
