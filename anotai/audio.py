"""Independent, timestamped WASAPI microphone and loopback tracks. Python 3.11."""
from __future__ import annotations

import audioop
import queue
import threading
import time
import wave
from contextlib import ExitStack

RATE = 16000
TRACKS = {"me": "mic.wav", "them": "system.wav"}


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

    def write(self, data, end_time):
        mono = audioop.tomono(data, 2, .5, .5) if self.channels == 2 else data
        pcm, self.state = audioop.ratecv(mono, 2, 1, self.rate, RATE, self.state)
        self.level = min(1.0, audioop.rms(pcm, 2) / 6000)
        self.last_signal = time.monotonic()
        # WASAPI can omit callbacks while the output is silent. Keep both tracks on the active clock.
        expected_start = round(end_time * RATE) - len(pcm) // 2
        if expected_start - self.frames > RATE // 4:
            self.silence_to(expected_start)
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
        while True:
            event = self.events.get()
            if event is None:
                return
            if not self.error:
                try:
                    speaker, data, elapsed = event
                    self.tracks[speaker].write(data, elapsed)
                except Exception as exc:
                    self.error = f"Falha ao salvar o áudio: {exc}"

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
        return {"seconds": self.elapsed(), "paused": self.running_since is None,
                "levels": {k: t.level if self.running_since is not None and now - t.last_signal < .5 else 0
                           for k, t in self.tracks.items()},
                "warnings": self.warnings + ([self.error] if self.error else [])
                + (["O disco não acompanhou a captura. Alguns trechos ficaram em silêncio."] if self.dropped else [])}
