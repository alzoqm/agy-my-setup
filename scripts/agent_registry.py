"""Shared persistent session registry for Antigravity external subagents (ext-claude, ext-codex).

Standard library only. Writes one atomic JSON file per job so that multiple MCP servers
(claude_workers_server, codex_workers_server, agent_monitor_server) can share live
session status without lock contention.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import time
from pathlib import Path
from typing import Any


AGY_DIR = Path.home() / ".gemini" / "antigravity"
BRAIN_DIR = AGY_DIR / "brain"
ANNOTATIONS_DIR = AGY_DIR / "annotations"
WORKTREE_ROOT = AGY_DIR / "worktrees"


def _read_conv_title(cid: str) -> str:
    pb = ANNOTATIONS_DIR / f"{cid}.pbtxt"
    if pb.exists():
        try:
            raw = pb.read_text(encoding="utf-8", errors="ignore")
            m = re.search(r'title:"((?:[^"\\]|\\.)*)"', raw)
            if m:
                t = bytes(m.group(1), "utf-8").decode("unicode_escape", errors="ignore")
                try:
                    t = t.encode("latin1").decode("utf-8")
                except (UnicodeEncodeError, UnicodeDecodeError):
                    pass
                if t:
                    return t
        except OSError:
            pass
    tfile = BRAIN_DIR / cid / ".system_generated" / "logs" / "transcript.jsonl"
    if tfile.exists():
        try:
            with tfile.open("r", encoding="utf-8", errors="ignore") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        obj = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if obj.get("type") == "USER_INPUT":
                        txt = str(obj.get("content", "")).replace("<USER_REQUEST>", "").replace("</USER_REQUEST>", "").strip()
                        txt = " ".join(txt.split())
                        if txt:
                            return txt[:48] + ("..." if len(txt) > 48 else "")
        except OSError:
            pass
    return cid[:8]


def resolve_caller_conversation(conversation_id: str | None = None, conversation_title: str | None = None) -> tuple[str | None, str | None]:
    """Resolve explicit or most-recently-active Antigravity conversation ID and title."""
    cid = (conversation_id or "").strip() or None
    title = (conversation_title or "").strip() or None
    if cid:
        return cid, title or _read_conv_title(cid)
    if BRAIN_DIR.exists():
        latest_cid = None
        latest_mtime = -1.0
        for d in BRAIN_DIR.iterdir():
            if not d.is_dir():
                continue
            tfile = d / ".system_generated" / "logs" / "transcript.jsonl"
            target = tfile if tfile.exists() else d
            try:
                mt = target.stat().st_mtime
                if mt > latest_mtime:
                    latest_mtime = mt
                    latest_cid = d.name
            except OSError:
                continue
        if latest_cid:
            return latest_cid, title or _read_conv_title(latest_cid)
    return None, title


def registry_dir() -> Path:
    override = os.environ.get("AGENT_SESSIONS_DIR")
    if override:
        p = Path(override)
    else:
        base = os.environ.get("PLUGIN_DATA") or str(Path(__file__).resolve().parent)
        p = Path(base) / "agent_sessions"
    p.mkdir(parents=True, exist_ok=True)
    return p


def _pid_alive(pid: int | None) -> bool:
    if not pid or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def _normalize_state(raw_state: str, pid: int | None, ended_at: float | None) -> tuple[str, bool]:
    """Map internal job states to Herdr-style display states and detect stale processes."""
    if raw_state in ("starting", "running", "blocked"):
        if ended_at is None and pid is not None and not _pid_alive(pid):
            return "stale", True
        if raw_state == "blocked":
            return "blocked", False
        return ("working" if raw_state == "running" else "starting"), False
    if raw_state == "completed":
        return "done", False
    return raw_state, False


_BLOCK_PATTERNS = (
    re.compile(r"(?i)(permission\s+denied|requires?\s+(?:user\s+)?approval|approve\s+this|allow\s+once|allow\s+always)"),
    re.compile(r"(?i)(waiting\s+for\s+(?:user|your)\s+(?:input|confirmation|response|approval))"),
    re.compile(r"\[[yY]/[nN]\]|\([yY]/[nN]\)"),
)


def detect_blocked_reason(text: str | None, is_error: bool = False) -> str | None:
    """Conservatively detect whether an agent message/error indicates a blocked approval/input state."""
    if not text:
        return None
    tail = text.strip()[-600:]
    for pat in _BLOCK_PATTERNS:
        m = pat.search(tail)
        if m:
            return f"Matched prompt pattern: {m.group(0)}"
    if is_error and "permission" in tail.lower():
        return "Permission error reported by agent"
    return None


def upsert_session(
    *,
    harness: str,
    job_id: str,
    state: str,
    cwd: str,
    task: str,
    model: str | None = None,
    effort: str | None = None,
    session_id: str | None = None,
    started_at: float | None = None,
    ended_at: float | None = None,
    last_message: str | None = None,
    commands_run: list[dict[str, Any]] | None = None,
    changed_files: Any = None,
    errors: list[str] | None = None,
    usage: dict[str, Any] | None = None,
    cost_usd: float | None = None,
    log_path: str | None = None,
    explain: str | None = None,
    pid: int | None = None,
    caller_conversation_id: str | None = None,
    caller_conversation_title: str | None = None,
    last_event_type: str | None = None,
    last_event_at: float | None = None,
    block_reason: str | None = None,
    worktree_path: str | None = None,
    worktree_branch: str | None = None,
    base_repo_path: str | None = None,
) -> None:
    """Atomically write/update a job session record."""
    rdir = registry_dir()
    target = rdir / f"{harness}_{job_id}.json"
    now = time.time()

    payload = {
        "jobId": job_id,
        "harness": harness,
        "sessionId": session_id,
        "rawState": state,
        "model": model or "(default)",
        "effort": effort or "",
        "cwd": cwd,
        "task": (task or "")[:2000],
        "startedAt": started_at or now,
        "updatedAt": now,
        "endedAt": ended_at,
        "lastMessage": (last_message or "")[:1500],
        "commandsRun": (commands_run or [])[-20:],
        "changedFiles": changed_files,
        "errors": (errors or [])[-10:],
        "usage": usage,
        "costUsd": cost_usd,
        "logPath": log_path,
        "explain": explain or "",
        "pid": pid,
        "callerConversationId": caller_conversation_id,
        "callerConversationTitle": caller_conversation_title or (caller_conversation_id[:8] if caller_conversation_id else "unknown"),
        "lastEventType": last_event_type or "",
        "lastEventAt": last_event_at or now,
        "blockReason": block_reason or "",
        "worktreePath": worktree_path or "",
        "worktreeBranch": worktree_branch or "",
        "baseRepoPath": base_repo_path or "",
    }

    tmp = rdir / f".{harness}_{job_id}.{os.getpid()}.tmp"
    try:
        tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, target)
    except OSError:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass


def list_sessions(limit: int = 50) -> list[dict[str, Any]]:
    """Read all recorded sessions sorted by updatedAt descending."""
    rdir = registry_dir()
    now = time.time()
    items: list[dict[str, Any]] = []

    for fpath in rdir.glob("*.json"):
        if fpath.name.startswith("."):
            continue
        try:
            data = json.loads(fpath.read_text(encoding="utf-8", errors="replace"))
        except (OSError, json.JSONDecodeError):
            continue

        raw_state = data.get("rawState") or "unknown"
        pid = data.get("pid")
        ended_at = data.get("endedAt")
        display_state, is_stale = _normalize_state(raw_state, pid, ended_at)

        started_at = float(data.get("startedAt") or now)
        updated_at = float(data.get("updatedAt") or started_at)
        last_ev_at = float(data.get("lastEventAt") or updated_at)
        last_ev_type = data.get("lastEventType") or ""
        block_reason = data.get("blockReason") or ""
        end_ref = float(ended_at) if ended_at else now

        explain = data.get("explain") or ""
        ev_age = max(0, int(now - last_ev_at))
        if is_stale:
            explain = "Process no longer alive (server restarted or exited unexpectedly)"
        elif display_state == "blocked":
            explain = block_reason or "Waiting for user approval or input"
        elif display_state == "working":
            ev_tag = f" ({last_ev_type})" if last_ev_type else ""
            if ev_age >= 60:
                explain = f"No stream event for {ev_age}s{ev_tag} · long tool or waiting"
            else:
                explain = f"Active stream{ev_tag} · last event {ev_age}s ago"
        elif not explain:
            if display_state == "done":
                explain = "Completed normally"
            elif display_state == "failed":
                explain = "Exited with error"

        items.append({
            **data,
            "state": display_state,
            "isStale": is_stale,
            "elapsedSec": round(max(0.0, end_ref - started_at), 1),
            "explain": explain,
        })

    items.sort(key=lambda x: (0 if x.get("state") == "blocked" else 1, -float(x.get("updatedAt") or 0)))
    return items[:limit]


def group_agents(sessions: list[dict[str, Any]], history_limit: int = 10) -> list[dict[str, Any]]:
    """Group job sessions by agent identity (harness + sessionId/threadId, fallback jobId) with recent history."""
    groups: dict[str, list[dict[str, Any]]] = {}
    for s in sessions:
        harness = s.get("harness") or "unknown"
        sid = (s.get("sessionId") or "").strip()
        jid = s.get("jobId") or ""
        key = f"{harness}:s:{sid}" if sid else f"{harness}:j:{jid}"
        groups.setdefault(key, []).append(s)

    agents: list[dict[str, Any]] = []
    for key, jobs in groups.items():
        jobs.sort(key=lambda x: (0 if x.get("state") == "blocked" else 1, -float(x.get("updatedAt") or 0)))
        latest = dict(jobs[0])
        recent = jobs[:max(1, history_limit)]
        latest["agentKey"] = key
        latest["historyCount"] = len(jobs)
        latest["history"] = [
            {
                "jobId": j.get("jobId"),
                "state": j.get("state"),
                "task": j.get("task") or "",
                "lastMessage": j.get("lastMessage") or "",
                "startedAt": j.get("startedAt"),
                "endedAt": j.get("endedAt"),
                "updatedAt": j.get("updatedAt"),
                "elapsedSec": j.get("elapsedSec"),
                "changedFiles": j.get("changedFiles"),
                "errors": j.get("errors") or [],
                "explain": j.get("explain") or "",
                "logPath": j.get("logPath") or "",
                "model": j.get("model") or "",
                "effort": j.get("effort") or "",
            }
            for j in recent
        ]
        agents.append(latest)

    agents.sort(key=lambda x: (0 if x.get("state") == "blocked" else 1, -float(x.get("updatedAt") or 0)))
    return agents


def find_latest_by_session(harness: str, session_id: str) -> dict[str, Any] | None:
    """Find the most recent recorded job for a given harness + sessionId/threadId."""
    if not session_id:
        return None
    for s in list_sessions(limit=200):
        if s.get("harness") == harness and s.get("sessionId") == session_id:
            return s
    return None


def clear_finished_sessions() -> int:
    """Remove session files for finished/stale jobs. Returns count removed."""
    rdir = registry_dir()
    removed = 0
    for fpath in rdir.glob("*.json"):
        if fpath.name.startswith("."):
            continue
        try:
            data = json.loads(fpath.read_text(encoding="utf-8", errors="replace"))
        except (OSError, json.JSONDecodeError):
            continue
        disp, _ = _normalize_state(data.get("rawState") or "", data.get("pid"), data.get("endedAt"))
        if disp in ("done", "failed", "cancelled", "stale"):
            try:
                fpath.unlink()
                removed += 1
            except OSError:
                pass
    return removed


def is_cancelled(harness: str, job_id: str) -> bool:
    """Check whether a session was already marked cancelled externally (e.g. from Agent Monitor)."""
    target = registry_dir() / f"{harness}_{job_id}.json"
    if not target.exists():
        return False
    try:
        data = json.loads(target.read_text(encoding="utf-8", errors="replace"))
        return data.get("rawState") == "cancelled"
    except (OSError, json.JSONDecodeError):
        return False


def cancel_session(harness: str, job_id: str) -> dict[str, Any]:
    """Terminate a running session process by PID and mark it cancelled in registry."""
    rdir = registry_dir()
    target = rdir / f"{harness}_{job_id}.json"
    if not target.exists():
        raise ValueError(f"Session not found: {harness}/{job_id}")
    data = json.loads(target.read_text(encoding="utf-8", errors="replace"))
    pid = data.get("pid")
    if pid and _pid_alive(pid):
        try:
            import signal
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass
    data["rawState"] = "cancelled"
    data["endedAt"] = time.time()
    data["updatedAt"] = time.time()
    data["explain"] = "Cancelled from Agent Monitor"
    tmp = rdir / f".{harness}_{job_id}.{os.getpid()}.tmp"
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, target)
    return data


def detect_git_branch(cwd: str) -> str:
    """Return current git branch name for a directory, or empty string."""
    if not cwd or not os.path.isdir(cwd):
        return ""
    try:
        r = subprocess.run(
            ["git", "-C", cwd, "rev-parse", "--abbrev-ref", "HEAD"],
            capture_output=True, text=True, timeout=2,
        )
        return r.stdout.strip() if r.returncode == 0 else ""
    except Exception:
        return ""


def create_isolated_worktree(repo_cwd: str, harness: str, job_id: str, branch_name: str | None = None) -> tuple[str, str, str]:
    """Create an isolated git worktree for a job. Returns (worktree_path, branch, base_repo_root)."""
    top = subprocess.run(
        ["git", "-C", repo_cwd, "rev-parse", "--show-toplevel"],
        capture_output=True, text=True, timeout=5,
    )
    if top.returncode != 0:
        raise ValueError(f"isolatedWorktree requires a git repository: {repo_cwd}")
    repo_root = top.stdout.strip()
    branch = (branch_name or "").strip() or f"agy/{harness}/{job_id}"
    WORKTREE_ROOT.mkdir(parents=True, exist_ok=True)
    wt_dir = WORKTREE_ROOT / f"{Path(repo_root).name}-{job_id}"
    res = subprocess.run(
        ["git", "-C", repo_root, "worktree", "add", "-b", branch, str(wt_dir), "HEAD"],
        capture_output=True, text=True, timeout=15,
    )
    if res.returncode != 0:
        raise ValueError(f"git worktree add failed: {res.stderr.strip() or res.stdout.strip()}")
    return str(wt_dir), branch, repo_root


def cleanup_worktree(harness: str, job_id: str) -> dict[str, Any]:
    """Remove an isolated git worktree and update the session record."""
    rdir = registry_dir()
    target = rdir / f"{harness}_{job_id}.json"
    if not target.exists():
        raise ValueError(f"Session not found: {harness}/{job_id}")
    data = json.loads(target.read_text(encoding="utf-8", errors="replace"))
    wt = data.get("worktreePath") or ""
    base = data.get("baseRepoPath") or ""
    branch = data.get("worktreeBranch") or ""
    if wt and base and os.path.isdir(wt):
        subprocess.run(["git", "-C", base, "worktree", "remove", "--force", wt], capture_output=True, text=True, timeout=15)
    if branch and base:
        subprocess.run(["git", "-C", base, "branch", "-D", branch], capture_output=True, text=True, timeout=5)
    data["worktreePath"] = ""
    data["explain"] = (data.get("explain") or "") + " · Worktree cleaned up"
    data["updatedAt"] = time.time()
    tmp = rdir / f".{harness}_{job_id}.{os.getpid()}.tmp"
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, target)
    return data


def get_git_diff(cwd: str, max_chars: int = 24000) -> dict[str, Any]:
    """Collect git status and diff (unstaged + staged + untracked summary) for a workspace."""
    if not cwd or not os.path.isdir(cwd):
        return {"isGit": False, "status": "", "diff": "", "error": f"Directory not found: {cwd}"}
    chk = subprocess.run(["git", "-C", cwd, "rev-parse", "--is-inside-work-tree"], capture_output=True, text=True, timeout=3)
    if chk.returncode != 0:
        return {"isGit": False, "status": "", "diff": "", "error": "Not a git repository"}
    st = subprocess.run(["git", "-C", cwd, "status", "--short"], capture_output=True, text=True, timeout=5)
    df = subprocess.run(["git", "-C", cwd, "diff", "HEAD"], capture_output=True, text=True, timeout=10)
    diff_txt = df.stdout if df.returncode == 0 else ""
    truncated = len(diff_txt) > max_chars
    if truncated:
        diff_txt = diff_txt[:max_chars] + "\n... [truncated]"
    return {
        "isGit": True,
        "branch": detect_git_branch(cwd),
        "status": st.stdout.strip(),
        "diff": diff_txt,
        "truncated": truncated,
    }


def read_log_tail(log_path: str, max_lines: int = 80) -> list[str]:
    """Safely read the last N lines of a job log file."""
    if not log_path:
        return []
    p = Path(log_path)
    if not p.exists() or not p.is_file():
        return []
    try:
        lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
        return lines[-max_lines:]
    except OSError:
        return []
