"""Local MCP tools over newline-delimited stdio or stateless Streamable HTTP."""
from __future__ import annotations

import hmac
import json
import os
import secrets
import sys
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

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


class LocalServer:
    def __init__(self, app):
        self.protocol = Protocol(app)
        self.path = app.settings.directory / "mcp-session.json"
        self.http = None
        self.token = ""

    def start(self, port):
        self.close()
        service = self
        token = secrets.token_urlsafe(32)
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def send_json(self, code, obj=None):
                data = json.dumps(obj, ensure_ascii=False).encode() if obj is not None else b""
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def authorized(self):
                host = self.headers.get("Host", "")
                origin = self.headers.get("Origin")
                valid = (host in (f"127.0.0.1:{port}", f"localhost:{port}") and
                         (origin is None or origin == "http://" + host) and
                         hmac.compare_digest(self.headers.get("Authorization", ""), "Bearer " + token))
                if not valid:
                    self.send_json(403, {"error": "Acesso negado."})
                return valid

            def do_POST(self):
                if not self.authorized():
                    return
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                    if not 0 < length <= 2 * 1024 * 1024:
                        return self.send_json(413)
                    if self.headers.get_content_type() != "application/json":
                        return self.send_json(415)
                    obj = json.loads(self.rfile.read(length))
                    if self.path == "/mcp":
                        result = service.protocol.reply(obj)
                        self.send_json(202 if result is None else 200, result)
                    elif self.path.startswith("/api/tools/"):
                        self.send_json(200, service.protocol.tool(self.path.split("/")[-1], obj))
                    else:
                        self.send_json(404)
                except (ValueError, KeyError, TypeError, RuntimeError) as exc:
                    self.send_json(400, {"error": str(exc)})

            def do_GET(self):
                if not self.authorized():
                    return
                if self.path == "/openapi.json":
                    paths = {"/api/tools/" + n: {"post": {"operationId": n, "summary": TOOLS[n][0],
                             "requestBody": {"content": {"application/json": {"schema": schema(n)["inputSchema"]}}},
                             "responses": {"200": {"description": "Resultado"}}}} for n in TOOLS}
                    self.send_json(200, {"openapi": "3.0.3", "info": {"title": "AnotAI", "version": VERSION},
                        "paths": paths, "security": [{"bearer": []}], "components": {"securitySchemes":
                        {"bearer": {"type": "http", "scheme": "bearer"}}}})
                else:
                    self.send_json(405 if self.path == "/mcp" else 404)
        self.http = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        self.token = token
        threading.Thread(target=self.http.serve_forever, daemon=True).start()
        save_json(self.path, {"port": port, "token": token})

    def close(self):
        if self.http:
            self.http.shutdown()
            self.http.server_close()
            self.http = None
            self.token = ""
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
