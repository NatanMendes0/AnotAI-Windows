"""Entry point shared by AnotAI.exe and the console companion AnotAI-cli.exe."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import traceback

from anotai import VERSION
from anotai.controller import Controller
from anotai.library import Library, read_json, save_json
from anotai.mcp import LocalServer, Protocol, instance_lock, stdio
from anotai.settings import Settings


def selftest(out):
    from anotai import transcription
    from anotai.desktop import UI
    result = {"ok": False, "version": VERSION}
    try:
        with tempfile.TemporaryDirectory() as path:
            lib = Library(Path(path) / "Biblioteca")
            key = lib.create("Teste")["id"]
            lib.edit(key, lambda m: m.update(notesMD="Anotação"))
            assert Library(lib.root).get(key)["notesMD"] == "Anotação"
            assert len(lib.builtins) == 6
        assert all((UI / name).is_file() for name in ("index.html", "app.js", "settings.js", "presentation.js",
                   "style.css", "icons.svg", "deps/marked.umd.js", "anotai.png", "pin.html"))
        if sys.platform == "win32":
            import pyaudiowpatch
            import pystray
            import webview.platforms.edgechromium
            from PIL import Image
            from anotai.settings import crypt
            assert crypt(crypt(b"anotai"), decrypt=True) == b"anotai"
            result["portAudio"] = pyaudiowpatch.get_portaudio_version_text()
            assert pystray.Icon and Image.open(UI / "anotai.png").width > 0
            exe = transcription.binary()
            if getattr(sys, "frozen", False):
                assert exe
                subprocess.run([exe, "--help"], check=True, capture_output=True, timeout=15)
        result["ok"] = True
    except Exception as exc:
        result["error"] = repr(exc)
    if out:
        save_json(Path(out), result)
    elif sys.stdout:
        print(json.dumps(result))
    return 0 if result["ok"] else 1


def main():
    from anotai import updater
    try:
        import truststore
        truststore.inject_into_ssl()
    except ImportError:
        pass
    args = argparse.ArgumentParser(prog="AnotAI")
    args.add_argument("--version", action="version", version=VERSION)
    args.add_argument("--selftest", nargs="?", const="", metavar="JSON")
    args.add_argument("--ui-smoke", metavar="JSON")
    args.add_argument("--ui-smoke-upgrade", metavar="JSON")
    args.add_argument("--transcribe", metavar="WAV")
    args.add_argument("--mcp", action="store_true")
    args.add_argument("--mcp-test", action="store_true")
    args.add_argument("--enhance-test", action="store_true")
    args.add_argument("--mictest", nargs="?", const="", metavar="JSON")
    args.add_argument("--mcp-serve", action="store_true")
    args.add_argument("--port", type=int)
    args.add_argument(updater.TRIAL_ARG, dest="trial")
    args.add_argument(updater.ROLLBACK_ARG, dest="rollback", action="store_true")
    opts = args.parse_args()
    if opts.selftest is not None:
        return selftest(opts.selftest)
    from anotai.desktop import run
    if opts.ui_smoke_upgrade:
        out = Path(opts.ui_smoke_upgrade).resolve()
        try:
            run(Controller(Settings()), smoke_path=out, verify_upgrade=True)
        except Exception:
            save_json(out, {"ok": False, "version": VERSION, "error": traceback.format_exc()})
        return 0 if (read_json(out) or {}).get("ok") else 1
    if opts.ui_smoke:
        out = Path(opts.ui_smoke).resolve()
        try:
            # WebView2 child processes can keep profile files open briefly after the window closes.
            with tempfile.TemporaryDirectory(prefix="anotai-ui-", ignore_cleanup_errors=True) as tmp:
                settings = Settings(Path(tmp) / "Perfil")
                settings.save({"setupComplete": True, "mcpEnabled": False})
                library = Library(Path(tmp) / "Biblioteca")
                library.create("Reunião de teste")
                run(Controller(settings, library), smoke_path=out)
        except Exception:
            save_json(out, {"ok": False, "version": VERSION, "error": traceback.format_exc()})
        return 0 if (read_json(out) or {}).get("ok") else 1
    settings = Settings()
    if opts.mcp_test:
        with tempfile.TemporaryDirectory() as tmp:
            fixture = Path(tmp)
            protocol = Protocol(Controller(Settings(fixture / "Config"), Library(fixture / "Biblioteca")))
            tools = protocol.reply({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})["result"]["tools"]
            print(f"MCP disponível: {len(tools)} ferramentas.")
            return 0 if tools else 1
    if opts.enhance_test:
        from anotai.ai import complete
        print(complete(settings, "Responda apenas OK.", [{"role": "user", "text": "Teste de conexão"}]))
        return 0
    if opts.mictest is not None:
        from anotai.audio import Capture
        import time
        config = settings.snapshot()
        result = []
        with tempfile.TemporaryDirectory() as tmp:
            for enabled in (False, True):
                folder = Path(tmp) / str(enabled)
                folder.mkdir()
                capture = Capture(folder, {**config, "echoCancellation": enabled}, lambda *_: None)
                capture.start()
                try:
                    time.sleep(3)
                    result.append({"echoCancellation": enabled, **capture.status()})
                finally:
                    capture.stop()
        if opts.mictest:
            save_json(Path(opts.mictest), result)
        else:
            print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if all("me" in row["sources"] for row in result) else 1
    if opts.transcribe:
        import wave
        from anotai import transcription
        from anotai.audio import RATE
        path = Path(opts.transcribe)
        with wave.open(str(path), "rb") as audio:
            frames = audio.getnframes()
        cfg = settings.snapshot()
        chunk = transcription.chunk_seconds(cfg) * RATE
        for start in range(0, frames, chunk):
            for seg in transcription.transcribe(settings, cfg, path, start, min(chunk, frames - start)):
                print(seg["text"], flush=True)
        return 0
    root = updater.install_root()
    if opts.mcp:
        import requests
        session = read_json(settings.directory / "mcp-session.json", {})
        if session and settings.snapshot()["mcpEnabled"]:
            url = f"http://127.0.0.1:{int(session['port'])}/mcp"
            client = requests.Session()
            client.trust_env = False
            def forward(obj):
                res = client.post(url, json=obj, headers={"Authorization": "Bearer " + session["token"]},
                                  timeout=(2, 600), allow_redirects=False)
                res.raise_for_status()
                return res.json() if res.content else None
            try:
                forward({"jsonrpc": "2.0", "id": 0, "method": "ping"})
            except requests.ConnectionError:
                pass
            else:
                stdio(forward)
                return 0
    if root and not (opts.trial or opts.rollback or opts.mcp or opts.mcp_serve):
        active = updater.active_executable(root, VERSION)
        if active:
            updater.spawn(active)
            return 0
    with instance_lock(settings.directory):
        app = Controller(settings)
        if opts.mcp:
            try:
                stdio(Protocol(app, live=False).reply)
            finally:
                app.shutdown()
            return 0
        if opts.mcp_serve:
            server = LocalServer(app, live=False)
            try:
                cfg = settings.snapshot()
                server.start(opts.port or cfg["mcpPort"], cfg["mcpRequireAuth"], cfg["mcpRemote"])
                print("Servidor MCP local ativo. O token e a porta estão em", server.path, file=sys.stderr)
                threading.Event().wait()
            except KeyboardInterrupt:
                pass
            finally:
                server.close()
                app.shutdown()
            return 0
        candidate = run(app, trial=opts.trial or "")
    if candidate:
        updater.restart_into(root, candidate, Path(sys.executable))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as error:
        if sys.stderr is not None:
            print(str(error), file=sys.stderr)
        elif sys.platform == "win32":
            import ctypes
            ctypes.windll.user32.MessageBoxW(None, str(error), "AnotAI", 0x10)
        raise SystemExit(1)
