"""Independent, timestamped WASAPI microphone and loopback tracks. Python 3.11."""
from __future__ import annotations

import audioop
import os
import queue
import shutil
import threading
import time
import wave
from collections import deque
from contextlib import ExitStack

from .library import read_json, save_json

RATE = 16000
TRACKS = {"me": "mic.wav", "them": "system.wav"}
METER_BARS = 28
METER_PERIOD = .1


def open_track(path):
    wav = wave.open(str(path), "rb")
    if (wav.getnchannels(), wav.getsampwidth(), wav.getframerate()) != (1, 2, RATE):
        wav.close()
        raise ValueError(f"A faixa {path.name} precisa ser um WAV PCM mono de 16 kHz.")
    return wav


def recording_offset(folder, meeting):
    end = max(meeting["durationSeconds"], max((s["end"] for s in meeting["transcript"]), default=0))
    frames = round(end * RATE)
    for name in TRACKS.values():
        if (folder / name).is_file():
            with open_track(folder / name) as wav:
                frames = max(frames, wav.getnframes())
    return frames


def append_recording(folder, session, offset, seconds):
    """Stage the complete WAVs and finish any interrupted replacements on retry."""
    plan_path = session / "append.json"
    plan = read_json(plan_path)
    staged = session / "combined"
    if plan is None:
        duration = _prepare_append(folder, session, staged, offset, seconds)
        plan = {"duration": duration}
        save_json(plan_path, plan)
    for name in TRACKS.values():
        if (staged / name).is_file():
            os.replace(staged / name, folder / name)
    return plan["duration"]


def _prepare_append(folder, session, staged, offset, seconds):
    names = [name for name in TRACKS.values() if (folder / name).is_file() or (session / name).is_file()]
    length = round(seconds * RATE)
    for name in names:
        if (session / name).is_file():
            with open_track(session / name) as wav:
                length = max(length, wav.getnframes())

    def copy_part(path, dest, frames):
        if path.is_file():
            with open_track(path) as source:
                for start in range(0, source.getnframes(), RATE * 30):
                    count = min(RATE * 30, source.getnframes() - start)
                    block = source.readframes(count)
                    if len(block) != count * 2:
                        raise OSError(f"Faixa incompleta: {path.name}")
                    dest.writeframesraw(block)
                    frames -= count
        while frames > 0:
            count = min(frames, RATE * 30)
            dest.writeframesraw(bytes(count * 2))
            frames -= count

    if staged.exists():
        shutil.rmtree(staged)
    staged.mkdir()
    for name in names:
        with wave.open(str(staged / name), "wb") as wav:
            wav.setparams((1, 2, RATE, 0, "NONE", "not compressed"))
            copy_part(folder / name, wav, offset)
            copy_part(session / name, wav, length)
    return (offset + length) / RATE


class EchoReduction:
    """Cancel the portion of the microphone correlated with recent system audio."""
    def __init__(self):
        self.reference = b""
        self.start = 0

    def feed(self, position, pcm):
        if not self.reference:
            self.start = position
        end = self.start + len(self.reference) // 2
        prefix = self.reference[:max(0, position - self.start) * 2]
        if position - end > RATE:
            self.start, prefix, end = position, b"", position
        combined = prefix + bytes(max(0, position - end) * 2) + pcm
        excess = max(0, len(combined) // 2 - RATE)
        self.reference = combined[excess * 2:]
        self.start += excess

    def filter(self, position, pcm):
        frames = len(pcm) // 2
        if frames < 64 or not self.reference or audioop.rms(pcm, 2) < 90:
            return pcm
        start = max(self.start, position - int(RATE * .23))
        stop = min(self.start + len(self.reference) // 2, position + frames + int(RATE * .035))
        if stop - start < frames:
            return pcm
        samples = self.reference[(start - self.start) * 2:(stop - self.start) * 2]
        reduced_ref = audioop.ratecv(samples, 2, 1, RATE, RATE // 4, None)[0]
        reduced_mic = audioop.ratecv(pcm, 2, 1, RATE, RATE // 4, None)[0]
        if audioop.rms(reduced_ref, 2) < 75:
            return pcm
        match, _ = audioop.findfit(reduced_ref, reduced_mic)
        best, strength = pcm, .84
        for offset in range(max(0, match * 4 - 3), min(len(samples) // 2 - frames, match * 4 + 3) + 1):
            block = samples[offset * 2:(offset + frames) * 2]
            if audioop.rms(block, 2) < 75:
                continue
            coefficient = audioop.findfactor(pcm, block)
            if abs(coefficient) > 4:
                continue
            residual = audioop.add(pcm, audioop.mul(block, 2, -coefficient * .9), 2)
            ratio = audioop.rms(residual, 2) / max(1, audioop.rms(pcm, 2))
            if ratio < strength:
                best, strength = residual, ratio
        return best


def devices():
    import pyaudiowpatch as pa
    with pa.PyAudio() as audio:
        mics, loops = [], []
        for i in range(audio.get_device_count()):
            dev = audio.get_device_info_by_index(i)
            if dev["maxInputChannels"]:
                (loops if dev.get("isLoopbackDevice") else mics).append({"id": i, "name": dev["name"]})
        return {"mics": mics, "loops": loops}


class Track:
    def __init__(self, path, rate, channels, chunk_seconds, on_chunk, stack):
        self.path, self.rate, self.channels = path, rate, channels
        self.chunk = RATE * chunk_seconds
        self.on_chunk = on_chunk
        self.frames = self.sent = 0
        self.state = None
        self.level = 0.0
        self.last_signal = 0.0
        raw = stack.enter_context(path.open("x+b", buffering=0))
        self.wav = stack.enter_context(wave.open(raw, "wb"))
        self.wav.setparams((1, 2, RATE, 0, "NONE", "not compressed"))
        self.wav.writeframes(b"")

    def silence_to(self, target):
        while self.frames < target:
            count = min(target - self.frames, RATE)
            self.wav.writeframes(bytes(2 * count))
            self.frames += count
            self.emit()

    def write(self, data, end_time, process=None):
        mono = audioop.tomono(data, 2, .5, .5) if self.channels == 2 else data
        pcm, self.state = audioop.ratecv(mono, 2, 1, self.rate, RATE, self.state)
        # WASAPI can omit callbacks while the output is silent. Keep both tracks on the active clock.
        expected_start = round(end_time * RATE) - len(pcm) // 2
        if expected_start - self.frames > RATE // 4:
            self.silence_to(expected_start)
        if process:
            pcm = process(max(0, expected_start), pcm)
        self.level = min(1.0, audioop.rms(pcm, 2) / 6000)
        self.last_signal = time.monotonic()
        self.wav.writeframes(pcm)
        self.frames += len(pcm) // 2
        self.emit()

    def emit(self, final=False):
        while self.frames - self.sent >= self.chunk or (final and self.frames > self.sent):
            count = min(self.frames - self.sent, self.chunk)
            self.on_chunk(self.path, self.sent, count)
            self.sent += count


class Capture:
    def __init__(self, folder, cfg, on_chunk):
        self.folder, self.cfg, self.on_chunk = folder, cfg, on_chunk
        self.stack = ExitStack()
        self.events = queue.Queue(maxsize=600)
        self.gate = threading.Lock()
        self.tracks = {}
        self.streams = []
        self.warnings = []
        self.running_since = None
        self.recorded = 0.0
        self.worker = None
        self.dropped = False
        self.error = ""
        self.echo = EchoReduction() if cfg.get("echoCancellation") and cfg["systemAudio"] else None
        self.meter_lock = threading.Lock()
        self.meters = {source: deque(maxlen=METER_BARS) for source in TRACKS}
        self.meter_at = None

    def elapsed(self):
        with self.gate:
            return self._elapsed()

    def _elapsed(self):
        return self.recorded + (time.monotonic() - self.running_since if self.running_since is not None else 0)

    def _callback(self, speaker):
        import pyaudiowpatch as pa

        def read(data, count, timing, status):
            with self.gate:
                if self.running_since is not None and not self.error:
                    try:
                        self.events.put_nowait((speaker, data, self._elapsed()))
                    except queue.Full:
                        self.dropped = True
            return None, pa.paContinue
        return read

    def start(self):
        import pyaudiowpatch as pa
        try:
            audio = self.stack.enter_context(pa.PyAudio())
            for speaker, field in (("me", "micDevice"), ("them", "systemDevice")):
                if speaker == "them" and not self.cfg["systemAudio"]:
                    continue
                try:
                    index = self.cfg[field]
                    if index is not None:
                        dev = audio.get_device_info_by_index(index)
                    elif speaker == "me":
                        dev = audio.get_default_input_device_info()
                    else:
                        dev = audio.get_default_wasapi_loopback()
                    if bool(dev.get("isLoopbackDevice")) != (speaker == "them") or not dev["maxInputChannels"]:
                        raise ValueError("O dispositivo selecionado mudou. Escolha-o novamente.")
                    rate = int(dev["defaultSampleRate"])
                    channels = min(2, int(dev["maxInputChannels"]))
                    stream = audio.open(format=pa.paInt16, rate=rate, channels=channels, input=True,
                                        input_device_index=int(dev["index"]), frames_per_buffer=max(256, rate // 20),
                                        start=False, stream_callback=self._callback(speaker))
                    self.stack.callback(stream.close)
                    stream.start_stream()
                    self.streams.append(stream)
                except (OSError, LookupError, ValueError) as exc:
                    label = "Microfone" if speaker == "me" else "Áudio do computador"
                    self.warnings.append(f"{label} indisponível: {exc}")
                    continue
                self.tracks[speaker] = Track(self.folder / TRACKS[speaker], rate, channels, self.cfg["interval"],
                                             self.on_chunk, self.stack)
            if not self.tracks:
                raise RuntimeError("Nenhum dispositivo pôde ser aberto. " + " ".join(self.warnings))
            self.worker = threading.Thread(target=self._write, name="gravar-wav", daemon=True)
            self.worker.start()
            self.resume()
        except BaseException:
            if self.worker and self.worker.is_alive():
                self.events.put(None)
                self.worker.join()
            self.stack.close()
            raise

    def _write(self):
        waiting = deque()
        def write_mic(data, elapsed):
            self.tracks["me"].write(data, elapsed, self.echo.filter if self.echo else None)

        while True:
            event = self.events.get()
            if not self.error:
                try:
                    if event is None:
                        while waiting:
                            write_mic(*waiting.popleft())
                        return
                    speaker, data, elapsed = event
                    if self.echo and "them" in self.tracks:
                        if speaker == "me":
                            waiting.append((data, elapsed))
                        else:
                            def reference(position, pcm):
                                self.echo.feed(position, pcm)
                                return pcm
                            self.tracks["them"].write(data, elapsed, reference)
                        while waiting and elapsed - waiting[0][1] >= .12:
                            write_mic(*waiting.popleft())
                    else:
                        self.tracks[speaker].write(data, elapsed)
                except Exception as exc:
                    self.error = f"Falha ao salvar o áudio: {exc}"
            if event is None:
                return

    def pause(self):
        with self.gate:
            self.recorded = self._elapsed()
            self.running_since = None
        for stream in self.streams:
            if stream.is_active():
                stream.stop_stream()

    def resume(self):
        restarted = []
        try:
            for stream in self.streams:
                if not stream.is_active():
                    stream.start_stream()
                    restarted.append(stream)
        except OSError:
            for stream in restarted:
                stream.stop_stream()
            raise
        with self.gate:
            if self.running_since is None:
                self.running_since = time.monotonic()

    def stop(self):
        try:
            self.pause()
        finally:
            self.events.put(None)
            self.worker.join()
            try:
                for track in self.tracks.values():
                    if not self.error:
                        track.silence_to(round(self.recorded * RATE))
                        track.emit(final=True)
            finally:
                self.stack.close()
        return self.recorded

    def status(self):
        now = time.monotonic()
        levels = {k: t.level if self.running_since is not None and now - t.last_signal < .25 else 0
                  for k, t in self.tracks.items()}
        with self.meter_lock:
            if self.running_since is None:
                for meter in self.meters.values():
                    meter.clear()
                self.meter_at = None
            elif self.meter_at is None or now - self.meter_at >= METER_PERIOD - .008:
                gap = now - self.meter_at if self.meter_at is not None else 0
                missing = min(METER_BARS, max(0, int(gap / METER_PERIOD) - 1)) if gap > .25 else 0
                for source, meter in self.meters.items():
                    meter.extend([0] * missing)
                    meter.append(levels.get(source, 0))
                self.meter_at = now
            history = {source: list(meter) for source, meter in self.meters.items()}
        return {"seconds": self.elapsed(), "paused": self.running_since is None,
                "levels": levels, "meters": history, "sources": list(self.tracks),
                "warnings": self.warnings + ([self.error] if self.error else [])
                + (["O disco não acompanhou a captura. Alguns trechos ficaram em silêncio."] if self.dropped else [])}
