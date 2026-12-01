#!/usr/bin/env python3
"""Pure-Python MCP server + MCP App (SEP-1865) for Antigravity Agent Monitor."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

import agent_registry

APP_URI = "ui://agent-monitor/app.html"
UI_HTML_PATH = Path(__file__).resolve().parent.parent / "ui" / "agent_monitor.html"
SCRIPTS_DIR = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("PLUGIN_DATA") or str(SCRIPTS_DIR))


def build_snapshot(
    limit: int = 50,
    state_filter: str | None = None,
    conversation_id: str | None = None,
    history_limit: int = 10,
) -> dict:
    all_sessions = agent_registry.list_sessions(limit=max(200, limit * 4))
    all_agents = agent_registry.group_agents(all_sessions, history_limit=history_limit)

    conv_map: dict[str, str] = {}
    for s in all_agents:
        cid = s.get("callerConversationId")
        if cid and cid not in conv_map:
            conv_map[cid] = s.get("callerConversationTitle") or cid[:8]
    conversations = [{"id": cid, "title": title} for cid, title in conv_map.items()]

    agents = all_agents
    if conversation_id and conversation_id != "all":
        agents = [s for s in agents if s.get("callerConversationId") == conversation_id]

    counts = {
        "total": len(agents),
        "blocked": sum(1 for s in agents if s.get("state") == "blocked"),
        "working": sum(1 for s in agents if s.get("state") in ("working", "starting")),
        "done": sum(1 for s in agents if s.get("state") == "done"),
        "failed": sum(1 for s in agents if s.get("state") == "failed"),
        "cancelled": sum(1 for s in agents if s.get("state") == "cancelled"),
        "stale": sum(1 for s in agents if s.get("state") == "stale"),
    }
    if state_filter and state_filter != "all":
        if state_filter == "working":
            agents = [s for s in agents if s.get("state") in ("working", "starting")]
        else:
            agents = [s for s in agents if s.get("state") == state_filter]
    agents = agents[:limit]
    return {
        "registryDir": str(agent_registry.registry_dir()),
        "conversations": conversations,
        "counts": counts,
        "agents": agents,
        "sessions": agents,
    }


def _run_claude_resume(
    *,
    job_id: str,
    cwd: str,
    prompt: str,
    model: str | None,
    effort: str | None,
    session_id: str | None,
    caller_conv_id: str | None,
    caller_conv_title: str | None,
    worktree_path: str,
    worktree_branch: str,
    base_repo_path: str,
    started_ev: threading.Event,
) -> None:
    import claude_workers_server as cw

    log_dir = DATA_DIR / "claude_jobs"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = str(log_dir / f"{job_id}.jsonl")
    started = time.time()
    messages: list[str] = []
    errors: list[str] = []
    state = "starting"
    ended = None
    last_ev_type = None
    last_ev_at = None
    block_reason = None
    last_sync = 0.0
    proc = None
    cur_sid = session_id

    def sync(explain: str = "", force: bool = False):
        nonlocal last_sync
        now = time.time()
        if not force and now - last_sync < 1.2:
            return
        last_sync = now
        agent_registry.upsert_session(
            harness="ext-claude",
            job_id=job_id,
            state=state,
            cwd=cwd,
            task=prompt,
            model=model or cw.DEFAULT_MODEL,
            effort=effort or cw.DEFAULT_EFFORT,
            session_id=cur_sid,
            started_at=started,
            ended_at=ended,
            last_message=(messages[-1] if messages else ""),
            errors=errors,
            log_path=log_path,
            explain=explain,
            pid=proc.pid if proc else None,
            caller_conversation_id=caller_conv_id,
            caller_conversation_title=caller_conv_title,
            last_event_type=last_ev_type,
            last_event_at=last_ev_at,
            block_reason=block_reason,
            worktree_path=worktree_path,
            worktree_branch=worktree_branch,
            base_repo_path=base_repo_path,
        )

    cmd = [cw.claude_exe(), "-p", "--output-format", "stream-json", "--verbose", "--permission-mode", "acceptEdits"]
    if model:
        cmd += ["--model", model]
    if effort:
        cmd += ["--effort", effort]
    if cur_sid:
        cmd += ["--resume", cur_sid]
    cmd += ["--", prompt]

    try:
        proc = subprocess.Popen(
            cmd,
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        state = "running"
        sync("Resumed from Agent Monitor", force=True)
        started_ev.set()
    except Exception as e:
        state = "failed"
        errors.append(repr(e))
        ended = time.time()
        sync("Failed to launch Claude CLI", force=True)
        started_ev.set()
        return

    def read_err():
        assert proc.stderr is not None
        for line in proc.stderr:
            s = line.strip()
            if s:
                errors.append(s[:500])

    threading.Thread(target=read_err, daemon=True).start()
    assert proc.stdout is not None
    with open(log_path, "w", encoding="utf-8") as lf:
        for line in proc.stdout:
            lf.write(line)
            lf.flush()
            s = line.strip()
            if not s:
                continue
            try:
                ev = json.loads(s)
            except Exception:
                continue
            etype = ev.get("type")
            if etype:
                last_ev_type = str(etype)
                last_ev_at = time.time()
            if etype == "system" and ev.get("subtype") == "init":
                cur_sid = ev.get("session_id") or cur_sid
                sync("Claude session initialized", force=True)
            elif etype == "assistant":
                for blk in ev.get("message", {}).get("content", []):
                    if blk.get("type") == "text" and blk.get("text"):
                        messages.append(blk["text"])
                        br = agent_registry.detect_blocked_reason(blk["text"])
                        if br:
                            block_reason = br
                            state = "blocked"
                sync()
            elif etype == "result":
                cur_sid = ev.get("session_id") or cur_sid
                res = ev.get("result")
                if res:
                    messages.append(res)
                if ev.get("is_error"):
                    errors.append(str(res or "Claude error"))
                    br = agent_registry.detect_blocked_reason(str(res or ""), is_error=True)
                    if br:
                        block_reason = br
                        state = "blocked"
                sync(force=True)

    rc = proc.wait()
    ended = time.time()
    if state == "cancelled" or agent_registry.is_cancelled("ext-claude", job_id):
        state = "cancelled"
    elif rc != 0 and state == "running":
        state = "failed"
    elif state == "running":
        state = "blocked" if block_reason else "completed"
    sync("Cancelled from Agent Monitor" if state == "cancelled" else f"Exited with code {rc}", force=True)


def _run_codex_resume(
    *,
    job_id: str,
    cwd: str,
    prompt: str,
    model: str | None,
    effort: str | None,
    session_id: str | None,
    caller_conv_id: str | None,
    caller_conv_title: str | None,
    worktree_path: str,
    worktree_branch: str,
    base_repo_path: str,
    started_ev: threading.Event,
) -> None:
    import codex_workers_server as cx

    log_dir = DATA_DIR / "jobs"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = str(log_dir / f"{job_id}.jsonl")
    started = time.time()
    messages: list[str] = []
    errors: list[str] = []
    state = "starting"
    ended = None
    last_ev_type = None
    last_ev_at = None
    block_reason = None
    last_sync = 0.0
    proc = None
    cur_tid = session_id

    def sync(explain: str = "", force: bool = False):
        nonlocal last_sync
        now = time.time()
        if not force and now - last_sync < 1.2:
            return
        last_sync = now
        agent_registry.upsert_session(
            harness="ext-codex",
            job_id=job_id,
            state=state,
            cwd=cwd,
            task=prompt,
            model=model or cx.DEFAULT_MODEL,
            effort=effort or cx.DEFAULT_EFFORT,
            session_id=cur_tid,
            started_at=started,
            ended_at=ended,
            last_message=(messages[-1] if messages else ""),
            errors=errors,
            log_path=log_path,
            explain=explain,
            pid=proc.pid if proc else None,
            caller_conversation_id=caller_conv_id,
            caller_conversation_title=caller_conv_title,
            last_event_type=last_ev_type,
            last_event_at=last_ev_at,
            block_reason=block_reason,
            worktree_path=worktree_path,
            worktree_branch=worktree_branch,
            base_repo_path=base_repo_path,
        )

    exe = cx.codex_exe()
    common = ["--json", "--skip-git-repo-check"]
    if model:
        common += ["-m", model]
    if effort:
        common += ["-c", f'model_reasoning_effort="{effort}"']
    if cur_tid:
        cmd = [exe, "exec", "resume", *common, '-c', 'sandbox_mode="workspace-write"', cur_tid, "-"]
    else:
        cmd = [exe, "exec", *common, "-s", "workspace-write", "-C", cwd, "-"]

    try:
        proc = subprocess.Popen(
            cmd,
            cwd=cwd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=cx.job_env(),
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        assert proc.stdin is not None
        proc.stdin.write(prompt.encode("utf-8"))
        proc.stdin.close()
        state = "running"
        sync("Resumed from Agent Monitor", force=True)
        started_ev.set()
    except Exception as e:
        state = "failed"
        errors.append(repr(e))
        ended = time.time()
        sync("Failed to launch Codex CLI", force=True)
        started_ev.set()
        return

    err_buf: list[bytes] = []
    assert proc.stderr is not None and proc.stdout is not None
    threading.Thread(target=lambda: err_buf.append(proc.stderr.read()), daemon=True).start()
    with open(log_path, "ab") as lg:
        for raw in proc.stdout:
            lg.write(raw)
            lg.flush()
            try:
                ev = json.loads(raw.decode("utf-8", "replace"))
            except Exception:
                continue
            t = ev.get("type")
            if t:
                last_ev_type = str(t)
                last_ev_at = time.time()
            if t == "thread.started":
                cur_tid = ev.get("thread_id") or cur_tid
                sync(force=True)
            elif t == "item.completed":
                it = ev.get("item", {})
                if it.get("type") == "agent_message":
                    txt = it.get("text") or ""
                    messages.append(txt)
                    br = agent_registry.detect_blocked_reason(txt)
                    if br:
                        block_reason = br
                        state = "blocked"
                sync()

    rc = proc.wait()
    ended = time.time()
    if state == "cancelled" or agent_registry.is_cancelled("ext-codex", job_id):
        state = "cancelled"
    elif rc != 0 and state == "running":
        tail = (err_buf[0] if err_buf else b"").decode("utf-8", "replace")[-1500:]
        errors.append(f"exit code {rc}: {tail}")
        br = agent_registry.detect_blocked_reason(tail, is_error=True)
        if br:
            block_reason = br
            state = "blocked"
        else:
            state = "failed"
    elif state == "running":
        state = "blocked" if block_reason else "completed"
    sync("Cancelled from Agent Monitor" if state == "cancelled" else f"Exited with code {rc}", force=True)


def intervene_session(harness: str, job_id: str, prompt: str, mode: str = "resume") -> dict:
    text = (prompt or "").strip()
    if not text:
        raise ValueError("Prompt must not be empty")
    sessions = agent_registry.list_sessions(limit=200)
    match = next((s for s in sessions if s.get("harness") == harness and s.get("jobId") == job_id), None)
    if not match:
        raise ValueError(f"Session not found: {harness}/{job_id}")

    if mode == "interrupt_resume" or match.get("state") in ("working", "starting", "blocked"):
        try:
            agent_registry.cancel_session(harness, job_id)
            time.sleep(0.15)
        except Exception:
            pass

    new_job_id = uuid.uuid4().hex[:12]
    cwd = match.get("cwd") or os.getcwd()
    model = match.get("model")
    if model == "(default)":
        model = None
    effort = match.get("effort") or None
    session_id = (match.get("sessionId") or "").strip() or None
    caller_conv_id = match.get("callerConversationId")
    caller_conv_title = match.get("callerConversationTitle")
    worktree_path = match.get("worktreePath") or ""
    worktree_branch = match.get("worktreeBranch") or ""
    base_repo_path = match.get("baseRepoPath") or ""

    started_ev = threading.Event()
    kwargs = dict(
        job_id=new_job_id,
        cwd=cwd,
        prompt=text,
        model=model,
        effort=effort,
        session_id=session_id,
        caller_conv_id=caller_conv_id,
        caller_conv_title=caller_conv_title,
        worktree_path=worktree_path,
        worktree_branch=worktree_branch,
        base_repo_path=base_repo_path,
        started_ev=started_ev,
    )
    if harness == "ext-claude":
        threading.Thread(target=_run_claude_resume, kwargs=kwargs, daemon=True).start()
    elif harness == "ext-codex":
        threading.Thread(target=_run_codex_resume, kwargs=kwargs, daemon=True).start()
    else:
        raise ValueError(f"Unsupported harness for intervention: {harness}")

    started_ev.wait(timeout=1.5)
    return {"harness": harness, "jobId": new_job_id, "sessionId": session_id}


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
                {
                    "name": "intervene_agent_job",
                    "title": "Intervene / Resume Agent Job",
                    "description": "Send a follow-up or intervention prompt to an agent session (optionally interrupting a running job first) and resume it (app-only).",
                    "inputSchema": {
                        "type": "object",
                        "properties": {
                            "harness": {"type": "string"},
                            "jobId": {"type": "string"},
                            "prompt": {"type": "string"},
                            "mode": {"type": "string", "description": "resume or interrupt_resume"},
                        },
                        "required": ["harness", "jobId", "prompt"],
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
        if tname == "intervene_agent_job":
            try:
                res = intervene_session(
                    args.get("harness", ""),
                    args.get("jobId", ""),
                    args.get("prompt", ""),
                    mode=args.get("mode") or "resume",
                )
            except ValueError as e:
                send_error(msg_id, -32602, str(e))
                return
            data = build_snapshot()
            send_response(msg_id, {
                "content": [{"type": "text", "text": f"Intervened {res['harness']}: started job {res['jobId']}"}],
                "structuredContent": {**data, "intervened": res},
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
