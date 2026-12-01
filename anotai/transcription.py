from __future__ import annotations

import audioop
import base64
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import wave
from pathlib import Path

import requests

from . import ai
from .audio import RATE, TRACKS
from .library import uid
from .settings import MODELS


def binary(override=""):
    if override.strip():
        chosen = Path(override.strip().strip('"')).expanduser()
        return str(chosen.resolve()) if chosen.is_file() and (os.name != "nt" or chosen.suffix.lower() == ".exe") else None
    bundled = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[1])) / "whisper" / "whisper-cli.exe"
    return str(bundled) if bundled.is_file() else shutil.which("whisper-cli")


def model_file(settings, model):
    if model not in MODELS:
        raise ValueError("Modelo Whisper desconhecido.")
    name = f"ggml-{model}.bin"
    user_file = settings.directory / "models" / name
    if getattr(sys, "frozen", False) and not user_file.is_file():
        bundled = Path(sys._MEIPASS) / "models" / name
        if bundled.is_file():
            return bundled
    return user_file


def download(settings, model, progress):
    if model_file(settings, model).is_file():
        return
    path = settings.directory / "models" / f"ggml-{model}.bin"
    path.parent.mkdir(parents=True, exist_ok=True)
    url = "https://huggingface.co/ggerganov/whisper.cpp/resolve/main/" + path.name
    with tempfile.NamedTemporaryFile(dir=path.parent, suffix=".part", delete=False) as part:
        temp = Path(part.name)
    try:
        digest = hashlib.sha1()
        with requests.get(url, stream=True, timeout=(15, 90)) as response, temp.open("wb") as dest:
            response.raise_for_status()
            total, received = int(response.headers.get("Content-Length", 0)), 0
            for block in response.iter_content(1024 * 1024):
                dest.write(block)
                digest.update(block)
                received += len(block)
                progress(received, total)
        if digest.hexdigest() != MODELS[model]:
            raise ValueError("O arquivo recebido não corresponde ao modelo publicado pelo whisper.cpp.")
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def local_ready(settings, cfg):
    return bool(binary(cfg.get("whisperPath", "")) and model_file(settings, cfg["model"]).is_file())


def ready(settings, cfg):
    if cfg["engine"] == "local":
        return local_ready(settings, cfg)
    return bool(settings.stt_keys(cfg["engine"])) or (cfg["fallback"] and local_ready(settings, cfg))


def chunk_seconds(cfg):
    return cfg["interval"] if cfg["engine"] == "local" else cfg["cloudInterval"]


def wav_data(pcm):
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav:
        wav.setparams((1, 2, RATE, 0, "NONE", "not compressed"))
        wav.writeframes(pcm)
    return buffer.getvalue()


def _local(settings, cfg, wav, prompt=""):
    exe, model = binary(cfg.get("whisperPath", "")), model_file(settings, cfg["model"])
    if not exe or not model.is_file():
        raise ValueError("Baixe o modelo Whisper em Configurações → Transcrição.")
    with tempfile.TemporaryDirectory(prefix="anotai-whisper-") as tmp:
        source, out = Path(tmp) / "audio.wav", Path(tmp) / "resultado"
        source.write_bytes(wav)
        language = "en" if cfg["model"].endswith(".en") else cfg["language"]
        args = ["-m", str(model.resolve()), "-f", source.name, "-l", language, "-oj", "-of", out.name]
        if prompt:
            args.extend(["--prompt", " ".join(prompt[-200:].split())])
        if sys.platform == "win32":
            # whisper.cpp expects UTF-8 model paths but Windows narrow argv uses the system code page.
            # Its line-based response file also keeps paths with spaces together.
            options = Path(tmp) / "args.txt"
            options.write_text("\n".join(args) + "\n", encoding="utf-8")
            args = ["@" + options.name]
        proc = subprocess.run([exe, *args], cwd=tmp, capture_output=True, timeout=480,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if proc.returncode:
            detail = (proc.stderr or proc.stdout).decode(errors="replace").strip()[-450:]
            raise RuntimeError(f"Whisper encerrou com código {proc.returncode}. {detail}".strip())
        data = json.loads(out.with_suffix(".json").read_text(encoding="utf-8"))
        return [(s["offsets"]["from"] / 1000, s["offsets"]["to"] / 1000, s["text"]) for s in data["transcription"]]


def _cloud(settings, cfg, wav, duration, prompt=""):
    engine = cfg["engine"]
    model = cfg["stt_" + engine + "Model"]
    url = {"groq": "https://api.groq.com/openai/v1", "openai": "https://api.openai.com/v1",
           "openrouter": "https://openrouter.ai/api/v1"}[engine] + "/audio/transcriptions"
    def request(key):
        fields = {"model": model, "response_format": "verbose_json"}
        if cfg["language"] != "auto":
            fields["language"] = cfg["language"]
        if prompt:
            fields["prompt"] = " ".join(prompt[-200:].split())
        headers = {"Authorization": "Bearer " + key}
        def send():
            if engine == "openrouter":
                return ai.post(url, headers=headers, json={**fields, "input_audio": {
                    "format": "wav", "data": base64.b64encode(wav).decode()}})
            return ai.post(url, headers=headers, data=fields, files={"file": ("audio.wav", wav, "audio/wav")})
        try:
            result = send()
        except requests.HTTPError as exc:
            if exc.response.status_code != 400:
                raise
            fields["response_format"] = "json"
            result = send()
        if result.get("segments"):
            return [(s["start"], s["end"], s["text"]) for s in result["segments"]]
        return [(0, duration, result["text"])]
    return ai.with_keys("STT " + engine, settings.stt_keys(engine), request)


def test_provider(settings):
    cfg = settings.snapshot()
    if cfg["engine"] == "local":
        if not local_ready(settings, cfg):
            raise ValueError("Configure o executável e o modelo do Whisper Local.")
        return "Whisper Local configurado."
    _cloud(settings, cfg, wav_data(bytes(RATE * 4)), 2)
    return "Serviço de transcrição respondeu."


def transcribe(settings, cfg, path, start, count, *, prompt="", fallback_notice=None):
    with wave.open(str(path), "rb") as wav:
        if (wav.getnchannels(), wav.getsampwidth(), wav.getframerate()) != (1, 2, RATE):
            raise ValueError("A faixa precisa ser um WAV PCM mono de 16 kHz.")
        wav.setpos(start)
        pcm = wav.readframes(count)
    # Measure short windows so a single quiet phrase in a long chunk survives the silence gate.
    if not any(audioop.rms(pcm[i:i + 1600], 2) > 75 for i in range(0, len(pcm), 1600)):
        return []
    data, duration = wav_data(pcm), len(pcm) / (RATE * 2)
    if cfg["engine"] == "local":
        segments = _local(settings, cfg, data, prompt)
    else:
        try:
            segments = _cloud(settings, cfg, data, duration, prompt)
        except (requests.RequestException, ValueError, RuntimeError, KeyError) as exc:
            if not cfg["fallback"] or not local_ready(settings, cfg):
                raise
            if fallback_notice:
                fallback_notice(f"{cfg['engine']} indisponível. Usando Whisper Local como reserva. {exc}")
            segments = _local(settings, cfg, data, prompt)
    speaker = "me" if path.name == TRACKS["me"] else "them"
    result = []
    for begin, end, text in segments:
        text = text.strip()
        if not text or re.fullmatch(r"\[.*?\]|\(.*?\)|[♪♫.\s]+", text):
            continue
        begin = max(0, min(float(begin), duration))
        end = max(begin, min(float(end), duration))
        result.append({"id": uid(), "speaker": speaker, "start": start / RATE + begin,
                       "end": start / RATE + end, "text": text})
    return result


def retranscribe(settings, lib, key, cfg):
    files = [lib.folder(key) / name for name in TRACKS.values() if (lib.folder(key) / name).is_file()]
    if not files:
        raise ValueError("Esta reunião não tem áudio salvo.")
    if not ready(settings, cfg):
        raise ValueError("Configure o transcritor em Configurações.")
    segments = []
    for path in files:
        with wave.open(str(path), "rb") as wav:
            frames = wav.getnframes()
        chunk = chunk_seconds(cfg) * RATE
        prompt = ""
        for start in range(0, frames, chunk):
            rows = transcribe(settings, cfg, path, start, min(chunk, frames - start), prompt=prompt)
            if rows:
                prompt = rows[-1]["text"]
                segments.extend(rows)
    # The previous transcript survives a failed request or an interrupted retranscription.
    return lib.edit(key, lambda m: m.update(transcript=sorted(segments, key=lambda s: s["start"])))
