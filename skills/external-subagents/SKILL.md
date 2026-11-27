---
name: external-subagents
description: Delegate tasks to the enabled external subagent MCP servers (claude, codex) using this machine's custom model, effort, and quota routing config.
---

# External Subagents (Active Machine Config)

Primary harness: **`ext-claude`** | Fallback order: `ext-claude` -> `ext-codex`

### Antigravity (Planning)
- **Planning tier**: `gemini 4 neon` (`medium`) — handles planning (기획), requirement scoping, task breakdown, and lightweight local reads/checks.

### `ext-claude` (**Primary Worker (~80%)**)
- Tools: `claude_start`, `claude_send`, `claude_poll`, `claude_result`, `claude_cancel`, `claude_list`, `claude_info`.
- **Research/bulk survey tier (pass explicitly)**: `model="haiku", effort="low"` (Haiku 5.5) for large-scale information gathering, multi-file surveys, and high-volume read-only exploration.
- **Design/architect tier (pass explicitly)**: `model="fable", effort="high"` (Fable 5.2).
- **Default/normal tier (used when `model`/`effort` omitted)**: `sonnet` (`medium`, Sonnet 5.5) for primary implementation work.
- **Hard tier (pass explicitly)**: `model="opus", effort="high"` (Opus 5.5) for difficult tasks and complex debugging.
- Flow: `claude_start(workspacePath, task, wait=true/false)` -> `claude_send(sessionId, task)`.

### `ext-codex` (Dedicated Reviewer / Specialist (~20%))
- **`ext-codex` Tools**: `codex_start`, `codex_send`, `codex_poll`, `codex_result`, `codex_cancel`, `codex_list`, `codex_info`.
- **Review tier (Codex only)**: `gpt-6.2-sol` (`reasoningEffort="medium"`) via `ext-codex` handles all code/design reviews and sandboxed verification.
- **Asset tier**: `gpt-6-luna` (`medium`).
- Flow: `codex_start(workspacePath, task, model="gpt-6.2-sol", reasoningEffort="medium", wait=true/false)` -> `codex_send(threadId, task)`.

## Fallback & Escalation
1. Start normal tasks on the harness's normal tier; escalate to its hard tier on complex architecture, RCA, or failure.
2. If the primary harness is rate-limited, fall back in order: `ext-claude` -> `ext-codex` -> direct Antigravity execution.

## Named Agent Flow Templates (`agent-flow`)
- When the user references a named flow template, fetch it with `get_agent_flow(name)` (or `list_agent_flows`), and orchestrate each stage in `stages` sequentially while running nodes within the same stage in parallel, forwarding prior stage summaries/diffs to dependent nodes.
- For any node with `harness: "antigravity"` (such as `agy-neon`), **never** execute it directly in the orchestrator turn; always spawn an independent subagent via `invoke_subagent(TypeName="self", Role=<node label>, Prompt=<node prompt + context>)` in parallel for each node in that stage.
- **Parallel launch rule**: Within any stage that has multiple nodes, issue all `claude_start(..., wait=false)`, `codex_start(..., wait=false)`, and `invoke_subagent(...)` calls in the **same turn**, then wait together via `claude_poll(jobIds=[...], waitMs=...)` / `codex_poll(jobIds=[...], waitMs=...)` before advancing to the next stage.
