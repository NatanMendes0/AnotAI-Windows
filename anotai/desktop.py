"""WebView2 window and native Windows actions. JavaScript sees only Bridge.call."""
from __future__ import annotations

import logging
import json
import os
import sys
import threading
import time
from contextlib import nullcontext
from pathlib import Path
from urllib.parse import quote

import requests

from . import REPOSITORY, VERSION, ai, audio, transcription, updater
from .library import atomic_write, obsidian_markdown, save_json
from .mcp import LocalServer
from .settings import KEY_NAMES

UI = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[1])) / "ui"


class Bridge:
    def __init__(self, app, server):
        self._app = app
        self._server = server
        self._win = self._pin = self._quick_notes = None
        self._closing = False
        self._update = None
        self._restart = False
        self._trial = ""
        self._pin_lock = threading.RLock()
        self._dismissed_pin = None
        self._pin_move = None
        self._notes_close_requested = False
        self._overlays_stop = threading.Event()
        self._tray = None
        self._tray_state = None
        self._settings_window = None
        self._settings_lock = threading.RLock()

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
            data["updateCheck"] = bool(getattr(sys, "frozen", False) and not self._trial)
            data["nativeSettings"] = bool(sys.platform == "win32" and self._win)
            cloud = app.settings.cloud_library()
            data["cloudLibrary"] = str(cloud) if cloud else ""
            if self._trial:
                updater.mark_ready(updater.install_root(), Path(sys.executable), VERSION, self._trial)
            return data
        if name == "status":
            status = app.status()
            tray_state = bool(status["meeting"]), bool(status.get("paused")), status["finalizing"]
            if self._tray and self._tray_state != tray_state:
                self._tray_state = tray_state
                self._tray.update_menu()
            return status
        if name == "pinStatus":
            return {**app.status(), "quickNotes": self._quick_notes is not None}
        if name == "pinStyle":
            return {"settings": app.settings.snapshot()}
        if name == "pinNotes":
            if p.get("open"):
                self._toggle_quick_notes()
            else:
                self._close_quick_notes()
            return None
        if name == "pinNotesSaveFailed":
            with self._pin_lock:
                self._notes_close_requested = False
            return None
        if name == "get":
            return lib.get(key)
        if name == "new":
            app.require_library()
            return lib.create(p.get("title", ""), p.get("category"))["id"]
        if name == "finishSetup":
            app.require_library()
            app.settings.save({"setupComplete": True})
            return lib.seed_welcome()
        if name == "record":
            return app.start(p.get("category"), system_audio=p.get("systemAudio"))
        if name == "resumeRecording":
            if not key:
                raise ValueError("Selecione a reunião para retomar.")
            return app.start(system_audio=p.get("systemAudio"), meeting_id=key)
        if name == "pause":
            return app.toggle_pause()
        if name == "stop":
            return app.stop()
        if name == "edit":
            return app.edit(key, p["field"], p["value"])
        if name == "delete":
            return app.delete(key)
        if name == "category":
            app.require_library()
            return lib.category(p["name"], key or None)
        if name == "template":
            app.require_library()
            return lib.save_template(p["name"], p["headings"], key or None, p.get("description", ""))
        if name == "summarize":
            return app.summarize(key)
        if name == "prompt":
            return ai.minutes_prompt(lib.get(key))
        if name == "retranscribe":
            return app.retranscribe(key)
        if name == "ask":
            return app.ask(key, p.get("text", ""), p.get("quickPrompt"))
        if name == "conversation":
            return app.conversation(p["action"], key, p.get("text", ""))
        if name == "assistant":
            return app.assistant(key, p["text"], retry=p.get("retry", False))
        if name == "assistantCancel":
            return app.cancel_assistant(key)
        if name == "openSettings":
            return self._open_settings(p.get("section", "Geral"))
        if name == "closeSettings":
            self._close_settings()
            return None
        if name == "requestMainQuit":
            self._win.run_js("window.requestQuit()")
            return None
        if name == "devices":
            return audio.devices()
        if name == "settings":
            patch = p.get("patch", {})
            if "library" in patch:
                raise ValueError("Use o seletor de pasta da biblioteca.")
            for field in ("ollamaURL", "openaiURL"):
                if field in patch:
                    patch[field] = ai.endpoint(patch[field])
            before = app.settings.snapshot()
            saved = app.settings.save(patch, p.get("keys"))
            if saved["floating"] and not before["floating"]:
                self._dismissed_pin = None
            if any(saved[k] != before[k] for k in ("mcpEnabled", "mcpPort", "mcpRequireAuth", "mcpRemote")):
                try:
                    if saved["mcpEnabled"]:
                        self._server.start(saved["mcpPort"], saved["mcpRequireAuth"], saved["mcpRemote"])
                    else:
                        self._server.close()
                except OSError:
                    app.settings.save({"mcpEnabled": False})
                    raise ValueError("Não foi possível abrir o servidor MCP nessa porta.") from None
            if saved != before:
                with lib.lock:
                    lib.revision += 1
            return saved
        if name == "mcpToken":
            return self._server.token
        if name == "mcpConfig":
            s = app.settings.snapshot()
            local_url = f"http://127.0.0.1:{s['mcpPort']}"
            executable = str(Path(sys.executable).with_name("AnotAI-cli.exe")) if getattr(sys, "frozen", False) else sys.executable
            args = ["--mcp"] if getattr(sys, "frozen", False) else [str(UI.parent / "launch.py"), "--mcp"]
            return {"token": self._server.token, "running": self._server.http is not None, "address": self._server.address,
                    "clients": self._server.clients, "localURL": local_url,
                    "stdio": {"mcpServers": {"anotai": {"command": executable, "args": args}}}}
        if name == "mcpRestart":
            s = app.settings.snapshot()
            if s["mcpEnabled"]:
                self._server.start(s["mcpPort"], s["mcpRequireAuth"], s["mcpRemote"])
            return None
        if name == "keys":
            if p.get("key") not in KEY_NAMES:
                raise ValueError("Provedor inválido.")
            return "\n".join(app.settings.provider_keys(p["key"]))
        if name == "testAI":
            if p.get("provider") not in ("groq", "gemini", "openai", "anthropic", "ollama"):
                raise ValueError("Provedor inválido.")
            ai.complete(app.settings, "Você está verificando a conexão. Responda OK.", [{"role": "user", "text": "Olá"}],
                        provider=p["provider"])
            return "O provedor de IA respondeu."
        if name == "testSTT":
            return transcription.test_provider(app.settings)
        if name == "model":
            return app.download_model(p["model"])
        if name == "modelCancel":
            app.cancel_model_download()
            return None
        if name == "listModels":
            config = app.settings.snapshot()
            if p.get("source") == "ollama":
                response = requests.get(ai.endpoint(config["ollamaURL"]) + "/api/tags", timeout=(5, 10))
                response.raise_for_status()
                return [entry["name"] for entry in response.json()["models"]]
            if p.get("source") == "openrouter":
                response = requests.get("https://openrouter.ai/api/v1/models", timeout=(5, 15))
                response.raise_for_status()
                return [entry["id"] for entry in response.json()["data"]
                        if "audio" in (entry.get("architecture") or {}).get("input_modalities", [])]
            raise ValueError("Provedor inválido.")
        if name == "open":
            app.require_library()
            os.startfile(str(lib.folder(key) if key else lib.root))
            return None
        if name == "privacy":
            os.startfile("ms-settings:privacy-microphone")
            return None
        if name == "soundSettings":
            os.startfile("ms-settings:sound")
            return None
        if name == "markdown":
            return obsidian_markdown(lib.get(key), p.get("transcript", False))
        if name in ("library", "export"):
            import webview
            if name == "library":
                mode = p.get("mode", "copy" if p.get("copy") else "open")
                if mode == "default":
                    return app.change_library(app.settings.default_library(), copy=not app.library_problem)
                if mode == "retry":
                    if not app.settings.library_root.is_dir():
                        raise ValueError(app.library_problem)
                    return app.change_library(app.settings.library_root)
                if mode == "cloud":
                    cloud = app.settings.cloud_library()
                    if cloud is None:
                        raise ValueError("OneDrive não está disponível neste computador.")
                    return app.change_library(cloud, copy=not app.library_problem and bool(lib.folders))
                owner = self._settings_window or self._win
                dest = owner.create_file_dialog(webview.FOLDER_DIALOG)
                if not dest:
                    return None
                path = dest if isinstance(dest, str) else dest[0]
                root = Path(path)
                if mode != "import" and not (root / "meetings").is_dir() and any(root.iterdir()):
                    path = root / "AnotAI"
                return app.import_library(path) if mode == "import" else app.change_library(path, copy=mode == "copy")
            doc = lib.get(key)
            title = "".join(c for c in doc["title"] if c.isalnum() or c in " -_").strip()[:100]
            dest = self._win.create_file_dialog(webview.SAVE_DIALOG, save_filename=f"{title or 'Reunião'}.md",
                                                file_types=("Markdown (*.md)",))
            if dest:
                path = Path(dest if isinstance(dest, str) else dest[0])
                if path.suffix.lower() != ".md":
                    path = path.with_name(path.name + ".md")
                atomic_write(path, obsidian_markdown(lib.get(key), include_transcript=True).encode())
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
        if name == "releaseNotes":
            tag = p.get("tag", "")
            updater.version(tag)
            os.startfile(REPOSITORY + "/releases/tag/" + tag)
            return None
        if name == "update":
            root = updater.install_root()
            if not root:
                raise ValueError("A atualização integrada está disponível no executável empacotado.")
            with app.job("atualização"):
                self._update = updater.stage_update(root, p["tag"], VERSION)
            return True
        if name in ("restart", "quit"):
            if (name == "restart" and app.recording) or app.jobs or app.model_lock.locked():
                raise ValueError("Finalize a gravação e aguarde as operações em andamento antes de sair.")
            if name == "restart" and self._update is None:
                raise ValueError("Baixe a atualização primeiro.")
            notes = self._quick_notes
            if notes:
                self._request_quick_notes_close()
                if not notes.events.closed.wait(5):
                    raise ValueError("Conclua o salvamento das anotações rápidas antes de sair.")
            self._restart = name == "restart"
            self._closing = True
            if app.capture:
                app.stop()
            self._close_pin()
            self._close_settings()
            threading.Timer(.15, self._win.destroy).start()
            return None
        if name == "show":
            self._win.show()
            self._win.restore()
            return None
        raise ValueError("Comando desconhecido.")

    def _open_settings(self, section):
        import webview
        with self._settings_lock:
            current = self._settings_window
            if not current:
                url = self._win.get_current_url().split("#", 1)[0]
                window = webview.create_window("Configurações — anotAI", url + "#settings=" + quote(section),
                                               js_api=self, width=760, height=612, min_size=(540, 465))
                self._settings_window = window
                def closed():
                    with self._settings_lock:
                        if self._settings_window is window:
                            self._settings_window = None
                window.events.closed += closed
                return True
        current.show()
        current.restore()
        current.run_js("window.openAppSettings?.(" + json.dumps(section) + ")")
        return True

    def _close_settings(self):
        with self._settings_lock:
            window, self._settings_window = self._settings_window, None
        if window:
            window.destroy()

    @staticmethod
    def _screen_area(x, y):
        import webview
        screens = webview.screens
        screen = next((s for s in screens if s.x <= x < s.x + s.width and s.y <= y < s.y + s.height), screens[0])
        area = getattr(screen, "frame", None)
        if area is not None and all(hasattr(area, attr) for attr in ("Left", "Top", "Right", "Bottom")):
            return area.Left, area.Top, area.Right, area.Bottom
        return screen.x, screen.y, screen.x + screen.width, screen.y + screen.height

    @staticmethod
    def _dpi_scale():
        import ctypes
        try:
            return ctypes.windll.shcore.GetScaleFactorForDevice(0) / 100 or 1
        except (AttributeError, OSError):
            return 1

    def _app_has_focus(self):
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        user32.GetForegroundWindow.restype = wintypes.HWND
        foreground = user32.GetForegroundWindow()
        if not foreground:
            return False
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(wintypes.HWND(foreground), ctypes.byref(pid))
        if pid.value != os.getpid():
            return False
        for overlay in (self._pin, self._quick_notes):
            native = getattr(overlay, "native", None)
            if native and native.IsHandleCreated and foreground == native.Handle.ToInt64():
                return False
        return True

    def _sync_overlays(self):
        capture = self._app.capture
        with self._pin_lock:
            focused = self._app_has_focus() if capture else False
        if (capture and self._dismissed_pin is not capture and self._app.settings.snapshot()["floating"]
                and not focused and not self._closing):
            self._show_pin()
        elif self._pin or self._quick_notes:
            self._close_pin()

    def watch_overlays(self):
        if not self._win.events.shown.wait(30):
            return
        while not self._overlays_stop.wait(.15):
            try:
                self._sync_overlays()
            except Exception:
                logging.getLogger(__name__).exception("Falha ao atualizar o controle flutuante")

    def _show_pin(self):
        import webview
        with self._pin_lock:
            capture = self._app.capture
            if self._pin or not capture or self._dismissed_pin is capture:
                return
            scale = self._dpi_scale()
            width, height = 268, 44
            cfg = self._app.settings.snapshot()
            bg = "#171717" if cfg["theme"] == "dark" else "#ffffff"
            position = cfg["pinPosition"].split(",")
            try:
                x, y = map(int, position)
                left, top, right, bottom = self._screen_area(x, y)
                if not (left <= x < right and top <= y < bottom):
                    raise ValueError("Monitor indisponível")
                x, y = min(x, right - width * scale), min(y, bottom - height * scale)
            except ValueError:
                _, top, right, _ = self._screen_area(self._win.x, self._win.y)
                x, y = right - (width + 20) * scale, top + 20 * scale
            url = self._win.get_current_url().rsplit("/", 1)[0] + "/pin.html"
            self._pin = webview.create_window("Controle de gravação — anotAI", url, js_api=self,
                                              width=width, height=height, x=round(x / scale), y=round(y / scale),
                                              resizable=False, frameless=True, easy_drag=False, focus=False,
                                              on_top=True, background_color=bg)
            pin = self._pin
            def closed():
                with self._pin_lock:
                    if self._pin is pin:
                        self._pin = None
                        self._dismissed_pin = capture
            pin.events.closed += closed

            if sys.platform == "win32" and getattr(pin, "native", None):
                import ctypes
                # Show passively, then allow the WebView to take focus on a click.
                user32 = ctypes.windll.user32
                handle = ctypes.c_void_p(pin.native.Handle.ToInt64())
                pin.focus = True
                user32.SetWindowLongW(handle, -20, user32.GetWindowLongW(handle, -20) & ~0x08000000)

            def moved(x, y):
                with self._pin_lock:
                    if self._pin_move:
                        self._pin_move.cancel()
                    self._pin_move = threading.Timer(.25, lambda: self._app.settings.save({"pinPosition": f"{x},{y}"}))
                    self._pin_move.daemon = True
                    self._pin_move.start()
            pin.events.moved += moved

    def _toggle_quick_notes(self):
        import webview
        with self._pin_lock:
            current = self._quick_notes
            if not current:
                pin = self._pin
                if not pin or not self._app.recording:
                    raise ValueError("O controle de gravação está fechado.")
                scale = self._dpi_scale()
                width, height = 360, 300
                left, top, right, bottom = self._screen_area(pin.x + pin.width // 2, pin.y + pin.height // 2)
                x = min(max(pin.x + (pin.width - width * scale) / 2, left), right - width * scale)
                y = pin.y + pin.height + 10 * scale
                if y + height * scale > bottom:
                    y = max(top, pin.y - (height + 10) * scale)
                window = webview.create_window("Anotações rápidas — anotAI", pin.get_current_url().split("#", 1)[0] + "#notes",
                                               js_api=self, width=width, height=height, min_size=(280, 180),
                                               x=round(x / scale), y=round(y / scale), on_top=True)
                self._quick_notes = window

                def closed():
                    with self._pin_lock:
                        if self._quick_notes is window:
                            self._quick_notes = None
                window.events.closed += closed

                def closing():
                    if self._quick_notes is window:
                        threading.Thread(target=self._request_quick_notes_close, daemon=True).start()
                        return False
                    return True
                window.events.closing += closing
                return
        self._request_quick_notes_close()

    def _request_quick_notes_close(self):
        with self._pin_lock:
            notes = self._quick_notes
            if not notes or self._notes_close_requested:
                return
            self._notes_close_requested = True
        try:
            if notes.events.loaded.is_set() and notes.evaluate_js("Boolean(window.closeQuickNotes)"):
                notes.run_js("window.closeQuickNotes()")
            else:
                self._close_quick_notes()
        except Exception:
            with self._pin_lock:
                self._notes_close_requested = False
            raise

    def _close_quick_notes(self):
        with self._pin_lock:
            notes, self._quick_notes = self._quick_notes, None
            self._notes_close_requested = False
        if notes:
            notes.destroy()

    def start_tray(self):
        import pystray
        from PIL import Image

        app, win = self._app, self._win

        def invoke(script, show=False):
            if show:
                win.show()
                win.restore()
            if script:
                win.run_js(script)

        def show_pin(*_):
            self._dismissed_pin = None
            self._sync_overlays()

        live = lambda _: app.capture is not None
        idle = lambda _: app.recording is None
        menu = pystray.Menu(
            pystray.MenuItem("Abrir anotAI", lambda *_: invoke("", show=True), default=True),
            pystray.MenuItem("Iniciar gravação", lambda *_: invoke("window.anotAIControl.start()", show=True),
                             visible=idle),
            pystray.MenuItem(lambda _: "Retomar gravação" if app.status().get("paused") else "Pausar gravação",
                             lambda *_: invoke("window.anotAIControl.pause()"), visible=live),
            pystray.MenuItem("Parar gravação", lambda *_: invoke("window.anotAIControl.stop()"), visible=live),
            pystray.MenuItem("Mostrar controle flutuante", show_pin,
                             visible=lambda _: live(_) and app.settings.snapshot()["floating"]),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Configurações…", lambda *_: invoke("window.anotAIControl.settings()", show=True)),
            pystray.MenuItem("Encerrar anotAI", lambda *_: invoke("window.requestQuit()", show=True)),
        )
        self._tray = pystray.Icon("anotAI", Image.open(UI / "anotai.png").copy(), "anotAI", menu)
        self._tray.run_detached()

    def _close_pin(self):
        self._request_quick_notes_close()
        with self._pin_lock:
            win, self._pin = self._pin, None
        if win:
            win.destroy()


def run(app, smoke_path=None, trial="", verify_upgrade=False):
    if sys.platform == "win32":
        import ctypes
        try:
            ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        except AttributeError:
            pass
    import webview
    server = LocalServer(app)
    cfg = app.settings.snapshot()
    if cfg["mcpEnabled"]:
        try:
            server.start(cfg["mcpPort"], cfg["mcpRequireAuth"], cfg["mcpRemote"])
        except OSError as exc:
            app.notice = f"Servidor MCP indisponível: {exc}"
    bridge = Bridge(app, server)
    bridge._trial = trial
    win = webview.create_window(f"anotAI v{VERSION}", str(UI / "index.html"), js_api=bridge,
                                width=1180, height=760, min_size=(760, 520), background_color="#f2f3f5")
    bridge._win = win
    def closing():
        if bridge._closing:
            return True
        if bridge._tray and bridge._tray.visible:
            threading.Thread(target=win.hide, daemon=True).start()
            return False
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
    if sys.platform == "win32" and not smoke_path:
        try:
            bridge.start_tray()
        except Exception:
            logging.getLogger(__name__).exception("Falha ao iniciar o ícone da bandeja")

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
            if not win.evaluate_js("!document.getElementById('home').hidden && document.getElementById('meeting').hidden"):
                raise RuntimeError("Um novo processo precisa abrir na tela Antes de gravar.")
            win.evaluate_js("document.querySelector('.meeting-item').click()")
            for _ in range(100):
                if win.evaluate_js("!document.getElementById('meeting').hidden"):
                    break
                time.sleep(.1)
            else:
                raise RuntimeError("A janela não abriu a reunião de teste.")
            if verify_upgrade:
                for _ in range(80):
                    if win.evaluate_js("document.getElementById('notes').value === 'Nota anterior' && "
                                       "document.documentElement.dataset.theme === 'dark'"):
                        break
                    time.sleep(.1)
                else:
                    raise RuntimeError("A instalação não carregou as notas ou as preferências anteriores.")
                win.evaluate_js("document.getElementById('assistant-link').click()")
                for _ in range(80):
                    if win.evaluate_js("!document.getElementById('assistant').hidden && "
                                       "document.getElementById('chat-title').textContent === 'Conversa anterior' && "
                                       "document.getElementById('assistant-messages').textContent.includes('Mensagem anterior')"):
                        result = {"ok": True, "version": VERSION}
                        return
                    time.sleep(.1)
                raise RuntimeError("A instalação não carregou a conversa anterior.")
            win.evaluate_js("document.getElementById('toggle-inspector').click()")
            if not win.evaluate_js("document.getElementById('inspector').hidden"):
                raise RuntimeError("O painel lateral não recolheu.")
            win.evaluate_js("document.getElementById('toggle-inspector').click()")
            win.evaluate_js("document.getElementById('settings-link').click()")
            for _ in range(120):
                settings_window = bridge._settings_window
                if settings_window and settings_window.events.loaded.is_set():
                    if settings_window.evaluate_js("Boolean(window.anotaiReady && document.querySelector('#settings').open)"):
                        break
                time.sleep(.15)
            else:
                raise RuntimeError("A janela nativa de configurações não foi aberta.")
            bridge._close_settings()
            win.evaluate_js("var n=document.getElementById('notes'); n.value='Teste Windows'; n.dispatchEvent(new Event('input'))")
            for _ in range(80):
                rows = app.library.list()
                if rows and app.library.get(rows[0]["id"])["notesMD"] == "Teste Windows":
                    result = {"ok": True, "version": VERSION}
                    break
                time.sleep(.1)
            else:
                raise RuntimeError("A nota criada pela interface não foi gravada na biblioteca.")
            app.recording = rows[0]["id"]
            class FakeCapture:
                def __init__(self):
                    self.running_since = time.monotonic()
                def pause(self):
                    self.running_since = None
                def resume(self):
                    self.running_since = time.monotonic()
                def status(self):
                    return {"paused": self.running_since is None, "sources": ["me", "them"],
                            "meters": {"me": [0.4], "them": [0.3]}, "seconds": 1}
            app.capture = FakeCapture()
            bridge._show_pin()
            pin = bridge._pin
            if not pin or not pin.events.loaded.wait(35):
                raise RuntimeError("O controle flutuante não abriu.")
            for _ in range(100):
                if pin.evaluate_js("Boolean(window.anotaiPinReady)"):
                    break
                time.sleep(.15)
            else:
                raise RuntimeError("A interface do controle flutuante não iniciou.")
            if sys.platform == "win32":
                import ctypes
                user32 = ctypes.windll.user32
                time.sleep(.25)
                def pin_point(selector):
                    rect = pin.evaluate_js(
                        f"(() => {{ var r = document.querySelector({json.dumps(selector)}).getBoundingClientRect();"
                        f" return {{x: r.left + r.width / 2, y: r.top + r.height / 2, vw: window.innerWidth, vh: window.innerHeight}}; }})()"
                    )
                    return round(pin.x + rect["x"] * (pin.width / rect["vw"])), round(pin.y + rect["y"] * (pin.height / rect["vh"]))
                sx, sy = pin_point(".pin-drag")
                start_x, start_y = pin.x, pin.y
                user32.SetCursorPos(sx, sy)
                user32.mouse_event(2, 0, 0, 0, 0)
                for step in range(1, 7):
                    time.sleep(.03)
                    user32.SetCursorPos(sx - round(70 * step / 6), sy + round(45 * step / 6))
                time.sleep(.03)
                user32.mouse_event(4, 0, 0, 0, 0)
                for _ in range(30):
                    if abs(pin.x - start_x) >= 20 or abs(pin.y - start_y) >= 20:
                        break
                    time.sleep(.1)
                else:
                    raise RuntimeError("O controle flutuante não pôde ser arrastado.")
                def click_pin(selector):
                    cx, cy = pin_point(selector)
                    user32.SetCursorPos(cx, cy)
                    user32.mouse_event(2, 0, 0, 0, 0)
                    time.sleep(.02)
                    user32.mouse_event(4, 0, 0, 0, 0)
                click_pin("#pause")
                for _ in range(30):
                    if app.capture.running_since is None:
                        break
                    time.sleep(.1)
                else:
                    raise RuntimeError("O botão pausar do controle flutuante não respondeu ao clique.")
                click_pin("#quick-toggle")
            else:
                pin.evaluate_js("document.getElementById('quick-toggle').click()")
            for _ in range(120):
                notes = bridge._quick_notes
                if notes and notes.events.loaded.is_set() and notes.evaluate_js("!document.getElementById('quick').disabled"):
                    break
                time.sleep(.15)
            else:
                raise RuntimeError("A janela de anotações rápidas não abriu.")
            notes.evaluate_js("var n=document.getElementById('quick'); n.value='Anotação flutuante'; n.dispatchEvent(new Event('input')); document.getElementById('close-quick').click()")
            for _ in range(80):
                if bridge._quick_notes is None and app.library.get(app.recording)["notesMD"] == "Anotação flutuante":
                    break
                time.sleep(.1)
            else:
                raise RuntimeError("A anotação da janela flutuante não foi salva ao fechar.")
        except Exception as exc:
            result = {"ok": False, "error": str(exc)}
        finally:
            app.capture = app.recording = None
            bridge._close_pin()
            bridge._close_settings()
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
                webview.start(smoke if smoke_path else bridge.watch_overlays, gui="edgechromium", private_mode=False,
                              storage_path=str(storage))
            finally:
                if handler:
                    logger.removeHandler(handler)
    finally:
        bridge._overlays_stop.set()
        if bridge._tray:
            bridge._tray.stop()
        server.close()
        app.shutdown()
    return bridge._update if bridge._restart else None
