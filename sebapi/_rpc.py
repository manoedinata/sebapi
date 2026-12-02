"""A minimal, dependency-free MCP server over stdio (JSON-RPC 2.0).

Implements the subset of the Model Context Protocol needed to expose tools,
resources and prompts:

  * ``initialize`` / ``notifications/initialized``
  * ``tools/list`` / ``tools/call``
  * ``resources/list`` / ``resources/read``
  * ``prompts/list`` / ``prompts/get``
  * ``ping``

Transport is newline-delimited JSON (the MCP stdio convention). A
``Content-Length`` header framed stream is also accepted for robustness.
"""

from __future__ import annotations

import json
import sys
import traceback
from dataclasses import dataclass, field
from typing import Any, Callable

PROTOCOL_VERSION = "2024-11-05"


@dataclass
class Tool:
    name: str
    description: str
    input_schema: dict
    handler: Callable[[dict], Any]


@dataclass
class Resource:
    uri: str
    name: str
    handler: Callable[[], dict]
    description: str = ""
    mime_type: str = "text/plain"
    title: str = ""


@dataclass
class Prompt:
    name: str
    description: str
    handler: Callable[[dict], dict]
    arguments: list = field(default_factory=list)


class McpServer:
    def __init__(self, name: str, version: str, instructions: str = "") -> None:
        self.name = name
        self.version = version
        self.instructions = instructions
        self.tools: dict[str, Tool] = {}
        self.resources: dict[str, Resource] = {}
        self.prompts: dict[str, Prompt] = {}

    # -- registration ------------------------------------------------------- #

    def tool(self, name: str, description: str, input_schema: dict | None = None,
             handler: Callable[[dict], Any] | None = None):
        """Register a tool. Usable directly (``tool(name, desc, schema, handler)``)
        or as a decorator (``@server.tool(name, desc, schema)``)."""
        schema = input_schema or {"type": "object", "properties": {}}
        if handler is not None:
            self.tools[name] = Tool(name, description, schema, handler)
            return handler

        def deco(fn: Callable[[dict], Any]) -> Callable[[dict], Any]:
            self.tools[name] = Tool(name, description, schema, fn)
            return fn

        return deco

    def resource(self, uri: str, name: str, description: str = "", mime_type: str = "text/plain", title: str = ""):
        def deco(fn: Callable[[], dict]) -> Callable[[], dict]:
            self.resources[uri] = Resource(uri, name, fn, description, mime_type, title or name)
            return fn

        return deco

    def prompt(self, name: str, description: str, arguments: list | None = None):
        def deco(fn: Callable[[dict], dict]) -> Callable[[dict], dict]:
            self.prompts[name] = Prompt(name, description, fn, arguments or [])
            return fn

        return deco

    # -- JSON-RPC dispatch -------------------------------------------------- #

    def _error(self, req_id, code: int, message: str):
        return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}

    def _result(self, req_id, result):
        return {"jsonrpc": "2.0", "id": req_id, "result": result}

    def dispatch(self, msg: dict) -> dict | None:
        method = msg.get("method")
        req_id = msg.get("id")
        params = msg.get("params") or {}
        is_notification = "id" not in msg

        try:
            if method == "initialize":
                client_version = params.get("protocolVersion")
                result = {
                    "protocolVersion": client_version or PROTOCOL_VERSION,
                    "capabilities": {
                        "tools": {"listChanged": False},
                        "resources": {"subscribe": False, "listChanged": False},
                        "prompts": {"listChanged": False},
                    },
                    "serverInfo": {"name": self.name, "version": self.version},
                }
                if self.instructions:
                    result["instructions"] = self.instructions
                return self._result(req_id, result)

            if method in ("notifications/initialized", "initialized"):
                return None

            if method == "ping":
                return self._result(req_id, {})

            if method == "tools/list":
                return self._result(req_id, {"tools": [
                    {"name": t.name, "description": t.description, "inputSchema": t.input_schema}
                    for t in self.tools.values()
                ]})

            if method == "tools/call":
                return self._call_tool(req_id, params)

            if method == "resources/list":
                return self._result(req_id, {"resources": [
                    {"uri": r.uri, "name": r.name, "title": r.title, "description": r.description,
                     "mimeType": r.mime_type}
                    for r in self.resources.values()
                ]})

            if method == "resources/read":
                return self._read_resource(req_id, params)

            if method == "prompts/list":
                return self._result(req_id, {"prompts": [
                    {"name": p.name, "description": p.description, "arguments": p.arguments}
                    for p in self.prompts.values()
                ]})

            if method == "prompts/get":
                return self._get_prompt(req_id, params)

            if is_notification:
                return None
            return self._error(req_id, -32601, f"Method not found: {method}")
        except Exception as exc:  # noqa: BLE001 - never kill the loop
            if is_notification:
                return None
            detail = f"{type(exc).__name__}: {exc}"
            return self._error(req_id, -32603, detail)

    def _call_tool(self, req_id, params: dict) -> dict:
        name = params.get("name")
        args = params.get("arguments") or {}
        tool = self.tools.get(name)
        if tool is None:
            return self._result(req_id, {
                "content": [{"type": "text", "text": f"Unknown tool: {name}"}],
                "isError": True,
            })
        missing = [k for k in tool.input_schema.get("required", []) if k not in args]
        if missing:
            return self._result(req_id, {
                "content": [{"type": "text", "text": f"Missing required argument(s): {', '.join(missing)}"}],
                "isError": True,
            })
        try:
            output = tool.handler(args)
            text = output if isinstance(output, str) else json.dumps(output, indent=2, ensure_ascii=False, default=str)
            return self._result(req_id, {"content": [{"type": "text", "text": text}], "isError": False})
        except Exception as exc:  # noqa: BLE001
            return self._result(req_id, {
                "content": [{"type": "text", "text": f"{type(exc).__name__}: {exc}"}],
                "isError": True,
            })

    def _read_resource(self, req_id, params: dict) -> dict:
        uri = params.get("uri")
        res = self.resources.get(uri)
        if res is None:
            return self._error(req_id, -32002, f"Resource not found: {uri}")
        out = res.handler()
        if isinstance(out, str):
            out = {"text": out}
        content = {"uri": uri, "mimeType": out.get("mimeType", res.mime_type)}
        if "blob" in out:
            content["blob"] = out["blob"]
        else:
            content["text"] = out.get("text", "")
        return self._result(req_id, {"contents": [content]})

    def _get_prompt(self, req_id, params: dict) -> dict:
        name = params.get("name")
        prompt = self.prompts.get(name)
        if prompt is None:
            return self._error(req_id, -32602, f"Unknown prompt: {name}")
        result = prompt.handler(params.get("arguments") or {})
        result.setdefault("description", prompt.description)
        return self._result(req_id, result)

    # -- transport ---------------------------------------------------------- #

    def _read_message(self) -> dict | None:
        stdin = sys.stdin.buffer
        while True:
            line = stdin.readline()
            if not line:
                return None
            stripped = line.strip()
            if not stripped:
                continue
            if stripped.lower().startswith(b"content-length:"):
                try:
                    length = int(stripped.split(b":", 1)[1].strip())
                except (IndexError, ValueError):
                    continue
                while True:  # consume remaining headers up to blank line
                    header = stdin.readline()
                    if header in (b"\n", b"\r\n", b""):
                        break
                body = stdin.read(length)
                if not body:
                    return None
                return json.loads(body.decode("utf-8"))
            return json.loads(stripped.decode("utf-8"))

    def _write_message(self, msg: dict) -> None:
        data = json.dumps(msg, ensure_ascii=False).encode("utf-8")
        out = sys.stdout.buffer
        out.write(data + b"\n")
        out.flush()

    def run(self) -> None:
        while True:
            try:
                msg = self._read_message()
            except json.JSONDecodeError:
                continue
            if msg is None:
                break
            response = self.dispatch(msg)
            if response is not None:
                self._write_message(response)
