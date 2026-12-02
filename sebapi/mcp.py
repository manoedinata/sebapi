"""MCP adapter: exposes :mod:`sebapi` as Model Context Protocol tools.

This is a thin wrapper — every tool maps to a library call, so anything an agent
can do over MCP is also reachable from plain Python. Run it with::

    sebapi-mcp            # console script, after `pip install .`
    python -m sebapi      # equivalent

It speaks newline-delimited JSON-RPC 2.0 over stdio.
"""

from __future__ import annotations

import json
from pathlib import Path

from . import _rpc
from ._rpc import McpServer
from .browser import Browser
from .client import SebClient
from .config import (
    SebConfig,
    compute_config_key_hash,
    compute_request_hash,
    quit_password_hash,
)
from .server import DEFAULT_EXAM_BASE_URL, DEFAULT_SERVER_BASE_URL, SebServer

_state: dict[str, SebClient | None] = {"client": None}


def _client() -> SebClient:
    if _state["client"] is None:
        raise RuntimeError(
            "No browser attached. Call browser_launch, browser_attach or seb_launch_app first."
        )
    return _state["client"]  # type: ignore[return-value]

def _drop_client() -> None:
    """Forget the current client, closing it best-effort.

    Called before attaching/launching again (so Playwright instances do not
    stack) and when a call proves the CDP connection is stale (e.g. the browser
    was restarted between calls).
    """
    client = _state["client"]
    _state["client"] = None
    if client is None:
        return
    try:
        client.close()
    except Exception:  # noqa: BLE001
        pass


def _sanitise(value):
    """Make settings JSON-safe (bytes -> base64 marker)."""
    if isinstance(value, (bytes, bytearray)):
        import base64

        return {"__data_base64__": base64.b64encode(bytes(value)).decode("ascii")}
    if isinstance(value, dict):
        return {k: _sanitise(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_sanitise(v) for v in value]
    return value


def build_server() -> McpServer:
    server = McpServer(
        name="sebapi",
        version="0.1.0",
        instructions=(
            "Programmatic control of Safe Exam Browser (SEB): read and click "
            "inside a Chrome/Chromium/Electron browser (including the SEB client), and "
            "read/write .seb configs and drive a seb-server. Start with browser_launch, "
            "browser_attach or seb_launch_app before browser_* tools."
        ),
    )

    # -- browser lifecycle -------------------------------------------------- #

    server.tool(
        "browser_launch",
        "Launch a system Chrome/Chromium and make it the active browser session.",
        {
            "type": "object",
            "properties": {
                "channel": {"type": "string", "description": "Playwright channel, e.g. 'chrome' or 'chromium'."},
                "executable_path": {"type": "string", "description": "Path to a browser binary (overrides channel)."},
                "headless": {"type": "boolean", "default": True},
                "url": {"type": "string", "description": "Optional page to open."},
            },
        },
        lambda a: _launch(a),
    )

    server.tool(
        "browser_attach",
        "Attach to an existing Chromium/Electron CDP endpoint (e.g. the SEB client on --remote-debugging-port).",
        {
            "type": "object",
            "properties": {
                "endpoint": {"type": "string", "default": "http://127.0.0.1:9222"},
                "page_index": {"type": "integer", "default": 0},
            },
        },
        lambda a: _attach(a),
    )

    server.tool(
        "seb_launch_app",
        "Launch the SEB desktop client with remote debugging and attach to it.",
        {
            "type": "object",
            "properties": {
                "root": {"type": "string", "description": "Path to the SEB checkout (dev mode)."},
                "config": {"type": "string", "description": "Path to a .seb config to load."},
                "mode": {"type": "string", "enum": ["dev", "app"], "default": "dev"},
                "electron_bin": {"type": "string", "description": "Electron binary or packaged app path."},
                "port": {"type": "integer", "default": 9222},
            },
        },
        lambda a: _launch_app(a),
    )

    server.tool(
        "browser_status",
        "Report whether a browser session is attached and the active page.",
        {"type": "object", "properties": {}},
        lambda a: _status(),
    )

    server.tool(
        "browser_close",
        "Close/disconnect the active browser session.",
        {"type": "object", "properties": {}},
        lambda a: _close(),
    )

    # -- navigation & tabs -------------------------------------------------- #

    server.tool(
        "browser_navigate",
        "Navigate the active page to a URL.",
        {"type": "object", "properties": {"url": {"type": "string"}}, "required": ["url"]},
        lambda a: _client().goto(a["url"]),
    )
    server.tool(
        "browser_tabs",
        "List open tabs.",
        {"type": "object", "properties": {}},
        lambda a: _client().tabs(),
    )
    server.tool(
        "browser_open_tab",
        "Open a new tab (optionally navigating to a URL).",
        {"type": "object", "properties": {"url": {"type": "string"}}},
        lambda a: _client().open_tab(a.get("url", "about:blank")),
    )
    server.tool(
        "browser_select_tab",
        "Switch the active tab by index.",
        {"type": "object", "properties": {"index": {"type": "integer"}}, "required": ["index"]},
        lambda a: _client().select_tab(int(a["index"])),
    )
    server.tool(
        "browser_close_tab",
        "Close the active tab, or the tab at an index.",
        {"type": "object", "properties": {"index": {"type": "integer"}}},
        lambda a: _client().close_tab(a.get("index")),
    )

    # -- reading ------------------------------------------------------------ #

    server.tool(
        "browser_read",
        "Read the active page (or a CSS-selector subtree) as markdown, text or html. "
        "Returns content plus links and form fields.",
        {
            "type": "object",
            "properties": {
                "selector": {"type": "string"},
                "mode": {"type": "string", "enum": ["markdown", "text", "html"], "default": "markdown"},
                "max_chars": {"type": "integer", "description": "Truncate content to this many characters."},
            },
        },
        lambda a: _client().read(selector=a.get("selector"), mode=a.get("mode", "markdown"),
                                 max_chars=a.get("max_chars", 20000)),
    )

    # -- interaction -------------------------------------------------------- #

    server.tool(
        "browser_click",
        "Click an element by CSS selector, visible text, or absolute x/y coordinates.",
        {
            "type": "object",
            "properties": {
                "selector": {"type": "string"},
                "text": {"type": "string"},
                "x": {"type": "integer"},
                "y": {"type": "integer"},
                "index": {"type": "integer", "default": 0},
                "exact": {"type": "boolean", "default": False},
                "button": {"type": "string", "default": "left"},
            },
        },
        lambda a: _client().click(selector=a.get("selector"), text=a.get("text"),
                                  x=a.get("x"), y=a.get("y"), index=a.get("index", 0),
                                  exact=a.get("exact", False), button=a.get("button", "left")),
    )

    server.tool(
        "browser_type",
        "Type text into an input/textarea, optionally clearing first and submitting with Enter.",
        {
            "type": "object",
            "properties": {
                "selector": {"type": "string"},
                "text": {"type": "string"},
                "clear": {"type": "boolean", "default": True},
                "submit": {"type": "boolean", "default": False},
                "slowly": {"type": "boolean", "default": False},
            },
            "required": ["selector", "text"],
        },
        lambda a: _client().type(a["selector"], a["text"], clear=a.get("clear", True),
                                 submit=a.get("submit", False), slowly=a.get("slowly", False)),
    )

    server.tool(
        "browser_press",
        "Press a keyboard key on an element (e.g. 'Enter', 'Escape').",
        {"type": "object", "properties": {"selector": {"type": "string"}, "key": {"type": "string"}},
         "required": ["selector", "key"]},
        lambda a: _client().press(a["selector"], a["key"]),
    )

    server.tool(
        "browser_eval",
        "Evaluate a JavaScript expression in the active page and return its value.",
        {"type": "object", "properties": {"expression": {"type": "string"}}, "required": ["expression"]},
        lambda a: _client().eval(a["expression"]),
    )

    server.tool(
        "browser_wait_for",
        "Wait until a selector appears, visible text matches, or the URL matches.",
        {
            "type": "object",
            "properties": {
                "selector": {"type": "string"},
                "text": {"type": "string"},
                "url": {"type": "string"},
                "timeout": {"type": "integer", "default": 30000},
            },
        },
        lambda a: _client().wait_for(selector=a.get("selector"), text=a.get("text"),
                                     url=a.get("url"), timeout=a.get("timeout", 30000)),
    )

    server.tool(
        "browser_screenshot",
        "Capture a screenshot of the page or an element. Saves to a path, or returns base64.",
        {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "full_page": {"type": "boolean", "default": False},
                "selector": {"type": "string"},
                "as_base64": {"type": "boolean", "default": False},
            },
        },
        lambda a: _client().screenshot(a.get("path"), full_page=a.get("full_page", False),
                                       selector=a.get("selector"), as_base64=a.get("as_base64", False)),
    )

    server.tool(
        "browser_console",
        "Return recent console messages / page errors from the active page.",
        {"type": "object", "properties": {"clear": {"type": "boolean", "default": True}}},
        lambda a: _client().console(clear=a.get("clear", True)),
    )

    # -- .seb config -------------------------------------------------------- #

    server.tool(
        "seb_config_read",
        "Parse a .seb/.plist config and return its settings plus derived keys.",
        {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]},
        lambda a: _read_config(a["path"]),
    )

    server.tool(
        "seb_config_write",
        "Write a settings dict to a .seb file (format 'xml' or 'binary') and return its keys.",
        {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "settings": {"type": "object"},
                "format": {"type": "string", "enum": ["xml", "binary"], "default": "xml"},
            },
            "required": ["path", "settings"],
        },
        lambda a: _write_config(a),
    )

    server.tool(
        "seb_config_set",
        "Load a config, apply dotted-path updates (e.g. {\"startURL\": \"...\"}), and write the result.",
        {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "updates": {"type": "object"},
                "output": {"type": "string", "description": "Output path (defaults to input)."},
                "format": {"type": "string", "enum": ["xml", "binary"]},
            },
            "required": ["path", "updates"],
        },
        lambda a: _set_config(a),
    )

    server.tool(
        "seb_config_keys",
        "Compute the Config Key and (when a salt is pinned) Browser Exam Key for a config.",
        {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]},
        lambda a: SebConfig.load(a["path"]).keys(),
    )

    server.tool(
        "seb_quit_password_hash",
        "Hash a quit/settings password exactly as SEB expects (SHA-256 hex).",
        {"type": "object", "properties": {"password": {"type": "string"}}, "required": ["password"]},
        lambda a: {"hashedQuitPassword": quit_password_hash(a["password"])},
    )

    server.tool(
        "seb_header_hash",
        "Compute the SEB request / config-key header hashes for a URL and config.",
        {"type": "object", "properties": {"path": {"type": "string"}, "url": {"type": "string"}},
         "required": ["path", "url"]},
        lambda a: _header_hash(a),
    )

    # -- seb-server --------------------------------------------------------- #

    server.tool(
        "seb_server_health",
        "Probe a seb-server's /exam-api/discovery endpoint.",
        {"type": "object", "properties": {"server_base_url": {"type": "string"}}},
        lambda a: SebServer(a.get("server_base_url", DEFAULT_SERVER_BASE_URL)).health(),
    )

    server.tool(
        "seb_exam_provision",
        "Provision a local test exam on seb-server (client config, exam config, exam, mapping).",
        {
            "type": "object",
            "properties": {
                "server_base_url": {"type": "string"},
                "exam_base_url": {"type": "string"},
                "config_template": {"type": "string", "description": "Template .seb containing __EXAM_URL__."},
                "metadata_output": {"type": "string", "description": "Optional JSON metadata output path."},
            },
            "required": ["config_template"],
        },
        lambda a: _provision(a),
    )

    server.tool(
        "seb_exam_export_client_config",
        "Download the client .seb config for a provisioned exam from seb-server.",
        {
            "type": "object",
            "properties": {
                "server_base_url": {"type": "string"},
                "client_config_id": {"type": "integer"},
                "exam_id": {"type": "integer"},
                "output": {"type": "string"},
            },
            "required": ["client_config_id", "exam_id", "output"],
        },
        lambda a: _export_client_config(a),
    )

    return server


# --------------------------------------------------------------------------- #
# handlers
# --------------------------------------------------------------------------- #

def _launch(args: dict) -> dict:
    kwargs = {k: args[k] for k in ("channel", "executable_path", "url") if args.get(k) is not None}
    kwargs["headless"] = args.get("headless", True)
    _drop_client()
    _state["client"] = SebClient.launch(**kwargs)
    return {"attached": True, "page": _state["client"].info()}


def _attach(args: dict) -> dict:
    endpoint = args.get("endpoint", "http://127.0.0.1:9222")
    _drop_client()
    _state["client"] = SebClient.attach(endpoint, page_index=int(args.get("page_index", 0)))
    return {"attached": True, "endpoint": endpoint, "tabs": _state["client"].tabs()}


def _launch_app(args: dict) -> dict:
    kwargs = {k: args[k] for k in ("root", "config", "mode", "electron_bin") if args.get(k) is not None}
    kwargs["port"] = int(args.get("port", 9222))
    _drop_client()
    _state["client"] = SebClient.launch_app(**kwargs)
    return {"attached": True, "tabs": _state["client"].tabs()}


def _status() -> dict:
    client = _state["client"]
    if client is None:
        return {"attached": False}
    try:
        return {"attached": True, "page": client.info(), "tabs": client.tabs()}
    except Exception as exc:  # noqa: BLE001
        # The CDP connection died (typically because the browser restarted
        # between calls). Drop it so the next attach starts clean.
        _drop_client()
        return {
            "attached": False,
            "error": str(exc),
            "hint": "The connection went stale; call browser_attach again.",
        }


def _close() -> dict:
    _drop_client()
    return {"closed": True}


def _read_config(path: str) -> dict:
    cfg = SebConfig.load(path)
    return {
        "path": str(Path(path).expanduser()),
        "format": cfg.format,
        "settings": _sanitise(cfg.settings),
        "start_url": cfg.start_url,
        "keys": cfg.keys(),
        "requires_server": cfg.requires_server(),
    }


def _write_config(args: dict) -> dict:
    cfg = SebConfig.from_settings(args["settings"], format=args.get("format", "xml"))
    p = cfg.save(args["path"], format=args.get("format"))
    return {"path": str(p), "bytes": p.stat().st_size, "keys": cfg.keys()}


def _set_config(args: dict) -> dict:
    cfg = SebConfig.load(args["path"])
    cfg.update(args["updates"])
    fmt = args.get("format")
    out = args.get("output") or args["path"]
    p = cfg.save(out, format=fmt)
    return {"path": str(p), "format": fmt or cfg.format, "changed": list(args["updates"].keys()),
            "keys": cfg.keys()}


def _header_hash(args: dict) -> dict:
    cfg = SebConfig.load(args["path"])
    url = args["url"]
    bek = cfg.browser_exam_key
    return {
        "url": url,
        "config_key": cfg.config_key,
        "browser_exam_key": bek,
        "X-SafeExamBrowser-RequestHash": compute_request_hash(bek, url) if bek else None,
        "X-SafeExamBrowser-ConfigKeyHash": compute_config_key_hash(cfg.config_key, url),
        "note": None if bek else "No examKeySalt in config; the Browser Exam Key is not stable.",
    }


def _provision(args: dict) -> dict:
    srv = SebServer(args.get("server_base_url", DEFAULT_SERVER_BASE_URL))
    meta = srv.provision(
        exam_base_url=args.get("exam_base_url", DEFAULT_EXAM_BASE_URL),
        config_template=args["config_template"],
    )
    if args.get("metadata_output"):
        p = Path(args["metadata_output"]).expanduser()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(meta, indent=2), encoding="utf-8")
        meta["metadata_output"] = str(p)
    return meta


def _export_client_config(args: dict) -> dict:
    srv = SebServer(args.get("server_base_url", DEFAULT_SERVER_BASE_URL))
    srv.login_with_retry()
    data = srv.wait_for_client_config(int(args["client_config_id"]), int(args["exam_id"]))
    p = Path(args["output"]).expanduser()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)
    return {"path": str(p), "bytes": len(data), "gzipped": data.startswith(b"\x1f\x8b")}


def main() -> int:
    build_server().run()
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
