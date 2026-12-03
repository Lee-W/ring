"""RiNG 的 provider-neutral hook handler——精準狀態的來源。

Agent CLI 在各事件把一段 JSON 從 stdin 餵進來。我們據此 upsert 一份
``~/.config/ring/sessions/<session_id>.json``，讓 registry 讀到精準狀態
（zero-config 靠 mtime / state 猜不出「在等你」，這裡靠事件直接知道）。

設計原則：hook 永遠 exit 0、不擋住 session；解析失敗就安靜放行。

事件 → 狀態：
  SessionStart / UserPromptSubmit → 🟢 工作中（剛開始 / 你剛回話，台上在跑）
  PreToolUse（非 action）/ PostToolUse → 🟢 工作中（工具在動，順便清掉剛答完的等你）
  Stop                            → 🟡 跑完停著（回完一輪，不代表需要你回應）；但最後一則
                                    assistant 訊息「結尾」像純文字提問時 → 🔴 等你
                                    （waiting_kind="question"，見 question_detect.py；
                                    config 鍵 detect_stop_questions 可關閉，預設開）
  PermissionRequest（裸）          → 🟢 工作中（權限判定中，多半瞬間自動放行；Claude Code
                                    真的停下來等人由後續的 permission_prompt Notification
                                    兜底轉 🔴；Codex 沒有這種事件，改由讀取側的靜默逾時
                                    判定補上，見 registry._promote_codex_permission_wait）
  actionable Notification / AskUserQuestion → 🔴 等你（需要你決策）
  一般 Notification                → 🟡 跑完停著；但既有狀態已是 🔴 時保住 🔴——Claude Code
                                    閒置滿 60 秒送的 idle_prompt 不是「使用者回應了」的證據
                                    （見 _notification_keeps_waiting）
  SubagentStop                    → 只清該 subagent 名下的等待與暫存摘要（需帶 agent_id）
  SessionEnd                      → 刪檔（乾淨離場）
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from contextlib import AbstractContextManager
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any
from urllib.parse import quote

from ring.config import get_config
from ring.fsutil import atomic_write_text, backup_file, file_lock
from ring.hook_protocol import HOOK_EVENTS, NormalizedHookEvent, adapter_for, provider_from_payload
from ring.i18n import gettext as _
from ring.i18n import set_lang
from ring.payload_log import maybe_log_raw_payload
from ring.ps_parse import _is_codex_internal_process
from ring.question_detect import stop_last_assistant_text, trailing_question_detail
from ring.registry import (
    RING_REGISTRY,
    Session,
    Status,
    _pid_tty,
    is_codex_internal_pid,
    ps_args,
    unhide_session,
)
from ring.stats import log_transition
from ring.terminal import detect_terminal_info
from ring.transcript import _extract_todo, _latest_action, _tail_records
from ring.waiting import (
    FOREGROUND_OWNER,
    UNKNOWN_OWNER,
    WaitingRequest,
    event_owner,
    primary_wait,
    read_waiting_requests,
    renew_wait,
    tool_request_id,
)

_HOOK_EVENTS = list(HOOK_EVENTS)

# Codex 的 hooks.json 用跟 Claude 同樣的 PascalCase 事件名，但只支援其中一小撮。
# 保守取有實證可用的：PermissionRequest（裸事件只代表權限準備判定；明確需互動才 → 🔴）、
# PreToolUse（→ 動作/清除）、PostToolUse（工具跑完 → 清除；0.144.4 binary 內嵌 schema
# 證實存在——它是「核可後最早的下一個事件」，能盡早清掉讀取側的核可等待判定）、
# Stop（→ 🟡 回合結束、清掉 waiting）。多裝 Codex 不認的事件有風險，故不照搬 Claude 全套。
_CODEX_HOOK_EVENTS = ["PreToolUse", "PermissionRequest", "PostToolUse", "Stop"]

# hook command 的 timeout（秒）。給足，因為 notify_backend="agent-hooks" 時權限 modal 會
# block 到使用者作答。install 用它判斷「既有條目要不要更新」——舊版裝的 timeout=10 會被升上來。
_HOOK_TIMEOUT = 600


@dataclass(frozen=True)
class _HookTarget:
    """一個 hook 安裝目標：settings 檔、要裝的事件、command、重啟提示。"""

    path: Path
    events: list[str]
    command: str
    restart_hint: str


def _hook_targets() -> list[_HookTarget]:
    """目前適用的安裝目標。Claude 一律裝；Codex 只在 ``~/.codex`` 存在（有在用）時才裝。"""
    home = Path.home()
    targets = [
        _HookTarget(
            home / ".claude" / "settings.json",
            _HOOK_EVENTS,
            "ring hook",
            _("重開 Claude Code session 後，🔴 等你狀態就會精準起來。"),
        )
    ]
    if (home / ".codex").is_dir():
        targets.append(
            _HookTarget(
                home / ".codex" / "hooks.json",
                _CODEX_HOOK_EVENTS,
                "ring hook --provider codex",
                _(
                    "重開 Codex session、並在它詢問時「信任」這個 hook，🔴 等你狀態才會精準起來"
                    "（Codex 不會執行未信任的 hook）。"
                ),
            )
        )
    return targets


def _ps_comm(pid: int) -> str | None:
    """單次 ``ps -o comm= -p <pid>``：pid 還活著回 comm，已不存在或失敗回 None。"""
    try:
        out = subprocess.run(["ps", "-o", "comm=", "-p", str(pid)], capture_output=True, text=True, timeout=2).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    return out.strip() or None


def _is_agent_process(pid: int, comm: str, process_names: tuple[str, ...]) -> bool:
    """comm 吻合 provider 名稱，且不是 Codex 的 app-server 常駐程式／sandbox。

    app-server 與互動 CLI 共用 ``codex`` binary，光看 comm 分不開；Codex 的 hook 常由
    app-server 執行，祖先鏈會先碰到它。只在 comm 為 codex 時多花一次 ``ps`` 看 args，
    查不到 args 就保守不綁（寧可交給 cwd／tty 判定，也不硬綁猜的 PID）。
    """
    name = Path(comm.strip()).name
    if name not in process_names:
        return False
    if name != "codex":
        return True
    args = ps_args(pid)
    return args is not None and not _is_codex_internal_process(args)


def _ps_table() -> dict[int, tuple[int, str]] | None:
    """單次 ``ps -Ao pid=,ppid=,comm=`` 拿整張行程表：``{pid: (ppid, comm)}``；失敗回 None。

    hook 在每個 PreToolUse／PostToolUse 都要找 agent pid；逐層 spawn ``ps`` 最多 12 次，
    改成一次拿全表、在行程內走祖先鏈。
    """
    try:
        out = subprocess.run(["ps", "-Ao", "pid=,ppid=,comm="], capture_output=True, text=True, timeout=2).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    table: dict[int, tuple[int, str]] = {}
    for line in out.splitlines():
        parts = line.split(None, 2)
        if len(parts) < 3:
            continue
        try:
            table[int(parts[0])] = (int(parts[1]), parts[2])
        except ValueError:
            continue
    return table or None


def _session_pid(process_names: tuple[str, ...]) -> int | None:
    """hook 是 agent CLI 的後代——往上找到真正的 provider process PID（一次 ``ps``，行程內走鏈）。"""
    if not process_names:
        return None
    table = _ps_table()
    if table is None:
        return None
    pid = os.getppid()
    for _attempt in range(12):
        row = table.get(pid)
        if row is None:
            return None
        ppid, comm = row
        if _is_agent_process(pid, comm, process_names):
            return pid
        if ppid <= 1:
            return None
        pid = ppid
    return None


def _confirm_previous_pid(previous_pid: int, process_names: tuple[str, ...]) -> bool:
    """registry 已記錄的 agent pid 是否仍活著、且仍是同一種 agent（單次 ``ps``，免祖先爬）。"""
    comm = _ps_comm(previous_pid)
    return comm is not None and _is_agent_process(previous_pid, comm, process_names)


def _controlling_tty() -> str:
    """hook process 自己的 controlling tty。非互動環境取不到時回空字串。"""
    try:
        return os.ttyname(sys.stdin.fileno())
    except OSError:
        return ""


def run_hook(provider: str = "claude-code") -> int:
    """讀一次 stdin → 寫 RiNG registry 狀態（看板）→ 轉等你時就地發通知 →（可選）委派 agent-hooks。

    轉 🔴 等你的事件，會在當下直接發系統通知（見 ``_ring_waiting_now``）——不必開著看板，
    關掉終端也照樣 ring 你。委派只在 ``notify_backend == "agent-hooks"`` 且 PATH 上有
    ``agent-hooks`` 時發生：把原始 payload 透傳給 ``agent-hooks callback``，由它同步出 modal、
    收按鈕、把決策寫到 stdout 回給 Claude（這條路下 ``_ring_waiting_now`` 自動短路、不重複發）。
    其餘情況 RiNG 記狀態 + 發通知後 exit 0（你在終端自己回答）。

    更新 registry 後嘗試懶惰 flush 合流 queue（見 ``notify_queue.flush_if_due``）——沒有常駐
    daemon，任何 hook 事件（不限於這次自己是不是 waiting 事件）都是「debounce 視窗過期」的
    天然觸發點，讓 headless（沒開 TUI）也能補發彙總通知。失敗安靜吞掉，不影響本次事件記錄。
    """
    try:
        raw = sys.stdin.read()
    except OSError:
        return 0
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, ValueError):
        return 0
    if not isinstance(data, dict):
        return 0

    selected_provider = provider_from_payload(data, fallback=provider)
    # 取證 log：診斷用、預設關閉（見 payload_log.py）。故意放在任何狀態判定/改寫之前，
    # 記下 hook 實際收到的原始資料——不影響、不參與下面的正規化流程。
    maybe_log_raw_payload(selected_provider, data)
    _record_session_state(data, selected_provider)
    return _delegate_to_agent_hooks(raw, selected_provider)


def _session_state_lock(path: Path) -> AbstractContextManager[None]:
    """同 session 的 hook 序列化整段 read-modify-write，包含 SessionEnd。

    lock 檔不隨 row 刪除，避免仍在排隊的 writer 鎖住舊 inode、另一個 writer 卻鎖住新 inode。
    """
    return file_lock(path)


def _record_session_state(data: dict[str, Any], selected_provider: str) -> None:
    """正規化後序列化 registry 更新；I/O 失敗不影響 hook 後續委派。"""
    adapter = adapter_for(selected_provider)
    event = adapter.normalize(data)
    if event is None:
        return
    event = _maybe_flag_trailing_question(event, data)

    path = RING_REGISTRY / f"{quote(event.session_id, safe=':')}.json"
    try:
        with _session_state_lock(path):
            before_status = _row_status(path)
            notification = _update_session_state(path, event, data, adapter.process_names)
            # 檔被刪（SessionEnd）時讀到 {}，視為非等你。
            after_status = _row_status(path)
    except OSError:
        return
    try:
        from ring.notify_queue import flush_if_due

        flush_if_due()
    except Exception:
        pass
    # 系統通知可能等待外部程序，不可持鎖阻擋後續解除等待的 hook。
    if notification is not None:
        _ring_waiting_now(*notification)
    if before_status == Status.WAITING.value and after_status != Status.WAITING.value:
        _withdraw_if_still_not_waiting(path, event.session_id)


# row 檔 mtime 與 ``time.time()`` 同為牆上時鐘；APFS 是奈秒解析度，這段寬限只為粗解析度檔案系統
# （HFS+ 為 1 秒）把 mtime 往下截斷的情況。寬限只會讓判斷偏向「不撤」。
_REWAIT_MTIME_SLACK = 1.0


def row_waiting_since(session_id: str, since: float) -> bool:
    """這個 session 的 hook row 是不是 waiting，而且是在 ``since``（epoch 秒）之後才寫的。

    TUI 撤回通知前的最後確認（唯讀、只讀自己的 row 檔，不做 discovery）。TUI 依本輪快照決定撤回，
    ``since`` 是快照開始讀取之前的時間；row 在那之後被 hook 重寫且仍是 waiting，代表 session
    還活著、還在等（可能剛發了新通知），不能撤。row 停在 waiting、但最後一次寫入早於快照
    （session 等待中死掉、被看板判定離場——讀取側只改記憶體裡的 status，不動 row 檔），
    就照快照撤。

    時間取 row 檔 mtime 而不是 row 內的 ``last_active``：hook 在寫檔前很早就取了 ``now``，
    中間還要查 process、讀 transcript，``last_active`` 可能早於快照、檔案卻在快照讀過之後才落地。
    mtime 與內容從同一個開啟的檔取得（寫入端是 temp＋rename，同一個 inode 的內容與 mtime 一致）。
    """
    path = RING_REGISTRY / f"{quote(session_id, safe=':')}.json"
    try:
        with path.open(encoding="utf-8") as fh:
            mtime = os.fstat(fh.fileno()).st_mtime
            data = json.load(fh)
    except (OSError, ValueError):
        return False
    if not isinstance(data, dict) or data.get("status") != Status.WAITING.value:
        return False
    return mtime >= since - _REWAIT_MTIME_SLACK


def _withdraw_if_still_not_waiting(path: Path, session_id: str) -> None:
    """離開等你 → 撤回該 session 在通知中心的通知。

    撤回（會跑外部程式）放在鎖外，理由同 ``_ring_waiting_now``。發送前再讀一次 row：
    另一個 hook 可能在鎖放開後又把它轉回 🔴 並發了新通知，這時撤回會撤掉新通知，所以
    仍是 waiting 就不撤（只縮小競態窗口，不能完全排除）。只讀本 session 自己的 row 檔，
    不做 discovery。失敗安靜吞掉。
    """
    if _row_status(path) == Status.WAITING.value:
        return
    try:
        from ring.notify import withdraw_waiting

        withdraw_waiting([session_id])
    except Exception:
        pass


def _apply_subagent_stop(
    path: Path, event: NormalizedHookEvent, prev_row: dict[str, Any], owner: str
) -> tuple[NormalizedHookEvent, dict[str, Any], str] | None:
    """SubagentStop 只做一件事：移除已收工 subagent 名下殘留的等待與暫存摘要。

    沒有既有 row、沒有 agent ID（Claude Code 內部 agent 無法對應 owner）、或該 owner 名下
    沒有東西可清時，一律不寫檔——不建列、不復活已離場 session、不刷新活動欄位。
    有東西可清時只改 waiting_requests／pending_permissions 與因此變動的 status 及其衍生欄位；
    last_event、last_event_owner、last_action、last_active、heartbeat 維持原值。
    """
    if not prev_row or owner in (FOREGROUND_OWNER, UNKNOWN_OWNER):
        return None
    requests = read_waiting_requests(prev_row)
    raw_pending = prev_row.get("pending_permissions")
    pending_list = raw_pending if isinstance(raw_pending, list) else []
    owns_pending = any(isinstance(item, dict) and item.get("owner") == owner for item in pending_list)
    if owner not in requests and not owns_pending:
        return None
    requests.pop(owner, None)
    row = dict(prev_row)
    if isinstance(raw_pending, list):
        row["pending_permissions"] = [
            item for item in pending_list if not (isinstance(item, dict) and item.get("owner") == owner)
        ]
    row["waiting_requests"] = {key: asdict(request) for key, request in requests.items()}
    prev_status = str(prev_row.get("status", ""))
    status_value = prev_status
    if prev_status == Status.WAITING.value:
        for key in ("waiting_kind", "waiting_agent_id", "waiting_detail", "waiting_for"):
            row.pop(key, None)
        if requests:
            selected = primary_wait(requests)
            if selected.kind:
                row["waiting_kind"] = selected.kind
            if selected.owner.startswith("agent:"):
                row["waiting_agent_id"] = selected.owner.removeprefix("agent:")
            if selected.detail:
                row["waiting_detail"] = selected.detail
            if selected.waiting_for:
                row["waiting_for"] = selected.waiting_for
        else:
            status_value = _status_without_waits(prev_row, event.provider).value
    row["status"] = status_value
    try:
        atomic_write_text(path, json.dumps(row))
    except OSError:
        return None
    if prev_status != status_value:
        log_transition(event.session_id, event.provider, event.cwd, status_value)
    return None


def _status_without_waits(prev_row: dict[str, Any], provider: str) -> Status:
    """還原「主 session 在等待之外本來的狀態」：前景最後一筆事件經既有正規化得出；
    最後事件明確來自 subagent 或無法判定時取 WORKING；升級前的舊 row 沒有 last_event_owner
    欄位，當時的 last_event 都是前景事件，視同前景。"""
    last_event = prev_row.get("last_event")
    if (
        prev_row.get("last_event_owner", FOREGROUND_OWNER) == FOREGROUND_OWNER
        and isinstance(last_event, str)
        and last_event
    ):
        normalized = adapter_for(provider).normalize({"hook_event_name": last_event, "session_id": "-"})
        if normalized is not None and normalized.status in (Status.IDLE, Status.WORKING):
            return normalized.status
    return Status.WORKING


def _update_session_state(
    path: Path, event: NormalizedHookEvent, data: dict[str, Any], process_names: tuple[str, ...]
) -> tuple[NormalizedHookEvent, dict[str, Any], str] | None:
    """持有 session lock 時合併並寫入；回傳需在鎖外發送的通知。"""
    prev_row = _previous_row(path)
    prev_status = str(prev_row["status"]) if "status" in prev_row else None
    owner = event_owner(data)
    is_subagent_event = owner != FOREGROUND_OWNER
    if event.event == "SubagentStop":
        return _apply_subagent_stop(path, event, prev_row, owner)
    if is_subagent_event:
        # Subagent SessionEnd 不是 host session 的結束。
        if event.status is Status.ENDED:
            raw_pending = prev_row.get("pending_permissions", [])
            owns_pending = isinstance(raw_pending, list) and any(
                isinstance(item, dict) and item.get("owner") == owner for item in raw_pending
            )
            if owner == UNKNOWN_OWNER or (owner not in read_waiting_requests(prev_row) and not owns_pending):
                return None
            # 只結束這個 agent 的待決事項；host 仍在工作，不能刪掉共用 registry。
            event = replace(event, status=Status.WORKING)
        if prev_row:
            event = replace(
                event,
                cwd=str(prev_row.get("cwd", event.cwd)),
                transcript_path=str(prev_row.get("source_path", "")),
            )
    unhide_session(event.session_id)
    if event.status is Status.ENDED:
        path.unlink(missing_ok=True)  # 乾淨離場：直接消失
        if prev_status is not None and prev_status != Status.ENDED.value:
            log_transition(event.session_id, event.provider, event.cwd, Status.ENDED.value)
        return None

    previous_pid = int(prev_row["agent_pid"]) if str(prev_row.get("agent_pid", "")).isdigit() else None
    agent_pid: int | None = None
    if not is_subagent_event:
        # 熱路徑：已綁定的 pid 還活著且 comm 吻合就直接沿用（1 次 ps）；SessionStart 是重新綁定
        # 的時機，一律走完整查詢。pid 失效或換人才付一次 ps -Ao 的全表代價。
        if (
            previous_pid is not None
            and event.event != "SessionStart"
            and process_names
            and _confirm_previous_pid(previous_pid, process_names)
        ):
            agent_pid = previous_pid
        else:
            agent_pid = _session_pid(process_names)
    same_binding = is_subagent_event or (
        event.event != "SessionStart" and (agent_pid is None or agent_pid == previous_pid)
    )
    if same_binding and agent_pid is None:
        # 查詢未知不是 session 換人；保留已取得的前景身分，成功的新 lookup 仍可重新綁定。
        # 例外：舊綁定確定是 Codex 內部 process（app-server 等，ps 查得到 args）就清成未綁定；
        # ps 失敗（查不到 args）不算確定，仍沿用舊值。
        previous_is_internal = (
            not is_subagent_event
            and previous_pid is not None
            and "codex" in process_names
            and is_codex_internal_pid(previous_pid)
        )
        if not previous_is_internal:
            agent_pid = previous_pid

    reset_waits = not is_subagent_event and (
        event.event == "SessionStart" or (previous_pid is not None and agent_pid != previous_pid)
    )
    previous_state = {} if reset_waits else prev_row
    requests = read_waiting_requests(previous_state)
    keep_waiting = _notification_keeps_waiting(event, prev_row)
    now = time.time()
    pending, matched = _pending_permission_details(event, previous_state, data, owner, now)
    request_id = tool_request_id(data)
    if event.event == "Notification" and event.waiting_kind == "permission" and matched is not None:
        # 無 agent ID 的 Notification 只有唯一候選時才可借用其來源與摘要。
        owner = str(matched["owner"])
        event = replace(event, detail=str(matched["detail"]))
        request_id = str(matched["request_id"])
    if event.status is Status.WAITING:
        previous_wait = requests.get(owner)
        if (
            event.event == "Notification"
            and event.waiting_kind == "permission"
            and not request_id
            and not pending
            and previous_wait is not None
            and previous_wait.kind == "permission"
            and previous_wait.tool_use_id
        ):
            # 暫存摘要 TTL 過後的泛用提醒不是另一筆請求，也不該蓋掉已知的工具摘要。
            request_id = previous_wait.tool_use_id
            event = replace(event, detail=previous_wait.detail)
        requests[owner] = renew_wait(
            previous_wait,
            WaitingRequest(owner, event.waiting_kind, event.detail, event.waiting_for, now, tool_use_id=request_id),
        )
    elif not keep_waiting and owner != UNKNOWN_OWNER:
        requests.pop(owner, None)
        if owner == FOREGROUND_OWNER:
            # 沒有 agent ID 的舊／匿名等待只能由前景的明確回應解除。
            requests.pop(UNKNOWN_OWNER, None)
    selected = primary_wait(requests) if requests else None
    status = Status.WAITING if selected is not None else event.status

    last_action, todo = event.last_action or "—", None
    tp = event.transcript_path
    if tp:
        records = _tail_records(Path(tp))
        if records:
            last_action = _latest_action(records)
            todo = _extract_todo(records)

    payload: dict[str, Any] = {
        "session_id": event.session_id,
        "provider": event.provider,
        "cwd": event.cwd,
        "origin_cwd": prev_row.get("origin_cwd", event.cwd) if is_subagent_event else event.cwd,
        "status": status.value,
        # 最後一個 hook 事件名：讀取側據此做 codex 的核可等待判定（最後事件是
        # PermissionRequest 且靜默逾時 → 🔴），任何後續事件覆寫它就自然清紅。
        "last_event": event.event,
        "last_event_owner": owner,
        "last_tool_use_id": request_id,
        "last_active": now,
        "heartbeat_at": now,
        "last_action": last_action,
        "hook_pid": os.getpid(),
        "waiting_requests": {key: asdict(request) for key, request in requests.items()},
        "pending_permissions": pending,
    }
    if agent_pid is not None:
        payload["agent_pid"] = agent_pid
    if tp:
        payload["source_path"] = tp
    previous_pane = str(prev_row.get("tmux_pane", "")) if same_binding else ""
    tmux_pane = previous_pane if is_subagent_event else os.environ.get("TMUX_PANE", "").strip() or previous_pane
    if tmux_pane:
        payload["tmux_pane"] = tmux_pane
    if todo:
        payload["todo"] = list(todo)
    if selected is not None and selected.waiting_for:
        payload["waiting_for"] = selected.waiting_for
    elif selected is None and event.waiting_for:
        payload["waiting_for"] = event.waiting_for

    # 裸 PermissionRequest（→ WORKING）帶著最具體的 tool/指令摘要；真的停下來等人時，
    # Claude Code 只補發籠統的 permission_prompt Notification（"Claude needs your
    # permission"，不含 tool/指令）。所以把摘要暫存進 row，Notification 轉 WAITING 時
    # （還新鮮的話）拿它當 waiting_detail，看板與通知才看得到具體是哪條指令在等核可。
    # Codex 沒有 Notification：這份暫存改由讀取側的靜默逾時判定拿去當 waiting_detail
    # （見 registry._promote_codex_permission_wait）。
    if matched is not None:
        payload["pending_permission_detail"] = matched["detail"]
        payload["pending_permission_detail_at"] = matched["at"]

    if selected is not None:
        if selected.kind:
            payload["waiting_kind"] = selected.kind
        if selected.owner.startswith("agent:"):
            payload["waiting_agent_id"] = selected.owner.removeprefix("agent:")
        if selected.detail:
            payload["waiting_detail"] = selected.detail
    previous_tty = str(prev_row.get("tty", "")) if same_binding else ""
    if is_subagent_event:
        tty = previous_tty or (_pid_tty(agent_pid) if agent_pid is not None else "")
    else:
        tty = event.tty or _controlling_tty() or (_pid_tty(agent_pid) if agent_pid is not None else "") or previous_tty
    if tty:
        payload["tty"] = tty

    # terminal 種類／視窗識別：同 tmux_pane，subagent 事件與取不到時沿用前值。
    previous_terminal = str(prev_row.get("terminal", "")) if same_binding else ""
    previous_terminal_id = str(prev_row.get("terminal_id", "")) if same_binding else ""
    if is_subagent_event:
        terminal, terminal_id = previous_terminal, previous_terminal_id
    else:
        terminal, terminal_id = detect_terminal_info()
        if not terminal:
            terminal, terminal_id = previous_terminal, previous_terminal_id
        elif not terminal_id and terminal == previous_terminal:
            terminal_id = previous_terminal_id  # 同一種 terminal 這次沒拿到 id：沿用前值
    if terminal:
        payload["terminal"] = terminal
        if terminal_id:
            payload["terminal_id"] = terminal_id

    # waiting 通知冷卻（防翻轉轟炸）：hook 是短命 process，冷卻狀態持久化在 registry row
    # 的 waiting_notified_at（上次 waiting 通知的 epoch 時間戳）。離開 WAITING 也要把時間戳
    # 帶進新 row（payload 每次重建，不帶會遺失），快速翻回 WAITING 時才判得出「還在冷卻期」。
    # 舊 row 沒這欄位 = 從未通知過 → 照發。讀取與預約通知時間同樣受 session lock 保護。
    last_notified = _as_epoch(previous_state.get("waiting_notified_at"))
    if last_notified is not None:
        payload["waiting_notified_at"] = last_notified
    should_ring = False
    if event.status is Status.WAITING:
        # 只通知本事件提出的等待；沿用其他 owner 的 🔴 不算新的等待事件。
        should_ring = _waiting_ring_allowed(last_notified, now)
        if should_ring:
            payload["waiting_notified_at"] = now

    atomic_write_text(path, json.dumps(payload))

    if prev_status != status.value:
        log_transition(event.session_id, event.provider, event.cwd, status.value)

    if should_ring:
        # 看板可能仍選著另一個等待者；即時通知要描述這次事件本身。
        return event, payload | {"waiting_kind": event.waiting_kind, "waiting_detail": event.detail}, last_action
    return None


def _notification_keeps_waiting(event: NormalizedHookEvent, prev_row: dict[str, Any]) -> bool:
    """這筆一般 Notification 是否該保住上一筆的 🔴 等你（而不是照正規化結果降成 🟡）。

    Claude Code 在輸入區閒置滿 60 秒就送一筆 ``notification_type=idle_prompt`` 的
    Notification（訊息 "Claude is waiting for your input"）。它的語意正是「還在等你」，
    卻因為不屬於 action-required 型別而被 hook_protocol 正規化成 🟡——結果 Stop 結尾
    提問升上來的 🔴（waiting_kind="question"）會在整整 60 秒後自己變黃，看板上「在等你」
    的那一列就這樣消失。2026-08-18 取證：hook_payloads.jsonl 裡 58 筆 idle_prompt 有 55
    筆緊接在 Stop 之後 60 秒，events.jsonl 對應的 waiting→idle 轉換也都是 held 60s。

    只有真的證明使用者已經回應的事件（UserPromptSubmit / PreToolUse / PostToolUse /
    下一輪 Stop）才該清掉 WAITING；Notification 一律只能升 🔴、不能降 🟡。這裡回 True 時
    由呼叫端保留 waiting_requests 的各來源內容（payload 每次重建，不帶就會遺失），
    再選出摘要欄位，並且不重發通知。
    """
    if event.event != "Notification" or event.status is not Status.IDLE:
        return False
    return str(prev_row.get("status", "")) == Status.WAITING.value


def _maybe_flag_trailing_question(event: NormalizedHookEvent, data: dict[str, Any]) -> NormalizedHookEvent:
    """Stop 事件、目前判定 🟡 跑完停著、且訊息結尾像純文字提問時，升級成 🔴 等你。

    這是 hook_protocol._ALWAYS_STATUS 的 Stop→IDLE 之外唯一會讀 assistant 文字的地方——
    寫死的映射本身測不到「agent 用文字問了問題但沒用 AskUserQuestion」這種情況（見
    ring.question_detect 模組 docstring）。保守判準：只看訊息結尾，中段有問句、結尾是
    陳述句一律不算，寧可漏報不要誤報。config 關閉（detect_stop_questions=false）或非
    Stop / 非 IDLE 一律原樣放行；抓不到文字或結尾不是問句也放行。
    """
    if event.event != "Stop" or event.status is not Status.IDLE:
        return event
    if not get_config().detect_stop_questions:
        return event
    text = stop_last_assistant_text(data)
    detail = trailing_question_detail(text)
    if not detail:
        return event
    return replace(event, status=Status.WAITING, waiting_kind="question", detail=detail)


def _previous_row(path: Path) -> dict[str, Any]:
    """讀 registry 檔目前的內容（給轉換偵測與通知冷卻用）；沒檔 / 壞檔回空 dict。"""
    return _read_row(path)


def _row_status(path: Path) -> object:
    """讀 row 目前的 status（撤回通知用）；沒檔 / 壞檔回 None。

    刻意不經 ``_previous_row``：那是「更新前讀到已提交的前一筆」的觀測點（併發測試靠它驗證），
    撤回判斷的額外讀取不該混進去。
    """
    return _read_row(path).get("status")


def _read_row(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text())
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _as_epoch(v: Any) -> float | None:
    """把 row 欄位值安全轉成 epoch float；缺欄位 / 型別不對回 None（視為從未通知）。"""
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


# 暫存的權限 detail 新鮮期（秒）：permission_prompt Notification 通常在裸 PermissionRequest
# 後 ~6 秒到；超過這個窗口的暫存視為過期（多半屬於已解決的舊請求），不再拿來當 detail。
_PENDING_DETAIL_TTL = 120.0

# 這些事件代表權限已放行（工具跑完）或回合已推進（新輸入 / 回合結束）→ 清掉暫存。
_PENDING_DETAIL_CLEAR_EVENTS = {"PostToolUse", "UserPromptSubmit", "Stop", "SubagentStop", "SessionEnd"}


def _pending_permission_details(
    event: NormalizedHookEvent, prev_row: dict[str, Any], data: dict[str, Any], owner: str, now: float
) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    """依來源／tool use ID 保存候選；沒有唯一配對時不向通知提供摘要。"""
    raw = prev_row.get("pending_permissions")
    if not isinstance(raw, list):
        raw = [
            {
                "owner": FOREGROUND_OWNER,
                "request_id": "",
                "detail": prev_row.get("pending_permission_detail"),
                "at": prev_row.get("pending_permission_detail_at"),
            }
        ]
    pending = [
        item
        for item in raw
        if isinstance(item, dict)
        and isinstance(item.get("owner"), str)
        and isinstance(item.get("request_id"), str)
        and isinstance(item.get("detail"), str)
        and item["detail"]
        and (at := _as_epoch(item.get("at"))) is not None
        and 0 <= now - at <= _PENDING_DETAIL_TTL
    ]
    request_id = tool_request_id(data)
    if owner != UNKNOWN_OWNER:
        if event.event in _PENDING_DETAIL_CLEAR_EVENTS:
            ambiguous_completion = (
                event.event == "PostToolUse" and not request_id and sum(item["owner"] == owner for item in pending) > 1
            )
            pending = [
                item
                for item in pending
                if ambiguous_completion
                or item["owner"] != owner
                or (event.event == "PostToolUse" and request_id and item["request_id"] != request_id)
            ]
        if event.event == "PermissionRequest" and event.status is Status.WORKING and event.detail:
            pending = [item for item in pending if (item["owner"], item["request_id"]) != (owner, request_id)]
            pending.append({"owner": owner, "request_id": request_id, "detail": event.detail, "at": now})
    # 缺少來源的 Notification 可能來自背景請求；多個候選時不把最後一筆當答案。
    unqualified = event.event == "Notification" and owner == FOREGROUND_OWNER
    candidates = [
        item
        for item in pending
        if (unqualified or item["owner"] == owner) and (not request_id or item["request_id"] == request_id)
    ]
    return pending, candidates[0] if len(candidates) == 1 else None


def _waiting_ring_allowed(last_notified: float | None, now: float) -> bool:
    """hook 的 waiting 通知是否放行：距上次通知未滿 ``waiting_cooldown_seconds`` 就不發。

    背景 subagent 的權限請求會讓 session 以 30 秒～2 分鐘頻率在 working↔waiting 間翻轉，
    每次轉入都發一則系統通知會轟炸使用者。cooldown=0 = 關閉（維持現行為：每次轉入都發）；
    從未通知過（``last_notified`` 為 None，含舊版 row 沒有該欄位）一律放行。
    """
    cooldown = get_config().waiting_cooldown_seconds
    if cooldown <= 0 or last_notified is None:
        return True
    return now - last_notified >= cooldown


def _ring_waiting_now(event: Any, payload: dict[str, Any], last_action: str) -> None:
    """session 轉 🔴 等你的當下，就地由 hook 發系統通知——不必等 RiNG 看板輪詢。

    WAITING 是 hook 資料驅動的（scan 模式永不標 WAITING），hook 是第一手知道「等你」
    的地方；在事件當下通知最即時，也不依賴看板有沒有開著（看板沒開時舊版根本不會 ring
    你）。唯一的例外是 codex 的核可等待：那是讀取側對 hook row 的靜默逾時判定，沒有
    對應的 hook 事件可在這裡發通知，由 TUI 的提醒排程器代發（見 tui._ring_on_waiting_alerts）。
    backend=none / agent-hooks 由 notify_waiting → _select_notifier 自動短路
    （agent-hooks 改走 _delegate_to_agent_hooks 的 modal 委派），不會重複發。
    失敗安靜吞掉，絕不擋住 session。
    """
    try:
        from ring.notify import notify_waiting

        notify_waiting(
            [
                Session(
                    session_id=event.session_id,
                    cwd=event.cwd,
                    status=Status.WAITING,
                    last_active=float(payload.get("last_active", time.time())),
                    last_action=last_action,
                    source="hook",
                    tty=payload.get("tty"),
                    provider=event.provider,
                    waiting_kind=str(payload.get("waiting_kind", "")),
                    waiting_detail=str(payload.get("waiting_detail", "")),
                    waiting_requests=tuple(
                        request
                        for owner, request in read_waiting_requests(payload).items()
                        if owner == payload.get("last_event_owner", FOREGROUND_OWNER)
                    ),
                    origin_cwd=event.cwd,
                )
            ]
        )
    except Exception:
        pass


def _delegate_to_agent_hooks(raw: str, selected_provider: str) -> int:
    """notify_backend=="agent-hooks" 且 agent-hooks 在 PATH → 透傳 payload 給它出決策。

    把原始 stdin 餵給 ``agent-hooks callback``，stdout 直接繼承（agent-hooks 把 hook
    response 寫給 Claude）。回傳 agent-hooks 的 exit code。沒設 / 沒裝 / 失敗 → 回 0，
    不影響 session。不設內部 timeout：權限對話框會 block 到使用者作答（外層由 Claude
    的 hook timeout 控）。
    """
    if get_config().notify_backend != "agent-hooks":
        return 0
    if shutil.which("agent-hooks") is None:
        return 0
    cmd = ["agent-hooks", "callback"]
    if selected_provider in {"claude-code", "codex"}:
        cmd += ["--provider", selected_provider]
    try:
        return subprocess.run(cmd, input=raw, text=True).returncode
    except Exception:
        return 0


@dataclass(frozen=True)
class HookStatus:
    """某個 hook provider 的安裝狀態快照（唯讀，不拋例外）。"""

    provider: str  # "claude-code" | "codex"
    path: Path  # target settings 檔
    applicable: bool  # 這個 target 目前適用嗎（Codex：~/.codex 是否存在）
    installed: bool  # 檔內是否已有 RiNG hook 條目
    exists: bool  # 設定檔本身是否存在


def _has_ring_entry(groups: list[Any]) -> bool:
    """掃 hook groups，回傳是否有任何 _is_ring_hook_command 命中的條目。"""
    for g in groups:
        if not isinstance(g, dict):
            continue
        for h in g.get("hooks", []):
            if _is_ring_hook_command(h.get("command", "")):
                return True
    return False


def hook_status() -> list[HookStatus]:
    """逐一檢視 claude-code / codex 兩個 provider，回報每個的安裝狀態（唯讀，不寫檔）。

    無條件回報兩個 provider（claude-code 永遠 applicable=True，codex 視 ~/.codex 而定）；
    讀檔失敗（檔不存在 / 非合法 JSON）一律當 installed=False，exists 照實填，不拋例外。
    """
    home = Path.home()
    providers = [
        {
            "provider": "claude-code",
            "path": home / ".claude" / "settings.json",
            "applicable": True,
            "events": _HOOK_EVENTS,
        },
        {
            "provider": "codex",
            "path": home / ".codex" / "hooks.json",
            "applicable": (home / ".codex").is_dir(),
            "events": _CODEX_HOOK_EVENTS,
        },
    ]
    result: list[HookStatus] = []
    for p in providers:
        path = p["path"]
        assert isinstance(path, Path)
        exists = path.exists()
        installed = False
        if exists:
            try:
                data: dict[str, Any] = json.loads(path.read_text() or "{}")
                hooks = data.get("hooks", {})
                events = p["events"]
                assert isinstance(events, list)
                installed = any(_has_ring_entry(list(hooks.get(event) or [])) for event in events)
            except Exception:
                installed = False
        result.append(
            HookStatus(
                provider=str(p["provider"]),
                path=path,
                applicable=bool(p["applicable"]),
                installed=installed,
                exists=exists,
            )
        )
    return result


def _is_ring_hook_command(cmd: str) -> bool:
    """判斷一條 command 字串是否為 RiNG 自己安裝的 hook 條目。

    判定規則（涵蓋新舊兩種形式，也涵蓋帶 provider 參數的形式）：
    - 把 command 以空白切成 tokens；
    - 前兩個 tokens 是 ``ring hook``（第一個可為 full path）。

    涵蓋：``"ring hook"``、``"/usr/local/bin/ring hook"``、``"ring hook --provider codex"``。
    不命中：``"some-other-tool hook"``、``"ring"``、``""``、別人裝的任意 command。
    """
    tokens = cmd.split()
    if len(tokens) < 2:
        return False
    return Path(tokens[0]).name == "ring" and tokens[1] == "hook"


# install-hooks 會就「使用者互動」事件警告：別的工具若也掛在這上面（彈自己的對話框 /
# 通知），會跟 RiNG 的通知重複觸發。其餘事件（PostToolUse 掛 formatter 之類）是正常
# 共存，不警告。
_CONFLICT_EVENTS = ("PermissionRequest", "Notification")


def _coresident_handlers(hooks: dict[str, Any]) -> list[str]:
    """列出掛在「使用者互動」事件上、非 RiNG 的 command（去重、保序）。

    這些 command 會跟 RiNG 在同一批事件觸發；若想完全改用 RiNG，通常得移除它們，
    免得通知 / dialog 重複。回傳空清單代表沒有衝突。
    """
    seen: list[str] = []
    for event in _CONFLICT_EVENTS:
        for g in hooks.get(event) or []:
            if not isinstance(g, dict):
                continue
            for h in g.get("hooks", []):
                cmd = h.get("command", "")
                if cmd and not _is_ring_hook_command(cmd) and cmd not in seen:
                    seen.append(cmd)
    return seen


def _print_conflict_warning(hooks: dict[str, Any]) -> None:
    """偵測到其他工具也掛在使用者互動事件上時，提醒它們會跟 RiNG 重複觸發。"""
    conflicts = _coresident_handlers(hooks)
    if not conflicts:
        return
    print(_("⚠️ 偵測到其他工具也掛在 {events}：{cmds}", events=", ".join(_CONFLICT_EVENTS), cmds=", ".join(conflicts)))
    print("   " + _("它們會跟 RiNG 的通知重複觸發；要完全改用 RiNG，建議移除它們。"))


def _remove_ring_hooks_from_groups(groups: list[Any]) -> tuple[list[Any], bool]:
    """從 hook groups 列表中移除所有 _is_ring_hook_command 命中的條目，並清掉變空的 group。

    回傳 (cleaned_groups, was_changed)：
    - cleaned_groups：移除後的 groups（因此變空的 group 也被移除）；
    - was_changed：是否有任何條目被移除。
    """
    new_groups = []
    changed = False
    for g in groups:
        if not isinstance(g, dict):
            new_groups.append(g)
            continue
        hooks_in_g = g.get("hooks", [])
        filtered = [h for h in hooks_in_g if not _is_ring_hook_command(h.get("command", ""))]
        if len(filtered) < len(hooks_in_g):
            changed = True
            # 有條目被移除：若還有其他 hook 保留就縮減；group 清空就整個丟掉
            if filtered:
                new_groups.append({**g, "hooks": filtered})
            # else: group 清空，不加回
        else:
            new_groups.append(g)
    return new_groups, changed


def install_hooks(dry_run: bool = False) -> int:
    """把 RiNG 的 hook 註冊進 Claude（~/.claude/settings.json）與 Codex（~/.codex/hooks.json，
    僅在 ~/.codex 存在時）。合併，不覆蓋既有 hooks。任一目標失敗回非 0。"""
    set_lang(get_config().lang)
    rc = 0
    for target in _hook_targets():
        rc |= _install_target(target, dry_run)
    return rc


def _backup_or_report(settings: Path) -> bool:
    """寫入前備份設定檔；失敗就印一行錯誤並回 False（呼叫端須中止，不可照樣覆寫）。"""
    try:
        backup_file(settings)
    except OSError as exc:
        print(_("⚠️ 無法備份 {path}（{error}），為避免弄壞設定檔，未寫入。", path=settings, error=exc))
        return False
    return True


def _install_target(target: _HookTarget, dry_run: bool) -> int:
    """把 RiNG hook 合併進單一 target 的 settings 檔。"""
    settings = target.path
    cmd = target.command
    data: dict[str, Any] = {}
    if settings.exists():
        try:
            data = json.loads(settings.read_text() or "{}")
        except json.JSONDecodeError:
            print(_("⚠️ {path} 不是合法 JSON，先處理它再來。", path=settings))
            return 1
        if not isinstance(data, dict):  # 頂層是 list 等：同樣當作不是有效設定檔
            print(_("⚠️ {path} 不是合法 JSON，先處理它再來。", path=settings))
            return 1

    hooks = data.setdefault("hooks", {})

    # 第一輪：掃描各 event，判斷是否需要變更（已有完全正確 cmd 且無舊 full-path 形式 → 不動）。
    events_need_change: list[str] = []
    for event in target.events:
        groups = list(hooks.get(event) or [])
        # 「已正確」＝有條目 cmd 完全相符且 timeout 已是現值。timeout 不同（例如舊版裝的 10）
        # 也算需要更新，這樣 install-hooks 能自我修復過時的 timeout。
        already_exact = any(
            h.get("command") == cmd and h.get("timeout") == _HOOK_TIMEOUT
            for g in groups
            if isinstance(g, dict)
            for h in g.get("hooks", [])
        )
        has_old_path = any(
            _is_ring_hook_command(h.get("command", "")) and h.get("command") != cmd
            for g in groups
            if isinstance(g, dict)
            for h in g.get("hooks", [])
        )
        if not already_exact or has_old_path:
            events_need_change.append(event)

    if dry_run:
        for event in target.events:
            groups = list(hooks.get(event) or [])
            cleaned, _changed = _remove_ring_hooks_from_groups(groups)
            # timeout 給足：notify_backend="agent-hooks" 時權限 modal 會 block 到使用者作答。
            cleaned.append({"hooks": [{"type": "command", "command": cmd, "timeout": _HOOK_TIMEOUT}]})
            hooks[event] = cleaned
        print(f"# dry-run → {settings}\n")
        print(json.dumps({"hooks": {e: hooks[e] for e in target.events}}, indent=2, ensure_ascii=False))
        return 0

    if not events_need_change:
        print(_("✅ RiNG hooks 已經裝過了，沒有變更。（{path}）", path=settings))
        _print_conflict_warning(hooks)
        return 0

    for event in events_need_change:
        groups = list(hooks.get(event) or [])
        cleaned, _changed = _remove_ring_hooks_from_groups(groups)
        # timeout 給足：notify_backend="agent-hooks" 時權限 modal 會 block 到使用者作答。
        cleaned.append({"hooks": [{"type": "command", "command": cmd, "timeout": _HOOK_TIMEOUT}]})
        hooks[event] = cleaned

    if not _backup_or_report(settings):  # 這是使用者自己的 Claude／Codex 設定檔：先留一份原樣
        return 1
    atomic_write_text(settings, json.dumps(data, indent=2, ensure_ascii=False) + "\n")
    print(_("✅ 已註冊 RiNG hooks（{events}）到 {path}", events=", ".join(events_need_change), path=settings))
    print("   " + target.restart_hint)
    _print_conflict_warning(hooks)
    return 0


def uninstall_hooks(dry_run: bool = False) -> int:
    """從 Claude 與 Codex（若有）的 settings 移除所有 RiNG hook 條目（對稱於 install_hooks）。"""
    set_lang(get_config().lang)
    rc = 0
    for target in _hook_targets():
        rc |= _uninstall_target(target, dry_run)
    return rc


def _uninstall_target(target: _HookTarget, dry_run: bool) -> int:
    """從單一 target 的 settings 檔移除 RiNG hook 條目。"""
    settings = target.path
    if not settings.exists():
        print(_("ℹ️ {path} 不存在，沒有可移除的 hook。", path=settings))
        return 0

    try:
        data: Any = json.loads(settings.read_text() or "{}")
    except json.JSONDecodeError:
        print(_("⚠️ {path} 不是合法 JSON，先處理它再來。", path=settings))
        return 1
    if not isinstance(data, dict):  # 頂層是 list 等：同樣當作不是有效設定檔
        print(_("⚠️ {path} 不是合法 JSON，先處理它再來。", path=settings))
        return 1

    hooks = data.get("hooks", {})
    removed: list[str] = []
    for event in target.events:
        groups = hooks.get(event)
        if not isinstance(groups, list):
            continue
        cleaned, was_removed = _remove_ring_hooks_from_groups(groups)
        if was_removed:
            removed.append(event)
            hooks[event] = cleaned

    if dry_run:
        print(f"# dry-run → {settings}\n")
        preview_hooks = {e: hooks.get(e, []) for e in target.events}
        print(json.dumps({"hooks": preview_hooks}, indent=2, ensure_ascii=False))
        return 0

    if not removed:
        print(_("ℹ️ 沒有找到 RiNG hook 條目，無需移除。（{path}）", path=settings))
        return 0

    if not _backup_or_report(settings):
        return 1
    atomic_write_text(settings, json.dumps(data, indent=2, ensure_ascii=False) + "\n")
    print(_("✅ 已移除 RiNG hooks（{events}）從 {path}", events=", ".join(removed), path=settings))
    return 0
