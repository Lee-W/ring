"""不依賴 Textual 的「新轉 waiting 偵測器」狀態件。

讓 TUI 與 headless watch() 兩條 loop 共用同一套「某 session 新轉為 waiting」邏輯，
避免維護兩套可能打架的差異邏輯。完全不 import Textual，可在無 macOS GUI 環境單測。
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass

from ring.registry import Session, Status


class WaitingWatcher:
    """追蹤 session snapshot 差集，回傳「本輪新轉為 waiting」的清單。

    第一輪（prime 語意）：只記錄當前 waiting set、回空清單，避免啟動瞬間把所有既有
    waiting session 當「新轉」狂發通知。第二輪起才開始吐差集。
    """

    def __init__(self) -> None:
        self._waiting_ids: set[str] = set()
        self._primed: bool = False

    def feed(self, sessions: list[Session]) -> list[Session]:
        """餵入當前 snapshot，回傳「本輪新轉為 waiting」的 Session 清單。

        :param sessions: 當前完整 session 快照（通常來自 board() / discover_sessions()）。
        :returns: 本輪從「非 waiting」轉為「waiting」的 session；第一輪一律回空清單。
        """
        current_waiting = {s.session_id for s in sessions if s.status is Status.WAITING}
        if not self._primed:
            # 第一輪只記錄，不發通知
            self._waiting_ids = current_waiting
            self._primed = True
            return []
        newly = current_waiting - self._waiting_ids
        self._waiting_ids = current_waiting
        if not newly:
            return []
        return [s for s in sessions if s.session_id in newly]


@dataclass
class _AlertState:
    first_seen: float
    last_alert: float
    repeats_sent: int = 0


class WaitingAlertScheduler:
    """決定哪些 waiting session 此輪需要通知。

    第一輪只 prime，不通知既有 waiting；之後新轉 waiting 立即通知，持續 waiting 則依
    ``repeat_seconds`` 做最多 ``repeat_max`` 次提醒（0 = 不限）。

    ``cooldown_seconds``：session 離開 WAITING 後若很快又轉回（例如背景 subagent 的權限
    請求在 working/waiting 間快速翻轉），距上次通知未滿冷卻期就不當「新轉入」立即通知——
    否則翻轉一次響一次。冷卻期只抑制「重新轉入」這一次的通知，state 仍照常建立，冷卻期滿
    後的 repeat 邏輯不受影響。0 = 關閉（回到「離開就丟狀態、再轉入必響」的舊行為）。
    """

    def __init__(
        self,
        repeat_seconds: tuple[int, ...] = (),
        repeat_max: int = 0,
        *,
        now: Callable[[], float] = time.time,
        cooldown_seconds: int = 0,
    ) -> None:
        self._repeat_seconds = repeat_seconds
        self._repeat_max = max(0, repeat_max)
        self._now = now
        self._cooldown_seconds = max(0, cooldown_seconds)
        self._states: dict[str, _AlertState] = {}
        # sid → 上次通知時間；離開 WAITING 後 self._states 會丟掉該 sid，但這裡保留給
        # 冷卻判斷用。只增不減地跟著 feed() 清理過期條目，避免無界成長。
        self._recently_alerted: dict[str, float] = {}
        self._primed = False
        self._repeated_ids: frozenset[str] = frozenset()
        self._left_ids: frozenset[str] = frozenset()

    @property
    def left_ids(self) -> frozenset[str]:
        """上一次 ``feed`` 裡「上一輪還在等你、這一輪不在等你了」的 session id（用來撤回通知）。"""
        return self._left_ids

    @property
    def repeated_ids(self) -> frozenset[str]:
        """上一次 ``feed`` 回傳的 due 裡，屬於「重複提醒」（而非首次轉入）的 session id。"""
        return self._repeated_ids

    def feed(self, sessions: list[Session]) -> list[Session]:
        current = {s.session_id: s for s in sessions if s.status is Status.WAITING}
        now = self._now()
        self._repeated_ids = frozenset()
        self._left_ids = frozenset()

        if not self._primed:
            self._states = {sid: _AlertState(first_seen=now, last_alert=now) for sid in current}
            self._recently_alerted = dict.fromkeys(current, now)
            self._primed = True
            return []

        self._left_ids = frozenset(self._states) - frozenset(current)
        due: list[Session] = []
        repeated: set[str] = set()
        next_states: dict[str, _AlertState] = {}
        for sid, session in current.items():
            state = self._states.get(sid)
            if state is None:
                last_alert = self._recently_alerted.get(sid)
                if self._cooldown_seconds > 0 and last_alert is not None and now - last_alert < self._cooldown_seconds:
                    # 冷卻中：不通知，但仍建立 state 追蹤，冷卻期滿後 repeat 邏輯照舊接手。
                    next_states[sid] = _AlertState(first_seen=now, last_alert=last_alert)
                else:
                    next_states[sid] = _AlertState(first_seen=now, last_alert=now)
                    self._recently_alerted[sid] = now
                    due.append(session)
                continue

            if self._should_repeat(state, now):
                state.last_alert = now
                state.repeats_sent += 1
                due.append(session)
                repeated.add(sid)
                self._recently_alerted[sid] = now
            next_states[sid] = state

        self._states = next_states
        self._repeated_ids = frozenset(repeated)
        self._prune_recently_alerted(now)
        return due

    def _prune_recently_alerted(self, now: float) -> None:
        """清掉超過冷卻期的 recently-alerted 條目，避免長跑 process 無界成長。"""
        if not self._cooldown_seconds:
            self._recently_alerted.clear()
            return
        cutoff = now - self._cooldown_seconds
        self._recently_alerted = {sid: t for sid, t in self._recently_alerted.items() if t >= cutoff}

    def _should_repeat(self, state: _AlertState, now: float) -> bool:
        if not self._repeat_seconds:
            return False
        if self._repeat_max and state.repeats_sent >= self._repeat_max:
            return False
        if state.repeats_sent < len(self._repeat_seconds):
            return now - state.first_seen >= self._repeat_seconds[state.repeats_sent]
        return now - state.last_alert >= self._repeat_seconds[-1]


class WithdrawRetry:
    """撤回通知的延後補撤排程（純類別，不碰 Textual、不碰時間以外的東西）。

    ``terminal-notifier -remove`` 只清「已送達」的通知，而通知在機器忙碌時可能晚十幾秒才落進
    通知中心，離開等你那一輪的撤回就撤了個空。所以離開等你後，再於 ``delays`` 秒後各補撤一次。

    ``schedule(ids)`` 以當下時間為起點排入全部 delays（同 id 重新排入則從 0 起算）；``due()`` 回傳已到期的 id，
    並把到期的 delay 用掉，全部用完的 id 即移除，不無界成長。
    """

    def __init__(
        self,
        delays: tuple[float, ...] = (20.0, 60.0),
        now: Callable[[], float] = time.time,
    ) -> None:
        self._delays = delays
        self._now = now
        self._pending: dict[str, list[float]] = {}

    def schedule(self, ids: list[str]) -> None:
        start = self._now()
        for sid in ids:
            self._pending[sid] = [start + d for d in self._delays]

    def due(self) -> list[str]:
        now = self._now()
        out: list[str] = []
        for sid in list(self._pending):
            times = self._pending[sid]
            remaining = [t for t in times if t > now]
            if len(remaining) != len(times):
                out.append(sid)
            if remaining:
                self._pending[sid] = remaining
            else:
                del self._pending[sid]
        return sorted(out)
