"""AnotAI's portable macOS/Windows library. The on-disk folder owns its identity."""
from __future__ import annotations

import json
from filecmp import cmp, dircmp
import os
import shutil
import tempfile
import threading
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4


def uid():
    return str(uuid4()).upper()


def now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def read_json(path, default=None):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return deepcopy(default)


def atomic_write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".anotai-", delete=False) as temp:
        temp_path = Path(temp.name)
    try:
        temp_path.write_bytes(data)
        os.replace(temp_path, path)
    finally:
        temp_path.unlink(missing_ok=True)


def save_json(path, value):
    atomic_write(path, (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode())


def clock(seconds):
    minutes, seconds = divmod(int(max(0, seconds) + .5), 60)
    return f"{minutes // 60}:{minutes % 60:02}:{seconds:02}" if minutes >= 60 else f"{minutes}:{seconds:02}"


def transcript_text(meeting):
    return "\n\n".join(
        f"**[{clock(s['start'])}] {'Eu' if s['speaker'] == 'me' else 'Outros'}:** {s['text']}"
        for s in meeting.get("transcript", [])
    )


def grouped_transcript(transcript, gap=6, span=45):
    groups = []
    for item in sorted(transcript, key=lambda s: s["start"]):
        text = item["text"].strip()
        if not text:
            continue
        previous = groups[-1] if groups else None
        if (previous and previous["speaker"] == item["speaker"] and item["start"] - previous["end"] <= gap
                and item["end"] - previous["start"] <= span):
            previous["text"] += " " + text
            previous["end"] = max(previous["end"], item["end"])
        else:
            groups.append({**item, "text": text})
    return groups


def meeting_details(meeting):
    date = datetime.fromisoformat(meeting["createdAt"].replace("Z", "+00:00")).astimezone()
    minutes = int(meeting["durationSeconds"] / 60)
    return date, f"{minutes} min" if minutes else "< 1 min"


def obsidian_markdown(meeting, include_transcript=False):
    date, duration = meeting_details(meeting)
    lines = ["---", "tipo: reuniao", f"data: {date:%Y-%m-%d}", f'duracao: "{duration}"',
             "tags: [reuniao]", "---", "", f"# 📋 {meeting['title']}",
             f"> 📅 **Data:** {date:%d/%m/%Y %H:%M} · ⏱️ **Duração:** {duration}", "---", ""]
    if summary := (meeting.get("enhancedMD") or "").strip():
        lines += ["## 📌 Resumo & Pontos Chave", summary, ""]
    if notes := meeting["notesMD"].strip():
        lines += ["## ✍️ Anotações Rápidas", notes, ""]
    if include_transcript and meeting["transcript"]:
        lines.append("## 💬 Transcrição Completa")
        for segment in grouped_transcript(meeting["transcript"]):
            speaker = "Eu" if segment["speaker"] == "me" else "Outros"
            lines.append(f"[{clock(segment['start'])}] **{speaker}:** {segment['text']}")
    return "\n".join(lines)


def message(role, text):
    return {"id": uid(), "role": role, "text": text, "date": now(), "toolsUsed": []}


class Library:
    def __init__(self, root, *, read_only=False):
        self.root = Path(root).resolve()
        self.meetings = self.root / "meetings"
        if read_only:
            if not self.meetings.is_dir():
                raise ValueError("A pasta escolhida não contém uma biblioteca.")
        else:
            if self.root.is_dir() and not self.meetings.exists() and any(self.root.iterdir()):
                raise ValueError("A pasta escolhida contém outros arquivos. Selecione uma pasta vazia ou uma biblioteca.")
            self.meetings.mkdir(parents=True, exist_ok=True)
            marker = self.root / ".anotai-library"
            if not marker.exists():
                atomic_write(marker, b"")
        self.lock = threading.RLock()
        self.folders = {}
        self.warnings = []
        self.revision = 0
        self.categories = read_json(self.root / "categories.json", [])
        self.custom_templates = read_json(self.root / "templates.json", [])
        self.builtins = read_json(Path(__file__).with_name("templates.json"))
        self.archive = read_json(self.root / "assistant-conversations.json",
                                 {"version": 1, "selectedID": None, "conversations": []})
        if self.archive.get("version") != 1:
            raise ValueError("Versão desconhecida do histórico de conversas.")
        for conversation in self.archive["conversations"]:
            if conversation.get("awaitingResponse"):
                conversation.update(awaitingResponse=False, workingTool=None,
                                    responseError="A resposta foi interrompida ao fechar o app. Você pode tentar novamente.")
        for folder in sorted(self.meetings.iterdir()):
            if not folder.is_dir() or folder.resolve().parent != self.meetings:
                continue
            try:
                doc = read_json(folder / "meeting.json")
                if doc is None:
                    continue
                if not isinstance(doc, dict) or not all(isinstance(doc.get(k), str) and doc[k]
                                                        for k in ("id", "title", "createdAt")):
                    raise ValueError("metadados obrigatórios ausentes")
                key = doc["id"].lower()
                if key in self.folders:
                    raise ValueError("ID duplicado")
                self.folders[key] = folder
            except (KeyError, ValueError, TypeError, OSError) as exc:
                self.warnings.append(f"{folder.name}: {exc}")

    def folder(self, meeting_id):
        try:
            return self.folders[meeting_id.lower()]
        except (KeyError, AttributeError):
            raise ValueError("Reunião não encontrada.") from None

    def get(self, meeting_id):
        with self.lock:
            folder = self.folder(meeting_id)
            doc = read_json(folder / "meeting.json")
            if not doc:
                raise ValueError("O arquivo da reunião não está disponível.")
            doc["folderName"] = folder.name
            for key, value in (("notesMD", ""), ("templateID", "auto"), ("enhancedMD", ""),
                               ("chat", []), ("transcript", []), ("durationSeconds", 0)):
                doc.setdefault(key, value)
            return doc

    def list(self, query=""):
        with self.lock:
            rows = []
            for key in self.folders:
                doc = self.get(key)
                if query and query.casefold() not in "\n".join((
                    doc["title"], doc["notesMD"], doc.get("enhancedMD") or "", transcript_text(doc)
                )).casefold():
                    continue
                rows.append({k: doc.get(k) for k in ("id", "title", "createdAt", "durationSeconds", "categoryID")}
                            | {"hasSummary": bool(doc.get("enhancedMD"))})
            return sorted(rows, key=lambda d: d["createdAt"], reverse=True)

    def create(self, title="", category_id=None):
        with self.lock:
            if category_id and not any(c["id"] == category_id for c in self.categories):
                raise ValueError("Categoria não encontrada.")
            key, local = uid(), datetime.now()
            folder = self.meetings / f"{local:%Y-%m-%d-%H%M%S}-{key[:8]}"
            doc = {"id": key, "createdAt": now(), "title": title.strip() or f"Reunião · {local:%H:%M}",
                   "folderName": folder.name, "categoryID": category_id, "durationSeconds": 0,
                   "isManualTitle": bool(title.strip()), "templateID": "auto", "notesMD": "",
                   "transcript": [], "chat": [], "enhancedMD": ""}
            folder.mkdir()
            self._persist(folder, doc)
            self.folders[key.lower()] = folder
            return doc

    def seed_welcome(self):
        with self.lock:
            marker = self.root / ".welcomed"
            if marker.exists() or self.folders:
                return None
            meeting = self.create("Boas-vindas ao anotAI 🎙️")
            notes = ("- Faça anotações rápidas enquanto conversa.\n"
                     "- O microfone aparece como **Eu** e o áudio do computador como **Outros**.\n"
                     "- O Whisper pode transcrever localmente no Windows.\n"
                     "- Configure um provedor de IA para aprimorar as notas e conversar com suas reuniões.")
            speech = [
                ("them", 2, 8, "Você faz anotações rápidas enquanto conversa e o aplicativo registra as duas fontes."),
                ("me", 9, 14, "Meu microfone aparece como Eu e o áudio do sistema como Outros."),
                ("them", 15, 24, "Você pode usar Whisper local ou escolher um provedor de transcrição na nuvem."),
                ("me", 25, 33, "Depois, posso transformar as anotações e a transcrição em um resumo."),
                ("them", 34, 41, "O resumo reúne os assuntos discutidos, as decisões e os próximos passos."),
            ]
            transcript = [{"id": uid(), "speaker": speaker, "start": start, "end": end, "text": text}
                          for speaker, start, end, text in speech]
            summary = ("# Boas-vindas ao anotAI\n\n"
                       "## Resumo\nGrave uma reunião, escreva notas e acompanhe a transcrição sem adicionar um bot à chamada.\n\n"
                       "## Como uma reunião funciona\n"
                       "- Inicie uma reunião pela barra lateral.\n"
                       "- Escreva em **Notas** durante a conversa.\n"
                       "- Consulte as fontes e os horários em **Transcrição**.\n\n"
                       "## Depois da chamada\n"
                       "- Use **Aprimorar com IA** para gerar um resumo.\n"
                       "- Use **Perguntar à IA** para consultar a reunião, ou copie o **Prompt para Resumo por IA**.\n")
            self.edit(meeting["id"], lambda doc: doc.update(
                notesMD=notes, transcript=transcript, durationSeconds=94, enhancedMD=summary))
            atomic_write(marker, b"")
            return meeting["id"]

    def _persist(self, folder, doc):
        save_json(folder / "meeting.json", doc)
        for name, content in (("notes.md", doc["notesMD"]), ("enhanced.md", doc.get("enhancedMD") or ""),
                              ("transcript.md", transcript_text(doc))):
            path = folder / name
            data = content.encode()
            if not path.exists() or path.read_bytes() != data:
                atomic_write(path, data)
        self.revision += 1

    def edit(self, key, change):
        """Apply a patch to the latest revision, including while a transcriber is running."""
        with self.lock:
            doc = self.get(key)
            change(doc)
            self._persist(self.folder(key), doc)
            return doc

    def delete(self, key):
        with self.lock:
            trash = self.root / "Lixeira"
            trash.mkdir(exist_ok=True)
            folder = self.folder(key)
            folder.rename(trash / f"{folder.name}-{uid()[:8]}")
            del self.folders[key.lower()]
            self.revision += 1

    def templates(self):
        return self.builtins + self.custom_templates

    def template(self, key):
        return next((t for t in self.templates() if t["id"] == key), self.builtins[0])

    def category(self, name, key=None):
        with self.lock:
            name = name.strip()
            items = deepcopy(self.categories)
            if any(c["id"] != key and c["name"].casefold() == name.casefold() for c in items):
                raise ValueError("Já existe uma categoria com esse nome.")
            if key:
                if not any(c["id"] == key for c in items):
                    raise ValueError("Categoria não encontrada.")
                items = [c for c in items if c["id"] != key]
            if name:
                key = key or uid()
                items.append({"id": key, "name": name})
            elif key:
                for row in self.list():
                    if row["categoryID"] == key:
                        self.edit(row["id"], lambda m: m.update(categoryID=None))
            else:
                raise ValueError("Informe um nome.")
            items.sort(key=lambda c: c["name"].casefold())
            save_json(self.root / "categories.json", items)
            self.categories = items
            self.revision += 1
            return key

    def save_template(self, name, headings, key=None, description=""):
        with self.lock:
            if key and not any(t["id"] == key for t in self.custom_templates):
                raise ValueError("Modelo personalizado não encontrado.")
            items = [t for t in self.custom_templates if t["id"] != key]
            name = name.strip()
            if name:
                sections = []
                for line in headings.splitlines():
                    title, _, hint = line.partition("|")
                    if title.strip():
                        sections.append({"id": uid(), "title": title.strip(), "hint": hint.strip()})
                if not sections:
                    raise ValueError("Informe pelo menos uma seção.")
                items.append({"id": key or uid(), "name": name, "description": description.strip(), "promptHint": "",
                              "sections": sections, "isBuiltin": False})
            save_json(self.root / "templates.json", items)
            self.custom_templates = items
            self.revision += 1

    def conversations(self, change=None):
        with self.lock:
            data = deepcopy(self.archive)
            if change:
                change(data)
                save_json(self.root / "assistant-conversations.json", data)
                self.archive = data
                self.revision += 1
            return data

    def copy_to(self, target):
        """Copy to an empty destination. Never merge unrelated libraries or remove the original."""
        target = Path(target).resolve()
        if target == self.root or self.root in target.parents or target in self.root.parents:
            raise ValueError("Escolha uma pasta separada da biblioteca atual.")
        target.mkdir(parents=True, exist_ok=True)
        if any(target.iterdir()):
            raise ValueError("Para copiar, escolha uma pasta vazia. Use Abrir para uma biblioteca existente.")
        with self.lock, tempfile.TemporaryDirectory(prefix=".anotai-copia-", dir=target) as tmp:
            staging = Path(tmp)
            for item in self.root.iterdir():
                if item.is_dir():
                    shutil.copytree(item, staging / item.name)
                elif item.is_file():
                    shutil.copy2(item, staging / item.name)
            if any(item != staging for item in target.iterdir()):
                raise ValueError("O destino recebeu arquivos durante a cópia. Escolha uma pasta vazia.")
            moved = []
            try:
                for item in staging.iterdir():
                    item.rename(target / item.name)
                    moved.append(target / item.name)
            except OSError:
                for item in reversed(moved):
                    item.rename(staging / item.name)
                raise

    def merge_to(self, target):
        """Publish merged history after staging, preserving both versions of conflicts."""
        target = Path(target).resolve()
        if target == self.root:
            return
        if self.root in target.parents or target in self.root.parents:
            raise ValueError("Escolha uma pasta separada da biblioteca atual.")
        if not target.exists() or not any(target.iterdir()):
            return self.copy_to(target)
        if not (target / "meetings").is_dir():
            raise ValueError("A pasta escolhida contém outros arquivos.")
        with self.lock, tempfile.TemporaryDirectory(prefix=".anotai-migracao-", dir=target.parent) as temp:
            workspace = Path(temp)
            staged = workspace / "biblioteca"
            previous = target.with_name(f".{target.name}-anterior-{uid()}")
            shutil.copytree(target, staged)
            destination = Library(staged)
            conflicts = staged / "Backups de migração" / uid()
            for key, folder in self.folders.items():
                existing = destination.folders.get(key)
                if existing and self._same_folder(folder, existing):
                    continue
                candidate = destination.meetings / folder.name
                if existing or candidate.exists():
                    candidate = conflicts / "meetings" / folder.name
                    candidate.parent.mkdir(parents=True, exist_ok=True)
                shutil.copytree(folder, candidate)
            for name, identifier in (("categories.json", lambda row: row["id"]),
                                     ("templates.json", lambda row: row["id"])):
                old, incoming = read_json(staged / name, []), read_json(self.root / name, [])
                merged = {identifier(row): row for row in old}
                duplicated = []
                for row in incoming:
                    key = identifier(row)
                    if key in merged and merged[key] != row:
                        duplicated.append(row)
                    else:
                        merged[key] = row
                if merged:
                    save_json(staged / name, list(merged.values()))
                if duplicated:
                    save_json(conflicts / name, duplicated)
            source_chat = self.root / "assistant-conversations.json"
            if source_chat.is_file():
                dest_chat = staged / source_chat.name
                if not dest_chat.exists():
                    shutil.copy2(source_chat, dest_chat)
                elif source_chat.read_bytes() != dest_chat.read_bytes():
                    chats = read_json(dest_chat)
                    old_ids = {c["id"] for c in chats["conversations"]}
                    chats["conversations"].extend(c for c in read_json(source_chat)["conversations"] if c["id"] not in old_ids)
                    save_json(dest_chat, chats)
                    atomic_write(conflicts / source_chat.name, source_chat.read_bytes())
            target.rename(previous)
            try:
                staged.rename(target)
            except OSError:
                previous.rename(target)
                raise
            shutil.rmtree(previous, ignore_errors=True)

    @staticmethod
    def _same_folder(left, right):
        comparison = dircmp(left, right)
        return not (comparison.left_only or comparison.right_only or comparison.common_funny or
                    comparison.funny_files) and all(cmp(left / p, right / p, shallow=False) for p in
                        comparison.common_files) and all(Library._same_folder(left / p, right / p)
                                                        for p in comparison.common_dirs)
