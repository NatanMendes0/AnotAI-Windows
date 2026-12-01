"""Local MCP tools over newline-delimited stdio or stateless Streamable HTTP."""
from __future__ import annotations

import hmac
import json
import os
import queue
import secrets
import sys
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlsplit

from . import VERSION, ai
from .library import clock, meeting_details, save_json, transcript_text

TOOLS = {
    "list_meetings": ("Listar reuniões por data.", {"category": "string", "search": "string", "limit": "integer"}, []),
    "search_meetings": ("Buscar nas notas, títulos e transcrições.", {"query": "string", "limit": "integer"}, ["query"]),
    "get_meeting": ("Ler uma reunião por ID ou título.", {"id": "string", "title": "string", "include_transcript": "boolean"}, []),
    "create_meeting": ("Criar uma reunião de texto.", {"title": "string", "notes": "string", "category": "string", "template_id": "string"}, []),
    "update_notes": ("Substituir ou acrescentar notas.", {"id": "string", "notes": "string", "append": "boolean"}, ["id", "notes"]),
    "set_enhanced_notes": ("Salvar o resumo em Markdown.", {"id": "string", "markdown": "string"}, ["id", "markdown"]),
    "enhance_meeting": ("Gerar resumo com o provedor configurado.", {"id": "string"}, ["id"]),
    "delete_meeting": ("Mover uma reunião para a Lixeira da biblioteca.", {"id": "string"}, ["id"]),
    "list_categories": ("Listar as categorias.", {}, []),
    "create_category": ("Criar uma categoria.", {"name": "string"}, ["name"]),
    "list_templates": ("Listar os modelos de resumo.", {}, []),
    "get_recording_status": ("Consultar a gravação.", {}, []),
    "start_recording": ("Iniciar captura no computador.", {"category": "string", "title": "string", "capture_system_audio": "boolean"}, []),
    "stop_recording": ("Parar e salvar a gravação.", {}, []),
    "get_live_transcript": ("Ler a transcrição em andamento.", {}, []),
}
PROMPTS = {"summarize_meeting": "Resuma a reunião.", "extract_action_items": "Liste ações, responsáveis e prazos.",
           "meeting_prep": "Prepare a pauta do próximo encontro."}


def schema(name):
    desc, fields, required = TOOLS[name]
    return {"name": name, "description": desc, "inputSchema": {"type": "object", "additionalProperties": False,
            "properties": {k: {"type": v} for k, v in fields.items()}, "required": required}}


class Protocol:
    def __init__(self, controller, live=True):
        self.app = controller
        self.live = live

    def _find(self, ref):
        lib = self.app.library
        value = ref.strip().casefold()
        if not value:
            raise ValueError("Informe o ID, o título ou a pasta da reunião.")
        if value in lib.folders:
            return lib.get(value)
        for key, folder in lib.folders.items():
            if folder.name.casefold() == value:
                return lib.get(key)
        titles = lib.list()
        match = next((row for row in titles if row["title"].casefold() == value), None)
        if match is None:
            match = next((row for row in titles if value in row["title"].casefold()), None)
        if match is None:
            raise ValueError("Reunião não encontrada.")
        return lib.get(match["id"])

    def _category(self, doc):
        return next((c["name"] for c in self.app.library.categories if c["id"] == doc.get("categoryID")), "")

    @staticmethod
    def _segments(doc):
        return [{**s, "speaker_label": "Eu" if s["speaker"] == "me" else "Outros",
                 "time": f"[{clock(s['start'])} - {clock(s['end'])}]"} for s in doc["transcript"]]

    def _recording_status(self):
        s = self.app.status()
        if not self.live:
            return {"app_running": False, "is_recording": False, "is_paused": False}
        result = {"app_running": True, "is_recording": bool(s["meeting"] and not s["finalizing"]),
                  "is_paused": bool(s.get("paused")), "mic_level": s.get("levels", {}).get("me", 0),
                  "system_level": s.get("levels", {}).get("them", 0), "pending_chunks": s["pending"]}
        if s["meeting"]:
            doc = self.app.library.get(s["meeting"])
            result.update(meeting_id=doc["id"], meeting_title=doc["title"], meeting_duration=clock(s.get("seconds", 0)),
                          transcript_segment_count=len(doc["transcript"]))
        return result

    def _list(self, args):
        lib = self.app.library
        cat, query = args.get("category", "").strip().casefold(), args.get("search", "").strip().casefold()
        items = []
        for row in lib.list():
            if len(items) >= max(0, args.get("limit", 20)):
                break
            doc = lib.get(row["id"])
            category = self._category(doc)
            if cat and not (cat == str(doc.get("categoryID")).casefold() or cat in category.casefold()):
                continue
            if query and not (query in doc["title"].casefold() or query in doc["notesMD"].casefold()):
                continue
            date, _ = meeting_details(doc)
            items.append({"id": doc["id"], "folder": doc["folderName"], "title": doc["title"], "date": doc["createdAt"],
                          "formatted_date": date.strftime("%d/%m/%Y %H:%M"), "duration_seconds": doc["durationSeconds"],
                          "duration_formatted": clock(doc["durationSeconds"]), "category": category,
                          "has_transcript": bool(doc["transcript"]), "transcript_segments_count": len(doc["transcript"]),
                          "has_enhanced_notes": bool(doc["enhancedMD"]),
                          "notes_preview": doc["notesMD"][:120].replace("\n", " ")})
        return {"total_meetings": len(lib.folders), "returned_count": len(items), "meetings": items}

    def _search(self, args):
        query = args["query"].strip()
        if not query:
            raise ValueError("Informe o que deseja buscar.")
        matches = []
        for row in self.app.library.list(query):
            doc = self.app.library.get(row["id"])
            fields = {"titulo": doc["title"], "anotacoes": doc["notesMD"], "ata_aprimorada": doc["enhancedMD"] or "",
                      "transcricao": transcript_text(doc)}
            matched = [name for name, source in fields.items() if query.casefold() in source.casefold()]
            if not matched:
                continue
            text = fields[matched[-1]]
            start = max(0, text.casefold().find(query.casefold()) - 70)
            matches.append({"id": doc["id"], "folder": doc["folderName"], "title": doc["title"],
                            "created_at": doc["createdAt"], "duration_formatted": clock(doc["durationSeconds"]),
                            "category": self._category(doc), "matched_in": matched,
                            "context_snippet": text[start:start+170].replace("\n", " ")})
        return {"query": query, "total_matches": len(matches), "results": matches[:max(0, args.get("limit", 10))]}

    def tool(self, name, args):
        if name not in TOOLS or not isinstance(args, dict):
            raise ValueError("Ferramenta ou argumentos inválidos.")
        _, fields, required = TOOLS[name]
        types = {"string": str, "integer": int, "boolean": bool}
        if any(k not in args for k in required) or any(k not in fields or type(v) is not types[fields[k]] for k, v in args.items()):
            raise ValueError("Os argumentos não correspondem à ferramenta.")
        app, lib = self.app, self.app.library
        if name != "get_recording_status":
            app.require_library()
        ref = args.get("id", args.get("title", ""))
        if name == "list_meetings":
            return self._list(args)
        if name == "search_meetings":
            return self._search(args)
        category = args.get("category", "")
        cid = next((c["id"] for c in lib.categories if category.casefold() in (c["id"].casefold(), c["name"].casefold())), None)
        if category and cid is None:
            raise ValueError("Categoria não encontrada.")
        if name == "get_meeting":
            doc = self._find(ref)
            folder = lib.folder(doc["id"])
            response = {"id": doc["id"], "folder": doc["folderName"], "folder_path": str(folder),
                        "title": doc["title"], "created_at": doc["createdAt"], "duration_seconds": doc["durationSeconds"],
                        "duration_formatted": clock(doc["durationSeconds"]), "category": self._category(doc),
                        "template_id": doc["templateID"], "notes": doc["notesMD"], "enhanced_notes": doc["enhancedMD"] or "",
                        "has_mic_audio": (folder / "mic.wav").is_file(),
                        "has_system_audio": (folder / "system.wav").is_file(),
                        "transcript_summary": {"segment_count": len(doc["transcript"]), "has_transcript": bool(doc["transcript"])}}
            if args.get("include_transcript", True):
                response.update(transcript_markdown=transcript_text(doc), transcript_segments=self._segments(doc))
            return response
        if name == "create_meeting":
            doc = lib.create(args.get("title", ""), cid)
            doc = lib.edit(doc["id"], lambda m: m.update(notesMD=args.get("notes", ""),
                           templateID=lib.template(args.get("template_id", "auto"))["id"]))
            return {"message": "Reunião criada com sucesso.", "id": doc["id"], "folder": doc["folderName"],
                    "title": doc["title"], "template_id": doc["templateID"], "notes": doc["notesMD"]}
        if name in ("update_notes", "set_enhanced_notes", "enhance_meeting", "delete_meeting"):
            key = self._find(ref)["id"]
        if name == "update_notes":
            doc = lib.edit(key, lambda m: m.update(notesMD=(m["notesMD"] + "\n" if args.get("append") else "") + args["notes"]))
            return {"message": "Anotações atualizadas com sucesso.", "id": key, "title": doc["title"], "notes": doc["notesMD"]}
        if name == "set_enhanced_notes":
            doc = lib.edit(key, lambda m: m.update(enhancedMD=args["markdown"]))
            return {"message": "Resumo por IA salvo com sucesso.", "id": key, "title": doc["title"]}
        if name == "enhance_meeting":
            if not ai.configured(app.settings, app.settings.snapshot()):
                return {"status": "ai_not_configured_in_anotai", "id": key,
                        "message": "Use set_enhanced_notes para salvar um resumo produzido pelo seu assistente."}
            doc = app.summarize(key)
            return {"message": "Resumo por IA gerado e salvo.", "id": key,
                    "title": doc["title"], "enhanced_notes": doc["enhancedMD"]}
        if name == "delete_meeting":
            app.delete(key)
            return {"message": "Reunião movida para a Lixeira.", "id": key}
        if name == "list_categories":
            rows = lib.list()
            return {"categories": [{**c, "meeting_count": sum(m["categoryID"] == c["id"] for m in rows)} for c in lib.categories]}
        if name == "create_category":
            return {"id": lib.category(args["name"]), "name": args["name"].strip(), "message": "Categoria criada com sucesso."}
        if name == "list_templates":
            return {"templates": lib.templates()}
        if name == "get_recording_status":
            return self._recording_status()
        if not self.live:
            raise ValueError("Abra o anotAI para controlar ou consultar uma gravação ativa.")
        if name == "start_recording":
            key = app.start(cid, args.get("title", ""), args.get("capture_system_audio"))
            return {"meeting_id": key, "title": lib.get(key)["title"], "message": "Gravação iniciada."}
        if name == "stop_recording":
            if not app.capture:
                return {"message": "Nenhuma gravação estava em andamento."}
            key = app.stop()
            doc = lib.get(key)
            return {"meeting_id": key, "title": doc["title"], "duration_seconds": doc["durationSeconds"],
                    "duration_formatted": clock(doc["durationSeconds"]), "transcript_segment_count": len(doc["transcript"]),
                    "message": "Gravação encerrada."}
        if not app.recording:
            raise ValueError("Nenhuma gravação ativa.")
        doc = lib.get(app.recording)
        return {"meeting_id": doc["id"], "meeting_title": doc["title"], "segment_count": len(doc["transcript"]),
                "segments": self._segments(doc), "formatted_transcript": transcript_text(doc)}

    def reply(self, obj):
        if not isinstance(obj, dict) or obj.get("jsonrpc") != "2.0" or not isinstance(obj.get("method"), str):
            return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request"}}
        if "id" not in obj:
            return None
        method, args = obj["method"], obj.get("params", {})
        response = {"jsonrpc": "2.0", "id": obj["id"]}
        try:
            if method == "initialize":
                versions = ("2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25")
                requested = args.get("protocolVersion")
                result = {"protocolVersion": requested if requested in versions else versions[-1],
                          "serverInfo": {"name": "anotai", "version": VERSION},
                          "capabilities": {"tools": {}, "resources": {}, "prompts": {}}}
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {"tools": [schema(n) for n in TOOLS]}
            elif method == "tools/call":
                try:
                    data = self.tool(args["name"], args.get("arguments", {}))
                    result = {"content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False)}]}
                except Exception as exc:
                    result = {"content": [{"type": "text", "text": str(exc)}], "isError": True}
            elif method == "resources/list":
                result = {"resources": [{"name": n, "uri": "anotai://" + n, "mimeType": "application/json"}
                                        for n in ("meetings", "status")]}
            elif method == "resources/templates/list":
                result = {"resourceTemplates": [{"name": "Reunião", "uriTemplate": "anotai://meetings/{id}"}]}
            elif method == "resources/read":
                uri = args["uri"]
                if uri == "anotai://meetings":
                    data = self._list({})
                elif uri == "anotai://status":
                    data = self._recording_status()
                elif uri.startswith("anotai://meetings/"):
                    data = self.app.library.get(uri.rsplit("/", 1)[1])
                else:
                    raise ValueError("Recurso desconhecido.")
                result = {"contents": [{"uri": uri, "mimeType": "application/json", "text": json.dumps(data, ensure_ascii=False)}]}
            elif method == "prompts/list":
                result = {"prompts": [{"name": n, "description": d, "arguments": [{"name": "meeting_id", "required": True}]}
                                      for n, d in PROMPTS.items()]}
            elif method == "prompts/get":
                ref = args["arguments"]["meeting_id"]
                doc = self._find(ref)
                text = PROMPTS[args["name"]] + "\n\n" + ai.meeting_context(doc)
                result = {"messages": [{"role": "user", "content": {"type": "text", "text": text}}]}
            else:
                return {**response, "error": {"code": -32601, "message": "Method not found"}}
            response["result"] = result
        except (KeyError, TypeError, ValueError) as exc:
            response["error"] = {"code": -32602, "message": str(exc)}
        return response


@contextmanager
def instance_lock(directory):
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / "instance.lock").open("a+b") as file:
        file.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise RuntimeError("O AnotAI já está aberto. Para conectar um cliente, ative o servidor MCP no aplicativo.") from exc
        yield



REST = {
    ("GET", "/api/meetings"): "list_meetings",
    ("GET", "/api/meetings/{id}"): "get_meeting",
    ("POST", "/api/meetings/search"): "search_meetings",
    ("GET", "/api/recording/status"): "get_recording_status",
    ("POST", "/api/recording/start"): "start_recording",
    ("POST", "/api/recording/stop"): "stop_recording",
}


def openapi(addr, authentication):
    paths = {}
    for (method, route), name in REST.items():
        description, fields, required = TOOLS[name]
        operation = {"operationId": name, "summary": description,
                     "responses": {"200": {"description": "Resultado"}}}
        if method == "GET" and fields:
            if "{id}" in route:
                fields, required = {"id": "string"}, ["id"]
            operation["parameters"] = [
                {"name": field, "in": "path" if "{" + field + "}" in route else "query",
                 "required": field in required, "schema": {"type": typ}} for field, typ in fields.items()]
        if method == "POST" and fields:
            operation["requestBody"] = {"required": bool(required),
                                        "content": {"application/json": {"schema": schema(name)["inputSchema"]}}}
        paths[route] = {method.lower(): operation}
    value = {"openapi": "3.0.3", "info": {"title": "anotAI", "version": VERSION},
             "servers": [{"url": addr}], "paths": paths}
    if authentication:
        value.update(security=[{"bearer": []}], components={
            "securitySchemes": {"bearer": {"type": "http", "scheme": "bearer"}}})
    return value


class MCPHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send_json(self, code, obj=None):
        data = json.dumps(obj, ensure_ascii=False).encode() if obj is not None else b""
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def authorized(self):
        service = self.server.service
        host = self.headers.get("Host", "").lower()
        origin = self.headers.get("Origin")
        local_names = {f"localhost:{service.port}", f"127.0.0.1:{service.port}"}
        trusted_origin = origin is None or origin in ("http://" + host, "https://" + host)
        authorized_token = hmac.compare_digest(self.headers.get("Authorization", "").encode(),
                                                ("Bearer " + service.token).encode())
        valid = trusted_origin and (service.remote or host in local_names) and (
            authorized_token or not service.require_token and self.client_address[0] == "127.0.0.1")
        if not valid:
            self.send_json(403, {"error": "Acesso negado."})
        return valid

    def get_args(self, query):
        params = {name: values[0] for name, values in parse_qs(query).items()}
        if "limit" in params:
            params["limit"] = int(params["limit"])
        return params

    def do_GET(self):
        if not self.authorized():
            return
        service = self.server.service
        target = urlsplit(self.path)
        path = target.path
        try:
            if path == "/sse":
                return self.sse(service)
            if path == "/openapi.json":
                return self.send_json(200, openapi(service.local_url, service.require_token))
            if path in ("/", "/status"):
                return self.send_json(200, {"name": "anotAI", "version": VERSION, "status": service.protocol.app.status()})
            if path == "/mcp":
                return self.send_json(405)
            tool = REST.get(("GET", path))
            if tool:
                args = self.get_args(target.query) if path == "/api/meetings" else {}
                return self.send_json(200, service.protocol.tool(tool, args))
            if path.startswith("/api/meetings/"):
                ref = unquote(path.removeprefix("/api/meetings/"))
                lib = service.protocol.app.library
                args = {"id": next((key for key, folder in lib.folders.items() if folder.name == ref), ref)}
                return self.send_json(200, service.protocol.tool("get_meeting", args))
            self.send_json(404)
        except (KeyError, ValueError, TypeError) as exc:
            self.send_json(400, {"error": str(exc)})

    def do_POST(self):
        if not self.authorized():
            return
        service = self.server.service
        target = urlsplit(self.path)
        path = target.path
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 <= length <= 2 * 1024 * 1024:
                return self.send_json(413)
            if length and self.headers.get_content_type() != "application/json":
                return self.send_json(415)
            obj = json.loads(self.rfile.read(length)) if length else {}
            if path == "/mcp":
                result = service.protocol.reply(obj)
                return self.send_json(202 if result is None else 200, result)
            if path == "/message":
                session = parse_qs(target.query).get("sessionId", [""])[0]
                with service.lock:
                    mailbox = service.sessions.get(session)
                if mailbox is None:
                    return self.send_json(404, {"error": "Sessão SSE não encontrada."})
                result = service.protocol.reply(obj)
                if result is not None:
                    try:
                        mailbox.put_nowait(result)
                    except queue.Full:
                        return self.send_json(429, {"error": "A sessão SSE está ocupada."})
                return self.send_json(202)
            tool = REST.get(("POST", path))
            if path.startswith("/api/tools/"):
                tool = path.rsplit("/", 1)[-1]
            if tool:
                return self.send_json(200, service.protocol.tool(tool, obj))
            self.send_json(404)
        except (ValueError, KeyError, TypeError, RuntimeError) as exc:
            self.send_json(400, {"error": str(exc)})

    def sse(self, service):
        session, mailbox = secrets.token_urlsafe(24), queue.Queue(maxsize=32)
        with service.lock:
            if len(service.sessions) >= 32:
                return self.send_json(503)
            service.sessions[session] = mailbox
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            self.wfile.write(f"event: endpoint\ndata: /message?sessionId={session}\n\n".encode())
            self.wfile.flush()
            while service.http is self.server:
                try:
                    result = mailbox.get(timeout=10)
                except queue.Empty:
                    self.wfile.write(b": ping\n\n")
                else:
                    if result is None:
                        break
                    data = json.dumps(result, ensure_ascii=False)
                    self.wfile.write(f"event: message\ndata: {data}\n\n".encode())
                self.wfile.flush()
        except (BrokenPipeError, ConnectionError, TimeoutError):
            pass
        finally:
            with service.lock:
                service.sessions.pop(session, None)


class LocalServer:
    def __init__(self, app, live=True):
        self.protocol = Protocol(app, live)
        self.path = app.settings.directory / "mcp-session.json"
        self.http = None
        self.token = ""
        self.address = ""
        self.port = None
        self.remote = False
        self.require_token = True
        self.sessions = {}
        self.lock = threading.RLock()

    @property
    def clients(self):
        with self.lock:
            return len(self.sessions)

    @property
    def local_url(self):
        return f"http://127.0.0.1:{self.port}"

    def start(self, port, require_auth=True, remote=False):
        self.close()
        self.token = secrets.token_urlsafe(32)
        self.remote, self.require_token = remote, require_auth or remote
        bind = "0.0.0.0" if remote else "127.0.0.1"
        http = ThreadingHTTPServer((bind, port), MCPHandler)
        http.service = self
        self.port = http.server_port
        self.address = f"http://{bind}:{self.port}"
        try:
            save_json(self.path, {"port": self.port, "token": self.token})
        except OSError:
            http.server_close()
            self.token = self.address = ""
            raise
        self.http = http
        threading.Thread(target=http.serve_forever, daemon=True).start()

    def close(self):
        if self.http:
            http, self.http = self.http, None
            with self.lock:
                for client in self.sessions.values():
                    try:
                        client.put_nowait(None)
                    except queue.Full:
                        pass
                self.sessions.clear()
            http.shutdown()
            http.server_close()
            self.token = self.address = ""
            self.path.unlink(missing_ok=True)


def stdio(respond):
    for line in sys.stdin.buffer:
        try:
            result = respond(json.loads(line))
        except ValueError:
            result = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}
        if result is not None:
            sys.stdout.buffer.write(json.dumps(result, ensure_ascii=False).encode() + b"\n")
            sys.stdout.buffer.flush()
