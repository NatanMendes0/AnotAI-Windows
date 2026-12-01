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
from .library import save_json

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
    def __init__(self, controller):
        self.app = controller

    def tool(self, name, args):
        if name not in TOOLS or not isinstance(args, dict):
            raise ValueError("Ferramenta ou argumentos inválidos.")
        _, fields, required = TOOLS[name]
        types = {"string": str, "integer": int, "boolean": bool}
        if any(k not in args for k in required) or any(k not in fields or type(v) is not types[fields[k]] for k, v in args.items()):
            raise ValueError("Os argumentos não correspondem à ferramenta.")
        app, lib = self.app, self.app.library
        key = args.get("id", "")
        category = args.get("category", "")
        cid = next((c["id"] for c in lib.categories if category.casefold() in (c["id"].casefold(), c["name"].casefold())), None)
        if category and cid is None:
            raise ValueError("Categoria não encontrada.")
        if name in ("list_meetings", "search_meetings"):
            rows = lib.list(args.get("query", args.get("search", "")))
            return [r for r in rows if not cid or r["categoryID"] == cid][:max(0, args.get("limit", 50))]
        if name == "get_meeting":
            if not key:
                key = next((r["id"] for r in lib.list() if r["title"].casefold() == args.get("title", "").casefold()), "")
            doc = lib.get(key)
            if not args.get("include_transcript", True):
                doc.pop("transcript", None)
            return doc
        if name == "create_meeting":
            doc = lib.create(args.get("title", ""), cid)
            return lib.edit(doc["id"], lambda m: m.update(notesMD=args.get("notes", ""),
                            templateID=lib.template(args.get("template_id", "auto"))["id"]))
        if name == "update_notes":
            return lib.edit(key, lambda m: m.update(notesMD=(m["notesMD"] + "\n" if args.get("append") else "") + args["notes"]))
        if name == "set_enhanced_notes":
            return lib.edit(key, lambda m: m.update(enhancedMD=args["markdown"]))
        if name == "enhance_meeting":
            return app.summarize(key)
        if name == "delete_meeting":
            app.delete(key)
            return {"deleted": key}
        if name == "list_categories":
            return lib.categories
        if name == "create_category":
            return {"id": lib.category(args["name"])}
        if name == "list_templates":
            return lib.templates()
        if name == "get_recording_status":
            return app.status()
        if name == "start_recording":
            return {"id": app.start(cid, args.get("title", ""), args.get("capture_system_audio"))}
        if name == "stop_recording":
            return {"id": app.stop()}
        return lib.get(app.recording)["transcript"] if app.recording else []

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
                    data = self.app.library.list()
                elif uri == "anotai://status":
                    data = self.app.status()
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
                try:
                    doc = self.app.library.get(ref)
                except ValueError:
                    doc = self.tool("get_meeting", {"title": ref})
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
    def __init__(self, app):
        self.protocol = Protocol(app)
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
