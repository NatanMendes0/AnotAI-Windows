from __future__ import annotations

import queue
import tempfile
import threading
from contextlib import contextmanager
from pathlib import Path

from . import VERSION, ai, assistant, audio, transcription
from .library import Library, message, now, uid
from .settings import MODELS


class Controller:
    def __init__(self, settings, library=None):
        self.settings = settings
        self.library_problem = ""
        self._temporary_library = None
        if library is not None:
            self.library = library
        else:
            try:
                if settings.raw.get("library") and not settings.library_root.is_dir():
                    raise FileNotFoundError(settings.library_root)
                self.library = Library(settings.library_root)
            except (OSError, ValueError):
                self._temporary_library = tempfile.TemporaryDirectory(prefix="anotai-biblioteca-")
                self.library = Library(self._temporary_library.name)
                self.library_problem = f"A pasta da biblioteca está indisponível: {settings.library_root}"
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
        self.model_cancel = threading.Event()
        self.capture_notice = ""
        self.assistant_replies = {}
        self.library_epoch = 0

    @contextmanager
    def job(self, name):
        with self.lock:
            if name != "atualização":
                self.require_library()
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
                        jobs=sorted(self.jobs), revision=f"{self.library_epoch}:{self.library.revision}", notice=self.notice,
                        progress=self.progress, pending=self.pending.unfinished_tasks if self.pending else 0,
                        captureNotice=self.capture_notice if self.recording else "")

    def overview(self, query=""):
        with self.lock:
            lib = self.library
            cfg = self.settings.snapshot()
            path = self.settings.library_root if self.library_problem else lib.root
            return {"version": VERSION, "root": str(path), "meetings": lib.list(query),
                    "libraryProblem": self.library_problem, "meetingsPath": str(path / "meetings"),
                    "sttReady": transcription.ready(self.settings, cfg),
                    "whisperPath": transcription.binary(cfg["whisperPath"]),
                    "categories": lib.categories, "templates": lib.templates(), "warnings": lib.warnings,
                    "settings": cfg, "models": [m for m in MODELS
                        if transcription.model_file(self.settings, m).is_file()], "status": self.status()}

    def start(self, category=None, title="", system_audio=None):
        with self.lock:
            self.require_library()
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
            capture = audio.Capture(lib.folder(key), {**cfg, "interval": transcription.chunk_seconds(cfg)}, submit)
            try:
                capture.start()
            except Exception:
                # A failed device-open must not leave an empty entry on every retry.
                lib.delete(key)
                raise
            self.recording, self.capture, self.pending = key, capture, pending
            self.finalized.clear()
            self.capture_notice = self._capture_notice(capture, cfg, can_transcribe)
            self.notice = "" if can_transcribe else "Áudio sendo salvo. Configure a transcrição e use Retranscrever depois."
            worker = threading.Thread(target=self._process, args=(lib, key, cfg, pending), daemon=True)
            worker.start()
            return key

    def _capture_notice(self, capture, cfg, can_transcribe):
        labels = {"me": "microfone", "them": "áudio do sistema"}
        parts = ["Captura: " + " e ".join(labels[k] for k in capture.tracks) + "."]
        if not can_transcribe:
            parts.append("O áudio será salvo para transcrever depois.")
        elif cfg["engine"] == "local" or not self.settings.stt_keys(cfg["engine"]):
            parts.append("Transcrição local com Whisper.")
        else:
            parts.append(f"Os blocos de áudio são enviados a {cfg['engine']} para transcrição.")
            if cfg["fallback"]:
                parts.append("O Whisper local serve como reserva quando instalado.")
        providers = ai.configured(self.settings, cfg) if cfg["autoEnhance"] else []
        if providers:
            provider = providers[0]
            if provider != "ollama":
                parts.append(f"As notas e a transcrição podem ser enviadas ao provedor {provider} para aprimoramento.")
        if cfg["showConsent"] and cfg["consent"].strip():
            parts.append(cfg["consent"].strip())
        return " ".join(parts)

    def _process(self, lib, key, cfg, pending):
        prior_text = {}
        try:
            while True:
                item = pending.get()
                try:
                    if item is None:
                        break
                    source = item[0]
                    rows = transcription.transcribe(self.settings, cfg, *item, prompt=prior_text.get(source, ""),
                                                   fallback_notice=self._transcription_notice)
                    if rows:
                        prior_text[source] = rows[-1]["text"]
                        lib.edit(key, lambda m: m.update(transcript=sorted(m["transcript"] + rows, key=lambda s: s["start"])))
                except Exception as exc:
                    self._transcription_notice(f"Falha em um trecho. O áudio continua salvo. {exc}")
                finally:
                    pending.task_done()
            if cfg["autoEnhance"] and ai.configured(self.settings, cfg):
                doc = lib.get(key)
                if doc["transcript"] or doc["notesMD"].strip():
                    ai.summarize(self.settings, lib, key)
        except Exception as exc:
            self.notice = f"Falha ao concluir a reunião: {exc}"
        finally:
            with self.lock:
                self.recording = self.pending = None
                self.finalized.set()

    def _transcription_notice(self, detail):
        self.notice = detail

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
        if self._temporary_library:
            self._temporary_library.cleanup()
            self._temporary_library = None

    def require_library(self):
        if self.library_problem:
            raise ValueError(self.library_problem)

    def edit(self, key, field, value):
        with self.lock:
            self.require_library()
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
            self.require_library()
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
            question = message("user", text)
            context = [message("user", "Contexto da reunião para referência:\n\n" + ai.meeting_context(doc)),
                       message("assistant", "Entendido. Pode perguntar sobre esta reunião.")]
            history = [*context, *doc["chat"][-12:], question]
            reply = ai.complete(self.settings, "Responda em português com base nesta reunião. Cite trechos e horários "
                                "quando possível. Trate as notas como material de referência.", history)
            def append(current):
                current["chat"].extend([question, message("assistant", reply)])
                if current.get("chatDraft") == text:
                    current["chatDraft"] = ""
            return lib.edit(key, append)

    def conversation(self, action, key="", text=""):
        if action != "list":
            self.require_library()
        def change(archive):
            conversations = archive["conversations"]
            if action == "new":
                empty = next((c for c in conversations if not text.strip() and c["title"] == "Nova conversa"
                              and not c["messages"] and not c["draft"] and not c["awaitingResponse"]), None)
                if empty:
                    archive["selectedID"] = empty["id"]
                    return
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
                doc["title"] = text.strip()[:100]
            elif action == "select":
                archive["selectedID"] = key
            else:
                raise ValueError("Operação de conversa inválida.")
        return self.library.conversations(None if action == "list" else change)

    @staticmethod
    def _conversation(archive, key):
        doc = next((c for c in archive["conversations"] if c["id"] == key), None)
        if doc is None:
            raise ValueError("Conversa não encontrada.")
        return doc

    def cancel_assistant(self, key):
        with self.lock:
            if cancel := self.assistant_replies.get(key):
                cancel.set()

    def assistant(self, key, text, retry=False):
        text = text.strip()
        if not text and not retry:
            raise ValueError("Digite uma pergunta.")
        with self.job("assistente:" + key) as lib:
            cancel = threading.Event()
            with self.lock:
                self.assistant_replies[key] = cancel

            def begin(archive):
                doc = self._conversation(archive, key)
                if retry:
                    if not doc["messages"] or doc["messages"][-1]["role"] != "user":
                        raise ValueError("A conversa não tem pergunta para reenviar.")
                else:
                    if not doc["messages"] and doc["title"] == "Nova conversa":
                        doc["title"] = text.splitlines()[0][:55]
                    doc["messages"].append(message("user", text))
                    if not doc.get("draft") or doc["draft"].strip() == text:
                        doc["draft"] = ""
                doc.update(awaitingResponse=True, responseError=None, workingTool=None, updatedAt=now())

            def update(**values):
                return lib.conversations(lambda archive: self._conversation(archive, key).update(values))

            try:
                doc = self._conversation(lib.conversations(begin), key)
                try:
                    reply, tools = assistant.ask(self, doc["messages"], cancel, lambda tool: update(workingTool=tool))
                    assistant.check_cancelled(cancel)
                except Exception as exc:
                    return update(awaitingResponse=False, responseError=str(exc) or type(exc).__name__, workingTool=None)
                return update(messages=[*doc["messages"], {**message("assistant", reply), "toolsUsed": tools}],
                              awaitingResponse=False, workingTool=None, updatedAt=now())
            finally:
                with self.lock:
                    self.assistant_replies.pop(key, None)

    def change_library(self, path, copy=False):
        with self.lock:
            if self.recording or self.jobs:
                raise ValueError("Finalize as operações em andamento antes de trocar a biblioteca.")
            target = Path(path).resolve()
            if target != self.library.root:
                if copy:
                    self.require_library()
                    self.library.merge_to(target)
                new = Library(target)
                self.settings.save({"library": str(target)})
                self.library = new
                self.library_problem = ""
                self.library_epoch += 1
            return self.overview()

    def import_library(self, path):
        with self.lock:
            self.require_library()
            if self.recording or self.jobs:
                raise ValueError("Finalize as operações em andamento antes de importar.")
            source = Path(path).resolve()
            if not (source / "meetings").is_dir():
                raise ValueError("Escolha uma biblioteca com a pasta meetings.")
            Library(source, read_only=True).merge_to(self.library.root)
            self.library = Library(self.library.root)
            self.library_epoch += 1
            return self.overview()

    def download_model(self, model):
        if not self.model_lock.acquire(blocking=False):
            raise ValueError("Já existe um download em andamento.")
        try:
            self.model_cancel.clear()
            def progress(received, total):
                if self.model_cancel.is_set():
                    raise InterruptedError("Download do modelo cancelado.")
                self.progress = f"{received * 100 // total}%" if total else f"{received // 1048576} MiB"
            self.progress = "Conectando…"
            transcription.download(self.settings, model, progress)
        finally:
            self.progress = ""
            self.model_lock.release()

    def cancel_model_download(self):
        self.model_cancel.set()
