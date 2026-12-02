import json
import os
from http.client import HTTPConnection
from array import array
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import MagicMock, patch
import wave
import zipfile

from anotai import ai, assistant, audio, transcription, updater
from anotai.controller import Controller
from anotai.library import Library, now, obsidian_markdown, read_json, save_json, uid
from anotai.mcp import LocalServer, Protocol, TOOLS
from anotai.settings import LAST_FIVE_MINUTES, Settings


class PortTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.tmp = Path(temp.name)
        self.settings = Settings(self.tmp / "Perfil")
        self.lib = Library(self.tmp / "Biblioteca")
        self.app = Controller(self.settings, self.lib)

    def test_import_mac_format_and_folder_rename(self):
        key, category = uid(), uid()
        folder = self.lib.meetings / "2026-11-30-renomeada"
        doc = {"id": key, "folderName": "../pasta-antiga", "title": "Alinhamento", "createdAt": now(),
               "notesMD": "Ação prevista", "categoryID": category, "futureField": True,
               "transcript": [{"id": uid(), "speaker": "them", "start": 4, "end": 6, "text": "Orçamento."}]}
        save_json(folder / "meeting.json", doc)
        save_json(self.lib.root / "categories.json", [{"id": category, "name": "Time"}])
        lib = Library(self.lib.root)
        self.assertEqual(lib.list("orçamento")[0]["id"], key)
        lib.edit(key.lower(), lambda m: m.update(notesMD="Nota editada"))
        self.assertEqual(read_json(folder / "meeting.json")["folderName"], folder.name)
        self.assertTrue(lib.get(key)["futureField"])
        self.assertEqual((folder / "notes.md").read_text(encoding="utf-8"), "Nota editada")
        self.assertIn("Outros", (folder / "transcript.md").read_text(encoding="utf-8"))
        self.assertEqual(lib.categories[0]["id"], category)

    def test_missing_library_requires_recovery_instead_of_recreating_it(self):
        missing = self.tmp / "Disco desconectado"
        self.settings.save({"library": str(missing)})
        app = Controller(self.settings)
        self.addCleanup(app.shutdown)
        self.assertIn(str(missing), app.overview()["libraryProblem"])
        self.assertFalse(missing.exists())
        with self.assertRaises(ValueError):
            app.start()
        chosen = self.tmp / "Biblioteca restaurada"
        self.assertEqual(app.change_library(chosen)["libraryProblem"], "")
        self.assertTrue((chosen / ".anotai-library").is_file())

    def test_welcome_meeting_is_seeded_only_once(self):
        first = self.lib.seed_welcome()
        self.assertEqual(self.lib.get(first)["transcript"][0]["speaker"], "them")
        self.lib.delete(first)
        self.assertIsNone(self.lib.seed_welcome())

    def test_independent_simultaneous_edits(self):
        key = self.lib.create()["id"]
        with ThreadPoolExecutor(2) as pool:
            edits = [pool.submit(self.app.edit, key, k, v) for k, v in (("title", "Manual"), ("notesMD", "Ação"))]
            for f in edits:
                f.result()
        self.settings.keys["groq"] = ["local-test"]
        with patch.object(ai, "complete", return_value="## Resumo\nAção"):
            self.app.summarize(key)
        self.assertEqual(self.lib.get(key)["title"], "Manual")
        self.assertIn("Ação", self.lib.get(key)["enhancedMD"])

    def test_categories_templates_and_safe_copy(self):
        cat = self.lib.category("Pesquisa")
        key = self.lib.create(category_id=cat)["id"]
        self.lib.save_template("Temas", "Objetivo\nPróximos passos")
        self.assertEqual(len(self.lib.templates()), 7)
        self.lib.category("", cat)
        self.assertIsNone(self.lib.get(key)["categoryID"])
        self.app.change_library(self.tmp / "Cópia", copy=True)
        self.assertEqual(self.app.library.get(key)["id"], key)
        self.assertTrue(self.lib.folder(key).exists())
        self.app.change_library(self.lib.root, copy=True)
        self.assertEqual([m["id"] for m in self.app.library.list()], [key])

    def test_deletion_preserves_audio_in_trash(self):
        key = self.lib.create()["id"]
        (self.lib.folder(key) / "mic.wav").write_bytes(b"audio")
        self.app.delete(key)
        self.assertEqual(self.lib.list(), [])
        self.assertEqual(next((self.lib.root / "Lixeira").glob("*/mic.wav")).read_bytes(), b"audio")

    def test_interrupted_library_copy_can_be_retried(self):
        key = self.lib.create("Origem")["id"]
        dest = self.tmp / "Destino"
        with patch("anotai.library.shutil.copytree", side_effect=OSError("disco cheio")):
            with self.assertRaises(OSError):
                self.app.change_library(dest, copy=True)
        self.assertEqual(list(dest.iterdir()), [])
        self.assertIs(self.app.library, self.lib)
        self.app.change_library(dest, copy=True)
        self.assertEqual(self.app.library.get(key)["title"], "Origem")

    def test_tracks_resample_and_emit_independent_offsets(self):
        chunks = []
        with ExitStack() as stack:
            for filename, channels in (("mic.wav", 1), ("system.wav", 2)):
                t = audio.Track(self.tmp / filename, 48000, channels, 1, lambda *args: chunks.append(args), stack)
                t.write(array("h", [400] * channels * 48000).tobytes(), 1)
                t.silence_to(24000)
                t.emit(final=True)
        for name in audio.TRACKS.values():
            parts = [(s, n) for p, s, n in chunks if p.name == name]
            self.assertEqual(parts, [(0, 16000), (16000, 8000)])
            with wave.open(str(self.tmp / name), "rb") as w:
                self.assertEqual((w.getnchannels(), w.getframerate(), w.getnframes()), (1, 16000, 24000))
                w.setpos(16000)
                self.assertEqual(w.readframes(8000), bytes(16000))

    def test_pause_resume_stops_device_and_excludes_pause(self):
        class Stream:
            active = False
            def start_stream(self): self.active = True
            def stop_stream(self): self.active = False
            def is_active(self): return self.active
            def close(self): self.active = False
        device = {"index": 0, "defaultSampleRate": 16000, "maxInputChannels": 1}
        pa = MagicMock()
        pa.get_default_input_device_info.return_value = device
        pa.open.return_value = stream = Stream()
        context = MagicMock()
        context.__enter__.return_value = pa
        module = types.SimpleNamespace(PyAudio=lambda: context, paInt16=8, paContinue=0)
        cfg = self.settings.snapshot() | {"systemAudio": False}
        c = audio.Capture(self.tmp, cfg, lambda *args: None)
        with patch.dict(sys.modules, {"pyaudiowpatch": module}), patch("anotai.audio.time.monotonic") as clock:
            clock.return_value = 2
            c.start()
            clock.return_value = 3
            c.pause()
            self.assertFalse(stream.active)
            clock.return_value = 14
            self.assertEqual(c.elapsed(), 1)
            c.resume()
            self.assertTrue(stream.active)
            clock.return_value = 15
            self.assertEqual(c.stop(), 2)
        self.assertFalse((self.tmp / "system.wav").exists())
        with wave.open(str(self.tmp / "mic.wav"), "rb") as wav:
            self.assertEqual(wav.getnframes(), 32000)

    def test_transcription_silence_source_and_offset(self):
        sample = array("h", [0]*16000 + [1500]*16000).tobytes()
        path = self.tmp / "system.wav"
        path.write_bytes(transcription.wav_data(sample))
        with patch.object(transcription, "_local", return_value=[(0, .5, "Primeiro"), (.5, 1, "[música]")]) as local:
            self.assertEqual(transcription.transcribe(self.settings, self.settings.snapshot(), path, 0, 16000), [])
            local.assert_not_called()
            out = transcription.transcribe(self.settings, self.settings.snapshot(), path, 16000, 16000)
        self.assertEqual([(s["speaker"], s["start"], s["end"], s["text"]) for s in out], [("them", 1, 1.5, "Primeiro")])

    def test_failed_retranscription_keeps_existing_transcript(self):
        key = self.lib.create()["id"]
        old = [{"id": uid(), "speaker": "me", "start": 0, "end": 1, "text": "Anterior"}]
        self.lib.edit(key, lambda m: m.update(transcript=old))
        (self.lib.folder(key) / "mic.wav").write_bytes(transcription.wav_data(bytes(32000)))
        with patch.object(transcription, "ready", return_value=True), patch.object(transcription, "transcribe", side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                self.app.retranscribe(key)
        self.assertEqual(self.lib.get(key)["transcript"], old)

    def test_resume_keeps_meeting_and_aligns_audio_when_system_capture_changes(self):
        def pcm(value, seconds):
            return array("h", [value] * (audio.RATE * seconds)).tobytes()

        class FakeCapture:
            def __init__(self, folder, cfg, submit):
                self.folder, self.submit = folder, submit
                self.tracks = {"me": None, **({"them": None} if cfg["systemAudio"] else {})}

            def start(self):
                pass

            def status(self):
                return {"seconds": 1}

            def stop(self):
                self.error = ""
                for speaker in self.tracks:
                    path = self.folder / audio.TRACKS[speaker]
                    path.write_bytes(transcription.wav_data(pcm(1500 if speaker == "me" else 1600, 1)))
                    self.submit(path, 0, audio.RATE)
                return 1

        self.settings.save({"autoEnhance": False})
        for had_system in (False, True):
            with self.subTest(had_system=had_system):
                key = self.lib.create()["id"]
                folder = self.lib.folder(key)
                original = {"durationSeconds": 2, "notesMD": "Nota", "enhancedMD": "Resumo",
                            "chat": [{"role": "user", "text": "Pergunta anterior"}],
                            "transcript": [{"speaker": "me", "start": 0, "end": 1, "text": "Anterior"}]}
                self.lib.edit(key, lambda m: m.update(original))
                (folder / "mic.wav").write_bytes(transcription.wav_data(pcm(1200, 2)))
                if had_system:
                    (folder / "system.wav").write_bytes(transcription.wav_data(pcm(1300, 2)))
                with patch.object(audio, "Capture", FakeCapture), patch.object(transcription, "ready", return_value=True), \
                        patch.object(transcription, "_local", return_value=[(0, .5, "Retomada")]):
                    with self.app.job("transcrição:" + key):
                        with self.assertRaisesRegex(ValueError, "retranscrição"):
                            self.app.start(meeting_id=key.lower())
                    self.assertEqual(self.app.start(meeting_id=key, system_audio=not had_system), key)
                    self.assertEqual(self.app.status()["seconds"], 3)
                    with self.assertRaisesRegex(ValueError, "em andamento"):
                        self.app.start(meeting_id=key)
                    with self.assertRaisesRegex(ValueError, "Finalize"):
                        self.app.retranscribe(key)
                    self.app.stop()
                    self.assertTrue(self.app.finalized.wait(5))

                doc = self.lib.get(key)
                self.assertEqual(doc["durationSeconds"], 3)
                for field in ("notesMD", "enhancedMD", "chat"):
                    self.assertEqual(doc[field], original[field])
                self.assertEqual(doc["transcript"][0], original["transcript"][0])
                self.assertTrue(all(s["start"] == 2 and s["end"] == 2.5 for s in doc["transcript"][1:]))
                self.assertEqual(len(doc["transcript"]), 2 if had_system else 3)
                for name, expected in (("mic.wav", pcm(1200, 2) + pcm(1500, 1)),
                                       ("system.wav", pcm(1300, 2) + pcm(0, 1) if had_system
                                        else pcm(0, 2) + pcm(1600, 1))):
                    with audio.open_track(folder / name) as saved:
                        self.assertEqual(saved.getnframes(), 3 * audio.RATE)
                        self.assertEqual(saved.readframes(3 * audio.RATE), expected)
                self.assertFalse(list(folder.glob(".retomada-*")))

    def test_resume_start_failure_leaves_saved_material_intact(self):
        key = self.lib.create("Anterior")["id"]
        folder = self.lib.folder(key)
        track = folder / "mic.wav"
        an_audio = transcription.wav_data(bytes(audio.RATE * 2))
        track.write_bytes(an_audio)
        before = (folder / "meeting.json").read_bytes()
        with patch.object(audio.Capture, "start", side_effect=OSError("Sem microfone")):
            with self.assertRaisesRegex(OSError, "Sem microfone"):
                self.app.start(meeting_id=key)
        self.assertIsNone(self.app.recording)
        self.assertEqual(track.read_bytes(), an_audio)
        self.assertEqual((folder / "meeting.json").read_bytes(), before)
        self.assertFalse(list(folder.glob(".retomada-*")))

    def test_retrying_a_partial_audio_commit_never_appends_twice(self):
        folder = self.tmp / "audio"
        session = folder / "session"
        session.mkdir(parents=True)
        sample = transcription.wav_data(bytes(audio.RATE * 2))
        for name in audio.TRACKS.values():
            (folder / name).write_bytes(sample)
            (session / name).write_bytes(sample)
        replace = os.replace

        def interrupted(source, target):
            if Path(target) == folder / "system.wav":
                raise PermissionError("Faixa ocupada")
            replace(source, target)

        with patch.object(audio.os, "replace", side_effect=interrupted):
            with self.assertRaisesRegex(PermissionError, "Faixa ocupada"):
                audio.append_recording(folder, session, audio.RATE, 1)
        self.assertEqual(audio.append_recording(folder, session, audio.RATE, 1), 2)
        for name in audio.TRACKS.values():
            with audio.open_track(folder / name) as saved:
                self.assertEqual(saved.getnframes(), audio.RATE * 2)

    def test_quick_prompts_persist_a_saved_empty_list(self):
        prompts = self.settings.snapshot()["quickPrompts"]
        self.assertEqual(prompts[0], LAST_FIVE_MINUTES)
        new = {"id": "custom", "title": "  Ações  ", "prompt": "Quais ações?"}
        self.settings.save({"quickPrompts": [new, {**prompts[0], "title": "Trecho recente"}]})
        loaded = Settings(self.settings.directory).snapshot()["quickPrompts"]
        self.assertEqual(loaded, [{**new, "title": "Ações"}, {**LAST_FIVE_MINUTES, "title": "Trecho recente"}])
        self.settings.save({"quickPrompts": []})
        self.assertEqual(Settings(self.settings.directory).snapshot()["quickPrompts"], [])

    def test_recent_prompt_uses_only_transcript_in_window_and_keeps_draft(self):
        key = self.lib.create()["id"]
        self.lib.edit(key, lambda m: m.update(durationSeconds=600, notesMD="Nota privada",
                      enhancedMD="Resumo antigo", chatDraft="Meu rascunho", transcript=[
                          {"speaker": "me", "start": 298, "end": 300, "text": "Fora do intervalo"},
                          {"speaker": "them", "start": 300, "end": 303, "text": "Ação recente"},
                          {"speaker": "me", "start": 595, "end": 600, "text": "Última decisão"}]))
        shortcut = LAST_FIVE_MINUTES["id"]
        with patch.object(ai, "complete", return_value="Relato") as complete:
            doc = self.app.ask(key, "", shortcut)
        context = complete.call_args.args[2][0]["text"]
        self.assertIn("5:00 e 10:00", context)
        self.assertIn("Ação recente", context)
        self.assertIn("Última decisão", context)
        self.assertNotIn("Fora do intervalo", context)
        self.assertNotIn("Nota privada", context)
        self.assertNotIn("Resumo antigo", context)
        self.assertEqual(doc["chatDraft"], "Meu rascunho")

        self.app.recording = key
        self.app.recording_offset = 600 * audio.RATE
        self.app.capture = types.SimpleNamespace(elapsed=lambda: 301)
        with patch.object(ai, "complete") as complete:
            doc = self.app.ask(key, "", shortcut)
            complete.assert_not_called()
        self.assertIn("Ainda não há transcrição disponível entre 10:01 e 15:01", doc["chat"][-1]["text"])

    def test_whisper_windows_paths_preserve_accents_spaces_and_unicode(self):
        from subprocess import CompletedProcess
        settings = Settings(self.tmp / "Usuários e reuniões 日本")
        model = transcription.model_file(settings, "base")
        model.parent.mkdir(parents=True)
        model.touch()
        def check(args, *, cwd, **kwargs):
            self.assertEqual(args[1:], ["@args.txt"])
            options = (Path(cwd) / "args.txt").read_text(encoding="utf-8").splitlines()
            self.assertEqual(options[1], str(model.resolve()))
            self.assertTrue((Path(cwd) / options[3]).is_file())
            save_json(Path(cwd) / "resultado.json", {"transcription": []})
            return CompletedProcess(args, 0, b"", b"")
        with patch.object(transcription, "binary", return_value="whisper-cli.exe"), patch.object(sys, "platform", "win32"), \
                patch.object(transcription.subprocess, "run", side_effect=check):
            self.assertEqual(transcription._local(settings, settings.snapshot(), b"audio"), [])

    def test_assistant_reply_stays_in_original_conversation(self):
        a = self.app.conversation("new")["selectedID"]
        def switch(*args):
            self.app.conversation("new", text="Outro assunto")
            return "Próximo passo", ["list_meetings"]
        with patch.object(assistant, "ask", side_effect=switch):
            archive = self.app.assistant(a, "Qual a ação?")
        self.assertNotEqual(archive["selectedID"], a)
        self.assertEqual(archive["conversations"][0]["messages"], [])
        self.assertEqual(archive["conversations"][1]["messages"][-1]["text"], "Próximo passo")
        self.assertEqual(archive["conversations"][1]["messages"][-1]["toolsUsed"], ["list_meetings"])

    def test_assistant_tool_round_trip_and_retry(self):
        self.settings.keys["groq"] = ["local-test"]
        for n in range(6):
            self.lib.create(f"Reunião {n}")
        conversation = self.app.conversation("new")["selectedID"]
        tool_turn = {"choices": [{"message": {"role": "assistant", "content": None, "tool_calls": [
            {"id": "r1", "type": "function", "function": {"name": "list_meetings", "arguments": '{"limit":6}'}}
        ]}}]}
        def respond(_url, **request):
            latest = request["json"]["messages"][-1]
            if latest["role"] == "user":
                return tool_turn
            self.assertEqual(latest["tool_call_id"], "r1")
            self.assertEqual(json.loads(latest["content"])["returned_count"], 6)
            return {"choices": [{"message": {"role": "assistant", "content": "Houve seis reuniões."}}]}
        with patch.object(ai, "post", side_effect=RuntimeError("serviço indisponível")):
            first = self.app.assistant(conversation, "Quais foram as seis últimas reuniões?")["conversations"][0]
        self.assertEqual(len(first["messages"]), 1)
        self.assertIn("serviço indisponível", first["responseError"])
        with patch.object(ai, "post", side_effect=respond):
            saved = self.app.assistant(conversation, "", retry=True)["conversations"][0]
        self.assertEqual([m["role"] for m in saved["messages"]], ["user", "assistant"])
        self.assertEqual(saved["messages"][1]["toolsUsed"], ["list_meetings"])
        self.assertFalse(saved["responseError"])

    def test_merge_preserves_existing_meetings_and_keeps_conflicts(self):
        original_id = self.lib.create("Conflito")["id"]
        source = self.tmp / "Cópia de origem"
        self.lib.copy_to(source)
        incoming = Library(source)
        incoming.edit(original_id, lambda m: m.update(notesMD="Nota do Mac"))
        other_id = incoming.create("Outra")["id"]
        self.app.import_library(incoming.root)
        self.assertEqual(self.app.library.get(original_id)["notesMD"], "")
        self.assertEqual(self.app.library.get(other_id)["title"], "Outra")
        self.assertEqual(next(self.lib.root.glob("Backups de migração/*/meetings/*/notes.md")).read_text(encoding="utf-8"), "Nota do Mac")

    def test_obsidian_export_groups_transcript_and_preserves_optional_content(self):
        entry = self.lib.create("Projeto")
        entry.update(notesMD="Revisão", enhancedMD="## Resumo", durationSeconds=65,
                     transcript=[{"speaker":"me","start":0,"end":1,"text":"Frase"},
                                 {"speaker":"me","start":2,"end":3,"text":"continua"},
                                 {"speaker":"them","start":4,"end":5,"text":"Outra voz"}])
        short = obsidian_markdown(entry)
        complete = obsidian_markdown(entry, include_transcript=True)
        self.assertTrue(short.startswith("---\ntipo: reuniao"))
        self.assertIn('duracao: "1 min"', short)
        self.assertNotIn("Transcrição Completa", short)
        self.assertIn("[0:00] **Eu:** Frase continua", complete)
        self.assertIn("[0:04] **Outros:** Outra voz", complete)

    def test_echo_reduction_only_filters_correlated_output(self):
        import random
        noise = random.Random(1)
        samples = [noise.randint(-5000, 5000) for _ in range(3200)]
        echo = audio.EchoReduction()
        echo.feed(0, array("h", samples).tobytes())
        far = array("h", [int(n * .6) for n in samples[400:1200]]).tobytes()
        near = array("h", [noise.randint(-4500,4500) for _ in range(800)]).tobytes()
        self.assertLess(audio.audioop.rms(echo.filter(800, far), 2), audio.audioop.rms(far, 2) / 4)
        self.assertEqual(echo.filter(800, near), near)

    def test_mcp_normal_entry_points(self):
        protocol = Protocol(self.app)
        def rpc(method, **params):
            return protocol.reply({"jsonrpc": "2.0", "id": "1", "method": method, "params": params})["result"]
        self.assertEqual(len(rpc("tools/list")["tools"]), len(TOOLS))
        doc = json.loads(rpc("tools/call", name="create_meeting", arguments={"title":"Projeto", "notes":"Entrega"})["content"][0]["text"])
        key = doc["id"]
        protocol.tool("update_notes", {"id":key, "notes":"Hoje", "append":True})
        self.assertEqual(self.lib.get(key)["notesMD"], "Entrega\nHoje")
        content = rpc("resources/read", uri="anotai://meetings/" + key)["contents"]
        self.assertEqual(json.loads(content[0]["text"])["title"], "Projeto")
        self.assertTrue(rpc("tools/call", name="get_meeting", arguments={"id":"inexistente"})["isError"])

    def test_mcp_http_stream_and_rest_use_the_same_library(self):
        server = LocalServer(self.app)
        try:
            server.start(0, require_auth=True)
        except PermissionError:
            self.skipTest("O ambiente bloqueia sockets locais.")
        self.addCleanup(server.close)
        doc = self.lib.create("Reunião de teste")
        rest = HTTPConnection("127.0.0.1", server.port, timeout=3)
        sse = HTTPConnection("127.0.0.1", server.port, timeout=3)
        self.addCleanup(rest.close)
        self.addCleanup(sse.close)
        rest.request("GET", "/status")
        reply = rest.getresponse()
        self.assertEqual(reply.status, 403)
        reply.read()
        headers = {"Authorization": "Bearer " + server.token, "Content-Type": "application/json"}
        rest.request("GET", "/api/meetings/" + doc["id"], headers=headers)
        self.assertEqual(json.loads(rest.getresponse().read())["id"], doc["id"])
        sse.request("GET", "/sse", headers=headers)
        stream = sse.getresponse()
        self.assertEqual(stream.headers["Content-Type"], "text/event-stream")
        self.assertEqual(stream.readline(), b"event: endpoint\n")
        endpoint = stream.readline().decode().removeprefix("data: ").strip()
        self.assertEqual(stream.readline(), b"\n")
        payload = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
        rest.request("POST", endpoint, json.dumps(payload), headers)
        self.assertEqual(rest.getresponse().status, 202)
        self.assertEqual(stream.readline(), b"event: message\n")
        self.assertEqual(len(json.loads(stream.readline()[6:])["result"]["tools"]), len(TOOLS))

    def test_key_storage_and_redaction(self):
        fake = lambda value, decrypt=False: bytes(byte ^ 73 for byte in value)
        with patch("anotai.settings.crypt", side_effect=fake):
            self.settings.save({}, {"groq": "secret-1\nsecret-2\nsecret-1"})
            self.assertNotIn("secret-", self.settings.path.read_text(encoding="utf-8"))
            s = Settings(self.settings.directory)
            self.assertEqual(s.stt_keys("groq"), ["secret-1","secret-2"])
            self.assertNotIn("secret-", json.dumps(s.snapshot()))
            s.save({"openaiURL": "https://example.invalid/v1"}, {"openai":"custom-key"})
            self.assertEqual(s.stt_keys("openai"), [])

    def test_update_rejects_missing_runtime_and_unsafe_path(self):
        for name in ("AnotAI.exe", "../fora"):
            archive = self.tmp / "package.zip"
            with zipfile.ZipFile(archive, "w") as z:
                z.writestr(name, b"test")
            with self.assertRaises(updater.UpdateError):
                updater.extract_package(archive, self.tmp / "stage", "v1.0.0")
            self.assertFalse((self.tmp / "stage").exists())

    def test_pin_and_quick_notes_window_lifecycle(self):
        import sys
        from types import SimpleNamespace
        from anotai.desktop import Bridge

        class Event:
            def __init__(self):
                self.handlers = []
            def __iadd__(self, fn):
                self.handlers.append(fn)
                return self
            def fire(self, *args):
                for fn in list(self.handlers):
                    fn(*args)

        class FakeWindow:
            def __init__(self, title, url, **kw):
                self.title, self.url, self.kw = title, url, kw
                self.x, self.y = kw.get("x", 100), kw.get("y", 100)
                self.width, self.height = kw.get("width", 232), kw.get("height", 44)
                self.events = SimpleNamespace(closed=Event(), closing=Event(), moved=Event(),
                                              loaded=SimpleNamespace(is_set=lambda: True))
                self.scripts = []
                self.destroyed = False
            def get_current_url(self):
                return self.url
            def run_js(self, script):
                self.scripts.append(script)
            def evaluate_js(self, script):
                return script == "Boolean(window.closeQuickNotes)"
            def destroy(self):
                self.destroyed = True
                self.events.closed.fire()

        created = []
        screen = SimpleNamespace(x=0, y=0, width=1920, height=1080,
                                 frame=SimpleNamespace(Left=0, Top=0, Right=1920, Bottom=1040))
        fake_webview = SimpleNamespace(
            screens=[screen],
            create_window=lambda title, url, **kw: created.append(FakeWindow(title, url, **kw)) or created[-1],
        )
        doc = self.lib.create("Reunião ao vivo")
        self.app.recording = doc["id"]
        self.app.capture = SimpleNamespace(status=lambda: {"paused": False, "sources": ["me"], "seconds": 5})
        bridge = Bridge(self.app, SimpleNamespace())
        bridge._win = FakeWindow("anotAI", "http://127.0.0.1:9999/index.html", x=50, y=50)

        with patch.dict(sys.modules, {"webview": fake_webview}), patch.object(bridge, "_app_has_focus") as focus:
            focus.return_value = True
            bridge._sync_overlays()
            self.assertFalse(created)
            focus.return_value = False
            bridge._sync_overlays()
            self.assertEqual(len(created), 1)
            self.assertTrue(created[0].url.endswith("/pin.html"))
            self.assertFalse(created[0].kw.get("focus"))
            self.assertFalse(created[0].kw.get("transparent"))
            self.assertTrue(created[0].kw.get("background_color"))
            self.assertFalse(bridge.call("pinStatus")["value"]["quickNotes"])
            self.assertTrue(bridge.call("pinNotes", {"open": True})["ok"])
            self.assertEqual(len(created), 2)
            self.assertTrue(created[1].url.endswith("/pin.html#notes"))
            self.assertTrue(bridge.call("pinStatus")["value"]["quickNotes"])
            # Second toggle requests graceful JS flush/close instead of opening a duplicate window
            self.assertTrue(bridge.call("pinNotes", {"open": True})["ok"])
            self.assertEqual(len(created), 2)
            self.assertEqual(created[1].scripts, ["window.closeQuickNotes()"])
            self.assertTrue(bridge.call("pinNotes", {"open": False})["ok"])
            self.assertTrue(created[1].destroyed)
            self.assertFalse(bridge.call("pinStatus")["value"]["quickNotes"])
            self.assertTrue(bridge.call("pinNotes", {"open": True})["ok"])
            self.assertEqual(len(created), 3)
            focus.return_value = True
            bridge._sync_overlays()
            self.assertTrue(created[0].destroyed)
            self.assertFalse(created[2].destroyed)
            self.assertEqual(created[2].scripts, ["window.closeQuickNotes()"])
            self.assertTrue(bridge.call("pinNotes", {"open": False})["ok"])
            self.assertTrue(created[2].destroyed)
            focus.return_value = False
            bridge._sync_overlays()
            self.assertEqual(len(created), 4)

    def test_export_dialog_saves_complete_markdown(self):
        from anotai.desktop import Bridge

        doc = self.lib.create("Decisão: reunião")
        self.lib.edit(doc["id"], lambda m: m.update(notesMD="Anotação", enhancedMD="## Resumo",
                      transcript=[{"speaker": "me", "start": 1, "end": 2, "text": "Texto da transcrição"}]))
        output = self.tmp / "exportada"
        dialog = MagicMock(return_value=(str(output),))
        bridge = Bridge(self.app, None)
        bridge._win = types.SimpleNamespace(create_file_dialog=dialog)
        with patch.dict(sys.modules, {"webview": types.SimpleNamespace(SAVE_DIALOG="save")}):
            self.assertEqual(bridge.call("export", {"id": doc["id"]}), {"ok": True, "value": True})
        dialog.assert_called_once_with("save", save_filename="Decisão reunião.md", file_types=("Markdown (*.md)",))
        markdown = output.with_suffix(".md").read_text(encoding="utf-8")
        for expected in ("## Resumo", "Anotação", "Texto da transcrição"):
            self.assertIn(expected, markdown)

    def test_ui_equalizer_is_fixed_and_meeting_chat_title_matches(self):
        import shutil
        import subprocess

        ui_dir = Path(__file__).resolve().parents[1] / "ui"
        html = (ui_dir / "index.html").read_text(encoding="utf-8")
        self.assertLess(html.index('data-tab="chat">Perguntar à IA'), html.index('data-tab="transcript">Transcrição'))

        node = shutil.which("node")
        if not node:
            self.skipTest("Node.js indisponível para testar presentation.js")

        script = """
        const fs = require('fs');
        const vm = require('vm');
        const code = fs.readFileSync(process.argv[1], 'utf8');
        const ctx = {};
        vm.runInNewContext(code, ctx);
        const silence = ctx.equalizerBarLevels([0.5, 0.2, 0.0], 16);
        const compactSilence = ctx.equalizerBarLevels([0.5, 0.0], 9);
        const sameCurrentA = ctx.equalizerBarLevels([0.9, 0.1, 0.1, 0.45], 16);
        const sameCurrentB = ctx.equalizerBarLevels([0.0, 0.1, 0.1, 0.45], 16);
        const active = ctx.equalizerBarLevels([0.2, 0.3, 0.6], 16);
        console.log(JSON.stringify({silence, compactSilence, sameCurrentA, sameCurrentB, active}));
        """
        out = subprocess.check_output([node, "-e", script, str(ui_dir / "presentation.js")], text=True)
        data = json.loads(out)
        self.assertEqual(data["silence"], [0] * 16)
        self.assertEqual(data["compactSilence"], [0] * 9)
        self.assertEqual(data["sameCurrentA"], data["sameCurrentB"])
        self.assertEqual(len(data["active"]), 16)
        self.assertTrue(all(0.08 <= v <= 1.0 for v in data["active"]))
        self.assertGreater(max(data["active"][6:10]), min(data["active"][0], data["active"][-1]))
