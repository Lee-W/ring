# RiNG 🎤

Start with the [documentation home page](index.md) for the product overview, installation, and first use. This page focuses on operations and advanced reference material.

## Common Commands

| Command | Purpose |
|---------|---------|
| `ring` | Print a one-shot snapshot |
| `ring --watch` | Keep refreshing; enters the TUI when Textual is installed |
| `ring --watch --interval 1` | Refresh every second |
| `ring --watch --count N` | Stop after N frames, useful for tests / CI |
| `ring --all` | Show ended sessions too |
| `ring --no-legend` | Hide the legend |
| `ring --lang zh-Hant` | Switch UI language |
| `ring focus SESSION_ID` | Focus a specific session; unique prefixes work |
| `ring config` | Show config path and effective settings |
| `ring config set KEY VALUE` | Write one config value |
| `ring quiet` | Show temporary global mute (quiet) status |
| `ring quiet on` / `off` / `30m` | Turn quiet on/off, or on for a while (auto-clears) |
| `ring doctor` | Read-only environment diagnosis |
| `ring digest --since 4h` | Away summary: recent session state and wait stats |
| `ring gc --dry-run` | Preview RiNG-owned stale state cleanup |
| `ring gc` | Clean RiNG-owned stale state files |
| `ring --format json` | Machine-readable board snapshot (for jq / scripts) |
| `ring --format oneline` | `🔴2 🟢1 🟡3` one-liner (for status bars) |
| `ring stats` | Waiting stats: how long agents kept 🔴 waiting in the last 7 days |
| `ring completion zsh` | Print a shell completion script (zsh / bash) |

### Status Bar Integration (`--format`)

```sh
ring --format oneline        # 🔴2 🟢1 🟡3 (empty output when no sessions, so the segment collapses)
ring --format json | jq '.counts.waiting'
```

- **tmux**: `set -g status-right '#(ring --format oneline) …'` (with `status-interval 5`).
- **SwiftBar / xbar / waybar**: wrap `ring --format oneline` or consume the JSON.
- JSON keys are a stable interface (additive only), safe to script against.

Each session's `waiting_requests` lists its active waits with `id` (an opaque request identifier),
`owner` (`foreground`, `agent:<id>`, or `unknown`), `kind`, and `detail`. Non-waiting sessions return
an empty array. Compare newly added request IDs within the same session to detect a wait that was
resolved and replaced between polls. Do not use `last_active` or `heartbeat_at` as a waiting
revision: background activity updates them too. Removing requests is not a new wait, and counts
still count sessions.

### Terminal column

When sessions run in two or more different terminals (kitty, iTerm2, Terminal.app, Ghostty, WezTerm, VS Code, tmux, ...),
the board adds a "terminal" column showing where each session lives. If you only use one terminal (however many windows
or tabs), the column is not shown. Inside tmux it always shows `tmux` (the exact pane is in the "go to" column).
When the column is shown, only iTerm2 gets a window suffix, and only when its sessions span several windows (for example
`iTerm2:w1`); kitty, tmux, Ghostty, WezTerm, Terminal.app, VS Code and Rex show the name only.

- Labels are at most 16 characters; overly long names are shortened.
- The column only appears when the present sessions span two or more distinct terminals; `—` (nothing recorded) does not
  count as a terminal and never triggers the column on its own.
- The hook records the value from the environment at event time, so sessions found only by scanning (no hook installed)
  have an empty value (shown as `—`).
- JSON always carries `terminal` and `terminal_id` per session (empty string when unknown).
- The hook still records ids for kitty (`KITTY_WINDOW_ID`, `KITTY_PID`) and iTerm2 (`ITERM_SESSION_ID`); other terminals
  are recognised by kind only. Display uses only iTerm2's `w<N>` (window index; the format is seen on one local sample
  and not confirmed by official docs); if it cannot be parsed, no suffix is added.

### Shell Completion (`ring completion`)

```sh
# ~/.zshrc
eval "$(ring completion zsh)"
# ~/.bashrc
eval "$(ring completion bash)"
```

Completes subcommands, flags, and `config set` keys; `ring focus` prompts for a session id or unique prefix.

## Watch Mode

- With **Textual** (`[tui]` extra) in a real terminal: interactive TUI.
  Use `↑/↓` to select, `Enter` / `Space` to jump, `p` to reply to a permission request in place, `n` to name a session, `a` to toggle ended sessions, `dd` to hide a session (it reappears automatically once it has new activity), `r` to refresh, and `q` to quit.
  If you have vim muscle memory like I do, `j/k` move up/down and `g/G` jump to the first/last row.
  The same j/k/g/G also work in the `p` permission reply modal.
  When the selected row is 🔴 waiting, a line under the table shows **what it is concretely waiting for** (the command to run, the question asked; hook mode only).
  Claude Code background agents carry a `⚙` badge. They have no terminal to jump to, so selecting one shows a `claude --resume` hint; completed agents are folded into ended sessions by default and remain available via `a`.
- Otherwise: Rich polling; without Rich, plain text.

### Jump To A Session

Select a session and press `Enter`, or run `ring focus SESSION_ID` with a full id or unique prefix.
RiNG focuses the terminal where that session is running. If the TUI is already open, `ring focus`
hands the request to the TUI so it selects that session; otherwise it focuses the terminal directly.

- **tmux**: switches directly to the pane via `switch-client`.
- **Neovim `:terminal`**: uses the terminal job's inherited `$NVIM` server socket to switch to the exact buffer, then lets the outer tmux or terminal focuser raise its pane/window.
- **Rex** on macOS: uses the local Rex CLI to find the pane by `tty` and bring Rex forward.
  This works with the default local Rex Server. RiNG looks for the CLI on PATH and in the standard Rex.app installation.
  Enable **Remote Control** in **Settings → General → Client Info** in Rex to jump directly to a pane.
  Add `"Rex"` if you use a custom `focusers` list.
- **iTerm2 / Terminal.app** on macOS: uses the session `tty` and AppleScript to focus the matching tab. The first run may ask for macOS Automation permission.
- **kitty**: connects to kitty's remote-control socket, lists its windows, matches the right one by `tty`, and calls `focus-window`; on macOS it also always sends one extra AppleScript activate afterwards (when a window was minimized to the Dock, `focus-window` only un-minimizes it and does not raise the app). **Prerequisite**: remote control is off by default — set `allow_remote_control` to `yes`/`socket`/`socket-only` and set `listen_on` in `kitty.conf` (e.g. `listen_on unix:/tmp/kitty-{kitty_pid}`); without it, this focuser quietly skips and does not affect the others. **Limits**: only scans sockets under `/tmp`; the Linux path is untested. **Note**: if your config already sets an explicit `focusers` list (instead of using the built-in default), the new version does not silently add `"kitty"` for you — add it yourself.
- **Linux X11 window** (`wmctrl`, best-effort fallback): for Linux without tmux — walks from the `tty` up to the terminal window that owns it and raises it via `wmctrl`. **Limits**: X11 only (usually a no-op on Wayland), raises the whole window but cannot pick the tab, and gnome-terminal's client/server model may not match. Requires `apt install wmctrl`.

TTY matching is most accurate in hook mode. Without hooks, Codex falls back to zero-config matching:
one live Codex session per cwd can jump correctly; multiple live Codex sessions in the same cwd are shown conservatively to avoid focusing the wrong tab.

When a jump does not land, every attempt is logged to `~/.config/ring/focus.jsonl` (one line per
jump, with each focuser's answer), so you can tell the failure modes apart afterwards: an empty
`tty` (none was captured), every focuser reporting `skip` (the tty is stale — the tab is most
likely gone), or iTerm2 reporting `unraised` (the tab was found but its window did not come
forward, usually because it lives on another Space).

### Jump From Neovim With RiNG.nvim

After installing and configuring [RiNG.nvim](https://github.com/Lee-W/ring.nvim), run `:RingJump`
to fetch a fresh snapshot and choose from all waiting sessions with `vim.ui.select()`. Each entry
shows the project/label, provider, short ID, and waiting reason. An in-flight poll is reused;
selection runs `ring focus` with the full session ID, while cancellation does nothing.

An optional mapping (the plugin does not install key mappings):

```lua
vim.keymap.set("n", "<leader>rj", "<cmd>RingJump<cr>", { desc = "Jump to waiting agent" })
```

If RiNG's TUI is running, the request returns to the board and selects that row. Otherwise it
attempts to focus the session's terminal. The terminal setup and session-location requirements
above still apply; this does not open a new session for a background agent without a terminal.
Failed or incomplete queries never use an old cached list. Errors and timeouts are reported even
when automatic waiting notifications are disabled.

With a custom executable or wrapper, configure both `command` and `focus_command` in the plugin
so queries and focus target the same environment. `focus_timeout` separately controls the focus
timeout (15 seconds by default). Use `:checkhealth ring` to check both executables and
`:help ring.nvim` for the complete reference.

With versions that support `waiting_requests`, RiNG.nvim also notifies on a new waiting round in
the same session, naming a newly waiting background request even when a foreground wait remains.
The initial Neovim snapshot stays silent. Older RiNG versions or custom output without request
identities fall back to session-ID tracking; counts-only output notifies only on a rising count.
If the provider supplies neither a request ID nor an intervening progress event and the prompts
are identical, a new waiting round cannot be distinguished reliably.

### Reply To Permission Requests In Place (`p`)

With the cursor on a 🔴 waiting row, press `p`. RiNG reads that session's screen, parses the
permission dialog (Claude Code's "Do you want to proceed?" box, including background-subagent
ones with a "from the … agent" header), and lists the numbered options verbatim in a modal.
After you pick one, RiNG **captures the screen again** to confirm the dialog is still there and
unchanged (it may have been answered while you were deciding), only then sends that single
digit, and re-checks that the dialog actually disappeared.
Once the reply is verified, the TUI immediately clears that waiting revision if the session has
only one pending wait. Only a newer hook event, such as another permission request, can mark it
as waiting again. When multiple agents share a waiting session, answering one dialog does not
resolve the others: the waiting marker remains until their hooks confirm progress.

- **Sessions inside tmux**: reads the screen with `tmux capture-pane` and sends keys with
  `tmux send-keys`.
- **Sessions in a plain iTerm2 tab on macOS** (no tmux): locates the matching iTerm2 session by
  its `tty` via AppleScript, and both reads the screen and sends keys through `osascript`. The
  first use triggers the macOS Automation permission prompt ("allow control of iTerm2") — allow
  it once.
- **Sessions in a kitty window** (no tmux): reads the screen with `kitty @ get-text` and sends
  digits with `kitty @ send-text`, using the same `tty` → window matching as the "Jump To A
  Session" kitty focuser above. **Prerequisite**: same as that kitty focuser — remote control
  must be enabled. **Limits**: sessions inside tmux always use the tmux backend, never kitty;
  the Linux path is untested.
- **Sessions directly in Rex on macOS**: uses the same pane lookup as jumping and recognizes dialogs in the visible screen.

Safety first: if no recognizable dialog can be parsed (missing markers, numbering, or cursor),
RiNG only shows a toast and **never sends a key** — without the dialog, keystrokes would land in
the chat input box as text. If the dialog happens to vanish in the instant the digit is sent and
the digit lands in the input box, RiNG sends a Backspace to clean it up and warns you.

**Limits**: reading the screen requires a tmux pane coordinate or a detectable tty in iTerm2 or Rex
on macOS, or in kitty with remote control enabled. For other sessions, press `Enter` to jump over and reply there.

### Notifications

Default behavior: with hooks installed, the moment a session changes to 🔴 waiting, the hook beeps
and sends a system notification right then — **no RiNG board needs to be open**, so it rings you even
after you close the terminal (notifications are event-driven, not polled). While a TUI is open, it
also nudges you again in-app (a toast) at 30s / 120s / 300s if the session keeps waiting.
Sound defaults to a single beep on the **first** transition to waiting (`notify_sound_events = ["waiting"]`);
repeat reminders and summary notifications are silent unless you opt in, see "Making Notifications Quieter".

For clickable notifications on macOS, install `terminal-notifier`:

```sh
brew install terminal-notifier
```

Without it, RiNG falls back to macOS text notifications without click-to-focus.
Notification sound, repeat timing, and backend selection are configurable; notification backends
are also pluggable via the `Notifier` extension point.

**Automatic clean-up** (terminal-notifier backend): each session keeps at most one notification in
Notification Center, and a new one for the same session replaces the previous one instead of stacking.
When the session is answered (leaves waiting) or ends, the hook withdraws that notification. While a
TUI is open, it also withdraws for Codex approval waits and for sessions the board decides have left. Because a notification can arrive more than ten seconds late, the withdrawal is repeated 20 and 60 seconds after the session leaves waiting (skipped if the session is waiting again by then).
The osascript and notify-send backends do not support grouping or withdrawal, so their notifications
pile up as before. Known limitations:

- The coalesced summary notification (`ring:summary`) is not withdrawn automatically; the next summary replaces it.
- A Codex approval-wait notification is only withdrawn while the TUI is open.
- After a background job changes its session id, the notification under the old id is not withdrawn.
- A wait longer than `active_window_seconds` (default 6 hours), when this scan cannot confirm by PID or a same-directory process that the session is still there, counts as left and the notification is withdrawn; no new notification is sent for such a stale session either.
- If a session returns to waiting within `waiting_cooldown_seconds` after a withdrawal, no new
  notification is sent (the cooldown semantics are unchanged).

#### Push To Your Phone (ntfy / webhook)

Desktop notifications do not help when you are away from the desk. Point RiNG at an
[ntfy](https://ntfy.sh) topic to push to your phone:

```toml
# ~/.config/ring/config.toml
notify_ntfy_url = "https://ntfy.sh/my-ring-topic"  # subscribe to the same topic in the ntfy app
notify_also = ["ntfy"]                             # desktop notification as usual, plus a copy to the phone
```

`notify_backend = "ntfy"` pushes to the phone only. For Slack / your own bot / IFTTT, set
`notify_webhook_url` to use the generic webhook backend (JSON POST with a stable, additive-only payload).

### Making Notifications Quieter

If notifications feel too loud, these knobs go from light to heavy (all in
`~/.config/ring/config.toml`; the fields are documented in
[`src/ring/config.py`](https://github.com/Lee-W/ring/blob/main/src/ring/config.py)):

- `notify_sound_events`: which occasions make a sound. Choose from `"waiting"` (first transition to
  waiting), `"repeat"` (repeat reminders while it keeps waiting) and `"summary"` (coalesced summary).
  Default `["waiting"]`; `[]` means never. System notifications and the TUI bell follow the same
  rule, so an open TUI no longer beeps twice for one wait. External plugin backends do not know this
  setting and keep making a sound on every notification.
- `notify_sound = false`: master switch; neither system notifications nor the TUI bell make a sound.
- `notify_sound_name`: pick a gentler sound.
- `notify_ignore_dnd = false`: let macOS Focus mode silence RiNG (`true` breaks through Focus).
- `notify_debounce_seconds`, `waiting_cooldown_seconds`: coalescing and cooldown, see the next
  section and the config list.
- `ring quiet 30m`: temporary global quiet.
- `ring doctor`: checks whether Claude Code's own notification channel is also beeping; sometimes
  RiNG is not the noisy one.

Known behavior: with `notify_debounce_seconds` above 0, sessions that start waiting later in the same
window are folded into the summary notification. The summary is silent by default, and the TUI does not
beep either while a system notifier is available, so those sessions get no sound. Add `"summary"` to
`notify_sound_events` if you want one (the summary notification itself then carries the sound).

There is currently no setting that turns repeat reminders off: `notify_repeat_seconds = []` falls back
to the default and `notify_repeat_max = 0` means unlimited. Use `notify_sound_events` to keep them silent.

### Notification Coalescing And Temporary Quiet (`notify_debounce_seconds` / `ring quiet`)

When several sessions flip to 🔴 waiting at once, sending one notification per session becomes
spam. Two independent, stackable mechanisms address this:

- **Coalescing (debounce)**: set `notify_debounce_seconds` (default `0`, off, backward compatible)
  to a positive number (e.g. `5`) and only the first notification within that window is sent right
  away (leading edge); the rest within the same window merge into a single "N more sessions are
  waiting for you" summary. RiNG has no long-running daemon, so the summary is flushed lazily by
  the next hook event, the TUI poll loop, or when quiet is turned off — never dropping the one
  notification that already fired.
- **Temporary global mute (`ring quiet`)**: mute for a while; every notification during that window
  is queued first, and a coalesced summary is sent once quiet is cleared. It shares the same queue
  as debounce, but the two mechanisms are independent — quiet is always available regardless of
  `notify_debounce_seconds`.

Before flushing, RiNG checks that each queued request is still waiting. Answered, ended, or replaced
requests are discarded, and the summary counts only sessions that still need a response. If a source
temporarily fails, uncertain queue entries remain pending until fresh data is available.

```sh
ring quiet            # show current status (on/off, remaining time)
ring quiet on         # turn on; stays muted until manually cleared
ring quiet 30m        # turn on for 30 minutes; auto-clears on expiry
ring quiet off        # turn off, flushing any coalesced summary right away
```

```toml
# ~/.config/ring/config.toml
notify_debounce_seconds = 5  # 0 = off (default); positive = coalescing window in seconds
```

While the TUI is open, the header shows quiet status and the queue count (e.g.
`🔇 QUIET · 12m left ｜ queue: 3`); it stays out of the way when quiet is off and the queue is
empty. Quiet is a global setting, not per-session.

### Cleaning RiNG State Files (`ring gc`)

When RiNG receives `SessionEnd`, it removes its own hook registry entry. If an agent crashes or the
final hook does not run, ended `~/.config/ring/sessions/*.json` files can remain. They are hidden from
the board by default, and you can remove them with `ring gc`. Newly written hook state is also bound
to the actual agent process PID, so a different Claude started later in the same directory cannot
make an old waiting state appear live again. Legacy state continues to use the cwd / tty fallback;
when formats coexist, processes already claimed by PID are not allocated again to legacy waits.
Ordinary hooks retain the existing binding if a PID lookup temporarily fails. `SessionStart` or a
successful lookup of a different PID establishes a new binding.

Waits within a session are stored separately by agent. If A and B both need input, A resuming or
ending resolves only A's wait; B keeps the session waiting. Response evidence from the foreground
transcript cannot resolve a background agent's wait, and background progress does not overwrite
the foreground terminal binding. The summary prefers a foreground wait, otherwise the first
outstanding wait in insertion order. Board and JSON counts still count sessions, not subagents.

Pending permission summaries are also separated by agent and tool-use ID. Another agent finishing
a tool does not clear them. A `permission_prompt` without an agent ID borrows a summary only when
there is a unique candidate; ambiguous candidates fall back to the notification's generic message.
Legacy single-wait state remains readable. A new `SessionStart` or a confirmed change of foreground
PID clears outstanding state from the previous binding.

Updates for the same session are serialized to prevent concurrent writes from colliding. System
notifications run after the lock is released, so they do not hold up subsequent hooks.

```sh
ring gc --dry-run        # preview what would be deleted
ring gc                  # delete ended registry files older than 7 days, plus expired IPC files
ring gc --older-than 1d  # use a 1-day threshold
ring gc --all-ended      # delete every registry file currently classified as ended
```

`ring gc` only cleans state files RiNG owns under `~/.config/ring/`. It does not touch Claude Code /
Codex transcripts or state. `ring doctor` remains read-only and never deletes files.

### Waiting Stats (`ring stats`)

In hook mode, RiNG logs session **state transitions** to `~/.config/ring/events.jsonl`
(transitions only, tiny, self-trimming past a size cap). `ring stats` then tells you, per project,
how many times an agent 🔴 waited on you and for how long (avg / max / total).

```sh
ring stats               # last 7 days
ring stats --since 12h   # custom window
```

Like precise notifications, 🔴 waiting is invisible to zero-config, so stats also needs hook mode.

## Session Sources

RiNG collects sessions from registered sources. Built-ins:

| Source | Reads From | Precision |
|--------|------------|-----------|
| **Claude Code zero-config** | `~/.claude/projects/**/*.jsonl`, mtimes, and `cwd` fields | no setup; detects recent activity and turn completion. Precise user-action prompts require hooks |
| **Codex zero-config** | `~/.codex/state_5.sqlite`, rollout JSONL, and live `codex` processes | no setup; detects live / ended / turn completion. Use hooks for precise jumps when multiple sessions share a cwd |
| **Ollama zero-config** | interactive `ollama run` processes with a controlling terminal | process-liveness only; shows cwd, TTY, and model, and excludes `ollama serve` |
| **llama.cpp zero-config** | interactive `llama-cli` or `llama cli` processes with a controlling terminal | process-liveness only; shows cwd, TTY, and model, and excludes `llama-server` / `llama server` |
| **hook registry** | `~/.config/ring/sessions/`, written by `ring hook` | precise: 🔴 waiting / 🟢 working / 🟡 idle / ⚫ ended |

Zero-config needs no setup. For precise “who needs me”, install hooks so provider events feed the RiNG registry.
RiNG includes installers for Claude Code and Codex; other tools can use the provider-neutral `ring hook` protocol.

Ollama and llama.cpp do not expose a session transcript or interaction hooks that RiNG can read, so their
zero-config rows stay 🟡: the row means the interactive CLI is alive, not that RiNG can distinguish generation
from waiting for the next prompt. The row disappears when the CLI exits. An outer agent that can emit lifecycle
events can use the provider-neutral hook protocol for precise states.
This source only includes `ollama run`, `llama-cli`, and the newer `llama cli` when they run directly in a terminal.
Ollama API clients, GUIs, Docker containers, and long-running servers are not treated as interactive sessions.
RiNG reads each process cwd through `lsof`, so both `ps` and `lsof` are required on macOS and Linux; `ring doctor`
reports a missing tool or a failed scan explicitly.

## States

RiNG reduces every session to four user-facing states. 🔴 waiting is sorted first.

| State | Meaning | What RiNG Saw |
|-------|---------|---------------|
| 🔴 waiting | You should return now | hook event requiring a user response, such as permission or choices |
| 🟢 working | Agent is running | prompt submitted or recent activity |
| 🟡 idle | The current turn finished | `Stop`, or no new activity past `working_threshold_seconds` |
| ⚫ ended | Session is over | `SessionEnd`, process ended, or local records aged out |

🔴 waiting requires hook mode. Zero-config can tell whether a session was recently active, but not whether it needs a decision from you.

## Hook Mode

Zero-config only has filesystem mtimes and local state snapshots, so it cannot reliably distinguish “needs a decision” from “just finished”.
Hooks send agent-CLI events directly to RiNG, making 🔴 waiting and notifications precise.

### Claude Code / Codex Installer

Hooks run `ring hook`, so install `ring` somewhere stable on `PATH` first:

```sh
uv tool install 'ring-cli[tui]'
```

Then register hooks:

```sh
ring install-hooks
ring install-hooks --dry-run
```

`ring install-hooks` is safe to run repeatedly: when RiNG's hooks are already registered it reports
"no change" and adds no duplicates, and it only touches RiNG's own entries without overwriting your
existing hooks. The hook command is `ring hook` (resolved via PATH), so most upgrades do not require
re-running it; if a new version changes the hooks (new events or timeout), or you install Codex later,
just run it once more.

Claude Code hooks are written to `~/.claude/settings.json`. If `~/.codex` exists, Codex hooks are also written to
`~/.codex/hooks.json`; Codex will ask you to trust the hook before it runs it.

Claude Code events:

| Claude Code Event | RiNG State |
|-------------------|------------|
| `SessionStart` / `UserPromptSubmit` | 🟢 working |
| `Stop` | 🟡 idle |
| `Notification` with `permission_prompt` / `elicitation_dialog` | 🔴 waiting |
| `PermissionRequest` / `PreToolUse` with `AskUserQuestion` | 🔴 waiting |
| `SubagentStop` (with `agent_id`) | clears only that subagent's leftover waits; writes nothing when there is nothing to clear, no row, or no `agent_id`, and restores the host's own state afterwards |
| `SessionEnd` | removed from the board |

`Stop` has one more exception: an agent sometimes doesn't use `AskUserQuestion` or trigger a permission
request, and just asks a plain-text question before stopping (e.g. "want me to fix B too?"). RiNG looks at
the **end** of the last assistant message for this: if it ends in a question mark (`？` / `?`, with any
trailing fenced code block stripped first) the session is promoted to 🔴 waiting (`waiting_kind="question"`),
with the question as its detail; a question that only appears mid-message, with a statement at the end,
does not count — conservative on purpose, biased toward missing a case rather than a false positive. This
applies to both Claude Code and Codex (`Stop` payloads from both carry `last_assistant_message`); the
`detect_stop_questions` config key can turn it off (on by default).

Codex currently installs the supported interactive events: `PreToolUse`, `PermissionRequest`, `PostToolUse`,
and `Stop`. Codex also emits `PermissionRequest` before an existing policy auto-approves the call, so a bare
event stays 🟢 working at the hook level. Codex hooks have no "user approved" event and no heartbeat — while
an approval prompt is pending, the hook channel is **completely silent**. RiNG therefore treats the silence
itself as the signal: when the last hook event is a `PermissionRequest` and nothing has followed for more than
`codex_permission_wait_seconds` (default 10s), the board marks the session 🔴 waiting with the pending command
as its detail; any subsequent event (the next tool call, `Stop`) naturally clears it.

Known Codex-side limitations (verified against 0.144.4; the hook payload has no field that could distinguish
these):

- **Approve and deny are indistinguishable**: neither emits a hook event. After you approve a long-running
  command, 🔴 lingers until the command finishes (`PostToolUse`); after a deny with no immediate follow-up
  action, 🔴 lingers until the next event or `Stop`.
- The system notification for this timeout-promoted 🔴 is sent by the TUI's alert scheduler (there is no hook
  event to notify from); headless `--watch` does not send this particular notification.

Verify that hooks are writing:

```sh
ls ~/.config/ring/sessions/
```

### Other Providers

Any tool can feed JSON into `ring hook`:

```sh
ring hook --provider codex
# shorthand:
ring hook codex
```

Payload field names are intentionally loose. At minimum, provide a session id, event, and cwd:

```json
{
  "provider": "codex",
  "session_id": "thread-123",
  "event": "Notification",
  "notification_type": "permission_prompt",
  "requires_action": true,
  "waiting_for": "permission",
  "cwd": "/repo/app",
  "tty": "/dev/ttys003",
  "last_action": "waiting for permission"
}
```

If a provider can distinguish “needs user action now” from “just waiting for the next prompt”,
send `requires_action = true/false` or `waiting_for = "permission" | "options" | "next_step"`.

Provider-neutral events follow the built-in semantics: `SessionStart` / `UserPromptSubmit` → 🟢
working; `Stop` → 🟡 idle by default, but a trailing plain-text question can promote it to 🔴
waiting; an actionable `Notification` or a `PermissionRequest` with explicit interaction data → 🔴
waiting; a bare `PermissionRequest` → 🟢 permission evaluation; `SessionEnd` removes the row.
Non-Claude session ids receive a provider prefix such as `codex:thread-123` to prevent collisions.

### System Notifications (🔔 Notify When Waiting + Click To Focus)

Notification details: system notifications are sent by `ring hook` at the event (both `--watch` and
the TUI only render the board; they no longer send system notifications). The default backend is `auto`:
RiNG prefers clickable `terminal-notifier`, then falls back to `osascript` on macOS or `notify-send`
on Linux. If none are available, RiNG keeps the board running and skips notifications.

Config keys include `notify_sound`, `notify_sound_name`, `notify_sound_events`, `notify_ignore_dnd`,
`notify_repeat_seconds`, `notify_repeat_max`, `notify_backend`, `waiting_cooldown_seconds`, and
`notify_debounce_seconds`. Custom notification channels can be added by registering another
`Notifier`.

The agent CLI notifies on its own too. `ring install-hooks` only writes the `hooks` key in
`~/.claude/settings.json`; it never touches Claude Code's own `preferredNotifChannel`. The two paths
run in parallel, so a single permission request produces two banners — and Claude Code's path also
fires `idle_prompt` roughly 60s after `Stop` ("idle, your turn"), a class RiNG deliberately keeps
silent on, so jumping over lands you on an empty prompt with nothing to answer. The "Claude Code's
Own Notifications" section of `ring doctor` prints the current channel and terminal; to make RiNG the
only source, set `preferredNotifChannel` to `notifications_disabled` (the trade-off: nothing then
notifies you when a turn actually finishes).

Background subagent permission requests can make a session flap between waiting and working in
quick succession. `waiting_cooldown_seconds` (180s by default) stops `ring hook`'s system
notification and the TUI's bell/reminder from firing again the instant a session re-enters waiting
within the cooldown window of its last alert; set it to `0` to disable the cooldown (alert on
every re-entry, the old behavior).

`agent-hooks` is an optional external hook helper / decision UI. If it is installed and
`notify_backend = "agent-hooks"`, `ring hook` still writes RiNG registry state, then passes the
raw payload to `agent-hooks callback` for the synchronous decision UI. RiNG `--watch` will not send
a duplicate notification. If `agent-hooks` is not on `PATH`, RiNG automatically falls back to `auto`.

### Remove Hooks

```sh
ring remove-hooks
ring remove-hooks --dry-run
```

This removes RiNG-installed hook entries from Claude Code / Codex settings. It does not delete
`~/.config/ring/` session records and does not touch other hooks.

## Troubleshooting And Uninstall

### Hooks Not Taking Effect

1. **Restart the session**: hooks only apply to agent sessions started after installation.
2. **Check that data is arriving**: `ls ~/.config/ring/sessions/` should show `<session_id>.json` files once hooks are writing.
3. **Run `ring doctor`**: a read-only diagnosis of hook installation, notification backends, focusers, and the config file location.
4. **Make sure `ring` is on PATH**: hooks run `ring hook`; if `ring` cannot be found nothing is written (`which ring` after `uv tool install`).
5. **Codex**: hooks are only installed when `~/.codex` exists, and Codex asks you to trust the new hook; if you installed Codex later, run `ring install-hooks` again.
6. **Re-register**: preview with `ring install-hooks --dry-run`, then run `ring install-hooks` (safe to repeat).

### Uninstall

```sh
ring remove-hooks            # first remove RiNG's hook entries from Claude Code / Codex
uv tool uninstall ring-cli   # then uninstall ring itself
```

RiNG keeps its own state and configuration under `~/.config/ring/`. `ring gc` only removes stale state
files of ended sessions; to wipe everything (including `config.toml`), delete the whole
`~/.config/ring/` directory by hand after uninstalling.

## Configuration

`~/.config/ring/config.toml`, all optional:

```toml
lang = "en"
interval = 2.0
show_all = false
legend = true
active_window_seconds = 21600
working_threshold_seconds = 90
waiting_window_seconds = 1800    # zero-config window for collapsing recent end-of-turn rows to 🟡
codex_permission_wait_seconds = 10  # bare Codex PermissionRequest + hook silence beyond this → 🔴 waiting; 0 = off
detect_stop_questions = true     # promote Stop to 🔴 waiting when it ends in a plain-text question; false = Stop always 🟡
notify_sound = true
notify_sound_name = "Glass"
notify_sound_events = ["waiting"]  # sound on: waiting (first transition) / repeat / summary; [] = never
notify_ignore_dnd = false
notify_backend = "auto"          # auto / terminal-notifier / osascript / notify-send / agent-hooks / none
notify_repeat_seconds = [30, 120, 300]
notify_repeat_max = 3
waiting_cooldown_seconds = 180   # suppress an immediate re-alert on re-entering waiting within this window; 0 = off
notify_debounce_seconds = 0      # cross-session notification coalescing window, in seconds; 0 = off (default)
notify_ntfy_url = ""             # full ntfy topic URL enables phone push (e.g. https://ntfy.sh/my-topic)
notify_webhook_url = ""          # URL enables the generic webhook backend (JSON POST)
notify_also = []                 # extra backends fired besides the primary, e.g. ["ntfy"]
focusers = ["Neovim", "tmux", "Rex", "iTerm2", "Terminal", "kitty", "linux-wm"]
plugins = []                     # external plugin modules imported at startup (see Extending)
debug_payload_log = false        # diagnostic raw hook payload log; may contain user input

[colors]
waiting = "bold red"
working = "green"
idle = "yellow"
ended = "grey50"
project = "cyan"
location = "bright_blue"
muted = "grey50"
```

## Language / Translation

The UI uses **gettext**. Source msgids are written in Taiwanese Mandarin, so the default
`zh-Hant` UI does not require a compiled catalog. Select English with `--lang en`,
`RING_LANG=en`, or the `lang` config key. Plurals use `ngettext`.

After adding a language or changing a user-facing string, update and compile the catalogs:

```sh
uv run poe i18n:extract  # extract msgids to src/ring/locale/ring.pot
# Copy ring.pot to src/ring/locale/<lang>/LC_MESSAGES/ring.po and translate msgstr entries.
uv run poe i18n:compile  # compile .po to .mo; commit both files
```

## Extending

RiNG is not tied to a specific tool or terminal.

| Extension Point | Purpose | Built-ins |
|-----------------|---------|-----------|
| `SessionSource` | find sessions | Claude Code, Codex, Ollama, llama.cpp, hook registry |
| `Focuser` | jump to terminals | Neovim terminal, tmux, Rex, iTerm2, Terminal.app, kitty, Linux X11 (wmctrl) |
| `Notifier` | notify when sessions are waiting | terminal-notifier, osascript, notify-send, ntfy, webhook |

Each backend is a small module under `ring/sources/`, `ring/focus/`, or `ring/notify/`, registered via `register_*()`.

### Loading Your Plugin Into An Installed `ring`

`register_*()` only counts if something runs it. The installed `ring` command loads plugins from
two places at startup:

1. **Entry point** (for published packages) — declare it in your package's `pyproject.toml`,
   pointing at a module or callable (a module registers on import; a callable is invoked once
   with no arguments):

   ```toml
   [project.entry-points."ring.plugins"]
   mytool = "ring_mytool.plugin"
   ```

2. **Config** (for local scripts) — add `plugins = ["my_module"]` to `~/.config/ring/config.toml`;
   the module must be importable (site-packages or `PYTHONPATH`).

A broken plugin prints one warning line to stderr and never blocks the board.

### Other Agent CLIs (`SessionSource`)

Built-ins include `HookRegistrySource`, `ClaudeCodeSource`, `CodexSource`, and process sources for
interactive Ollama / llama.cpp sessions. Prefer feeding `ring hook` when the tool exposes lifecycle
events. Otherwise, implement a source that returns `Session` objects and register it:

```python
from ring.registry import Session, Status
from ring.sources import register_source


class MyToolSource:
    name = "mytool"

    def discover(self) -> list[Session]:
        return [
            Session(session_id="…", cwd="…", status=Status.WORKING, last_active=0.0, last_action="→ …", source="mytool")
        ]


register_source(MyToolSource())
```

### Other Terminals (`Focuser`)

Implement the `Focuser` protocol (`try_focus(session) -> (ok, msg) | None`) and call
`ring.focus.register_focuser(MyFocuser())`. The Neovim focuser first switches to the exact
`:terminal` buffer through the inherited `$NVIM` server socket, then lets an outer focuser raise the
tmux pane or terminal window. Configure attempt order with the `focusers` setting.

### Other Notification Backends (`Notifier`)

Implement the `Notifier` protocol and register it with `ring.notify.register_notifier()`:

```python
from ring.notify import register_notifier


class MyNotifier:
    name = "mytool-notify"

    def available(self) -> bool: ...
    def supports_click(self) -> bool: ...
    def send(self, sessions): ...


register_notifier(MyNotifier())
```

Select the backend with `notify_backend` (`auto`, a registered name, or `none`).
