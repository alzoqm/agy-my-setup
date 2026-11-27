#!/usr/bin/env python3
"""Pure-Python MCP server + MCP App (SEP-1865) for Antigravity Agent Monitor."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import agent_registry

APP_URI = "ui://agent-monitor/app.html"
UI_HTML_PATH = Path(__file__).resolve().parent.parent / "ui" / "agent_monitor.html"


def build_snapshot(limit: int = 50, state_filter: str | None = None, conversation_id: str | None = None) -> dict:
    all_sessions = agent_registry.list_sessions(limit=limit)
    conv_map: dict[str, str] = {}
    for s in all_sessions:
        cid = s.get("callerConversationId")
        if cid and cid not in conv_map:
            conv_map[cid] = s.get("callerConversationTitle") or cid[:8]
    conversations = [{"id": cid, "title": title} for cid, title in conv_map.items()]

    sessions = all_sessions
    if conversation_id and conversation_id != "all":
        sessions = [s for s in sessions if s.get("callerConversationId") == conversation_id]

    counts = {
        "total": len(sessions),
        "blocked": sum(1 for s in sessions if s.get("state") == "blocked"),
        "working": sum(1 for s in sessions if s.get("state") in ("working", "starting")),
        "done": sum(1 for s in sessions if s.get("state") == "done"),
        "failed": sum(1 for s in sessions if s.get("state") == "failed"),
        "cancelled": sum(1 for s in sessions if s.get("state") == "cancelled"),
        "stale": sum(1 for s in sessions if s.get("state") == "stale"),
    }
    if state_filter and state_filter != "all":
        if state_filter == "working":
            sessions = [s for s in sessions if s.get("state") in ("working", "starting")]
        else:
            sessions = [s for s in sessions if s.get("state") == state_filter]
    return {
        "registryDir": str(agent_registry.registry_dir()),
        "conversations": conversations,
        "counts": counts,
        "sessions": sessions,
    }


def load_app_html() -> str:
    override = os.environ.get("AGENT_MONITOR_APP_HTML")
    p = Path(override) if override else UI_HTML_PATH
    if p.exists():
        return p.read_text(encoding="utf-8")
    return "<html><body><h3>Agent Monitor UI file missing.</h3></body></html>"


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
            "serverInfo": {"name": "agent-monitor", "version": "1.0.0"},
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
                    "name": "open_agent_monitor",
                    "title": "Agent Monitor",
                    "description": "Open the live Agent Monitor side pane showing all delegated ext-claude and ext-codex sessions, their assigned tasks, states, and progress.",
                    "inputSchema": {
                        "type": "object",
                        "properties": {
                            "state_filter": {
                                "type": "string",
                                "description": "Optional filter: all, working, done, failed, stale.",
                            }
                        },
                    },
                    "_meta": {
                        "ui": {"resourceUri": APP_URI},
                        "com.google.antigravity/ui": {
                            "entrypoints": [
                                {"type": "aux_pane", "title": "Agent Monitor"},
                                {"type": "global", "title": "Agent Monitor"},
                            ]
                        },
                    },
                },
                {
                    "name": "refresh_agent_monitor",
                    "title": "Refresh Agent Monitor",
                    "description": "Fetch updated session statuses across ext-claude and ext-codex.",
                    "inputSchema": {
                        "type": "object",
                        "properties": {
                            "state_filter": {"type": "string"},
                            "limit": {"type": "integer"},
                        },
                    },
                    "_meta": {"ui": {"visibility": ["app", "model"]}},
                },
                {
                    "name": "read_agent_log",
                    "title": "Read Agent Log Tail",
                    "description": "Read the last N lines of a job's JSONL log file (app-only).",
                    "inputSchema": {
                        "type": "object",
                        "properties": {
                            "harness": {"type": "string"},
                            "jobId": {"type": "string"},
                            "maxLines": {"type": "integer", "default": 60},
                        },
                        "required": ["harness", "jobId"],
                    },
                    "_meta": {"ui": {"visibility": ["app"]}},
                },
                {
                    "name": "cancel_agent_job",
                    "title": "Cancel Agent Job",
                    "description": "Terminate a running/blocked agent job by PID and mark it cancelled (app-only).",
                    "inputSchema": {
                        "type": "object",
                        "properties": {
                            "harness": {"type": "string"},
                            "jobId": {"type": "string"},
                        },
                        "required": ["harness", "jobId"],
                    },
                    "_meta": {"ui": {"visibility": ["app"]}},
                },
                {
                    "name": "clear_agent_sessions",
                    "title": "Clear Finished Agent Sessions",
                    "description": "Remove finished/stale session records from the monitor (app-only).",
                    "inputSchema": {"type": "object", "properties": {}},
                    "_meta": {"ui": {"visibility": ["app"]}},
                },
                {
                    "name": "get_agent_diff",
                    "title": "Get Agent Git Diff",
                    "description": "Fetch git status and diff for a job's workspace or isolated worktree (app-only).",
                    "inputSchema": {
                        "type": "object",
                        "properties": {
                            "harness": {"type": "string"},
                            "jobId": {"type": "string"},
                        },
                        "required": ["harness", "jobId"],
                    },
                    "_meta": {"ui": {"visibility": ["app"]}},
                },
                {
                    "name": "cleanup_agent_worktree",
                    "title": "Cleanup Agent Worktree",
                    "description": "Remove an isolated git worktree created for a job (app-only).",
                    "inputSchema": {
                        "type": "object",
                        "properties": {
                            "harness": {"type": "string"},
                            "jobId": {"type": "string"},
                        },
                        "required": ["harness", "jobId"],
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
                    "name": "Agent Monitor UI",
                    "description": "Live Multi-Agent Session & Task Monitor",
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
        if tname in ("open_agent_monitor", "refresh_agent_monitor"):
            data = build_snapshot(
                limit=int(args.get("limit") or 50),
                state_filter=args.get("state_filter"),
            )
            c = data["counts"]
            summary = (
                f"Agent Monitor: {c['total']} sessions "
                f"(blocked: {c['blocked']}, working: {c['working']}, done: {c['done']}, failed: {c['failed']}, stale: {c['stale']})."
            )
            send_response(msg_id, {
                "content": [{"type": "text", "text": summary}],
                "structuredContent": data,
            })
            return
        if tname == "cancel_agent_job":
            updated = agent_registry.cancel_session(args.get("harness", ""), args.get("jobId", ""))
            data = build_snapshot()
            send_response(msg_id, {
                "content": [{"type": "text", "text": f"Cancelled {updated.get('harness')}/{updated.get('jobId')}"}],
                "structuredContent": data,
            })
            return
        if tname == "clear_agent_sessions":
            removed = agent_registry.clear_finished_sessions()
            data = build_snapshot()
            send_response(msg_id, {
                "content": [{"type": "text", "text": f"Cleared {removed} finished sessions."}],
                "structuredContent": data,
            })
            return
        if tname == "get_agent_diff":
            harness = args.get("harness", "")
            job_id = args.get("jobId", "")
            sessions = agent_registry.list_sessions(limit=200)
            match = next((s for s in sessions if s.get("harness") == harness and s.get("jobId") == job_id), None)
            diff_data = agent_registry.get_git_diff(match.get("cwd") if match else "")
            send_response(msg_id, {
                "content": [{"type": "text", "text": f"Diff fetched for {harness}/{job_id}"}],
                "structuredContent": {"harness": harness, "jobId": job_id, **diff_data},
            })
            return
        if tname == "cleanup_agent_worktree":
            updated = agent_registry.cleanup_worktree(args.get("harness", ""), args.get("jobId", ""))
            data = build_snapshot()
            send_response(msg_id, {
                "content": [{"type": "text", "text": f"Cleaned worktree for {updated.get('harness')}/{updated.get('jobId')}"}],
                "structuredContent": data,
            })
            return
        if tname == "read_agent_log":
            harness = args.get("harness", "")
            job_id = args.get("jobId", "")
            max_lines = int(args.get("maxLines") or 60)
            sessions = agent_registry.list_sessions(limit=100)
            match = next((s for s in sessions if s.get("harness") == harness and s.get("jobId") == job_id), None)
            lines = agent_registry.read_log_tail(match.get("logPath") if match else "", max_lines=max_lines)
            send_response(msg_id, {
                "content": [{"type": "text", "text": f"Read {len(lines)} log lines for {harness}/{job_id}"}],
                "structuredContent": {"harness": harness, "jobId": job_id, "lines": lines},
            })
            return
        send_error(msg_id, -32601, f"Unknown tool: {tname}")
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
