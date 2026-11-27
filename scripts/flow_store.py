"""Persistent store and DAG topological planner for Agent Flow templates."""
from __future__ import annotations

import json
import os
import re
import time
from collections import defaultdict, deque
from pathlib import Path
from typing import Any

AGENT_CATALOG = [
    {"id": "agy-neon", "harness": "antigravity", "subagentType": "self", "model": "gemini-4-neon", "effort": "medium", "label": "Antigravity (Neon)", "role": "기획 · 요구사항 정리 · 1차 탐색 (subagent)"},
    {"id": "claude-haiku", "harness": "ext-claude", "model": "haiku", "effort": "low", "label": "Claude Haiku 5.5 (low)", "role": "대규모 자료 조사 · 탐색"},
    {"id": "claude-fable", "harness": "ext-claude", "model": "fable", "effort": "high", "label": "Claude Fable 5.2 (high)", "role": "시스템 설계 · 아키텍처"},
    {"id": "claude-sonnet", "harness": "ext-claude", "model": "sonnet", "effort": "medium", "label": "Claude Sonnet 5.5 (medium)", "role": "기본 구현 · 리팩토링 · 테스트"},
    {"id": "claude-opus", "harness": "ext-claude", "model": "opus", "effort": "high", "label": "Claude Opus 5.5 (high)", "role": "고난도 알고리즘 · 디버깅"},
    {"id": "codex-sol", "harness": "ext-codex", "model": "gpt-6.2-sol", "effort": "medium", "label": "Codex GPT-6.2-Sol (medium)", "role": "독립 코드/설계 리뷰 · 검증"},
    {"id": "codex-luna", "harness": "ext-codex", "model": "gpt-6-luna", "effort": "medium", "label": "Codex GPT-6-Luna (medium)", "role": "이미지 · 에셋 생성"},
]


def flows_dir() -> Path:
    override = os.environ.get("AGENT_FLOWS_DIR")
    if override:
        p = Path(override)
    else:
        base = os.environ.get("PLUGIN_DATA") or str(Path(__file__).resolve().parent)
        p = Path(base) / "agent_flows"
    p.mkdir(parents=True, exist_ok=True)
    return p


def _slug(name: str) -> str:
    s = re.sub(r"[^\w가-힣-]+", "_", (name or "").strip()).strip("_")
    return s or f"flow_{int(time.time())}"


def list_flows() -> list[dict[str, Any]]:
    d = flows_dir()
    items = []
    for fpath in d.glob("*.json"):
        if fpath.name.startswith("."):
            continue
        try:
            data = json.loads(fpath.read_text(encoding="utf-8", errors="replace"))
            items.append(data)
        except (OSError, json.JSONDecodeError):
            continue
    items.sort(key=lambda x: float(x.get("updatedAt") or 0), reverse=True)
    return items


def get_flow(name: str) -> dict[str, Any] | None:
    target_norm = (name or "").strip().lower()
    if not target_norm:
        return None
    for fl in list_flows():
        if (fl.get("name") or "").strip().lower() == target_norm:
            return fl
    # Partial/slug fallback
    for fl in list_flows():
        if target_norm in (fl.get("name") or "").strip().lower():
            return fl
    return None


def save_flow(name: str, description: str, nodes: list[dict], edges: list[dict]) -> dict[str, Any]:
    clean_name = (name or "").strip()
    if not clean_name:
        raise ValueError("플로우 이름은 비워둘 수 없습니다.")
    d = flows_dir()
    slug = _slug(clean_name)
    # Remove any old file with exact same name under different slug if needed
    payload = {
        "name": clean_name,
        "slug": slug,
        "description": (description or "").strip(),
        "nodes": nodes or [],
        "edges": edges or [],
        "updatedAt": time.time(),
    }
    plan = compile_execution_plan(payload)
    payload["stages"] = plan["stages"]
    payload["hasCycle"] = plan["hasCycle"]

    target = d / f"{slug}.json"
    tmp = d / f".{slug}.{os.getpid()}.tmp"
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, target)
    return payload


def delete_flow(name: str) -> bool:
    d = flows_dir()
    target_norm = (name or "").strip().lower()
    removed = False
    for fpath in d.glob("*.json"):
        try:
            data = json.loads(fpath.read_text(encoding="utf-8", errors="replace"))
            if (data.get("name") or "").strip().lower() == target_norm or fpath.stem == _slug(name):
                fpath.unlink()
                removed = True
        except (OSError, json.JSONDecodeError):
            continue
    return removed


def compile_execution_plan(flow: dict[str, Any]) -> dict[str, Any]:
    """Topologically sort flow nodes into parallelizable execution stages."""
    nodes = {n["id"]: n for n in (flow.get("nodes") or []) if n.get("id")}
    edges = flow.get("edges") or []
    indeg = {nid: 0 for nid in nodes}
    adj: dict[str, list[str]] = defaultdict(list)
    preds: dict[str, list[str]] = defaultdict(list)

    for e in edges:
        u, v = e.get("from"), e.get("to")
        if u in nodes and v in nodes and u != v:
            adj[u].append(v)
            preds[v].append(u)
            indeg[v] += 1

    q = deque([nid for nid, deg in indeg.items() if deg == 0])
    stages: list[list[dict[str, Any]]] = []
    visited = 0

    catalog_map = {a["id"]: a for a in AGENT_CATALOG}
    while q:
        level_size = len(q)
        stage_nodes = []
        for _ in range(level_size):
            u = q.popleft()
            visited += 1
            nd = dict(nodes[u])
            meta = catalog_map.get(nd.get("agent"), {})
            nd["harness"] = nd.get("harness") or meta.get("harness", "ext-claude")
            nd["model"] = nd.get("model") or meta.get("model", "sonnet")
            nd["effort"] = nd.get("effort") or meta.get("effort", "medium")
            if nd["harness"] == "antigravity":
                nd["subagentType"] = nd.get("subagentType") or meta.get("subagentType", "self")
                nd["executionHint"] = "MUST spawn an independent Antigravity subagent via invoke_subagent(TypeName='self', Role=node.label, Prompt=...) for each node; NEVER execute directly as the orchestrator."
            nd["dependsOn"] = preds.get(u, [])
            stage_nodes.append(nd)
            for v in adj[u]:
                indeg[v] -= 1
                if indeg[v] == 0:
                    q.append(v)
        stages.append(stage_nodes)

    has_cycle = visited < len(nodes)
    return {"stages": stages, "hasCycle": has_cycle}
