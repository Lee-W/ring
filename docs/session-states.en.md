# Session States

RiNG reduces every tracked session to four states, defined by `Status` in
[`src/ring/registry.py`](https://github.com/Lee-W/ring/blob/main/src/ring/registry.py):

- 🔴 **Waiting (`WAITING`)**: the session needs a decision, such as permission, an answer, or a choice.
- 🟢 **Working (`WORKING`)**: the agent is running, a prompt was just submitted, or a tool call is in flight.
- 🟡 **Idle (`IDLE`)**: the current turn finished and RiNG does not believe immediate action is required.
- ⚫ **Ended (`ENDED`)**: the session ended or its local record aged past the active window.

The diagram shows the most common hook-mode transitions. Labels include the actual hook event names where useful; explicit payload fields can still override the ordinary result, as described below.

```mermaid
stateDiagram-v2
    state "🟢 Working（WORKING）" as WORKING
    state "🟡 Idle（IDLE）" as IDLE
    state "🔴 Waiting（WAITING）" as WAITING
    state "⚫ Ended（ENDED）" as ENDED

    [*] --> WORKING: SessionStart / UserPromptSubmit
    WORKING --> IDLE: Stop
    IDLE --> WORKING: prompt submitted / tool started or completed
    WAITING --> WORKING: tool started or completed after a reply
    WORKING --> WAITING: permission prompt / actionable notification / trailing question
    IDLE --> WAITING: permission prompt / actionable notification
    WAITING --> IDLE: Stop without a question
    WORKING --> ENDED: SessionEnd
    IDLE --> ENDED: SessionEnd
    WAITING --> ENDED: SessionEnd
    ENDED --> [*]
```

## Event Reference

- **`SessionStart` / `UserPromptSubmit` → `WORKING`**: unconditional; a new session or a user reply means the agent is working.
- **`Stop` → `IDLE` or `WAITING`**: normalization defaults to `IDLE`. When `detect_stop_questions` is enabled and the last plain-text assistant message ends with a recognized question, the hook handler promotes it to `WAITING` with `waiting_kind=question`.
- **Bare `PermissionRequest` → `WORKING`**: this event only proves that the provider is evaluating permission. Many calls are auto-approved by policy, so it cannot immediately mean “needs you.” A payload that explicitly requires interaction still becomes `WAITING`.
- **Claude Code permission wait → `WAITING`**: when Claude Code actually stops, a later `permission_prompt` notification marks the session waiting and reuses the concrete command detail captured from the bare permission event.
- **Codex permission wait → delayed `WAITING`**: Codex has no later notification. If the last event remains a bare `PermissionRequest` beyond `codex_permission_wait_seconds`, the read path promotes that hook row to `WAITING`; any later hook event clears the condition. If the row is older than `active_window_seconds` and this scan cannot confirm by PID or a same-directory process that the session is still alive (for example, the process scan failed), it is not promoted to `WAITING` and is treated as `ENDED` instead. This cap applies to a `WAITING` row of any provider, not only Codex.
- **`PreToolUse` → `WAITING` or `WORKING`**: `AskUserQuestion`, or non-empty `questions`, `options`, or `choices`, means `WAITING`; any other tool start means `WORKING`.
- **`PostToolUse` → `WORKING`**: the tool ran, so the prior interaction was handled and any stale waiting state is cleared.
- **`Notification` → `WAITING` or `IDLE`**: `permission_prompt`, `elicitation_dialog`, or another action-required payload means `WAITING`; an ordinary notification means `IDLE`. An ordinary notification only settles `WORKING` into `IDLE`; it never demotes an existing `WAITING` — Claude Code's `idle_prompt`, sent after 60 seconds of an idle input box, proves it is still waiting for you, not that you answered. Only `UserPromptSubmit`, `PreToolUse`, `PostToolUse`, or the next `Stop` clears `WAITING`.
- **Explicit override**: `requires_action`, `action_required`, `needs_user_action`, `requires_input`, `interactive`, or a recognized `waiting_for` value takes precedence and selects `WAITING` / `IDLE`. `SessionStart`, `UserPromptSubmit`, and `SessionEnd` are not overridden.
- **`SubagentStop` → no state of its own**: it only removes the leftover waits and pending permission summaries owned by that subagent (by `agent_id`), leaving the foreground and other agents' waits alone. With no existing row, no `agent_id`, or nothing owned by that subagent, nothing is written (no row is created and an ended session is not revived). When there is something to clear, only the wait entries and status change; `last_event`, `last_active`, and `last_action` keep their values. If no waits remain, the status returns to the host session's own state (last foreground event `Stop` gives `IDLE`, a tool event gives `WORKING`; `WORKING` when the last event came from a subagent or cannot be determined).
- **`SessionEnd` → `ENDED`**: the hook handler deletes the registry file, so the session leaves the default board. Visible `ENDED` rows mainly come from zero-config records aging beyond the active window.

## Zero-Config Mode

Without hooks, RiNG can only infer `WORKING`, `IDLE`, and `ENDED` from local records, processes, and idle time. The zero-config scan never guesses `WAITING`; precise waiting comes from hook payloads, trailing-question detection on Stop, or the delayed Codex permission rule. Claude Code sessions launched by an IDE extension (VS Code, Cursor, and similar) have no terminal, but are still recognized as present while their process is alive.
