import pytest

import ring.sources as sources
from ring.registry import Session, Status


@pytest.fixture(autouse=True)
def _no_tmux_process_tree(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("ring.tmux_scan._tmux_pane_targets", lambda: {})
    monkeypatch.setattr("ring.tmux_scan._tmux_process_tree_targets", lambda sessions: {})
    monkeypatch.setattr("ring.tmux_scan._tmux_targets_by_cwd", lambda: {})


class _FakeSource:
    name = "mytool"

    def discover(self) -> list[Session]:
        return [Session("custom-1", "/work/x", Status.WORKING, 100.0, "→ doing", "mytool")]


def test_custom_source_sessions_appear(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sources, "_SOURCES", [_FakeSource()])
    monkeypatch.setattr("ring.tmux_scan._tmux_targets", lambda: {})
    result = sources.discover_sessions()
    assert any(s.session_id == "custom-1" and s.source == "mytool" for s in result)


def test_register_source_appends(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sources, "_SOURCES", list(sources._SOURCES))  # 別污染全域預設
    before = len(sources.sources())
    sources.register_source(_FakeSource())
    assert len(sources.sources()) == before + 1
    assert sources.sources()[-1].name == "mytool"


def test_default_sources_include_supported_clis() -> None:
    assert {s.name for s in sources.sources()} >= {"claude-code", "codex", "ollama", "llama.cpp"}


class _StaticSource:
    def __init__(self, name: str, sessions: list[Session]) -> None:
        self.name = name
        self._sessions = sessions

    def discover(self) -> list[Session]:
        return self._sessions


class _FlakySource(_StaticSource):
    fail = False

    def discover(self) -> list[Session]:
        if self.fail:
            raise RuntimeError("source unavailable")
        return super().discover()


def test_source_failure_keeps_snapshot_and_other_sources(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    broken = _FlakySource("flaky", [Session("waiting", "/x", Status.WAITING, 1.0, "", "custom")])
    good = _StaticSource("good", [Session("working", "/y", Status.WORKING, 1.0, "", "custom")])
    monkeypatch.setattr(sources, "_SOURCES", [broken, good])
    monkeypatch.setattr("ring.tmux_scan._tmux_targets", lambda: {})
    first = sources.discover_sessions()
    first[0].status = Status.WORKING  # 消費者的本地修改不能污染快照。
    broken.fail = True
    result = sources.discover_sessions()
    assert [(s.session_id, s.status) for s in result] == [("waiting", Status.WAITING), ("working", Status.WORKING)]
    assert "source unavailable" in capsys.readouterr().err
    assert sources.stale_session_ids() == {"waiting"}
    sources.discover_sessions()
    assert capsys.readouterr().err == ""  # 同一錯誤不每輪刷警告。
    broken.fail = False
    broken._sessions = []
    assert [s.session_id for s in sources.discover_sessions()] == ["working"]
    assert sources.source_errors() == {}
    assert sources.stale_session_ids() == set()


def test_first_source_failure_does_not_hide_healthy_source(monkeypatch: pytest.MonkeyPatch) -> None:
    broken = _FlakySource("flaky", [])
    broken.fail = True
    good = _StaticSource("good", [Session("working", "/y", Status.WORKING, 1.0, "", "custom")])
    monkeypatch.setattr(sources, "_SOURCES", [broken, good])
    monkeypatch.setattr("ring.tmux_scan._tmux_targets", lambda: {})
    assert [s.session_id for s in sources.discover_sessions()] == ["working"]


def test_hidden_sessions_are_filtered_out(monkeypatch: pytest.MonkeyPatch) -> None:
    """隱藏之後沒有新活動（last_active <= hidden_at）→ 仍不收進看板。"""
    monkeypatch.setattr(
        sources,
        "_SOURCES",
        [
            _StaticSource("hook", [Session("hidden-1", "/work/x", Status.WAITING, 100.0, "→ wait", "hook")]),
            _StaticSource("scan", [Session("visible-1", "/work/y", Status.IDLE, 90.0, "—", "scan")]),
        ],
    )
    monkeypatch.setattr("ring.registry.hidden_sessions", lambda: {"hidden-1": 200.0})
    monkeypatch.setattr("ring.tmux_scan._tmux_targets", lambda: {})

    result = sources.discover_sessions()

    assert [s.session_id for s in result] == ["visible-1"]


def test_hidden_session_auto_revives_on_newer_activity(monkeypatch: pytest.MonkeyPatch) -> None:
    """隱藏之後有比 hidden_at 更新的活動（scan-only session 也算）→ 自動解除隱藏並收進看板。"""
    monkeypatch.setattr(
        sources,
        "_SOURCES",
        [_StaticSource("scan", [Session("revived-1", "/work/z", Status.WORKING, 150.0, "→ doing", "scan")])],
    )
    monkeypatch.setattr("ring.registry.hidden_sessions", lambda: {"revived-1": 100.0})
    monkeypatch.setattr("ring.tmux_scan._tmux_targets", lambda: {})

    unhidden: list[str] = []
    monkeypatch.setattr("ring.registry.unhide_session", lambda sid: unhidden.append(sid))

    result = sources.discover_sessions()

    assert [s.session_id for s in result] == ["revived-1"]
    assert unhidden == ["revived-1"]


def test_newer_scan_clears_stale_hook_waiting(monkeypatch: pytest.MonkeyPatch) -> None:
    hook_session = Session(
        "same-id",
        "/work/app",
        Status.WAITING,
        100.0,
        "permission",
        "hook",
        tty="/dev/ttys001",
        provider="claude-code",
    )
    scan_session = Session(
        "same-id",
        "/work/app",
        Status.WORKING,
        110.0,
        "user replied",
        "scan",
        provider="claude-code",
    )
    scan_session._tail_kind = "working"
    monkeypatch.setattr(
        sources,
        "_SOURCES",
        [_StaticSource("hook", [hook_session]), _StaticSource("scan", [scan_session])],
    )
    monkeypatch.setattr("ring.tmux_scan._tmux_targets", lambda: {})

    result = sources.discover_sessions()

    assert len(result) == 1
    assert result[0].source == "scan"
    assert result[0].status is Status.WORKING
    assert result[0].tty == "/dev/ttys001"


def test_newer_scan_bookkeeping_write_does_not_clear_hook_waiting(monkeypatch: pytest.MonkeyPatch) -> None:
    """權限請求後 Claude Code 補寫的簿記紀錄（last-prompt/ai-title/mode 等）推進了 mtime，
    但對話尾仍是 interrupted（工具呼叫進行中，使用者沒有真的回應）——不該清掉 WAITING。

    這是症狀 2 的反例：只看 last_active 先後、不看 _tail_kind 就會把貨真價實的
    「等你回應權限請求」誤判成「使用者已回應」，讓 🔴 WAITING 被靜默蓋掉。
    """
    hook_session = Session(
        "same-id",
        "/work/app",
        Status.WAITING,
        100.0,
        "permission",
        "hook",
        tty="/dev/ttys001",
        provider="claude-code",
    )
    scan_session = Session(
        "same-id",
        "/work/app",
        Status.WORKING,
        110.0,  # 比 hook 的 last_active 新——但只是簿記寫入推進的 mtime
        "bookkeeping write",
        "scan",
        provider="claude-code",
    )
    scan_session._tail_kind = "interrupted"  # 對話尾仍是工具呼叫進行中，使用者沒有真的回應
    monkeypatch.setattr(
        sources,
        "_SOURCES",
        [_StaticSource("hook", [hook_session]), _StaticSource("scan", [scan_session])],
    )
    monkeypatch.setattr("ring.tmux_scan._tmux_targets", lambda: {})

    result = sources.discover_sessions()

    assert len(result) == 1
    assert result[0].source == "hook"
    assert result[0].status is Status.WAITING


def test_newer_scan_unknown_tail_does_not_clear_hook_waiting(monkeypatch: pytest.MonkeyPatch) -> None:
    """scan 沒讀到可判斷的對話訊息時，放久變 IDLE 也不是「使用者已回應」的證據。

    ``_tail_kind == "none"`` 可能來自空檔、全是簿記噪音，或讀取視窗裡沒有真訊息。
    舊判準只排除 interrupted，會讓這種不確定 row 覆蓋 hook 的 WAITING；等 scan 的
    閒置門檻一到，看板就會把仍需回應的 session 顯示成「跑完停著」。
    """
    hook_session = Session(
        "same-id",
        "/work/app",
        Status.WAITING,
        100.0,
        "permission",
        "hook",
        tty="/dev/ttys001",
        provider="claude-code",
        waiting_kind="permission",
    )
    scan_session = Session(
        "same-id",
        "/work/app",
        Status.IDLE,
        110.0,
        "no conversation evidence",
        "scan",
        provider="claude-code",
    )
    scan_session._tail_kind = "none"
    monkeypatch.setattr(
        sources,
        "_SOURCES",
        [_StaticSource("hook", [hook_session]), _StaticSource("scan", [scan_session])],
    )
    monkeypatch.setattr("ring.tmux_scan._tmux_targets", lambda: {})

    result = sources.discover_sessions()

    assert len(result) == 1
    assert result[0].source == "hook"
    assert result[0].status is Status.WAITING


@pytest.mark.parametrize("row_updated_at", [100.0, 120.0])
def test_foreground_scan_only_resolves_foreground_wait(row_updated_at: float) -> None:
    from ring.waiting import FOREGROUND_OWNER, WaitingRequest

    foreground = WaitingRequest(FOREGROUND_OWNER, "permission", "foreground", since=100.0)
    background = WaitingRequest("agent:b", "question", "background", since=100.0)
    current = Session(
        "s1",
        "/app",
        Status.WAITING,
        row_updated_at,
        "tool",
        "hook",
        provider="claude-code",
        waiting_kind="permission",
        waiting_detail="foreground",
        waiting_requests=(foreground, background),
    )
    candidate = Session(
        "s1", "/app", Status.WORKING, 110.0, "user reply", "scan", provider="claude-code", _tail_kind="working"
    )
    result = sources._merge_duplicate_session(current, candidate)
    assert result.status is Status.WAITING
    assert (result.waiting_requests, result.waiting_kind, result.waiting_detail) == (
        (background,),
        "question",
        "background",
    )
    assert current.waiting_requests == (foreground, background)


@pytest.mark.parametrize(
    ("hook_tty", "scan_tty", "expected_tty"),
    [
        pytest.param(None, "/dev/ttys001", "/dev/ttys001", id="missing-hook-tty"),
        pytest.param("/dev/ttys002", "/dev/ttys001", "/dev/ttys002", id="existing-hook-tty"),
        pytest.param(None, None, None, id="ambiguous-scan-tty"),
    ],
)
def test_codex_discovery_fills_missing_hook_tty(
    monkeypatch: pytest.MonkeyPatch, hook_tty: str | None, scan_tty: str | None, expected_tty: str | None
) -> None:
    hook_session = Session(
        "codex:same-id", "/work/app", Status.WAITING, 100.0, "permission", "hook", tty=hook_tty, provider="codex"
    )
    scan_session = Session(
        "codex:same-id", "/work/app", Status.IDLE, 90.0, "scan", "codex", tty=scan_tty, provider="codex"
    )
    monkeypatch.setattr(
        sources,
        "_SOURCES",
        [_StaticSource("hook", [hook_session]), _StaticSource("codex", [scan_session])],
    )
    monkeypatch.setattr("ring.tmux_scan._tmux_targets", lambda: {})

    result = sources.discover_sessions()

    assert [(s.source, s.status, s.tty) for s in result] == [("hook", Status.WAITING, expected_tty)]


def test_older_scan_does_not_clear_hook_waiting(monkeypatch: pytest.MonkeyPatch) -> None:
    hook_session = Session("same-id", "/work/app", Status.WAITING, 100.0, "permission", "hook", provider="claude-code")
    scan_session = Session("same-id", "/work/app", Status.IDLE, 90.0, "older", "scan", provider="claude-code")
    monkeypatch.setattr(
        sources,
        "_SOURCES",
        [_StaticSource("hook", [hook_session]), _StaticSource("scan", [scan_session])],
    )
    monkeypatch.setattr("ring.tmux_scan._tmux_targets", lambda: {})

    result = sources.discover_sessions()

    assert len(result) == 1
    assert result[0].source == "hook"
    assert result[0].status is Status.WAITING


def test_hook_tmux_pane_binding_wins_over_cwd_collision(monkeypatch: pytest.MonkeyPatch) -> None:
    sessions = [
        Session(
            "hook-a",
            "/work/app",
            Status.WAITING,
            100.0,
            "permission",
            "hook",
            tmux_pane="%1",
        ),
        Session(
            "hook-b",
            "/work/app",
            Status.WAITING,
            90.0,
            "permission",
            "hook",
            tmux_pane="%2",
        ),
    ]
    monkeypatch.setattr(sources, "_SOURCES", [_StaticSource("hook", sessions)])
    monkeypatch.setattr("ring.registry.hidden_sessions", lambda: {})
    monkeypatch.setattr("ring.tmux_scan._tmux_pane_targets", lambda: {"%1": "main:1.0", "%2": "main:1.1"})
    monkeypatch.setattr("ring.tmux_scan._tmux_process_tree_targets", lambda sessions: {})
    monkeypatch.setattr("ring.tmux_scan._tmux_targets", lambda: {"/work/app": "main:1.0"})
    monkeypatch.setattr("ring.tmux_scan._tmux_targets_by_cwd", lambda: {"/work/app": ["main:1.0", "main:1.1"]})

    result = sources.discover_sessions()
    by_id = {s.session_id: s.tmux_target for s in result}

    assert by_id == {"hook-a": "main:1.0", "hook-b": "main:1.1"}


def test_dead_tmux_pane_binding_falls_back_to_cwd(monkeypatch: pytest.MonkeyPatch) -> None:
    session = Session(
        "hook-a",
        "/work/app",
        Status.WAITING,
        100.0,
        "permission",
        "hook",
        tmux_pane="%dead",
    )
    monkeypatch.setattr(sources, "_SOURCES", [_StaticSource("hook", [session])])
    monkeypatch.setattr("ring.registry.hidden_sessions", lambda: {})
    monkeypatch.setattr("ring.tmux_scan._tmux_pane_targets", lambda: {})
    monkeypatch.setattr("ring.tmux_scan._tmux_process_tree_targets", lambda sessions: {})
    monkeypatch.setattr("ring.tmux_scan._tmux_targets", lambda: {"/work/app": "main:1.0"})
    monkeypatch.setattr("ring.tmux_scan._tmux_targets_by_cwd", lambda: {"/work/app": ["main:1.0"]})

    result = sources.discover_sessions()

    assert result[0].tmux_target == "main:1.0"


def test_same_cwd_scan_sessions_get_distinct_fallback_targets(monkeypatch: pytest.MonkeyPatch) -> None:
    sessions = [
        Session("scan-a", "/work/app", Status.WAITING, 100.0, "permission", "scan"),
        Session("scan-b", "/work/app", Status.WORKING, 90.0, "doing", "scan"),
    ]
    monkeypatch.setattr(sources, "_SOURCES", [_StaticSource("scan", sessions)])
    monkeypatch.setattr("ring.registry.hidden_sessions", lambda: {})
    monkeypatch.setattr("ring.tmux_scan._tmux_pane_targets", lambda: {})
    monkeypatch.setattr("ring.tmux_scan._tmux_process_tree_targets", lambda sessions: {})
    monkeypatch.setattr("ring.tmux_scan._tmux_targets", lambda: {"/work/app": "main:1.0"})
    monkeypatch.setattr("ring.tmux_scan._tmux_targets_by_cwd", lambda: {"/work/app": ["main:1.0", "main:1.1"]})

    result = sources.discover_sessions()
    by_id = {s.session_id: s.tmux_target for s in result}

    assert by_id == {"scan-a": "main:1.0", "scan-b": "main:1.1"}


def test_end_turn_scan_does_not_clear_hook_question_waiting(monkeypatch: pytest.MonkeyPatch) -> None:
    """Stop 結尾提問的 🔴（waiting_kind="question"）不該被 end_turn 的 scan row 清掉。

    這種等待本來就伴隨 end_turn 的對話尾——scan 讀到 ``_tail_kind == "waiting"`` 只是
    同一件事的另一種說法，不是「使用者回應了」。Stop 之後任何一筆簿記寫入推進 mtime
    都會讓 candidate 比 hook row 新，不擋就等於紅色憑空消失。
    """
    hook_session = Session(
        "same-id",
        "/work/app",
        Status.WAITING,
        100.0,
        "要不要順便修 B？",
        "hook",
        tty="/dev/ttys001",
        provider="claude-code",
        waiting_kind="question",
    )
    scan_session = Session(
        "same-id",
        "/work/app",
        Status.IDLE,
        110.0,  # 簿記寫入推進的 mtime
        "end turn",
        "scan",
        provider="claude-code",
    )
    scan_session._tail_kind = "waiting"  # assistant end_turn 收尾＝提問本身，不是回應
    monkeypatch.setattr(
        sources,
        "_SOURCES",
        [_StaticSource("hook", [hook_session]), _StaticSource("scan", [scan_session])],
    )
    monkeypatch.setattr("ring.tmux_scan._tmux_targets", lambda: {})

    result = sources.discover_sessions()

    assert len(result) == 1
    assert result[0].source == "hook"
    assert result[0].status is Status.WAITING


def test_user_prompt_scan_still_clears_hook_question_waiting(monkeypatch: pytest.MonkeyPatch) -> None:
    """真人送出 prompt（tail "working"）仍照舊清掉提問等待——保紅不讓紅色卡死。"""
    hook_session = Session(
        "same-id",
        "/work/app",
        Status.WAITING,
        100.0,
        "要不要順便修 B？",
        "hook",
        tty="/dev/ttys001",
        provider="claude-code",
        waiting_kind="question",
    )
    scan_session = Session(
        "same-id",
        "/work/app",
        Status.WORKING,
        110.0,
        "user replied",
        "scan",
        provider="claude-code",
    )
    scan_session._tail_kind = "working"
    monkeypatch.setattr(
        sources,
        "_SOURCES",
        [_StaticSource("hook", [hook_session]), _StaticSource("scan", [scan_session])],
    )
    monkeypatch.setattr("ring.tmux_scan._tmux_targets", lambda: {})

    result = sources.discover_sessions()

    assert len(result) == 1
    assert result[0].source == "scan"
    assert result[0].status is Status.WORKING
