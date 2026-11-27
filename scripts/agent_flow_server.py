#!/usr/bin/env python3
"""Pure-Python MCP server + MCP App (SEP-1865) for Agent Flow Builder."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import flow_store

APP_URI = "ui://agent-flow/app.html"
UI_HTML_PATH = Path(__file__).resolve().parent.parent / "ui" / "agent_flow.html"


def build_state(selected_name: str | None = None) -> dict:
    flows = flow_store.list_flows()
    selected = None
    if selected_name:
        selected = flow_store.get_flow(selected_name)
    if not selected and flows:
        selected = flows[0]
    return {
        "catalog": flow_store.AGENT_CATALOG,
        "flows": flows,
        "selected": selected,
    }


def load_app_html() -> str:
    override = os.environ.get("AGENT_FLOW_APP_HTML")
    p = Path(override) if override else UI_HTML_PATH
    if p.exists():
        return p.read_text(encoding="utf-8")
    return "<html><body><h3>Agent Flow Builder UI missing.</h3></body></html>"


def send_response(msg_id, result):
    out = {"jsonrpc": "2.0", "id": msg_id, "result": result}
    sys.stdout.write(json.dumps(out, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def send_error(msg_id, code, message):
    out = {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}
    sys.stdout.write(json.dumps(out, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def handle_request(req: dict):
    method = req.get("method")
    msg_id = req.get("id")
    params = req.get("params") or {}

    if method == "initialize":
        send_response(msg_id, {
            "protocolVersion": "2024-11-05",
            "capabilities": {
                "tools": {"listChanged": False},
                "resources": {"subscribe": False, "listChanged": False},
            },
            "serverInfo": {"name": "agent-flow", "version": "1.0.0"},
        })
        return

    if method == "notifications/initialized":
        return

    if method == "ping":
        send_response(msg_id, {})
        return

    if method == "tools/list":
        send_response(msg_id, {
            "tools": [
                {
                    "name": "open_agent_flow_builder",
                    "title": "Agent Flow Builder",
                    "description": "Open the visual Agent Flow Chart Builder to create, connect, name, and run multi-agent workflow templates.",
                    "inputSchema": {
                        "type": "object",
                        "properties": {
                            "name": {"type": "string", "description": "Optional flow template name to focus."}
                        },
                    },
                    "_meta": {
                        "ui": {"resourceUri": APP_URI},
                        "com.google.antigravity/ui": {
                            "entrypoints": [
                                {"type": "aux_pane", "title": "Agent Flow Builder"},
                                {"type": "global", "title": "Agent Flow Builder"},
                            ]
                        },
                    },
                },
                {
                    "name": "list_agent_flows",
                    "title": "List Agent Flow Templates",
                    "description": "List all saved Agent Flow templates (names, descriptions, node counts).",
                    "inputSchema": {"type": "object", "properties": {}},
                    "_meta": {"ui": {"visibility": ["app", "model"]}},
                },
                {
                    "name": "get_agent_flow",
                    "title": "Get Agent Flow Template",
                    "description": "Fetch a named Agent Flow template and its topologically sorted execution stages so the orchestrator can execute it.",
                    "inputSchema": {
                        "type": "object",
                        "properties": {
                            "name": {"type": "string", "description": "Flow template name."}
                        },
                        "required": ["name"],
                    },
                    "_meta": {"ui": {"visibility": ["app", "model"]}},
                },
                {
                    "name": "save_agent_flow",
                    "title": "Save Agent Flow Template",
                    "description": "Save or update a named Agent Flow chart template (app-only).",
                    "inputSchema": {
                        "type": "object",
                        "properties": {
                            "name": {"type": "string"},
                            "description": {"type": "string"},
                            "nodes": {"type": "array"},
                            "edges": {"type": "array"},
                        },
                        "required": ["name", "nodes", "edges"],
                    },
                    "_meta": {"ui": {"visibility": ["app"]}},
                },
                {
                    "name": "delete_agent_flow",
                    "title": "Delete Agent Flow Template",
                    "description": "Delete a saved Agent Flow template by name (app-only).",
                    "inputSchema": {
                        "type": "object",
                        "properties": {"name": {"type": "string"}},
                        "required": ["name"],
                    },
                    "_meta": {"ui": {"visibility": ["app"]}},
                },
            ]
        })
        return

    if method == "resources/list":
        send_response(msg_id, {
            "resources": [
                {
                    "uri": APP_URI,
                    "name": "Agent Flow Builder UI",
                    "description": "Visual Flow Chart Editor for Multi-Agent Templates",
                    "mimeType": "text/html;profile=mcp-app",
                }
            ]
        })
        return

    if method == "resources/read":
        uri = params.get("uri")
        if uri == APP_URI:
            send_response(msg_id, {
                "contents": [
                    {
                        "uri": APP_URI,
                        "mimeType": "text/html;profile=mcp-app",
                        "text": load_app_html(),
                        "_meta": {"ui": {"prefersBorder": False}},
                    }
                ]
            })
        else:
            send_error(msg_id, -32602, f"Unknown resource URI: {uri}")
        return

    if method == "tools/call":
        tname = params.get("name")
        args = params.get("arguments") or {}
        try:
            if tname == "open_agent_flow_builder":
                st = build_state(args.get("name"))
                send_response(msg_id, {
                    "content": [{"type": "text", "text": f"Agent Flow Builder opened ({len(st['flows'])} templates)."}],
                    "structuredContent": st,
                })
                return
            if tname == "list_agent_flows":
                st = build_state()
                summary = [
                    {"name": f["name"], "description": f.get("description", ""), "nodeCount": len(f.get("nodes", [])), "hasCycle": f.get("hasCycle", False)}
                    for f in st["flows"]
                ]
                send_response(msg_id, {
                    "content": [{"type": "text", "text": json.dumps(summary, ensure_ascii=False, indent=1)}],
                    "structuredContent": st,
                })
                return
            if tname == "get_agent_flow":
                fl = flow_store.get_flow(args.get("name", ""))
                if not fl:
                    send_response(msg_id, {
                        "content": [{"type": "text", "text": f"Flow template not found: {args.get('name')}"}],
                        "isError": True,
                    })
                    return
                plan = flow_store.compile_execution_plan(fl)
                out = {**fl, **plan}
                send_response(msg_id, {
                    "content": [{"type": "text", "text": json.dumps(out, ensure_ascii=False, indent=1)}],
                    "structuredContent": out,
                })
                return
            if tname == "save_agent_flow":
                saved = flow_store.save_flow(
                    args.get("name", ""),
                    args.get("description", ""),
                    args.get("nodes") or [],
                    args.get("edges") or [],
                )
                st = build_state(saved["name"])
                send_response(msg_id, {
                    "content": [{"type": "text", "text": f"Saved flow '{saved['name']}'."}],
                    "structuredContent": st,
                })
                return
            if tname == "delete_agent_flow":
                ok = flow_store.delete_flow(args.get("name", ""))
                st = build_state()
                send_response(msg_id, {
                    "content": [{"type": "text", "text": f"Deleted={ok}"}],
                    "structuredContent": st,
                })
                return
            send_error(msg_id, -32601, f"Unknown tool: {tname}")
        except Exception as e:
            send_response(msg_id, {
                "content": [{"type": "text", "text": f"error: {e}"}],
                "isError": True,
            })
        return

    if msg_id is not None:
        send_error(msg_id, -32601, f"Method not found: {method}")


def main():
    for raw in sys.stdin:
        raw = raw.strip()
        if not raw:
            continue
        try:
            req = json.loads(raw)
        except json.JSONDecodeError:
            continue
        handle_request(req)


if __name__ == "__main__":
    main()
