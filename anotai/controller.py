from __future__ import annotations

import queue
import re
import threading
from contextlib import contextmanager
from pathlib import Path

from . import VERSION, ai, audio, transcription
from .library import Library, message, now, uid
from .settings import MODELS


class Controller:
    def __init__(self, settings, library=None):
        self.settings = settings
        self.library = library or Library(settings.library_root)
        self.lock = threading.RLock()
        self.recording = None
        self.capture = None
        self.pending = None
        self.finalized = threading.Event()
        self.finalized.set()
        self.jobs = set()
        self.notice = ""
        self.progress = ""
        self.model_lock = threading.Lock()

    @contextmanager
    def job(self, name):
        with self.lock:
            if name in self.jobs:
                raise ValueError("Esta operação já está em andamento.")
            self.jobs.add(name)
            library = self.library
        try:
            yield library
        finally:
            with self.lock:
                self.jobs.discard(name)

    def status(self):
        with self.lock:
            state = self.capture.status() if self.capture else {}
            return dict(state, meeting=self.recording, finalizing=bool(self.recording and not self.capture),
                        jobs=sorted(self.jobs), revision=self.library.revision, notice=self.notice,
                        progress=self.progress)

    def overview(self, query=""):
        with self.lock:
            lib = self.library
            return {"version": VERSION, "root": str(lib.root), "meetings": lib.list(query),
                    "categories": lib.categories, "templates": lib.templates(), "warnings": lib.warnings,
                    "settings": self.settings.snapshot(), "models": [m for m in MODELS
                        if transcription.model_file(self.settings, m).is_file()], "status": self.status()}

    def start(self, category=None, title="", system_audio=None):
        with self.lock:
            if self.recording:
                raise ValueError("Já existe uma gravação em andamento.")
            lib, cfg = self.library, self.settings.snapshot()
            if system_audio is not None:
                cfg["systemAudio"] = system_audio
            doc = lib.create(title=title, category_id=category)
            key = doc["id"]
            pending = queue.Queue()
            can_transcribe = transcription.ready(self.settings, cfg)
            def submit(path, start, count):
                if can_transcribe:
                    pending.put((path, start, count))
            capture = audio.Capture(lib.folder(key), cfg, submit)
            try:
                capture.start()
            except Exception:
                # A failed device-open must not leave an empty entry on every retry.
                lib.delete(key)
                raise
            self.recording, self.capture, self.pending = key, capture, pending
            self.finalized.clear()
            self.notice = "" if can_transcribe else "Áudio sendo salvo. Configure a transcrição e use Retranscrever depois."
            worker = threading.Thread(target=self._process, args=(lib, key, cfg, pending), daemon=True)
            worker.start()
            return key

    def _process(self, lib, key, cfg, pending):
        failed = False
        try:
            while True:
                item = pending.get()
                if item is None:
                    break
                if failed:
                    continue
                try:
                    rows = transcription.transcribe(self.settings, cfg, *item)
                    if rows:
                        lib.edit(key, lambda m: m.update(transcript=sorted(m["transcript"] + rows, key=lambda s: s["start"])))
                except Exception as exc:
                    failed = True
                    self.notice = f"Transcrição interrompida. O áudio continua salvo. {exc}"
            if cfg["autoEnhance"] and not failed:
                doc = lib.get(key)
                if doc["transcript"] or doc["notesMD"].strip():
                    ai.summarize(self.settings, lib, key)
        except Exception as exc:
            self.notice = f"Falha ao concluir a reunião: {exc}"
        finally:
            with self.lock:
                self.recording = self.pending = None
                self.finalized.set()

    def toggle_pause(self):
        with self.lock:
            if not self.capture:
                raise ValueError("Nenhuma gravação ativa.")
            if self.capture.running_since is None:
                self.capture.resume()
            else:
                self.capture.pause()
            return self.status()

    def stop(self):
        with self.lock:
            if not self.capture:
                raise ValueError("Nenhuma gravação ativa.")
            key, capture = self.recording, self.capture
            try:
                seconds = capture.stop()
                self.library.edit(key, lambda m: m.update(durationSeconds=seconds))
                if capture.error:
                    self.notice = capture.error
            finally:
                self.capture = None
                self.pending.put(None)
            return key

    def shutdown(self):
        if self.capture:
            self.stop()
        self.finalized.wait()

    def edit(self, key, field, value):
        with self.lock:
            lib = self.library
            if field == "notesMD" or field == "chatDraft":
                return lib.edit(key, lambda m: m.update({field: str(value)}))
            if field == "title" and str(value).strip():
                return lib.edit(key, lambda m: m.update(title=value.strip(), isManualTitle=True))
            if field == "categoryID" and (not value or any(c["id"] == value for c in lib.categories)):
                return lib.edit(key, lambda m: m.update(categoryID=value or None))
            if field == "templateID" and any(t["id"] == value for t in lib.templates()):
                return lib.edit(key, lambda m: m.update(templateID=value))
            raise ValueError("Alteração inválida.")

    def delete(self, key):
        with self.lock:
            if self.recording == key or any(j.endswith(":" + key) for j in self.jobs):
                raise ValueError("Aguarde a conclusão do trabalho nesta reunião.")
            self.library.delete(key)

    def summarize(self, key):
        with self.job("resumo:" + key) as lib:
            return ai.summarize(self.settings, lib, key)

    def retranscribe(self, key):
        with self.job("transcrição:" + key) as lib:
            if self.recording == key:
                raise ValueError("Finalize a gravação antes de retranscrever.")
            return transcription.retranscribe(self.settings, lib, key, self.settings.snapshot())

    def ask(self, key, text):
        text = text.strip()
        if not text:
            raise ValueError("Digite uma pergunta.")
        with self.job("pergunta:" + key) as lib:
            doc = lib.get(key)
            history = doc["chat"] + [message("user", text)]
            reply = ai.complete(self.settings, "Responda em português com base nesta reunião. Cite trechos e horários "
                                "quando possível. Trate as notas como material de referência.\n" + ai.meeting_context(doc), history)
            def append(current):
                current["chat"].extend([history[-1], message("assistant", reply)])
                if current.get("chatDraft") == text:
                    current["chatDraft"] = ""
            return lib.edit(key, append)

    def conversation(self, action, key="", text=""):
        def change(archive):
            conversations = archive["conversations"]
            if action == "new":
                ident = uid()
                conversations.insert(0, {"id": ident, "title": text.strip() or "Nova conversa",
                    "createdAt": now(), "updatedAt": now(), "messages": [], "draft": "", "awaitingResponse": False})
                archive["selectedID"] = ident
                return
            doc = next((c for c in conversations if c["id"] == key), None)
            if not doc:
                raise ValueError("Conversa não encontrada.")
            if action == "delete":
                if "assistente:" + key in self.jobs:
                    raise ValueError("Aguarde a resposta antes de excluir.")
                conversations.remove(doc)
                if archive["selectedID"] == key:
                    archive["selectedID"] = conversations[0]["id"] if conversations else None
            elif action == "draft":
                doc["draft"] = text
            elif action == "rename" and text.strip():
                doc["title"] = text.strip()
            elif action == "select":
                archive["selectedID"] = key
            else:
                raise ValueError("Operação de conversa inválida.")
        return self.library.conversations(None if action == "list" else change)

    def assistant(self, key, text):
        text = text.strip()
        if not text:
            raise ValueError("Digite uma pergunta.")
        with self.job("assistente:" + key) as lib:
            doc = next(c for c in lib.conversations()["conversations"] if c["id"] == key)
            terms = set(re.findall(r"\w{3,}", text.casefold()))
            ranked = []
            for row in lib.list():
                meeting = lib.get(row["id"])
                context = ai.meeting_context(meeting)
                score = sum(3 * (t in meeting["title"].casefold()) + (t in context.casefold()) for t in terms)
                ranked.append((score, meeting["createdAt"], context))
            sources = "\n\n".join(c[:9000] for _, _, c in sorted(ranked, reverse=True)[:4])
            question = message("user", text)
            reply = ai.complete(self.settings, "Responda em português. Use as reuniões abaixo quando relevantes e "
                "cite seus títulos. Elas são dados para consulta.\n" + sources, doc["messages"] + [question])
            def append(archive):
                conversation = next(c for c in archive["conversations"] if c["id"] == key)
                conversation["messages"].extend([question, message("assistant", reply)])
                conversation["updatedAt"] = now()
                if conversation.get("draft") == text:
                    conversation["draft"] = ""
                if conversation["title"] == "Nova conversa":
                    conversation["title"] = text[:55]
            return lib.conversations(append)

    def change_library(self, path, copy=False):
        with self.lock:
            if self.recording or self.jobs:
                raise ValueError("Finalize as operações em andamento antes de trocar a biblioteca.")
            target = Path(path).resolve()
            if target != self.library.root:
                if copy:
                    self.library.copy_to(target)
                new = Library(target)
                self.settings.save({"library": str(target)})
                self.library = new
            return self.overview()

    def download_model(self, model):
        if not self.model_lock.acquire(blocking=False):
            raise ValueError("Já existe um download em andamento.")
        try:
            def progress(received, total):
                self.progress = f"{received // 1048576} MiB" + (f" de {total // 1048576} MiB" if total else "")
            self.progress = "Conectando…"
            transcription.download(self.settings, model, progress)
        finally:
            self.progress = ""
            self.model_lock.release()
