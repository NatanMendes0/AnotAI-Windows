"""WebView2 window and native Windows actions. JavaScript sees only Bridge.call."""
from __future__ import annotations

import logging
import os
import sys
import threading
import time
from contextlib import nullcontext
from pathlib import Path

import requests

from . import VERSION, ai, audio, updater
from .library import atomic_write, save_json, transcript_text
from .mcp import LocalServer

UI = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[1])) / "ui"


class Bridge:
    def __init__(self, app, server):
        self._app = app
        self._server = server
        self._win = self._pin = None
        self._closing = False
        self._update = None
        self._restart = False
        self._trial = ""
        self._pin_lock = threading.RLock()
        self._dismissed_pin = None

    def call(self, name, args=None):
        try:
            return {"ok": True, "value": self._dispatch(name, args or {})}
        except Exception as exc:
            return {"ok": False, "error": str(exc) or type(exc).__name__}

    def _dispatch(self, name, p):
        app, lib = self._app, self._app.library
        key = p.get("id", "")
        if name == "overview":
            data = app.overview(p.get("query", ""))
            if self._trial:
                updater.mark_ready(updater.install_root(), Path(sys.executable), VERSION, self._trial)
            return data
        if name == "status":
            status = app.status()
            if status["meeting"] and not status["finalizing"] and app.settings.snapshot()["floating"]:
                self._show_pin()
            elif self._pin:
                self._close_pin()
            return status
        if name == "get":
            return lib.get(key)
        if name == "new":
            return lib.create(p.get("title", ""), p.get("category"))["id"]
        if name == "record":
            return app.start(p.get("category"))
        if name == "pause":
            return app.toggle_pause()
        if name == "stop":
            return app.stop()
        if name == "edit":
            return app.edit(key, p["field"], p["value"])
        if name == "delete":
            return app.delete(key)
        if name == "category":
            return lib.category(p["name"], key or None)
        if name == "template":
            return lib.save_template(p["name"], p["headings"], key or None)
        if name == "summarize":
            return app.summarize(key)
        if name == "prompt":
            doc = lib.get(key)
            return ai.summary_prompt(doc, lib.template(doc["templateID"]))
        if name == "retranscribe":
            return app.retranscribe(key)
        if name == "ask":
            return app.ask(key, p["text"])
        if name == "conversation":
            return app.conversation(p["action"], key, p.get("text", ""))
        if name == "assistant":
            return app.assistant(key, p["text"])
        if name == "devices":
            return audio.devices()
        if name == "settings":
            patch = p.get("patch", {})
            if "library" in patch:
                raise ValueError("Use o seletor de pasta da biblioteca.")
            before = app.settings.snapshot()
            saved = app.settings.save(patch, p.get("keys"))
            if saved["floating"] and not before["floating"]:
                self._dismissed_pin = None
            if any(saved[k] != before[k] for k in ("mcpEnabled", "mcpPort")):
                try:
                    if saved["mcpEnabled"]:
                        self._server.start(saved["mcpPort"])
                    else:
                        self._server.close()
                except OSError:
                    app.settings.save({"mcpEnabled": False})
                    raise ValueError("Não foi possível abrir o servidor MCP nessa porta.") from None
            return saved
        if name == "mcpToken":
            return self._server.token
        if name == "model":
            return app.download_model(p["model"])
        if name == "open":
            os.startfile(str(lib.folder(key) if key else lib.root))
            return None
        if name == "privacy":
            os.startfile("ms-settings:privacy-microphone")
            return None
        if name in ("library", "export"):
            import webview
            if name == "library":
                dest = self._win.create_file_dialog(webview.FOLDER_DIALOG)
                return app.change_library(dest[0], p.get("copy", False)) if dest else None
            doc = lib.get(key)
            parts = {"notes": doc["notesMD"], "summary": doc["enhancedMD"], "transcript": transcript_text(doc)}
            content = parts.get(p["part"]) if p["part"] in parts else "\n\n".join(v for v in parts.values() if v)
            dest = self._win.create_file_dialog(webview.SAVE_DIALOG, save_filename="reuniao.md",
                                                file_types=("Markdown (*.md)",))
            if dest:
                path = Path(dest if isinstance(dest, str) else dest[0])
                atomic_write(path, (content or "").encode())
            return bool(dest)
        if name == "checkUpdate":
            res = requests.get(updater.API_BASE + "/releases/latest", timeout=(5, 15))
            if res.status_code == 404:
                return ""
            res.raise_for_status()
            data = res.json()
            tag = data["tag_name"]
            if updater.version(tag) > updater.version("v" + VERSION):
                updater.verified_asset(data, tag)
                return tag
            return ""
        if name == "update":
            root = updater.install_root()
            if not root:
                raise ValueError("A atualização integrada está disponível no executável empacotado.")
            with app.job("atualização"):
                self._update = updater.stage_update(root, p["tag"], VERSION)
            return True
        if name in ("restart", "quit"):
            if app.recording or app.jobs or app.model_lock.locked():
                raise ValueError("Finalize a gravação e aguarde as operações em andamento antes de sair.")
            if name == "restart" and self._update is None:
                raise ValueError("Baixe a atualização primeiro.")
            self._restart = name == "restart"
            self._closing = True
            self._close_pin()
            threading.Timer(.15, self._win.destroy).start()
            return None
        if name == "show":
            self._win.show()
            self._win.restore()
            return None
        raise ValueError("Comando desconhecido.")

    def _show_pin(self):
        import webview
        with self._pin_lock:
            key = self._app.recording
            if self._pin or not key or self._dismissed_pin == key:
                return
            self._pin = webview.create_window("AnotAI · Gravação", str(UI / "pin.html"), js_api=self,
                                              width=360, height=210, min_size=(295, 150), on_top=True,
                                              background_color="#f2f3f5")
            pin = self._pin
            def closed():
                with self._pin_lock:
                    if self._pin is pin:
                        self._pin = None
                        self._dismissed_pin = key
            pin.events.closed += closed

    def _close_pin(self):
        with self._pin_lock:
            win, self._pin = self._pin, None
        if win:
            win.destroy()


def run(app, smoke_path=None, trial=""):
    import webview
    server = LocalServer(app)
    cfg = app.settings.snapshot()
    if cfg["mcpEnabled"]:
        try:
            server.start(cfg["mcpPort"])
        except OSError as exc:
            app.notice = f"Servidor MCP indisponível: {exc}"
    bridge = Bridge(app, server)
    bridge._trial = trial
    win = webview.create_window(f"AnotAI · {VERSION}", str(UI / "index.html"), js_api=bridge,
                                width=1280, height=820, min_size=(760, 520), background_color="#f2f3f5")
    bridge._win = win
    def closing():
        if bridge._closing:
            return True
        try:
            # Closing runs on the WinForms thread. The bridge call must run
            # after this callback returns so WebView2 can process the script.
            if win.events.loaded.is_set():
                def request_quit():
                    try:
                        if win.evaluate_js("typeof window.requestQuit === 'function'"):
                            win.run_js("window.requestQuit()")
                            return
                    except Exception:
                        pass
                    if not app.recording and not app.jobs:
                        bridge._closing = True
                        win.destroy()
                threading.Thread(target=request_quit, daemon=True).start()
                return False
        except Exception:
            pass
        return not app.recording
    win.events.closing += closing

    def smoke():
        # Exercise the packaged renderer, bridge and persistence via the controls a user operates.
        result = {"ok": False}
        try:
            if not win.events.loaded.wait(75):
                raise RuntimeError("O WebView2 não carregou a página inicial em 75 segundos.")
            for _ in range(150):
                if win.evaluate_js("Boolean(window.anotaiReady)"):
                    break
                time.sleep(.15)
            else:
                raise RuntimeError("WebView2 não iniciou a interface.")
            win.evaluate_js("document.getElementById('new-note').click()")
            for _ in range(100):
                if win.evaluate_js("!document.getElementById('meeting').hidden"):
                    break
                time.sleep(.1)
            else:
                raise RuntimeError("A janela não abriu a nova reunião.")
            win.evaluate_js("var n=document.getElementById('notes'); n.value='Teste Windows'; n.dispatchEvent(new Event('input'))")
            for _ in range(80):
                rows = app.library.list()
                if rows and app.library.get(rows[0]["id"])["notesMD"] == "Teste Windows":
                    result = {"ok": True, "version": VERSION}
                    break
                time.sleep(.1)
            else:
                raise RuntimeError("A nota criada pela interface não foi gravada na biblioteca.")
        except Exception as exc:
            result["error"] = str(exc)
        finally:
            save_json(smoke_path, result)
            bridge._closing = True
            win.destroy()
    # WebView2 otherwise uses a user-data directory next to its host executable.
    # Keep that data in the user profile to support read-only install folders.
    storage = app.settings.directory / "WebView2"
    if smoke_path:
        os.environ.setdefault("WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS", "--disable-gpu")
    log = (smoke_path.with_suffix(".webview.log").open("w", encoding="utf-8")
           if smoke_path else nullcontext())
    try:
        with log as stream:
            logger = logging.getLogger("pywebview")
            handler = logging.StreamHandler(stream) if stream else None
            if handler:
                logger.addHandler(handler)
            try:
                webview.start(smoke if smoke_path else None, gui="edgechromium", private_mode=False,
                              storage_path=str(storage))
            finally:
                if handler:
                    logger.removeHandler(handler)
    finally:
        server.close()
        app.shutdown()
    return bridge._update if bridge._restart else None
