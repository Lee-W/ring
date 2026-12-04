## 0.20.2 (2026-12-04)

### Fix

- TUI 撤回通知在送達延遲時補撤
- 陳年且無法證實存活的 session 不再判成等你
- 存活的 IDE extension session 不再被裸 SessionStart 規則判離場
- 辨識 VS Code extension 啟動的無 TTY Claude 行程

## 0.20.1 (2026-12-03)

### Fix

- 補上 Codex session 跳轉所需的終端位置

## 0.20.0 (2026-12-03)

### Feat

- 通知以 session 分組，離開等你時自動撤回
- 通知聲依提醒時機設定，預設只在首次轉入等你時響一次

### Fix

- 終端欄只在橫跨兩種以上 terminal 時顯示，iTerm2 後綴改為視窗
- 內部 process 的判斷在單次 discovery 只查一次，hook 清掉綁在 app-server 的舊 pid
- Codex hook 不再把 app-server 常駐程式綁成 agent pid，舊綁定視為未綁定

## 0.19.0 (2026-12-02)

### Feat

- 支援跳轉到 Rex 分頁與就地回覆權限

## 0.18.0 (2026-12-01)

### Feat

- 看板新增「終端」欄，分辨 session 所在的 terminal

## 0.17.7 (2026-11-19)

### Fix

- 接上 SubagentStop，清掉已結束 subagent 名下殘留的等待

## 0.17.6 (2026-10-24)

### Fix

- Codex sqlite 讀取失敗不再當成無 session，unhide_session 無隱藏項時不搶鎖
- 抽出 fsutil 統一鎖與原子寫入，修補 settings.json 與 hidden-sessions 的資料安全問題

### Perf

- 輪詢加 transcript 解析快取，hook 熱路徑改用單次 ps

## 0.17.5 (2026-10-01)

### Fix

- keep session monitoring responsive and notifications current

## 0.17.4 (2026-09-08)

### Fix

- 讓輪詢辨識同一 session 的新等待
- 保留各 agent 的等待並正確配對權限摘要

## 0.17.3 (2026-09-07)

### Fix

- 讓等待狀態不被背景 subagent 與並行 hook 誤清
- 防止同目錄的新 Claude 復活舊等待狀態

## 0.17.2 (2026-08-19)

### Fix

- 沒有回應證據時保留等待狀態

## 0.17.1 (2026-08-18)

### Fix

- 讓等你的 session 不會放著 60 秒就自己變成跑完停著

## 0.17.0 (2026-08-16)

### Feat

- 讓 doctor 抓出 Claude Code 自己也在發的通知

## 0.16.0 (2026-08-13)

### Feat

- 支援在 kitty 的 TUI 內回覆權限請求
- 支援跳轉回 kitty 終端

### Fix

- 修好選項一折行就整份權限對話框讀不到
- 讓 tmux session 跳轉也把外層終端視窗帶到前景

## 0.15.1 (2026-08-04)

### Refactor

- 把 tmux 掃描與路徑正規化從 registry 拆成獨立模組

## 0.15.0 (2026-07-31)

### Feat

- improve local AI discovery and reply responsiveness

## 0.14.2 (2026-07-31)

### Fix

- stop background-agent host sessions from padding the board

## 0.14.1 (2026-07-25)

### Fix

- stop cross-window iTerm2 jumps from failing with Invalid index

## 0.14.0 (2026-07-21)

### Feat

- surface background-agent input requests as waiting
- debounce burst notifications and add quiet mode

## 0.13.0 (2026-07-17)

### Feat

- flag turns that end with a question as waiting
- surface codex approval waits via hook-silence timeout

### Fix

- stop bare PermissionRequest events from flapping sessions into waiting

## 0.12.0 (2026-07-15)

### Feat

- add opt-in raw hook payload debug log
- detect Ollama and llama.cpp CLI sessions

## 0.11.4 (2026-07-14)

### Fix

- keep bare Codex PermissionRequest events in working status

## 0.11.3 (2026-07-14)

### Fix

- stop Bash tool-call shell wrapper from being misjudged as a claude session
- keep sessions on the board when a process scan fails

### Perf

- batch lsof/ps calls in claude and codex process discovery

## 0.11.2 (2026-07-13)

### Fix

- clear waiting state after in-board permission replies
- stop internal agent processes creating ghost sessions

## 0.11.1 (2026-07-13)

### Fix

- show background agent sessions instead of dropping them

## 0.11.0 (2026-07-12)

### Feat

- reply to permission prompts from iTerm2 sessions without tmux
- reply to permission prompts directly from the board

## 0.10.0 (2026-07-10)

### Feat

- per-session cooldown for waiting notifications

### Fix

- live session marked ended after cd into subdirectory
- ghost sessions from bg-spare warm-up processes

## 0.9.0 (2026-07-10)

### BREAKING CHANGE

- the idle_threshold_seconds config option is removed

### Feat

- remove idle-too-long notifications

### Fix

- session liveness and waiting-state misdetection

## 0.8.1 (2026-07-08)

### Fix

- "ring --version" not showing

## 0.8.0 (2026-07-08)

### Feat

- notify when a session sits idle too long
- add ring digest command
- monitor hook heartbeat freshness
- classify waiting sessions
- polish ring focus command
- improve session cleanup and targeting

### Fix

- refuse hiding synthetic process rows

## 0.7.0 (2026-07-03)

### Feat

- focus Neovim terminal sessions

### Fix

- skip dead terminal buffers when focusing Neovim sessions

## 0.6.0 (2026-07-03)

### Feat

- add --format output, remote notify, plugins, stats & completion

## 0.5.0 (2026-06-28)

### Feat

- jump back to Linux terminals via wmctrl

### Refactor

- split transcript parsing out of registry

## 0.4.0 (2026-06-27)

### Feat

- ring you from the hook the moment a session needs you

### Fix

- keep stale live codex thread on symlinked cwd

## 0.3.0 (2026-06-25)

### Feat

- add ring gc

### Refactor

- split cli command handlers

## 0.2.0 (2026-06-25)

### Feat

- add notify_ignore_dnd to bypass Do Not Disturb on macOS
- add `ring doctor` read-only environment diagnostics
- add vim-style j/k/g/G navigation to the TUI
- add `ring config` to show, get, and set settings
- install/remove RiNG hooks for Codex (~/.codex/hooks.json) too
- delegate decisions to agent-hooks via notify_backend = "agent-hooks"
- support notify_backend = "none" to run RiNG as a silent board
- add notify_backend config to force osascript notifications
- hide the tool column when every session is the same tool
- name a session in the TUI to mark what it is
- show the tool (Claude / Codex) in a dedicated column
- warn when other tools hook the same permission events
- support explicit action-required hook state
- add provider-neutral hook protocol
- make waiting notifications harder to miss
- add codex session support
- 通知可點擊跳回 RiNG TUI 並選中等你回話的 session
- notify on waiting sessions
- **sources**: 替有 live process 卻無 transcript 的 session 補列
- **registry**: scan 模式偵測 🔴 待回覆狀態
- **cli**: 路徑過長時中段省略，避免擠掉動作欄
- RiNG 0.1.0 — 看所有 active Claude Code session 的場館 TUI

### Fix

- ignore Claude background processes
- **tui**: re-evaluate tool column on every refresh
- warn that Codex must trust the hook, and self-heal stale timeouts
- warn that Codex must trust the hook, and self-heal stale timeouts
- make notification body the location, not a cryptic repeated name
- purge un-jumpable phantom rows left by the source-as-provider bug
- stop hiding a lone live session when its recorded tty is wrong
- match sessions to live processes through symlinked paths
- stop reading SessionStart "source" as the provider
- clear waiting state on tool activity and keep notification routing alive
- clear stale waiting state from newer scans
- install action-required claude hooks
- narrow waiting state to action-required events
- hide stale hook sessions
- **registry**: scan 模式改用開場 cwd 歸屬 session，修中途 cd 漂到別專案

### Refactor

- split notify and sources into pluggable packages
- make notifications a pluggable Notifier abstraction
- make provider liveness detection registry-based, not hardcoded
- 抽象出 SessionSource、focus 拆成 package、dist 改名 ring
