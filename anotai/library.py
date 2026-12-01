"""AnotAI's portable macOS/Windows library. The on-disk folder owns its identity."""
from __future__ import annotations

import json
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
    minutes, seconds = divmod(int(max(0, seconds)), 60)
    return f"{minutes // 60}:{minutes % 60:02}:{seconds:02}" if minutes >= 60 else f"{minutes}:{seconds:02}"


def transcript_text(meeting):
    return "\n\n".join(
        f"**[{clock(s['start'])}] {'Eu' if s['speaker'] == 'me' else 'Outros'}:** {s['text']}"
        for s in meeting.get("transcript", [])
    )


def message(role, text):
    return {"id": uid(), "role": role, "text": text, "date": now(), "toolsUsed": []}


class Library:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.meetings = self.root / "meetings"
        self.meetings.mkdir(parents=True, exist_ok=True)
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

    def save_template(self, name, headings, key=None):
        with self.lock:
            if key and not any(t["id"] == key for t in self.custom_templates):
                raise ValueError("Modelo personalizado não encontrado.")
            items = [t for t in self.custom_templates if t["id"] != key]
            name = name.strip()
            if name:
                sections = [{"id": uid(), "title": s.strip(), "hint": ""} for s in headings.splitlines() if s.strip()]
                if not sections:
                    raise ValueError("Informe pelo menos uma seção.")
                items.append({"id": key or uid(), "name": name, "description": "", "promptHint": "",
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
