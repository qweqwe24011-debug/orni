"""39. Транскрибация аудио и встреч, разделение говорящих и протокол встречи.

Распознавание речи — локально через Handy CLI + GigaAM v3 (как в основном
ассистенте). Аудио/видео конвертируется в WAV 16 кГц моно через ffmpeg.
Разделение говорящих — приблизительное, по длинным паузам; протокол встречи
составляется локальной моделью (с экстрактивным запасным вариантом).
"""
from __future__ import annotations

import datetime as _dt
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import wave

from ._common import (
    ExtraToolError, atomic_write, clean_list, clean_text, llm_generate, now_iso,
    redact_all,
)
from system_tools import _as_float, _as_int, _resolve_path, _trim, _truthy, _which, _workspace_dir

DEFAULT_STT_MODEL = "handy-computer/gigaam-v3-e2e-rnnt-gguf/gigaam-v3-e2e-rnnt-Q8_0.gguf"


def handy_bin() -> str:
    env = os.environ.get("VOICE_ASSISTANT_HANDY")
    if env:
        return os.path.realpath(os.path.abspath(os.path.expanduser(env)))
    found = shutil.which("handy")
    if found:
        return found
    return os.path.join(os.path.expanduser("~"), ".local", "bin", "handy")


def stt_model() -> str:
    return os.environ.get("VOICE_ASSISTANT_STT_MODEL", DEFAULT_STT_MODEL)


def _transcribe_timeout() -> int:
    try:
        v = int(os.environ.get("VOICE_ASSISTANT_TRANSCRIPTION_TIMEOUT", "600"))
    except Exception:
        v = 600
    return max(5, min(v, 3600))


def _ffmpeg_bin() -> str | None:
    env = os.environ.get("VOICE_ASSISTANT_FFMPEG")
    if env:
        p = os.path.realpath(os.path.abspath(os.path.expanduser(env)))
        return p if os.path.isfile(p) and os.access(p, os.X_OK) else None
    return shutil.which("ffmpeg")


def _to_wav_16k(src: str, tmpdir: str) -> str:
    out = os.path.join(tmpdir, "audio-16k.wav")
    ff = _ffmpeg_bin()
    if not ff:
        if os.path.splitext(src)[1].lower() == ".wav":
            return src
        raise ExtraToolError("ffmpeg не найден — не могу сконвертировать аудио в WAV 16 кГц")
    cmd = [
        ff, "-v", "error", "-y", "-i", src, "-vn",
        "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", out,
    ]
    try:
        r = subprocess.run(
            cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True, errors="replace", timeout=300,
        )
    except subprocess.TimeoutExpired:
        raise ExtraToolError("ffmpeg не успел преобразовать аудио")
    except FileNotFoundError:
        raise ExtraToolError(f"ffmpeg не найден: {ff}")
    if r.returncode != 0 or not os.path.isfile(out) or os.path.getsize(out) <= 44:
        err = redact_all((r.stderr or r.stdout or "").strip())[:300]
        raise ExtraToolError(f"не удалось прочитать аудио/видео: {err or 'ошибка ffmpeg'}")
    return out


def _run_handy(wav: str, *, timeout: int | None = None) -> dict:
    hb = handy_bin()
    if not (os.path.isfile(hb) and os.access(hb, os.X_OK)):
        raise ExtraToolError(f"Handy не найден: {hb}. Запустите install.sh или укажите VOICE_ASSISTANT_HANDY")
    model = stt_model()
    cmd = [hb, "--transcribe-file", wav, "--model", model, "--json"]
    env = dict(os.environ)
    env["PATH"] = os.path.expanduser("~/.local/bin") + os.pathsep + env.get("PATH", "")
    try:
        r = subprocess.run(
            cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True, errors="replace",
            timeout=max(5, int(timeout or _transcribe_timeout())), env=env,
        )
    except subprocess.TimeoutExpired:
        raise ExtraToolError(f"распознавание не уложилось в {timeout or _transcribe_timeout()} с")
    except FileNotFoundError:
        raise ExtraToolError(f"Handy не найден: {hb}")
    out = (r.stdout or "").strip()
    if r.returncode != 0:
        lines = (r.stderr or out or "").strip().splitlines()
        tail = redact_all(lines[-1])[:300] if lines else f"код {r.returncode}"
        raise ExtraToolError(f"Handy не смог распознать аудио: {tail}")
    parsed = None
    for line in reversed(out.splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                parsed = json.loads(line)
                break
            except Exception:
                continue
    if parsed is None:
        # иногда Handy печатает просто текст
        text = out.strip()
        segments = []
    else:
        text = str(parsed.get("text") or "").strip()
        segments = parsed.get("segments") if isinstance(parsed.get("segments"), list) else []
        if not text and isinstance(parsed.get("result"), str):
            text = parsed["result"].strip()
    return {
        "text": redact_all(text),
        "segments": segments if isinstance(segments, list) else [],
        "model": model,
    }


def transcribe_file(path: str) -> dict:
    """Распознать аудио/видеофайл и вернуть {text, segments, model, path, duration_s}."""
    real = _resolve_path(path)
    if not os.path.isfile(real):
        raise ExtraToolError(f"файл не найден: {real}")
    tmp = tempfile.mkdtemp(prefix="ornit-stt-")
    try:
        wav = _to_wav_16k(real, tmp)
        res = _run_handy(wav)
        dur = 0.0
        try:
            with wave.open(wav, "rb") as wf:
                dur = round(wf.getnframes() / float(wf.getframerate() or 1), 2)
        except Exception:
            pass
        res.update({"path": real, "duration_s": dur})
        return res
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _wav_duration(src: str) -> float:
    ff = _ffmpeg_bin()
    fp = shutil.which("ffprobe")
    if ff and fp:
        try:
            r = subprocess.run(
                [fp, "-v", "error", "-show_entries", "format=duration",
                 "-of", "default=noprint_wrappers=1:nokey=1", src],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=30,
            )
            if r.returncode == 0 and r.stdout.strip():
                return max(0.0, float(r.stdout.strip()))
        except Exception:
            pass
    try:
        with wave.open(src, "rb") as wf:
            return wf.getnframes() / float(wf.getframerate() or 1)
    except Exception:
        return 0.0


def _detect_silences(wav: str, min_gap: float = 1.0, threshold: str = "-35dB") -> list[tuple[float, float]]:
    ff = _ffmpeg_bin()
    if not ff:
        return []
    cmd = [
        ff, "-v", "info", "-i", wav, "-af", f"silencedetect=noise={threshold}:d={min_gap}",
        "-f", "null", "-",
    ]
    try:
        r = subprocess.run(
            cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True, errors="replace", timeout=300,
        )
    except Exception:
        return []
    text = r.stderr or ""
    starts = [float(x) for x in re.findall(r"silence_start:\s*([0-9.]+)", text)]
    ends = [float(x) for x in re.findall(r"silence_end:\s*([0-9.]+)", text)]
    out = []
    for i, st in enumerate(starts):
        en = ends[i] if i < len(ends) else None
        if en is not None and en > st:
            out.append((st, en))
    return out


def _cut_wav(wav: str, start: float, duration: float, out: str) -> None:
    ff = _ffmpeg_bin()
    if not ff:
        raise ExtraToolError("ffmpeg не найден")
    cmd = [
        ff, "-v", "error", "-y", "-ss", f"{max(0.0, start):.3f}",
        "-t", f"{max(0.05, duration):.3f}", "-i", wav,
        "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", out,
    ]
    r = subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE, text=True, errors="replace", timeout=180)
    if r.returncode != 0 or not os.path.isfile(out):
        raise ExtraToolError("ffmpeg не смог вырезать фрагмент аудио")


def diarized_transcribe(real: str, speakers: int = 2, min_gap: float = 1.0) -> dict:
    """Приблизительное разделение говорящих по паузам (>= min_gap секунд)."""
    speakers = _as_int(speakers, 2, 1, 10)
    tmp = tempfile.mkdtemp(prefix="ornit-diar-")
    try:
        wav = _to_wav_16k(real, tmp)
        dur = _wav_duration(wav)
        if speakers <= 1 or dur <= 0:
            r = _run_handy(wav)
            label = "Участник 1"
            seg = {"start": 0.0, "end": round(dur, 2), "speaker": label, "text": r["text"]}
            return {
                "text": f"{label}: {r['text']}" if r["text"] else "",
                "segments": [seg] if r["text"] else [],
                "model": r["model"], "duration_s": round(dur, 2),
                "diarization": "одноголосый режим",
            }
        silences = _detect_silences(wav, min_gap=max(0.3, float(min_gap)))
        # Речевые куски = дополнение к паузам
        chunks: list[tuple[float, float]] = []
        pos = 0.0
        for st, en in silences:
            if st - pos >= 0.4:
                chunks.append((pos, st))
            pos = max(pos, en)
        if dur - pos >= 0.4:
            chunks.append((pos, dur))
        if not chunks:
            chunks = [(0.0, dur)]
        if len(chunks) > 60:
            chunks = chunks[:60]
        segments = []
        texts = []
        speaker_idx = 0
        for i, (st, en) in enumerate(chunks):
            part = os.path.join(tmp, f"chunk-{i}.wav")
            try:
                _cut_wav(wav, st, en - st, part)
                r = _run_handy(part)
                text = r["text"].strip()
                if not text:
                    continue
                label = f"Участник {speaker_idx + 1}"
                segments.append({
                    "start": round(st, 2), "end": round(en, 2),
                    "speaker": label, "text": text,
                })
                texts.append(f"{label}: {text}")
                speaker_idx = (speaker_idx + 1) % speakers
            except ExtraToolError:
                # пустой/битый фрагмент пропускаем
                continue
        return {
            "text": "\n".join(texts),
            "segments": segments,
            "model": stt_model(),
            "duration_s": round(dur, 2),
            "diarization": (
                f"приблизительно, по паузам >= {min_gap} с; "
                f"говорящих: {speakers}. Для точного разделения нужна модель диаризации."
            ),
        }
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


_SENT_RE = re.compile(r"[^.!?…\n]+(?:[.!?…]+|\n|$)")


def _fallback_protocol(transcript: str, title: str, participants: list[str],
                       date_str: str) -> str:
    text = re.sub(r"\s+", " ", transcript or "").strip()
    sents = [s.strip() for s in _SENT_RE.findall(text) if len(s.strip()) > 15]
    summary = sents[:5] or ([text[:500]] if text else [])
    lines = [
        f"# Протокол встречи: {title}",
        "",
        f"**Дата:** {date_str}",
        f"**Участники:** {', '.join(participants) if participants else 'не указаны'}",
        "",
        "## Краткое содержание",
    ]
    if summary:
        lines += ["- " + s for s in summary]
    else:
        lines.append("- Текст встречи пуст.")
    lines += [
        "",
        "## Обсуждённые вопросы",
        "- _Автоматический экстрактивный конспект (языковая модель недоступна)._",
        "",
        "## Решения",
        "- Не определены автоматически — уточните по расшифровке.",
        "",
        "## Поручения",
        "- Не определены автоматически.",
        "",
        "## Расшифровка (фрагмент)",
        "",
        "```",
        _trim(transcript or "", 6000),
        "```",
    ]
    return "\n".join(lines) + "\n"


def generate_protocol(transcript: str, title: str = "Встреча",
                      participants=None, date_str: str = "") -> dict:
    transcript = str(transcript or "").strip()
    if not transcript:
        raise ExtraToolError("пустая расшифровка встречи")
    participants = clean_list(participants, 30)
    date_str = clean_text(date_str, 80) or _dt.datetime.now().astimezone().strftime("%d.%m.%Y %H:%M")
    system = (
        "Ты — помощник, который составляет чёткие протоколы встреч на русском языке. "
        "Не выдумывай факты, которых нет в расшифровке. Если сведений нет — напиши «не указано»."
    )
    prompt = (
        f"Составь протокол встречи в Markdown.\n"
        f"Название: {title}\nДата: {date_str}\n"
        f"Участники (если известны): {', '.join(participants) if participants else 'не указаны'}\n\n"
        "Структура:\n"
        f"# Протокол встречи: {title}\n"
        f"**Дата:** {date_str}\n"
        f"**Участники:** ...\n\n"
        "## Краткое содержание\n"
        "## Обсуждённые вопросы (тезисы)\n"
        "## Принятые решения\n"
        "## Поручения — таблица или список: задача — ответственный — срок\n"
        "## Вопросы и риски\n\n"
        "Расшифровка:\n" + _trim(transcript, 32000)
    )
    try:
        res = llm_generate(prompt, system=system, timeout=180, temperature=0.2, max_tokens=2500)
        text = str(res.get("text") or "").strip()
        if text:
            return {
                "protocol": text,
                "generated_by": "llm",
                "model": res.get("model") or "",
                "engine": res.get("engine") or "",
            }
    except Exception:
        pass
    return {
        "protocol": _fallback_protocol(transcript, title, participants, date_str),
        "generated_by": "fallback",
        "model": "",
        "engine": "fallback",
    }


def _safe_title_slug(title: str) -> str:
    s = re.sub(r"[^A-Za-zА-Яа-яЁё0-9]+", "-", str(title or "").strip()).strip("-")
    return s[:40] or "meeting"


def _save_meeting(title: str, transcript: str, protocol: str, output_dir: str = "") -> dict:
    if output_dir:
        base_dir = _resolve_path(output_dir, default_dir=os.path.join(_workspace_dir(), "meetings"))
    else:
        base_dir = os.path.join(_workspace_dir(), "meetings")
    os.makedirs(base_dir, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    slug = _safe_title_slug(title)
    base = os.path.join(base_dir, f"meeting-{stamp}-{slug}")
    i = 1
    while os.path.exists(base + ".md") or os.path.exists(base + ".txt"):
        i += 1
        base = os.path.join(base_dir, f"meeting-{stamp}-{slug}-{i}")
    proto_path = base + ".md"
    trans_path = base + ".txt"
    atomic_write(proto_path, protocol, 0o600)
    atomic_write(trans_path, transcript, 0o600)
    return {"protocol_path": proto_path, "transcript_path": trans_path}


def tool_transcribe(args: dict | None = None) -> dict:
    args = args if isinstance(args, dict) else {}
    action = str(args.get("action") or "status").strip().lower()

    if action in ("status", "info"):
        hb = handy_bin()
        ff = _ffmpeg_bin()
        return {
            "ok": True, "action": "status",
            "handy": hb,
            "handy_available": os.path.isfile(hb) and os.access(hb, os.X_OK),
            "ffmpeg": ff or "", "ffmpeg_available": bool(ff),
            "model": stt_model(),
            "timeout_s": _transcribe_timeout(),
            "workspace": _workspace_dir(),
            "capabilities": ["transcribe", "meeting", "protocol", "diarization_by_pauses"],
        }
    if action in ("transcribe", "audio", "file", "stt"):
        raw = args.get("path") or args.get("file") or args.get("audio")
        if raw in (None, ""):
            raise ExtraToolError("укажите путь к аудио/видеофайлу (path)")
        res = transcribe_file(str(raw))
        text = res["text"]
        max_chars = _as_int(args.get("max_chars") or 30000, 30000, 200, 200000)
        truncated = len(text) > max_chars
        if truncated:
            text = text[:max_chars].rstrip() + "\n…[обрезано]"
        out = {
            "ok": True, "action": "transcribe",
            "path": res["path"], "text": text, "chars": len(res["text"]),
            "truncated": truncated, "duration_s": res.get("duration_s", 0),
            "model": res.get("model") or stt_model(),
            "segments": res.get("segments") or [],
        }
        save_to = args.get("save_to") or args.get("output")
        if save_to not in (None, ""):
            dest = _resolve_path(str(save_to), default_dir=_workspace_dir())
            atomic_write(dest, res["text"] + ("\n" if res["text"] and not res["text"].endswith("\n") else ""), 0o600)
            out["saved_to"] = dest
        return out
    if action in ("meeting", "meet", "transcribe_meeting"):
        raw = args.get("path") or args.get("file") or args.get("audio")
        if raw in (None, ""):
            raise ExtraToolError("укажите путь к записи встречи (path)")
        real = _resolve_path(str(raw))
        if not os.path.isfile(real):
            raise ExtraToolError(f"файл не найден: {real}")
        title = clean_text(args.get("title") or os.path.splitext(os.path.basename(real))[0], 120) or "Встреча"
        speakers = _as_int(args.get("speakers") or 1, 1, 1, 10)
        diarize = _truthy(args.get("diarize"), speakers > 1)
        if diarize and speakers <= 1:
            speakers = 2
        min_gap = _as_float(args.get("min_gap"), 1.0, 0.3, 10.0)
        if diarize:
            res = diarized_transcribe(real, speakers=speakers, min_gap=min_gap)
        else:
            r = transcribe_file(str(raw))
            res = {
                "text": r["text"], "segments": r.get("segments") or [],
                "model": r.get("model") or stt_model(),
                "duration_s": r.get("duration_s", 0),
                "diarization": "выключено",
            }
        transcript = res["text"]
        want_protocol = _truthy(args.get("protocol"), True)
        participants = clean_list(args.get("participants") or args.get("speakers_list"), 30)
        date_str = clean_text(args.get("date"), 80) or _dt.datetime.now().astimezone().strftime("%d.%m.%Y %H:%M")
        proto = None
        if want_protocol:
            proto = generate_protocol(transcript, title=title, participants=participants, date_str=date_str)
        out = {
            "ok": True, "action": "meeting",
            "path": real, "title": title,
            "duration_s": res.get("duration_s", 0),
            "transcript": _trim(transcript, 30000),
            "segments": res.get("segments") or [],
            "diarization": res.get("diarization") or "",
            "model": res.get("model") or stt_model(),
            "participants": participants,
        }
        if proto:
            out["protocol"] = _trim(proto["protocol"], 12000)
            out["protocol_generated_by"] = proto["generated_by"]
            out["protocol_model"] = proto["model"]
        keep_files = _truthy(args.get("save"), True)
        if keep_files:
            saved = _save_meeting(
                title, transcript,
                proto["protocol"] if proto else transcript,
                clean_text(args.get("output_dir") or args.get("folder"), 500),
            )
            out.update(saved)
            out["saved"] = True
        else:
            out["saved"] = False
        return out
    if action in ("protocol", "summary", "minutes"):
        text = args.get("text")
        if text is None and (args.get("path") or args.get("file")):
            real = _resolve_path(str(args.get("path") or args.get("file")))
            if not os.path.isfile(real):
                raise ExtraToolError(f"файл не найден: {real}")
            ext = os.path.splitext(real)[1].lower()
            if ext in (".txt", ".md", ".json") and not _truthy(args.get("audio"), False):
                try:
                    with open(real, encoding="utf-8", errors="replace") as f:
                        text = f.read()
                except Exception as e:
                    raise ExtraToolError(f"не удалось прочитать файл: {e}")
            else:
                text = transcribe_file(real)["text"]
        transcript = str(text or "").strip()
        if not transcript:
            raise ExtraToolError("укажите текст расшифровки (text) или файл (path)")
        title = clean_text(args.get("title"), 120) or "Встреча"
        participants = clean_list(args.get("participants"), 30)
        date_str = clean_text(args.get("date"), 80) or _dt.datetime.now().astimezone().strftime("%d.%m.%Y %H:%M")
        proto = generate_protocol(transcript, title=title, participants=participants, date_str=date_str)
        out = {
            "ok": True, "action": "protocol",
            "protocol": _trim(proto["protocol"], 16000),
            "generated_by": proto["generated_by"], "model": proto["model"],
            "chars": len(proto["protocol"]),
        }
        save_to = args.get("save_to") or args.get("output")
        if save_to not in (None, ""):
            dest = _resolve_path(str(save_to), default_dir=os.path.join(_workspace_dir(), "meetings"))
            atomic_write(dest, proto["protocol"] + "\n", 0o600)
            out["saved_to"] = dest
        return out
    raise ExtraToolError(
        f"неизвестное действие transcribe: {action} (status, transcribe, meeting, protocol)"
    )
