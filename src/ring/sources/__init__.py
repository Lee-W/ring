"""Session 來源 package——讓 RiNG 不綁死 Claude Code。

每個工具是一個 ``SessionSource``：core 不認識任何具體工具，只把各 source 吐出的
``Session`` 收齊、配 tmux 座標、排序。要支援別的 agent CLI＝在這個 package 加一個
模組、``register_source()`` 註冊，core 零改動（跟 ``focus`` 的 focuser 同一套設計）。
"""

from __future__ import annotations

import sys
from dataclasses import replace
from threading import RLock

import ring.registry as registry
import ring.tmux_scan as tmux_scan
from ring.i18n import gettext as _
from ring.registry import Session, Status
from ring.sources.base import SessionSource
from ring.sources.claude_code import source as _claude_code
from ring.sources.codex import source as _codex
from ring.sources.hook_registry import source as _hook_registry
from ring.sources.local_llm import llama_cpp_source as _llama_cpp
from ring.sources.local_llm import ollama_source as _ollama
from ring.waiting import FOREGROUND_OWNER, primary_wait

# 註冊表（順序＝彙整順序）。hook registry 先於 zero-config source，精準事件優先。
_SOURCES: list[SessionSource] = [_hook_registry, _claude_code, _codex, _ollama, _llama_cpp]
_SOURCE_SNAPSHOTS: dict[int, tuple[SessionSource, list[Session]]] = {}
_SOURCE_ERRORS: dict[int, str] = {}
_SOURCE_LOCK = RLock()


def discover_source_sessions(source: SessionSource) -> list[Session]:
    """逐來源隔離失敗；快照獨立複製，避免看板修改污染下一輪的 fallback。"""
    key = id(source)
    with _SOURCE_LOCK:
        active = {id(item) for item in _SOURCES} | {key}
        for stale in set(_SOURCE_SNAPSHOTS) - active:
            _SOURCE_SNAPSHOTS.pop(stale, None)
        for stale in set(_SOURCE_ERRORS) - active:
            _SOURCE_ERRORS.pop(stale, None)
        try:
            snapshot = [replace(s, recent_actions=list(s.recent_actions)) for s in source.discover()]
        except Exception as exc:
            error = str(exc)
            if _SOURCE_ERRORS.get(key) != error:
                print(
                    _("⚠️ session 來源 '{name}' 讀取失敗，保留上次資料：{error}", name=source.name, error=error),
                    file=sys.stderr,
                )
            _SOURCE_ERRORS[key] = error
            snapshot = _SOURCE_SNAPSHOTS.get(key, (source, []))[1]
        else:
            _SOURCE_SNAPSHOTS[key] = (source, snapshot)
            _SOURCE_ERRORS.pop(key, None)
        return [replace(s, recent_actions=list(s.recent_actions)) for s in snapshot]


def source_errors() -> dict[str, str]:
    """目前來源讀取錯誤；未知資料不能作為 GC／通知過期的證據。"""
    with _SOURCE_LOCK:
        return {source.name: _SOURCE_ERRORS[id(source)] for source in _SOURCES if id(source) in _SOURCE_ERRORS}


def stale_session_ids() -> set[str]:
    """失敗來源暫留的 ID；保留看板狀態，但不能用舊快照補發通知。"""
    with _SOURCE_LOCK:
        return {
            s.session_id
            for source in _SOURCES
            if id(source) in _SOURCE_ERRORS
            for s in _SOURCE_SNAPSHOTS.get(id(source), (source, []))[1]
        }


def register_source(source: SessionSource, *, first: bool = False) -> None:
    """外部擴充入口：註冊一個自訂 session 來源。"""
    if first:
        _SOURCES.insert(0, source)
    else:
        _SOURCES.append(source)


def sources() -> list[SessionSource]:
    """目前已註冊的來源。"""
    return list(_SOURCES)


def discover_sessions() -> list[Session]:
    """場館點名：彙整所有來源的 session，配 tmux 座標、排序（等你的排最上面）。

    手動隱藏（``dd``）的 session 預設不收進看板；但只要它在任一來源出現的
    ``last_active`` 比隱藏當下還新，就代表它又活了——自動解除隱藏並照樣收進來，
    這對所有來源都成立，不只裝了 hook 的 session。
    """
    merged: dict[str, Session] = {}
    for source in _SOURCES:
        for s in discover_source_sessions(source):
            current = merged.get(s.session_id)
            merged[s.session_id] = s if current is None else _merge_duplicate_session(current, s)

    hidden = registry.hidden_sessions()
    found: list[Session] = []
    for s in merged.values():
        hidden_at = hidden.get(s.session_id)
        if hidden_at is None:
            found.append(s)
            continue
        if s.last_active > hidden_at:
            registry.unhide_session(s.session_id)
            found.append(s)
        # 否則：仍在隱藏保留期內、沒有新活動 → 不收進看板。

    # None＝這輪掃描失敗（未知）；保守當成「沒有已知背景 agent」，不影響上面已經
    # 由 hook/scan 各自來源判定好的 status，只影響 kind="agent" 標籤與 IDLE→ENDED 降級。
    bg_agent_ids = registry.background_agent_session_ids() or set()
    for s in found:
        if s.session_id in bg_agent_ids:
            s.kind = "agent"
            # 背景 agent 跑完後不會像前景 session 一樣停在終端等下一輪輸入；它只會由
            # daemon 暫留 process。繼續顯示成「跑完停著」既無法跳轉也無事可處理，反而
            # 把已完成工作混進在場清單。歸入 ENDED 後預設收起，`--all` / TUI 的 a 仍可查。
            if s.status is Status.IDLE:
                s.status = Status.ENDED

    bound_targets = tmux_scan._tmux_pane_targets()
    process_targets = tmux_scan._tmux_process_tree_targets(found)
    targets = tmux_scan._tmux_targets()
    targets_by_cwd = tmux_scan._tmux_targets_by_cwd()
    used_by_cwd: dict[str, int] = {}
    for s in found:
        if s.tmux_pane and (bound := bound_targets.get(s.tmux_pane)):
            s.tmux_target = bound
            continue

        if process_target := process_targets.get(s.session_id):
            s.tmux_target = process_target
            continue

        cwd_targets = targets_by_cwd.get(s.cwd, [])
        if len(cwd_targets) > 1:
            idx = used_by_cwd.get(s.cwd, 0)
            if idx < len(cwd_targets):
                s.tmux_target = cwd_targets[idx]
                used_by_cwd[s.cwd] = idx + 1
                continue

        s.tmux_target = targets.get(s.cwd)
    found.sort(key=lambda s: (s.status.rank, s.idle_for))
    return found


def _merge_duplicate_session(current: Session, candidate: Session) -> Session:
    """同一 session 來自多個來源時合併。

    hook registry 通常最精準，所以預設保留先到的 hook row。不過 Claude Code 有些
    action-required 狀態之後未必會送出能清掉 waiting 的 hook；如果 zero-config scan
    已看到同一 session 有更新紀錄且不再是 WAITING，就用 scan 清掉 stale waiting，
    同時保留 hook 拿到的 tty，避免跳轉能力退化。

    只看 last_active 先後還不夠：Claude Code 在送出需要權限的 tool_use 之後，會繼續
    往同一份 transcript 追加幾筆非對話簿記紀錄（last-prompt / ai-title / mode /
    permission-mode 等），這些紀錄一樣會推進檔案 mtime，但不代表使用者真的回應了
    權限請求。因此還要求 candidate 的 ``_tail_kind`` 是明確的 ``"working"`` 或
    ``"waiting"``——只有真人 prompt 或對話真的收尾才算「使用者真的回應了」。
    單純簿記寫入（tail 仍是 interrupted），以及尾端沒有任何可判斷訊息（"none"），
    都不是回應證據；尤其不能因為 scan row 放久後從 WORKING 變成 IDLE，就把紅色清掉。

    例外：``waiting_kind="question"``（Stop 結尾提問升上來的 🔴）本來就伴隨 end_turn
    的對話尾——scan 看到 ``_tail_kind == "waiting"`` 只是同一件事的另一種說法，不是
    「使用者回應了」。這種 row 只由真人 prompt（tail "working"）或後續 hook 事件清掉，
    否則 Stop 之後任何一筆簿記寫入推進 mtime 都會讓紅色憑空消失。
    """
    # Codex hook 若拿不到控制終端，沿用同一 thread 的掃描結果，保留 hook 的狀態。
    if (
        current.source == "hook"
        and current.provider == candidate.source == "codex"
        and not current.tty
        and candidate.tty
    ):
        current = replace(current, tty=candidate.tty)

    foreground_wait = next((r for r in current.waiting_requests if r.owner == FOREGROUND_OWNER), None)
    # 背景 hook 會更新 row 的 last_active，但不能讓已解決的前景等待又蓋過 transcript 證據。
    waiting_since = foreground_wait.since if foreground_wait is not None else current.last_active
    if (
        current.source == "hook"
        and current.status is Status.WAITING
        and candidate.provider == current.provider
        and candidate.status is not Status.WAITING
        and candidate.last_active > waiting_since
        and candidate._tail_kind in {"working", "waiting"}
        and not (current.waiting_kind == "question" and candidate._tail_kind == "waiting")
    ):
        # Host transcript 只能證明前景已回應，不能代替另一個 subagent 解除等待。
        remaining = {r.owner: r for r in current.waiting_requests if r.owner != FOREGROUND_OWNER}
        if remaining:
            selected = primary_wait(remaining)
            return replace(
                current,
                waiting_requests=tuple(remaining.values()),
                waiting_kind=selected.kind,
                waiting_detail=selected.detail,
            )
        if not candidate.tty:
            candidate.tty = current.tty
        if not candidate.terminal:
            candidate.terminal = current.terminal
            candidate.terminal_id = current.terminal_id
        if not candidate.tmux_target:
            candidate.tmux_target = current.tmux_target
        return candidate
    return current


def get_by_id(session_id: str) -> Session | None:
    """現查現給：重跑 discover_sessions() 後 filter 出指定 session_id。

    每次呼叫都重跑 discover，不快取舊 Session——scan 的 tty 只在「該 cwd 剛好一個
    live claude」才填，舊 Session 的 tty 可能已失效（例如點擊通知時），
    必須重新 discover 才能拿到當下有效的 tty。

    :param session_id: 要查詢的 session id。
    :returns: 找到時回對應 Session；找不到回 None。
    """
    for s in discover_sessions():
        if s.session_id == session_id:
            return s
    return None


__all__ = [
    "SessionSource",
    "discover_sessions",
    "get_by_id",
    "register_source",
    "sources",
]
