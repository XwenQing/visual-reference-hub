"""Newline-delimited stdio JSON-RPC MCP, with no MCP SDK dependency."""
from __future__ import annotations
import json
import sys
from .contracts import validate, ContractError
from .evolution_engine import EvolutionEngine
from .scheduler import schedule


def obj(properties=None, required=None):
    return {"type": "object", "properties": properties or {}, "required": required or [], "additionalProperties": False}

STRING = {"type": "string"}
BOOLEAN = {"type": "boolean"}
TOOLS = [
    {"name": "healthcheck", "description": "Check local Eagle health and reference folders", "inputSchema": obj()},
    {"name": "init_eagle", "description": "Discover/create reference folders; dry_run defaults true", "inputSchema": obj({"dry_run": BOOLEAN})},
    {"name": "search_references", "description": "Search reviewed references across characters, pose, vibe, archetype", "inputSchema": obj({"query": STRING, "image_path": STRING, "limit": {"type": "integer", "minimum": 1, "maximum": 100}}, ["query"])},
    {"name": "score_and_ingest_local", "description": "Score a local original with explicit reviewer attestation and import/queue passing art", "inputSchema": obj({"path": STRING, "source_url": STRING, "author": obj({"name": STRING, "handle": STRING, "profile_url": STRING, "verified_from_source": BOOLEAN}), "review": {"type": "object", "required": ["reviewer", "inspected_full_res", "dimensions"], "properties": {"reviewer": {"type": "string", "minLength": 1}, "inspected_full_res": {"const": True}, "dimensions": obj({k: {"type": "integer", "minimum": 0, "maximum": 5} for k in ("subject", "environment", "lighting", "mood", "composition", "art_style")}, ["subject", "environment", "lighting", "mood", "composition", "art_style"])}}}, ["path", "review"])},
    {"name": "replay_pending", "description": "Replay local pending queue idempotently", "inputSchema": obj({"limit": {"type": "integer", "minimum": 1}, "dry_run": BOOLEAN})},
    {"name": "evolve_status", "description": "Read safe evolution overlays and audit paths", "inputSchema": obj()},
    {"name": "update_schedule", "description": "Preview/install launchd or schtasks schedule; dry_run defaults true", "inputSchema": obj({"times": STRING, "os": {"enum": ["macos", "windows", "auto"]}, "dry_run": BOOLEAN}, ["times"])},
]


class MCPServer:
    def __init__(self, app):
        self.app = app
        self.initialized = False

    def handle(self, request):
        if not isinstance(request, dict) or request.get("jsonrpc") != "2.0" or not isinstance(request.get("method"), str) or ("id" in request and (isinstance(request["id"], (dict, list, bool)))):
            return {"jsonrpc": "2.0", "id": request.get("id") if isinstance(request, dict) and not isinstance(request.get("id"), (dict, list, bool)) else None, "error": {"code": -32600, "message": "Invalid Request"}}
        if "id" not in request:
            return None
        request_id = request["id"]
        method, params = request["method"], request.get("params", {})
        def response(result):
            return {"jsonrpc": "2.0", "id": request_id, "result": result}
        def error(code, message):
            return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}
        if not isinstance(params, dict):
            return error(-32602, "params must be an object")
        if method == "initialize":
            self.initialized = True
            requested = params.get("protocolVersion", "2024-11-05")
            return response({"protocolVersion": requested if requested in ("2024-11-05", "2025-03-26", "2025-06-18") else "2024-11-05", "capabilities": {"tools": {"listChanged": False}}, "serverInfo": {"name": "art-collector", "version": "0.1.0"}, "instructions": "Read local full-res art before submitting an explicit review. Never fabricate attribution."})
        if method == "ping":
            return response({})
        if method == "tools/list":
            return response({"tools": TOOLS})
        if method != "tools/call":
            return error(-32601, "Method not found")
        name, args = params.get("name"), params.get("arguments", {})
        tool = next((t for t in TOOLS if t["name"] == name), None)
        if not tool:
            return error(-32602, "Unknown tool")
        try:
            validate(args, tool["inputSchema"])
        except (ContractError, TypeError):
            return error(-32602, "Invalid tool arguments")
        try:
            app = self.app
            if name == "healthcheck":
                result = app.healthcheck()
            elif name == "init_eagle":
                result = app.init_eagle(args.get("dry_run", True))
            elif name == "search_references":
                result = {"results": app.search_index.search(args["query"], args.get("image_path"), args.get("limit", 10))}
            elif name == "score_and_ingest_local":
                result = app.ingest_local(args["path"], args["review"], args.get("source_url", ""), args.get("author"))
            elif name == "replay_pending":
                result = app.replay_pending(args.get("limit", 100), args.get("dry_run", False))
            elif name == "evolve_status":
                result = EvolutionEngine(app.config).status()
            elif name == "update_schedule":
                cfg_file = app.config.root / ("config/pipeline.yaml" if (app.config.root / "config/pipeline.yaml").is_file() else "config/pipeline.json")
                result = schedule(cfg_file, args["times"], args.get("os", "auto"), args.get("dry_run", True), data_dir=app.config.data_dir, root=app.config.root)
            return response({"content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}], "isError": False})
        except Exception as exc:
            # Runtime errors are tool results, malformed RPC gets protocol errors.
            return response({"content": [{"type": "text", "text": type(exc).__name__ + ": tool failed; inspect local state"}], "isError": True})


def serve(app, input_stream=None, output_stream=None):
    source, target = input_stream or sys.stdin, output_stream or sys.stdout
    server = MCPServer(app)
    while True:
        line = source.readline(2 * 1024 * 1024 + 1)
        if not line:
            break
        if len(line) > 2 * 1024 * 1024:
            result = {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Message too large"}}
            # Drain the oversized message before processing another line.
            while line and not line.endswith("\n"):
                line = source.readline(65536)
        else:
            try:
                result = server.handle(json.loads(line))
            except (ValueError, RecursionError):
                result = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}
        if result is not None:
            target.write(json.dumps(result, ensure_ascii=False) + "\n")
            target.flush()
