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
    {"id": "orchestrator-start", "harness": "orchestrator", "roleType": "start", "model": "orchestrator", "effort": "medium", "label": "Orchestrator · 시작", "role": "요구사항 분석 · 작업 분배 (직접 수행)"},
    {"id": "orchestrator-end", "harness": "orchestrator", "roleType": "end", "model": "orchestrator", "effort": "medium", "label": "Orchestrator · 종료", "role": "최종 결과 종합 · 사용자 응답 (직접 수행)"},
    {"id": "agy-neon", "harness": "antigravity", "subagentType": "self", "model": "gemini-4-neon", "effort": "medium", "label": "Antigravity (Neon)", "role": "기획 · 요구사항 정리 · 1차 탐색 (subagent)"},
    {"id": "claude-haiku", "harness": "ext-claude", "model": "haiku", "effort": "low", "label": "Claude Haiku 5.5 (low)", "role": "대규모 자료 조사 · 탐색"},
    {"id": "claude-fable", "harness": "ext-claude", "model": "fable", "effort": "high", "label": "Claude Fable 5.2 (high)", "role": "시스템 설계 · 아키텍처"},
    {"id": "claude-sonnet", "harness": "ext-claude", "model": "sonnet", "effort": "medium", "label": "Claude Sonnet 5.5 (medium)", "role": "기본 구현 · 리팩토링 · 테스트"},
    {"id": "claude-opus", "harness": "ext-claude", "model": "opus", "effort": "high", "label": "Claude Opus 5.5 (high)", "role": "고난도 알고리즘 · 디버깅"},
    {"id": "codex-sol", "harness": "ext-codex", "model": "gpt-6.2-sol", "effort": "medium", "label": "Codex GPT-6.2-Sol (medium)", "role": "독립 코드/설계 리뷰 · 검증"},
    {"id": "codex-astra", "harness": "ext-codex", "model": "gpt-6.2-astra", "effort": "medium", "label": "Codex GPT-6.2-Astra (medium)", "role": "고난도 추론 · 심층 분석 · 리뷰"},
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


def _normalize_edges(edges: list[dict]) -> list[dict]:
    out = []
    for e in edges or []:
        if not isinstance(e, dict):
            continue
        item = dict(e)
        etype = "feedback" if item.get("type") == "feedback" else "handoff"
        item["type"] = etype
        if etype == "feedback":
            try:
                mi = int(item.get("maxIterations") or 2)
            except (TypeError, ValueError):
                mi = 2
            item["maxIterations"] = max(1, min(10, mi))
            item["condition"] = (item.get("condition") or "피드백/수정 사항이 있으면 재작업, 없으면 통과").strip()
            item["resumeSession"] = True
        else:
            item.pop("maxIterations", None)
            item.pop("condition", None)
            item.pop("resumeSession", None)
        out.append(item)
    return out


def _normalize_nodes(nodes: list[dict]) -> list[dict]:
    catalog_map = {a["id"]: a for a in AGENT_CATALOG}
    out = []
    for n in nodes or []:
        if not isinstance(n, dict):
            continue
        item = dict(n)
        meta = catalog_map.get(item.get("agent"), {})
        harness = item.get("harness") or meta.get("harness", "ext-claude")
        is_orch = harness == "orchestrator" or item.get("agent") in ("orchestrator-start", "orchestrator-end")
        if is_orch:
            item["minCount"] = 1
            item["maxCount"] = 1
            item.pop("scalingHint", None)
        else:
            try:
                min_c = int(item.get("minCount") if item.get("minCount") is not None else 1)
            except (TypeError, ValueError):
                min_c = 1
            min_c = max(1, min(10, min_c))
            try:
                max_c = int(item.get("maxCount") if item.get("maxCount") is not None else min_c)
            except (TypeError, ValueError):
                max_c = min_c
            max_c = max(min_c, min(10, max_c))
            item["minCount"] = min_c
            item["maxCount"] = max_c
            hint = (item.get("scalingHint") or "").strip()
            if hint:
                item["scalingHint"] = hint
            else:
                item.pop("scalingHint", None)
        out.append(item)
    return out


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
        "nodes": _normalize_nodes(nodes or []),
        "edges": _normalize_edges(edges or []),
        "updatedAt": time.time(),
    }
    plan = compile_execution_plan(payload)
    payload["stages"] = plan["stages"]
    payload["hasCycle"] = plan["hasCycle"]
    payload["feedbackLoops"] = plan["feedbackLoops"]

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


def _reachable(start: str, graph: dict[str, list[str]]) -> set[str]:
    seen = {start}
    dq = deque([start])
    while dq:
        cur = dq.popleft()
        for nxt in graph.get(cur, []):
            if nxt not in seen:
                seen.add(nxt)
                dq.append(nxt)
    return seen


def compile_execution_plan(flow: dict[str, Any]) -> dict[str, Any]:
    """Topologically sort handoff edges into parallelizable stages and compile feedback loops."""
    nodes = {n["id"]: n for n in _normalize_nodes(flow.get("nodes") or []) if n.get("id")}
    edges = _normalize_edges(flow.get("edges") or [])
    indeg = {nid: 0 for nid in nodes}
    adj: dict[str, list[str]] = defaultdict(list)
    preds: dict[str, list[str]] = defaultdict(list)
    feedback_edges: list[dict[str, Any]] = []

    for e in edges:
        u, v = e.get("from"), e.get("to")
        if u not in nodes or v not in nodes or u == v:
            continue
        if e.get("type") == "feedback":
            feedback_edges.append(e)
        else:
            adj[u].append(v)
            preds[v].append(u)
            indeg[v] += 1

    q = deque([nid for nid, deg in indeg.items() if deg == 0])
    stages: list[list[dict[str, Any]]] = []
    topo_order: dict[str, int] = {}
    visited = 0

    catalog_map = {a["id"]: a for a in AGENT_CATALOG}
    while q:
        level_size = len(q)
        stage_nodes = []
        for _ in range(level_size):
            u = q.popleft()
            topo_order[u] = visited
            visited += 1
            nd = dict(nodes[u])
            meta = catalog_map.get(nd.get("agent"), {})
            nd["harness"] = nd.get("harness") or meta.get("harness", "ext-claude")
            nd["model"] = nd.get("model") or meta.get("model", "sonnet")
            nd["effort"] = nd.get("effort") or meta.get("effort", "medium")
            if nd["harness"] == "orchestrator":
                if meta.get("roleType"):
                    nd["roleType"] = meta["roleType"]
                nd["dynamicScaling"] = False
                nd["executionHint"] = "Executed directly by the main orchestrator (do NOT spawn a subagent)."
            else:
                min_c = nd.get("minCount", 1)
                max_c = nd.get("maxCount", min_c)
                nd["dynamicScaling"] = max_c > min_c
                hints = []
                if nd["harness"] == "antigravity":
                    nd["subagentType"] = nd.get("subagentType") or meta.get("subagentType", "self")
                    hints.append("MUST spawn an independent Antigravity subagent via invoke_subagent(TypeName='self', Role=node.label, Prompt=...) for each instance; NEVER execute directly as the orchestrator.")
                if max_c > min_c:
                    scale_hint = f" (기준: {nd['scalingHint']})" if nd.get("scalingHint") else ""
                    hints.append(
                        f"DYNAMIC SCALING ({min_c}~{max_c}): Orchestrator must choose k in [{min_c}, {max_c}] based on task scope and independent work units{scale_hint}, then launch all k workers in a single parallel turn with non-overlapping subtasks (use isolatedWorktree=true when k>=2 for code edits)."
                    )
                elif min_c > 1:
                    scale_hint = f" (기준: {nd['scalingHint']})" if nd.get("scalingHint") else ""
                    hints.append(
                        f"FIXED PARALLEL ({min_c}): Launch {min_c} parallel workers in a single turn with non-overlapping subtasks{scale_hint} (use isolatedWorktree=true for code edits)."
                    )
                if hints:
                    nd["executionHint"] = " ".join(hints)
            nd["dependsOn"] = preds.get(u, [])
            stage_nodes.append(nd)
            for v in adj[u]:
                indeg[v] -= 1
                if indeg[v] == 0:
                    q.append(v)
        stages.append(stage_nodes)

    has_cycle = visited < len(nodes)

    feedback_loops: list[dict[str, Any]] = []
    for e in feedback_edges:
        u, v = e["from"], e["to"]
        fwd_from_v = _reachable(v, adj)
        bwd_to_u = _reachable(u, preds)
        between = (fwd_from_v & bwd_to_u) | {u, v}
        rerun_ids = sorted(between, key=lambda nid: topo_order.get(nid, 10**9))
        feedback_loops.append({
            "edgeId": e.get("id"),
            "from": u,
            "to": v,
            "maxIterations": e.get("maxIterations", 2),
            "condition": e.get("condition", "피드백/수정 사항이 있으면 재작업, 없으면 통과"),
            "resumeSession": True,
            "rerunNodeIds": rerun_ids,
        })

    return {"stages": stages, "hasCycle": has_cycle, "feedbackLoops": feedback_loops}
