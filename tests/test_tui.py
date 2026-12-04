import asyncio
import threading
import time
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from textual.widgets import DataTable

import ring.permission as permission
import ring.tui as tui
from ring.config import Config
from ring.registry import Session, Status
from ring.watcher import WithdrawRetry


@pytest.fixture(autouse=True)
def _silence_notifications(monkeypatch: pytest.MonkeyPatch) -> None:
    """TUI 不再自己發系統通知（改由 ring hook 在事件當下發），但 _ring_on_waiting_alerts
    仍會響 in-app 鈴。測試時把 RingApp.bell 擋掉，保持 hermetic、不吵。"""
    monkeypatch.setattr(tui.RingApp, "bell", lambda self: None, raising=False)
    # 撤回通知會真的跑 terminal-notifier -remove；要驗證呼叫的測試自己再 patch。
    monkeypatch.setattr("ring.notify.withdraw_waiting", lambda ids: None)


@pytest.fixture(autouse=True)
def _hermetic_notify_queue(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """把 debounce queue／quiet 狀態檔導去 tmp_path，避免 _reload 的 flush_if_due /
    _quiet_badge 碰到機器上真實的狀態檔。"""
    monkeypatch.setattr("ring.notify_queue._QUEUE_PATH", tmp_path / "notify-queue.json")
    monkeypatch.setattr("ring.notify_queue._QUIET_PATH", tmp_path / "quiet")


@pytest.mark.asyncio
async def test_tui_mounts_and_lists_sessions(monkeypatch: pytest.MonkeyPatch) -> None:
    sessions = [
        Session("a", "/x/maigo", Status.WAITING, 0.0, "→ Edit", "scan"),
        Session("b", "/y/blog", Status.WORKING, 0.0, "hi", "scan"),
    ]
    monkeypatch.setattr(tui, "board", lambda show_all: sessions)
    monkeypatch.setattr(tui, "running_agent_pids", lambda: [1, 2])

    app = tui.RingApp(lang="en")
    async with app.run_test() as pilot:
        table = app.query_one(DataTable)
        assert table.row_count == 2
        await pilot.press("a")  # toggle 含已離場；這批沒有 ended，列數不變
        assert table.row_count == 2


@pytest.mark.asyncio
async def test_vim_keys_move_row_cursor(monkeypatch: pytest.MonkeyPatch) -> None:
    sessions = [
        Session("a", "/x/maigo", Status.WAITING, 0.0, "→ Edit", "scan"),
        Session("b", "/y/blog", Status.WORKING, 0.0, "hi", "scan"),
        Session("c", "/z/ring", Status.IDLE, 0.0, "hi", "scan"),
    ]
    monkeypatch.setattr(tui, "board", lambda show_all: sessions)
    monkeypatch.setattr(tui, "running_agent_pids", lambda: [1, 2, 3])

    app = tui.RingApp(lang="en")
    async with app.run_test() as pilot:
        table = app.query_one(DataTable)
        assert table.cursor_row == 0
        await pilot.press("j")  # 下移
        assert table.cursor_row == 1
        await pilot.press("k")  # 上移
        assert table.cursor_row == 0
        await pilot.press("G")  # 跳到最後一列
        assert table.cursor_row == 2
        await pilot.press("g")  # 跳回第一列
        assert table.cursor_row == 0


@pytest.mark.asyncio
async def test_tui_jump_without_tmux_target_does_not_crash(monkeypatch: pytest.MonkeyPatch) -> None:
    sessions = [Session("a", "/x/maigo", Status.WAITING, 0.0, "→ Edit", "scan")]  # tmux_target=None
    monkeypatch.setattr(tui, "board", lambda show_all: sessions)
    monkeypatch.setattr(tui, "running_agent_pids", lambda: [1])

    app = tui.RingApp(lang="en")
    async with app.run_test() as pilot:
        await pilot.press("enter")  # 沒 tmux 座標 → 只 notify，不該炸
        assert app.query_one(DataTable).row_count == 1


@pytest.mark.asyncio
async def test_quiet_active_suppresses_bell(monkeypatch: pytest.MonkeyPatch) -> None:
    """quiet active 時，新轉 waiting 也不該響 in-app 鈴（quiet 說到做到）。"""
    import ring.notify_queue as notify_queue

    state: dict[str, list[Session]] = {"sessions": [Session("a", "/x/p", Status.WORKING, 0.0, "-", "scan")]}
    monkeypatch.setattr(tui, "board", lambda show_all: state["sessions"])
    monkeypatch.setattr(tui, "running_agent_pids", lambda: [1])

    app = tui.RingApp(lang="en")
    async with app.run_test():
        notify_queue.set_quiet(None)
        bells: list[int] = []
        monkeypatch.setattr(app, "bell", lambda: bells.append(1))
        state["sessions"] = [Session("a", "/x/p", Status.WAITING, 0.0, "-", "scan")]  # WORKING → WAITING
        app._reload()
        await app.workers.wait_for_complete()
        assert bells == []


@pytest.mark.asyncio
async def test_quiet_active_enqueues_codex_promoted_alert_instead_of_dropping(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#1 修復證據：quiet active 時 codex 核可等待（讀取側逾時判定，走 notify_waiting(promoted)
    才會 enqueue）不能被永久漏掉——`notify_waiting(promoted)` 必須先於 quiet 的 early return
    被呼叫，它自己的 quiet gate 才會把這個 session enqueue，quiet 解除後才補得回來。
    這裡刻意不 mock `ring.notify.notify_waiting`，讓它真的走到 notify_queue.enqueue()。"""
    import ring.notify_queue as notify_queue

    state: dict[str, list[Session]] = {
        "sessions": [Session("codex:t1", "/x/p", Status.WORKING, 0.0, "-", "hook", provider="codex")]
    }
    monkeypatch.setattr(tui, "board", lambda show_all: state["sessions"])
    monkeypatch.setattr(tui, "running_agent_pids", lambda: [1])
    monkeypatch.setattr("shutil.which", lambda _name: None)  # 沒有真的通知後端可用，不會噴通知

    app = tui.RingApp(lang="en")
    async with app.run_test():
        notify_queue.set_quiet(None)
        assert notify_queue.peek_count() == 0

        state["sessions"] = [
            Session(
                "codex:t1",
                "/x/p",
                Status.WAITING,
                0.0,
                "-",
                "hook",
                provider="codex",
                waiting_kind="permission",
            )
        ]
        app._reload()
        await app.workers.wait_for_complete()

        assert notify_queue.peek_count() == 1  # 入隊了，不是被丟掉

        # quiet 解除後，之前入隊的 codex 核可等待要能被 flush 補發彙總（而非永久消失）。
        summary_calls: list[int] = []
        monkeypatch.setattr("ring.notify.notify_summary", lambda count, sample: summary_calls.append(count))
        notify_queue.clear_quiet()
        app._reload()
        await app.workers.wait_for_complete()
        assert summary_calls == [1]
        assert notify_queue.peek_count() == 0


@pytest.mark.asyncio
async def test_header_badge_shows_quiet_and_queue_count(monkeypatch: pytest.MonkeyPatch) -> None:
    import ring.notify_queue as notify_queue

    # clear_quiet 之後的下一次 _reload 會懶惰 flush（見 notify_queue.flush_if_due）；
    # 擋掉真正的送出，這個測試只關心 badge 文字，不該真的打通知後端。
    monkeypatch.setattr("ring.notify.notify_summary", lambda count, sample: None)
    sessions = [Session("a", "/x/maigo", Status.WORKING, 0.0, "hi", "scan")]
    monkeypatch.setattr(tui, "board", lambda show_all: sessions)
    monkeypatch.setattr(tui, "running_agent_pids", lambda: [1])

    app = tui.RingApp(lang="en")
    async with app.run_test():
        assert "QUIET" not in app.sub_title
        assert "queue:" not in app.sub_title

        notify_queue.set_quiet(None)
        notify_queue.enqueue([Session("b", "/y/p", Status.WAITING, 0.0, "-", "hook")])
        app._reload()
        await app.workers.wait_for_complete()
        assert "QUIET" in app.sub_title
        assert "queue: 1" in app.sub_title

        notify_queue.clear_quiet()
        app._reload()
        await app.workers.wait_for_complete()
        assert "QUIET" not in app.sub_title


@pytest.mark.asyncio
async def test_new_waiting_rings_bell(monkeypatch: pytest.MonkeyPatch) -> None:
    state: dict[str, list[Session]] = {"sessions": [Session("a", "/x/p", Status.WORKING, 0.0, "-", "scan")]}
    monkeypatch.setattr(tui, "board", lambda show_all: state["sessions"])
    monkeypatch.setattr(tui, "running_agent_pids", lambda: [1])

    # 這條規則依賴「系統通知有沒有出過聲」：無可用系統通知後端時，初次提醒由 TUI 響鈴。
    monkeypatch.setattr("ring.notify.system_notifier_active", lambda: False)

    app = tui.RingApp(lang="en")
    async with app.run_test():
        bells: list[int] = []
        monkeypatch.setattr(app, "bell", lambda: bells.append(1))
        state["sessions"] = [Session("a", "/x/p", Status.WAITING, 0.0, "-", "scan")]  # WORKING → WAITING
        app._reload()
        await app.workers.wait_for_complete()
        assert bells == [1]


# ---------------------------------------------------------------------------
# presence 生命週期
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_tui_writes_presence_on_mount(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """TUI 啟動後 presence 檔存在。"""
    sessions = [Session("a", "/x/maigo", Status.WAITING, 0.0, "→ Edit", "scan")]
    monkeypatch.setattr(tui, "board", lambda show_all: sessions)
    monkeypatch.setattr(tui, "running_agent_pids", lambda: [1])

    pres_path = tmp_path / "tui-presence"

    with patch("ring.tui.write_tui_presence", lambda **kw: pres_path.touch()):
        app = tui.RingApp(lang="en")
        async with app.run_test():
            assert pres_path.exists()

    assert not pres_path.exists()  # 離場後不得保留 presence。


@pytest.mark.asyncio
async def test_tui_clears_presence_on_unmount(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """TUI 離場後 clear_tui_presence 被呼叫。"""
    sessions = [Session("a", "/x/maigo", Status.WAITING, 0.0, "→ Edit", "scan")]
    monkeypatch.setattr(tui, "board", lambda show_all: sessions)
    monkeypatch.setattr(tui, "running_agent_pids", lambda: [1])

    cleared: list[int] = []

    with patch("ring.tui.clear_tui_presence", lambda **kw: cleared.append(1)):
        app = tui.RingApp(lang="en")
        async with app.run_test():
            pass  # on_unmount 呼叫 clear_tui_presence

    assert cleared == [1]


# ---------------------------------------------------------------------------
# _poll_focus_request
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_poll_focus_request_moves_cursor(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """有有效 request + _own_tty 非空 → 游標移到對應 row、記住 _focused_sid，且 focus_jump 被呼叫餵自己的 tty。"""
    from unittest.mock import MagicMock

    from ring.ipc import write_focus_request

    req_path = tmp_path / "focus-request"
    sessions = [
        Session("first-id", "/x/proj1", Status.WAITING, 0.0, "→ Edit", "hook"),
        Session("second-id", "/y/proj2", Status.WORKING, 0.0, "hi", "hook"),
    ]
    monkeypatch.setattr(tui, "board", lambda show_all: sessions)
    monkeypatch.setattr(tui, "running_agent_pids", lambda: [1])

    # 預先寫入 request
    write_focus_request("second-id", request_path=req_path)

    def _read_with_tmp(**kw: object) -> str | None:
        from ring.ipc import read_focus_request as _r

        return _r(request_path=req_path)

    # mock focus_jump（self-activation 複用的 focuser 鏈入口）
    mock_jump = MagicMock(return_value=(True, "mocked-tty"))

    app = tui.RingApp(lang="en")
    # 設定 _own_tty 非空，讓 activate 路徑實際執行
    app._own_tty = "/dev/ttys001"

    with (
        patch("ring.tui.read_focus_request", _read_with_tmp),
        patch("ring.tui.focus_jump", mock_jump),
    ):
        async with app.run_test():
            table = app.query_one(DataTable)
            # _reload 已在 on_mount 呼叫並觸發 _poll_focus_request → cursor 應在 row=1
            assert table.cursor_row == 1
            # request 被消費
            assert not req_path.exists()
            # 通知指向的 session 被記住，供持續標記
            assert app._focused_sid == "second-id"
            # activate 路徑：focus_jump 有被呼叫，且餵的是自己的 tty
            assert mock_jump.called
            assert mock_jump.call_args.args[0].tty == "/dev/ttys001"


@pytest.mark.asyncio
async def test_poll_focus_request_headless_skips_activate(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """_own_tty = ""（headless）→ activate 整段被跳過、不崩、游標仍正確移動。"""
    from unittest.mock import MagicMock

    from ring.ipc import write_focus_request

    req_path = tmp_path / "focus-request"
    sessions = [
        Session("first-id", "/x/proj1", Status.WAITING, 0.0, "→ Edit", "hook"),
        Session("second-id", "/y/proj2", Status.WORKING, 0.0, "hi", "hook"),
    ]
    monkeypatch.setattr(tui, "board", lambda show_all: sessions)
    monkeypatch.setattr(tui, "running_agent_pids", lambda: [1])

    write_focus_request("second-id", request_path=req_path)

    def _read_with_tmp(**kw: object) -> str | None:
        from ring.ipc import read_focus_request as _r

        return _r(request_path=req_path)

    mock_jump = MagicMock()

    app = tui.RingApp(lang="en")
    # headless：_own_tty 為空字串，activate 整段應被跳過
    app._own_tty = ""

    with (
        patch("ring.tui.read_focus_request", _read_with_tmp),
        patch("ring.tui.focus_jump", mock_jump),
    ):
        async with app.run_test():
            table = app.query_one(DataTable)
            # 游標仍正確移到 row=1
            assert table.cursor_row == 1
            # request 被消費
            assert not req_path.exists()
            # activate 路徑被跳過：focus_jump 完全沒被呼叫
            mock_jump.assert_not_called()


@pytest.mark.asyncio
async def test_poll_focus_request_session_not_found_does_not_crash(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """request session_id 不在 sessions → 走不在場分支，不崩。"""
    from ring.ipc import write_focus_request

    req_path = tmp_path / "focus-request"
    sessions = [Session("only-id", "/x/proj", Status.WAITING, 0.0, "→ Edit", "hook")]
    monkeypatch.setattr(tui, "board", lambda show_all: sessions)
    monkeypatch.setattr(tui, "running_agent_pids", lambda: [1])

    write_focus_request("nonexistent-id", request_path=req_path)

    def _read_with_tmp(**kw: object) -> str | None:
        from ring.ipc import read_focus_request as _r

        return _r(request_path=req_path)

    app = tui.RingApp(lang="en")
    with patch("ring.tui.read_focus_request", _read_with_tmp):
        async with app.run_test():
            # 不崩即可
            assert app.query_one(DataTable).row_count == 1


@pytest.mark.asyncio
async def test_label_shown_in_project_cell(monkeypatch: pytest.MonkeyPatch) -> None:
    """有自訂標籤的 session → 專案欄直接顯示標籤（取代 workspace 名）。"""
    sessions = [Session("sess-1", "/x/maigo", Status.WAITING, 0.0, "→ Edit", "hook")]
    monkeypatch.setattr(tui, "board", lambda show_all: sessions)
    monkeypatch.setattr(tui, "running_agent_pids", lambda: [1])
    monkeypatch.setattr(tui, "load_labels", lambda **kw: {"sess-1": "重構登入"})

    app = tui.RingApp(lang="en")
    async with app.run_test():
        table = app.query_one(DataTable)
        cells = [str(c) for c in table.get_row_at(0)]
        project_cell = cells[1]  # 單一 provider → 無工具欄，專案欄在 index 1
        assert project_cell == "重構登入"  # 取了名就取代 workspace 名


@pytest.mark.asyncio
async def test_tui_hides_tool_column_when_uniform(monkeypatch: pytest.MonkeyPatch) -> None:
    """全同一個 provider → 啟動時不加工具欄（6 欄）；混用 → 加（7 欄）。"""
    uniform = [
        Session("a", "/x/maigo", Status.WAITING, 0.0, "-", "hook", provider="claude-code"),
        Session("b", "/y/ring", Status.WORKING, 0.0, "-", "hook", provider="claude-code"),
    ]
    monkeypatch.setattr(tui, "board", lambda show_all: uniform)
    monkeypatch.setattr(tui, "running_agent_pids", lambda: [1])
    app = tui.RingApp(lang="en")
    async with app.run_test():
        assert len(app.query_one(DataTable).columns) == 6  # 無工具欄

    mixed = [
        Session("a", "/x/maigo", Status.WAITING, 0.0, "-", "hook", provider="claude-code"),
        Session("b", "/y/ring", Status.WORKING, 0.0, "-", "codex", provider="codex"),
    ]
    monkeypatch.setattr(tui, "board", lambda show_all: mixed)
    app2 = tui.RingApp(lang="en")
    async with app2.run_test():
        assert len(app2.query_one(DataTable).columns) == 7  # 有工具欄


@pytest.mark.asyncio
async def test_tool_column_disappears_after_reload_to_uniform(monkeypatch: pytest.MonkeyPatch) -> None:
    """刷新後 provider 從混用（7 欄）變單一（6 欄），工具欄動態消失。"""
    state: dict[str, list[Session]] = {
        "sessions": [
            Session("a", "/x/maigo", Status.WAITING, 0.0, "-", "hook", provider="claude-code"),
            Session("b", "/y/ring", Status.WORKING, 0.0, "-", "codex", provider="codex"),
        ]
    }
    monkeypatch.setattr(tui, "board", lambda show_all: state["sessions"])
    monkeypatch.setattr(tui, "running_agent_pids", lambda: [1])

    app = tui.RingApp(lang="en")
    async with app.run_test():
        table = app.query_one(DataTable)
        assert len(table.columns) == 7  # 混用 → 工具欄存在

        # 模擬刷新後全改成同一個 provider
        state["sessions"] = [
            Session("a", "/x/maigo", Status.WAITING, 0.0, "-", "hook", provider="claude-code"),
            Session("b", "/y/ring", Status.WORKING, 0.0, "-", "hook", provider="claude-code"),
        ]
        app._reload()
        await app.workers.wait_for_complete()
        assert len(table.columns) == 6  # 工具欄消失


@pytest.mark.asyncio
async def test_tool_column_appears_after_reload_to_mixed(monkeypatch: pytest.MonkeyPatch) -> None:
    """刷新後 provider 從單一（6 欄）變混用（7 欄），工具欄動態出現。"""
    state: dict[str, list[Session]] = {
        "sessions": [
            Session("a", "/x/maigo", Status.WAITING, 0.0, "-", "hook", provider="claude-code"),
            Session("b", "/y/ring", Status.WORKING, 0.0, "-", "hook", provider="claude-code"),
        ]
    }
    monkeypatch.setattr(tui, "board", lambda show_all: state["sessions"])
    monkeypatch.setattr(tui, "running_agent_pids", lambda: [1])

    app = tui.RingApp(lang="en")
    async with app.run_test():
        table = app.query_one(DataTable)
        assert len(table.columns) == 6  # 全同一種 → 無工具欄

        # 模擬刷新後混入第二種 provider
        state["sessions"] = [
            Session("a", "/x/maigo", Status.WAITING, 0.0, "-", "hook", provider="claude-code"),
            Session("b", "/y/ring", Status.WORKING, 0.0, "-", "codex", provider="codex"),
        ]
        app._reload()
        await app.workers.wait_for_complete()
        assert len(table.columns) == 7  # 工具欄出現


@pytest.mark.asyncio
async def test_cursor_preserved_across_column_switch(monkeypatch: pytest.MonkeyPatch) -> None:
    """欄位切換（混用→單一）時，游標停在原本選的列，不被 clear(columns=True) reset 成 0。"""
    state: dict[str, list[Session]] = {
        "sessions": [
            Session("a", "/x/maigo", Status.WAITING, 0.0, "-", "hook", provider="claude-code"),
            Session("b", "/y/ring", Status.WORKING, 0.0, "-", "codex", provider="codex"),
            Session("c", "/z/app", Status.IDLE, 0.0, "-", "codex", provider="codex"),
        ]
    }
    monkeypatch.setattr(tui, "board", lambda show_all: state["sessions"])
    monkeypatch.setattr(tui, "running_agent_pids", lambda: [1])

    app = tui.RingApp(lang="en")
    async with app.run_test():
        table = app.query_one(DataTable)
        table.move_cursor(row=2)  # 使用者選到第 3 列

        # 刷新後全改成同一個 provider → 觸發欄位切換（7→6 欄）
        state["sessions"] = [
            Session("a", "/x/maigo", Status.WAITING, 0.0, "-", "hook", provider="claude-code"),
            Session("b", "/y/ring", Status.WORKING, 0.0, "-", "hook", provider="claude-code"),
            Session("c", "/z/app", Status.IDLE, 0.0, "-", "hook", provider="claude-code"),
        ]
        app._reload()
        await app.workers.wait_for_complete()
        assert table.cursor_row == 2  # 游標還在第 3 列，沒被 reset


@pytest.mark.asyncio
async def test_name_session_saves_label(monkeypatch: pytest.MonkeyPatch) -> None:
    """按 n → 輸入 → Enter，會以 (session_id, 輸入值) 呼叫 set_label。"""
    sessions = [Session("sess-1", "/x/maigo", Status.WAITING, 0.0, "→ Edit", "hook")]
    monkeypatch.setattr(tui, "board", lambda show_all: sessions)
    monkeypatch.setattr(tui, "running_agent_pids", lambda: [1])
    monkeypatch.setattr(tui, "load_labels", lambda **kw: {})
    monkeypatch.setattr(tui, "get_label", lambda sid, **kw: "")

    saved: list[tuple[str, str]] = []
    monkeypatch.setattr(tui, "set_label", lambda sid, label, **kw: saved.append((sid, label)))

    app = tui.RingApp(lang="en")
    async with app.run_test() as pilot:
        await pilot.press("n")  # 開命名浮層
        await pilot.pause()
        for ch in "task1":
            await pilot.press(ch)
        await pilot.press("enter")
        await pilot.pause()

    assert saved == [("sess-1", "task1")]


@pytest.mark.asyncio
async def test_name_session_escape_does_not_save(monkeypatch: pytest.MonkeyPatch) -> None:
    """按 n → Esc 取消，不呼叫 set_label。"""
    sessions = [Session("sess-1", "/x/maigo", Status.WAITING, 0.0, "→ Edit", "hook")]
    monkeypatch.setattr(tui, "board", lambda show_all: sessions)
    monkeypatch.setattr(tui, "running_agent_pids", lambda: [1])
    monkeypatch.setattr(tui, "load_labels", lambda **kw: {})
    monkeypatch.setattr(tui, "get_label", lambda sid, **kw: "")

    saved: list[tuple[str, str]] = []
    monkeypatch.setattr(tui, "set_label", lambda sid, label, **kw: saved.append((sid, label)))

    app = tui.RingApp(lang="en")
    async with app.run_test() as pilot:
        await pilot.press("n")
        await pilot.pause()
        await pilot.press("escape")
        await pilot.pause()

    assert saved == []


@pytest.mark.asyncio
async def test_delete_session_requires_dd_and_clears_label(monkeypatch: pytest.MonkeyPatch) -> None:
    """按 d 只 arm；第二次 d 才刪 RiNG registry，並清掉該 session label。"""
    state: dict[str, list[Session]] = {"sessions": [Session("sess-1", "/x/maigo", Status.ENDED, 0.0, "—", "hook")]}
    monkeypatch.setattr(tui, "board", lambda show_all: state["sessions"])
    monkeypatch.setattr(tui, "running_agent_pids", lambda: [])
    monkeypatch.setattr(tui, "load_labels", lambda **kw: {"sess-1": "舊 session"})
    monkeypatch.setattr(tui, "get_label", lambda sid, **kw: "舊 session")

    deleted: list[str] = []
    hidden: list[str] = []
    labels: list[tuple[str, str]] = []

    def _delete(sid: str) -> bool:
        deleted.append(sid)
        state["sessions"] = []
        return True

    monkeypatch.setattr(tui, "delete_session_state", _delete)
    monkeypatch.setattr(tui, "hide_session", lambda sid: hidden.append(sid))
    monkeypatch.setattr(tui, "set_label", lambda sid, label, **kw: labels.append((sid, label)))

    app = tui.RingApp(lang="en", show_all=True)
    async with app.run_test() as pilot:
        table = app.query_one(DataTable)
        assert table.row_count == 1

        await pilot.press("d")
        assert deleted == []
        assert hidden == []
        assert table.row_count == 1

        await pilot.press("d")
        assert deleted == ["sess-1"]
        assert hidden == ["sess-1"]
        assert labels == [("sess-1", "")]
        assert table.row_count == 0


@pytest.mark.asyncio
async def test_delete_session_hides_non_registry_source(monkeypatch: pytest.MonkeyPatch) -> None:
    """scan/Codex 原始來源沒有 RiNG registry 可刪時，仍寫 tombstone 讓列消失。"""
    from textual.widgets import Static

    hidden: set[str] = set()
    sessions = [Session("scan-1", "/x/maigo", Status.IDLE, 0.0, "—", "scan")]
    monkeypatch.setattr(tui, "board", lambda show_all: [s for s in sessions if s.session_id not in hidden])
    monkeypatch.setattr(tui, "running_agent_pids", lambda: [])
    monkeypatch.setattr(tui, "delete_session_state", lambda sid: False)
    monkeypatch.setattr(tui, "hide_session", lambda sid: hidden.add(sid))

    cleared: list[tuple[str, str]] = []
    monkeypatch.setattr(tui, "set_label", lambda sid, label, **kw: cleared.append((sid, label)))

    app = tui.RingApp(lang="en")
    async with app.run_test() as pilot:
        await pilot.press("d")
        await pilot.press("d")

        assert app.query_one(DataTable).row_count == 0
        assert cleared == [("scan-1", "")]
        assert "Hidden" in str(app.query_one("#status", Static).render())


@pytest.mark.asyncio
async def test_delete_session_refuses_synthetic_proc(monkeypatch: pytest.MonkeyPatch) -> None:
    from textual.widgets import Static

    sessions = [Session("synthetic:/x/live", "/x/live", Status.IDLE, 0.0, "—", "proc")]
    monkeypatch.setattr(tui, "board", lambda show_all: sessions)
    monkeypatch.setattr(tui, "running_agent_pids", lambda: [])

    hidden: list[str] = []
    deleted: list[str] = []
    labels: list[tuple[str, str]] = []

    def fake_delete(sid: str) -> bool:
        deleted.append(sid)
        return False

    monkeypatch.setattr(tui, "hide_session", lambda sid: hidden.append(sid))
    monkeypatch.setattr(tui, "delete_session_state", fake_delete)
    monkeypatch.setattr(tui, "set_label", lambda sid, label, **kw: labels.append((sid, label)))

    app = tui.RingApp(lang="en")
    async with app.run_test() as pilot:
        await pilot.press("d")
        await pilot.press("d")

        assert hidden == []
        assert deleted == []
        assert labels == []
        assert app.query_one(DataTable).row_count == 1
        assert "process" in str(app.query_one("#status", Static).render())


@pytest.mark.asyncio
async def test_focused_highlight_clears_when_no_longer_waiting(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """通知指向的 session 回應後（離開 WAITING）→ 持續標記自動解除。"""
    from ring.ipc import write_focus_request

    req_path = tmp_path / "focus-request"
    state: dict[str, list[Session]] = {"sessions": [Session("sid-1", "/x/proj", Status.WAITING, 0.0, "→ Edit", "hook")]}
    monkeypatch.setattr(tui, "board", lambda show_all: state["sessions"])
    monkeypatch.setattr(tui, "running_agent_pids", lambda: [1])

    write_focus_request("sid-1", request_path=req_path)

    def _read_once(**kw: object) -> str | None:
        from ring.ipc import read_focus_request as _r

        return _r(request_path=req_path)

    app = tui.RingApp(lang="en")
    app._own_tty = ""  # 跳過 activate
    with patch("ring.tui.read_focus_request", _read_once):
        async with app.run_test():
            assert app._focused_sid == "sid-1"  # 通知指向已記住
            # session 回應 → 不再 WAITING
            state["sessions"] = [Session("sid-1", "/x/proj", Status.WORKING, 0.0, "hi", "hook")]
            app._reload()
            await app.workers.wait_for_complete()
            assert app._focused_sid is None  # 標記自動解除


@pytest.mark.asyncio
async def test_detail_row_shows_waiting_detail(monkeypatch: pytest.MonkeyPatch) -> None:
    """選中 🔴 等你且有 waiting_detail 的列 → detail 列顯示它在等什麼。"""
    from textual.widgets import Static

    sessions = [
        Session(
            "w",
            "/x/maigo",
            Status.WAITING,
            0.0,
            "→ 等你",
            "hook",
            waiting_kind="permission",
            waiting_detail="Bash: rm -rf node_modules",
        ),
        Session("b", "/y/blog", Status.WORKING, 0.0, "→ Edit", "hook"),
    ]
    monkeypatch.setattr(tui, "board", lambda show_all: sessions)
    monkeypatch.setattr(tui, "running_agent_pids", lambda: [1])

    app = tui.RingApp(lang="en")
    async with app.run_test() as pilot:
        detail = app.query_one("#detail", Static)
        # WAITING 排最上面，游標預設在第 0 列 → 顯示 detail
        assert "🔐" in str(detail.render())
        assert "rm -rf node_modules" in str(detail.render())
        # 移到沒有 detail 的列 → 清空
        app.query_one(DataTable).move_cursor(row=1)
        await pilot.pause()
        assert str(detail.render()) == ""


@pytest.mark.asyncio
async def test_detail_row_shows_hook_stale_warning(monkeypatch: pytest.MonkeyPatch) -> None:
    from textual.widgets import Static

    session = Session("stale", "/x/proj", Status.WORKING, 0.0, "→ Edit", "hook", hook_stale=True)
    monkeypatch.setattr(tui, "board", lambda show_all: [session])
    monkeypatch.setattr(tui, "running_agent_pids", lambda: [1])

    app = tui.RingApp(lang="en")
    async with app.run_test():
        detail = str(app.query_one("#detail", Static).render())
        assert "heartbeat" in detail
        assert "hook" in detail


@pytest.mark.asyncio
async def test_jump_oldest_waiting_hotkey(monkeypatch: pytest.MonkeyPatch) -> None:
    sessions = [
        Session("newer", "/x/new", Status.WAITING, 200.0, "→ newer", "hook"),
        Session("older", "/x/old", Status.WAITING, 100.0, "→ older", "hook"),
        Session("idle", "/x/idle", Status.IDLE, 50.0, "—", "hook"),
    ]
    jumped: list[str] = []

    def fake_focus_jump(s: Session) -> tuple[bool, str]:
        jumped.append(s.session_id)
        return True, "jumped"

    monkeypatch.setattr(tui, "board", lambda show_all: sessions)
    monkeypatch.setattr(tui, "running_agent_pids", lambda: [1])
    monkeypatch.setattr(tui, "focus_jump", fake_focus_jump)

    app = tui.RingApp(lang="en")
    async with app.run_test() as pilot:
        await pilot.press("w")
        assert jumped == ["older"]
        assert app.query_one(DataTable).cursor_row == 1


@pytest.mark.asyncio
async def test_jump_oldest_waiting_hotkey_without_waiting(monkeypatch: pytest.MonkeyPatch) -> None:
    from textual.widgets import Static

    sessions = [Session("idle", "/x/idle", Status.IDLE, 50.0, "—", "hook")]
    monkeypatch.setattr(tui, "board", lambda show_all: sessions)
    monkeypatch.setattr(tui, "running_agent_pids", lambda: [1])

    app = tui.RingApp(lang="en")
    async with app.run_test() as pilot:
        await pilot.press("w")
        assert "session" in str(app.query_one("#status", Static).render()).lower()


# ---------------------------------------------------------------------------
# 就地回覆權限（p）
# ---------------------------------------------------------------------------

_PERM_FIXTURES = Path(__file__).parent / "fixtures" / "permission"


def _perm_screen(name: str) -> str:
    return (_PERM_FIXTURES / name).read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_permission_reply_without_tmux_target(monkeypatch: pytest.MonkeyPatch) -> None:
    """無終端座標時顯示提示。"""
    sessions = [Session("a", "/x/maigo", Status.WAITING, 0.0, "→ Bash", "hook")]  # tmux_target=None
    monkeypatch.setattr(tui, "board", lambda show_all: sessions)
    monkeypatch.setattr(tui, "running_agent_pids", lambda: [1])
    captured: list[str] = []
    monkeypatch.setattr(permission, "capture_pane", lambda target: captured.append(target))

    app = tui.RingApp(lang="en")
    async with app.run_test() as pilot:
        await pilot.press("p")
        from textual.widgets import Static

        assert "cannot find a terminal pane" in str(app.query_one("#status", Static).render())
        assert captured == []  # 連 capture 都不該發生


@pytest.mark.asyncio
async def test_permission_reply_no_dialog_on_screen(monkeypatch: pytest.MonkeyPatch) -> None:
    """有座標但畫面上沒有權限對話框 → toast、不開浮層、不送鍵。"""
    sessions = [Session("a", "/x/maigo", Status.WAITING, 0.0, "→ Bash", "hook", tmux_target="main:1.0")]
    monkeypatch.setattr(tui, "board", lambda show_all: sessions)
    monkeypatch.setattr(tui, "running_agent_pids", lambda: [1])
    monkeypatch.setattr(permission, "capture_pane", lambda target: _perm_screen("no-dialog-after-reply.txt"))
    sent: list[tuple[str, str]] = []
    monkeypatch.setattr(permission, "send_key", lambda target, key: sent.append((target, key)))

    app = tui.RingApp(lang="en")
    async with app.run_test() as pilot:
        await pilot.press("p")
        assert not isinstance(app.screen, tui._PermissionModal)
        assert sent == []


@pytest.mark.asyncio
async def test_permission_reply_modal_lists_options_and_esc_cancels(monkeypatch: pytest.MonkeyPatch) -> None:
    sessions = [Session("a", "/x/maigo", Status.WAITING, 0.0, "→ Bash", "hook", tmux_target="main:1.0")]
    monkeypatch.setattr(tui, "board", lambda show_all: sessions)
    monkeypatch.setattr(tui, "running_agent_pids", lambda: [1])
    monkeypatch.setattr(permission, "capture_pane", lambda target: _perm_screen("dialog-bash.txt"))
    replied: list[int] = []

    def fake_reply(target: str, dialog: permission.PermissionDialog, number: int) -> permission.ReplyOutcome:
        replied.append(number)
        return permission.ReplyOutcome.OK

    monkeypatch.setattr(permission, "send_permission_reply", fake_reply)

    app = tui.RingApp(lang="en")
    async with app.run_test() as pilot:
        await pilot.press("p")
        assert isinstance(app.screen, tui._PermissionModal)
        from textual.widgets import OptionList

        option_list = app.screen.query_one(OptionList)
        assert option_list.option_count == 3
        assert "1. Yes" in str(option_list.get_option_at_index(0).prompt)
        await pilot.press("escape")  # 取消 → 不送
        assert not isinstance(app.screen, tui._PermissionModal)
        assert replied == []


def _eleven_option_screen() -> str:
    """程式內組一個 11 選項的權限對話框畫面，跟 test_permission.py 的同型 fixture 同形。"""
    lines = [
        "",
        " Do you want to proceed?",
        " ❯ 1. Yes",
        *(f"   {n}. Option {n}" for n in range(2, 12)),
        "",
        " Esc to cancel · Tab to amend · ctrl+e to explain",
    ]
    return "\n".join(lines) + "\n"


@pytest.mark.asyncio
async def test_two_digit_option_not_auto_pressed(monkeypatch: pytest.MonkeyPatch) -> None:
    """編號 ≥10 的選項：send_permission_reply 不被呼叫，status 顯示新的兩位數警告訊息，浮層關閉。"""
    sessions = [Session("a", "/x/maigo", Status.WAITING, 0.0, "→ Bash", "hook", tmux_target="main:1.0")]
    monkeypatch.setattr(tui, "board", lambda show_all: sessions)
    monkeypatch.setattr(tui, "running_agent_pids", lambda: [1])
    monkeypatch.setattr(permission, "capture_pane", lambda target: _eleven_option_screen())
    replied: list[int] = []

    def fake_reply(target: str, dialog: permission.PermissionDialog, number: int) -> permission.ReplyOutcome:
        replied.append(number)
        return permission.ReplyOutcome.OK

    monkeypatch.setattr(permission, "send_permission_reply", fake_reply)

    app = tui.RingApp(lang="en")
    async with app.run_test() as pilot:
        await pilot.press("p")
        assert isinstance(app.screen, tui._PermissionModal)
        await pilot.press("G")  # 跳到最後一個選項（編號 11）
        await pilot.press("enter")
        assert replied == []  # 沒有代按
        from textual.widgets import Static

        status = str(app.query_one("#status", Static).render())
        assert "two-digit" in status
        assert not isinstance(app.screen, tui._PermissionModal)


@pytest.mark.asyncio
async def test_two_digit_cap_trips_exactly_at_ten(monkeypatch: pytest.MonkeyPatch) -> None:
    """cap 分界點本身：`_submit` 的判準是 `number >= 10`——如果被誤寫成 `> 10`，
    編號正好 10 的選項會漏過防護、真的送出按鍵。這條專門守編號 10（不是 11）。"""
    sessions = [Session("a", "/x/maigo", Status.WAITING, 0.0, "→ Bash", "hook", tmux_target="main:1.0")]
    monkeypatch.setattr(tui, "board", lambda show_all: sessions)
    monkeypatch.setattr(tui, "running_agent_pids", lambda: [1])
    monkeypatch.setattr(permission, "capture_pane", lambda target: _eleven_option_screen())
    replied: list[int] = []

    def fake_reply(target: str, dialog: permission.PermissionDialog, number: int) -> permission.ReplyOutcome:
        replied.append(number)
        return permission.ReplyOutcome.OK

    monkeypatch.setattr(permission, "send_permission_reply", fake_reply)

    app = tui.RingApp(lang="en")
    async with app.run_test() as pilot:
        await pilot.press("p")
        await pilot.press(*(["j"] * 9))  # highlighted 0（選項 1）→ 9（選項 10）
        await pilot.press("enter")
        assert replied == []  # 沒有代按


@pytest.mark.asyncio
async def test_option_nine_just_below_cap_is_sent_normally(monkeypatch: pytest.MonkeyPatch) -> None:
    """cap 分界點的鄰居：編號 9（一位數）必須正常送出——跟上一條成對，證明 `>= 10` 真的是
    在 10 這個點翻轉，不是被『按到很後面的選項』這種巧合蓋過去。"""
    sessions = [Session("a", "/x/maigo", Status.WAITING, 0.0, "→ Bash", "hook", tmux_target="main:1.0")]
    monkeypatch.setattr(tui, "board", lambda show_all: sessions)
    monkeypatch.setattr(tui, "running_agent_pids", lambda: [1])
    monkeypatch.setattr(permission, "capture_pane", lambda target: _eleven_option_screen())
    replied: list[int] = []

    def fake_reply(target: str, dialog: permission.PermissionDialog, number: int) -> permission.ReplyOutcome:
        replied.append(number)
        return permission.ReplyOutcome.OK

    monkeypatch.setattr(permission, "send_permission_reply", fake_reply)

    app = tui.RingApp(lang="en")
    async with app.run_test() as pilot:
        await pilot.press("p")
        await pilot.press(*(["j"] * 8))  # highlighted 0（選項 1）→ 8（選項 9）
        await pilot.press("enter")
        await pilot.pause()
        assert replied == [9]  # 一位數編號照常送出


@pytest.mark.asyncio
async def test_permission_modal_vim_keys_move_option_cursor(monkeypatch: pytest.MonkeyPatch) -> None:
    """浮層的 OptionList 支援 vim 風 j/k/g/G 導覽，跟主表格同一組鍵。"""
    sessions = [Session("a", "/x/maigo", Status.WAITING, 0.0, "→ Bash", "hook", tmux_target="main:1.0")]
    monkeypatch.setattr(tui, "board", lambda show_all: sessions)
    monkeypatch.setattr(tui, "running_agent_pids", lambda: [1])
    monkeypatch.setattr(permission, "capture_pane", lambda target: _perm_screen("dialog-bash.txt"))

    app = tui.RingApp(lang="en")
    async with app.run_test() as pilot:
        await pilot.press("p")
        from textual.widgets import OptionList

        option_list = app.screen.query_one(OptionList)
        assert option_list.highlighted == 0  # 實測初始值：mount 時聚焦第一個選項
        await pilot.press("j")  # 下移
        assert option_list.highlighted == 1
        await pilot.press("k")  # 上移
        assert option_list.highlighted == 0
        await pilot.press("G")  # 跳到最後一個選項
        assert option_list.highlighted == 2
        await pilot.press("g")  # 跳回第一個選項
        assert option_list.highlighted == 0


@pytest.mark.asyncio
async def test_permission_modal_vim_j_then_enter_sends_moved_to_option(monkeypatch: pytest.MonkeyPatch) -> None:
    """按 j 移動游標後再按 Enter，送出的是移動後那個選項，不是初始選項。"""
    sessions = [Session("a", "/x/maigo", Status.WAITING, 0.0, "→ Bash", "hook", tmux_target="main:1.0")]
    monkeypatch.setattr(tui, "board", lambda show_all: sessions)
    monkeypatch.setattr(tui, "running_agent_pids", lambda: [1])
    monkeypatch.setattr(permission, "capture_pane", lambda target: _perm_screen("dialog-bash.txt"))
    replied: list[int] = []

    def fake_reply(target: str, dialog: permission.PermissionDialog, number: int) -> permission.ReplyOutcome:
        replied.append(number)
        return permission.ReplyOutcome.OK

    monkeypatch.setattr(permission, "send_permission_reply", fake_reply)

    app = tui.RingApp(lang="en")
    async with app.run_test() as pilot:
        await pilot.press("p")
        await pilot.press("j")  # 移到選項 2
        await pilot.press("enter")
        await pilot.pause()
        assert replied == [2]


@pytest.mark.asyncio
async def test_agent_kind_badge_shown_in_status_cell(monkeypatch: pytest.MonkeyPatch) -> None:
    """kind="agent" 的 session 在 status cell 尾綴加 ⚙ badge。"""
    sessions = [Session("agent-1", "/x/proj", Status.WORKING, 0.0, "→ Edit", "hook", kind="agent")]
    monkeypatch.setattr(tui, "board", lambda show_all: sessions)
    monkeypatch.setattr(tui, "running_agent_pids", lambda: [1])

    app = tui.RingApp(lang="en")
    async with app.run_test():
        table = app.query_one(DataTable)
        cells = [str(c) for c in table.get_row_at(0)]
        assert "⚙" in cells[0]


@pytest.mark.asyncio
async def test_agent_kind_detail_shows_resume_hint(monkeypatch: pytest.MonkeyPatch) -> None:
    """選中背景 agent 列（無 waiting_detail）→ detail 顯示接回提示，含 session-id。"""
    from textual.widgets import Static

    sessions = [Session("agent-1", "/x/proj", Status.WORKING, 0.0, "→ Edit", "hook", kind="agent")]
    monkeypatch.setattr(tui, "board", lambda show_all: sessions)
    monkeypatch.setattr(tui, "running_agent_pids", lambda: [1])

    app = tui.RingApp(lang="en")
    async with app.run_test():
        detail = str(app.query_one("#detail", Static).render())
        assert "agent-1" in detail
        assert "claude --resume" in detail


@pytest.mark.asyncio
async def test_agent_jump_shows_resume_hint_without_focus_jump(monkeypatch: pytest.MonkeyPatch) -> None:
    """背景 agent（無 tmux/tty）按 Enter → 顯示接回提示、不呼叫 focus_jump（沒有畫面可跳）。"""
    from textual.widgets import Static

    sessions = [Session("agent-1", "/x/proj", Status.WORKING, 0.0, "→ Edit", "hook", kind="agent")]
    monkeypatch.setattr(tui, "board", lambda show_all: sessions)
    monkeypatch.setattr(tui, "running_agent_pids", lambda: [1])

    jumped: list[str] = []

    def fake_focus_jump(s: Session) -> tuple[bool, str]:
        jumped.append(s.session_id)
        return True, "jumped"

    monkeypatch.setattr(tui, "focus_jump", fake_focus_jump)

    app = tui.RingApp(lang="en")
    async with app.run_test() as pilot:
        await pilot.press("enter")
        assert jumped == [], "背景 agent 沒有終端可跳，不該呼叫 focus_jump"
        status = str(app.query_one("#status", Static).render())
        assert "agent-1" in status
        assert "claude --resume" in status


@pytest.mark.asyncio
async def test_foreground_jump_unaffected_by_agent_handling(monkeypatch: pytest.MonkeyPatch) -> None:
    """kind="foreground"（預設）的 session 按 Enter → 行為不變，正常呼叫 focus_jump。"""
    sessions = [Session("fg-1", "/x/proj", Status.WORKING, 0.0, "→ Edit", "hook", tmux_target="main:1.0")]
    monkeypatch.setattr(tui, "board", lambda show_all: sessions)
    monkeypatch.setattr(tui, "running_agent_pids", lambda: [1])

    jumped: list[str] = []

    def fake_focus_jump(s: Session) -> tuple[bool, str]:
        jumped.append(s.session_id)
        return True, "jumped"

    monkeypatch.setattr(tui, "focus_jump", fake_focus_jump)

    app = tui.RingApp(lang="en")
    async with app.run_test() as pilot:
        await pilot.press("enter")
        assert jumped == ["fg-1"]


@pytest.mark.asyncio
async def test_agent_permission_reply_shows_resume_hint_without_sending_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """背景 agent（無 tmux/tty）按 p → toast 接回提示，不送鍵、連 capture 都不該發生。"""
    from textual.widgets import Static

    sessions = [Session("agent-1", "/x/proj", Status.WAITING, 0.0, "→ Bash", "hook", kind="agent")]
    monkeypatch.setattr(tui, "board", lambda show_all: sessions)
    monkeypatch.setattr(tui, "running_agent_pids", lambda: [1])
    captured: list[str] = []
    monkeypatch.setattr(permission, "capture_pane", lambda target: captured.append(target))

    app = tui.RingApp(lang="en")
    async with app.run_test() as pilot:
        await pilot.press("p")
        status = str(app.query_one("#status", Static).render())
        assert "agent-1" in status
        assert "claude --resume" in status
        assert captured == []


@pytest.mark.asyncio
async def test_permission_reply_digit_key_sends_reply(monkeypatch: pytest.MonkeyPatch) -> None:
    """浮層裡按數字鍵 → 以該編號呼叫 send_permission_reply（用 pane id 優先於 window 座標）。"""
    sessions = [
        Session("a", "/x/maigo", Status.WAITING, 0.0, "→ Bash", "hook", tmux_target="main:1.0", tmux_pane="%12")
    ]
    monkeypatch.setattr(tui, "board", lambda show_all: sessions)
    monkeypatch.setattr(tui, "running_agent_pids", lambda: [1])
    monkeypatch.setattr(permission, "capture_pane", lambda target: _perm_screen("dialog-bash.txt"))
    calls: list[tuple[permission.PermissionBackend, int]] = []

    def fake_reply(
        backend: permission.PermissionBackend, dialog: permission.PermissionDialog, number: int
    ) -> permission.ReplyOutcome:
        calls.append((backend, number))
        return permission.ReplyOutcome.OK

    monkeypatch.setattr(permission, "send_permission_reply", fake_reply)

    app = tui.RingApp(lang="en")
    async with app.run_test() as pilot:
        await pilot.press("p")
        assert isinstance(app.screen, tui._PermissionModal)
        await pilot.press("2")
        await app.workers.wait_for_complete()
        assert len(calls) == 1
        backend, number = calls[0]
        assert isinstance(backend, permission.TmuxBackend)
        assert backend.target == "%12"  # pane id 優先於 window 座標
        assert number == 2
        assert not isinstance(app.screen, tui._PermissionModal)


@pytest.mark.asyncio
async def test_permission_reply_ack_suppresses_stale_waiting_until_new_hook(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """p 已確認回覆後，同 revision 的 registry 不再卡 WAITING；較新的 hook 仍會重新生效。"""
    revision = {"value": 100.0}

    def fresh_board(show_all: bool) -> list[Session]:
        return [
            Session(
                "a",
                "/x/maigo",
                Status.WAITING,
                revision["value"],
                "→ Bash",
                "hook",
                tmux_target="main:1.0",
                waiting_kind="permission",
                waiting_detail="Bash: make deploy",
            )
        ]

    monkeypatch.setattr(tui, "board", fresh_board)
    monkeypatch.setattr(tui, "running_agent_pids", lambda: [1])
    monkeypatch.setattr(permission, "capture_pane", lambda target: _perm_screen("dialog-bash.txt"))
    monkeypatch.setattr(
        permission,
        "send_permission_reply",
        lambda backend, dialog, number: permission.ReplyOutcome.OK,
    )

    app = tui.RingApp(lang="en")
    async with app.run_test() as pilot:
        await pilot.press("p")
        await pilot.press("2")
        await app.workers.wait_for_complete()

        assert app._sessions[0].status is Status.WORKING
        assert app._sessions[0].waiting_kind == ""
        assert app._sessions[0].waiting_detail == ""
        assert "working" in str(app.query_one(DataTable).get_row_at(0)[0])

        revision["value"] = 101.0
        app._reload()
        await app.workers.wait_for_complete()
        assert app._sessions[0].status.value == "waiting"
        assert "a" not in app._permission_acks


@pytest.mark.asyncio
async def test_permission_reply_does_not_ack_other_waiters(monkeypatch: pytest.MonkeyPatch) -> None:
    from ring.waiting import WaitingRequest

    def fresh_board(show_all: bool) -> list[Session]:
        return [
            Session(
                "a",
                "/app",
                Status.WAITING,
                100.0,
                "Bash",
                "hook",
                tmux_target="main:1.0",
                waiting_kind="permission",
                waiting_detail="first command",
                waiting_requests=(WaitingRequest("agent:a"), WaitingRequest("agent:b")),
            )
        ]

    monkeypatch.setattr(tui, "board", fresh_board)
    monkeypatch.setattr(tui, "running_agent_pids", lambda: [])
    monkeypatch.setattr(permission, "capture_pane", lambda target: _perm_screen("dialog-bash.txt"))
    monkeypatch.setattr(permission, "send_permission_reply", lambda *args: permission.ReplyOutcome.OK)
    app = tui.RingApp(lang="en")
    async with app.run_test() as pilot:
        await pilot.press("p")
        await pilot.press("2")
        await app.workers.wait_for_complete()
        assert app._sessions[0].status is Status.WAITING
        assert "a" not in app._permission_acks
        # Even an older single-wait acknowledgment cannot suppress a multi-wait snapshot.
        app._permission_acks["a"] = 100.0
        app._reload()
        await app.workers.wait_for_complete()
        assert app._sessions[0].status is Status.WAITING
        assert "a" not in app._permission_acks


@pytest.mark.asyncio
async def test_permission_reply_does_not_block_tui(monkeypatch: pytest.MonkeyPatch) -> None:
    """send/capture 還在等終端反應時，選項鍵應立刻返回，Textual 事件迴圈不能卡住。"""
    sessions = [Session("a", "/x/maigo", Status.WAITING, 0.0, "→ Bash", "hook", tmux_target="main:1.0")]
    monkeypatch.setattr(tui, "board", lambda show_all: sessions)
    monkeypatch.setattr(tui, "running_agent_pids", lambda: [1])
    monkeypatch.setattr(permission, "capture_pane", lambda target: _perm_screen("dialog-bash.txt"))
    started = threading.Event()
    release = threading.Event()

    def slow_reply(
        backend: permission.PermissionBackend, dialog: permission.PermissionDialog, number: int
    ) -> permission.ReplyOutcome:
        started.set()
        release.wait(timeout=2)
        return permission.ReplyOutcome.OK

    monkeypatch.setattr(permission, "send_permission_reply", slow_reply)

    app = tui.RingApp(lang="en")
    async with app.run_test() as pilot:
        await pilot.press("p")
        before = time.monotonic()
        await pilot.press("2")
        elapsed = time.monotonic() - before

        assert elapsed < 1.0
        assert not isinstance(app.screen, tui._PermissionModal)
        assert await asyncio.to_thread(started.wait, 1)

        release.set()
        await app.workers.wait_for_complete()
        assert app._sessions[0].status is Status.WORKING


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["scan", "notification"])
async def test_refresh_keeps_keyboard_responsive_and_serializes_scans(
    monkeypatch: pytest.MonkeyPatch, operation: str
) -> None:
    started, release = threading.Event(), threading.Event()
    finished = threading.Event()
    calls: list[bool] = []
    sessions = [Session(str(i), f"/x/{i}", Status.WORKING, 0.0, "", "scan") for i in range(2)]

    def scan(show_all: bool) -> list[Session]:
        calls.append(show_all)
        if operation == "scan" and len(calls) == 2:
            started.set()
            release.wait(5)
            finished.set()
        return sessions

    def flush(*, current_sessions: list[Session]) -> None:
        if operation == "notification" and len(calls) == 2:
            started.set()
            release.wait(5)
            finished.set()

    monkeypatch.setattr(tui, "board", scan)
    monkeypatch.setattr(tui, "flush_if_due", flush)
    monkeypatch.setattr(tui, "running_agent_pids", lambda: [])
    app = tui.RingApp(interval=60)
    async with app.run_test() as pilot:
        try:
            app._reload()
            assert await asyncio.to_thread(started.wait, 1)
            await asyncio.wait_for(pilot.press("j"), timeout=1)
            assert not finished.is_set()  # 工作還沒完成時就已處理按鍵。
            assert app.query_one(DataTable).cursor_row == 1
            app._reload(retry=False)  # timer tick 不重疊掃描，也不累積重跑。
            assert len(calls) == 2
            await asyncio.wait_for(pilot.press("a"), timeout=1)
            assert app._show_all
        finally:
            release.set()
        await app.workers.wait_for_complete()
        await pilot.pause()
        await app.workers.wait_for_complete()
        assert calls == [False, False, True]  # 切換篩選不能被進行中的舊掃描吃掉。


@pytest.mark.asyncio
async def test_permission_capture_does_not_block_keyboard(monkeypatch: pytest.MonkeyPatch) -> None:
    sessions = [Session(str(i), f"/x/{i}", Status.WAITING, 0.0, "", "hook", tmux_target="main:1.0") for i in range(2)]
    started, release = threading.Event(), threading.Event()
    captures: list[str] = []

    def capture(target: str) -> str:
        captures.append(target)
        started.set()
        assert release.wait(5)
        return _perm_screen("dialog-bash.txt")

    monkeypatch.setattr(tui, "board", lambda show_all: sessions)
    monkeypatch.setattr(tui, "running_agent_pids", lambda: [])
    monkeypatch.setattr(permission, "capture_pane", capture)
    app = tui.RingApp(interval=60)
    async with app.run_test() as pilot:
        try:
            await asyncio.wait_for(pilot.press("p"), timeout=1)
            assert await asyncio.to_thread(started.wait, 1)
            await asyncio.wait_for(pilot.press("j"), timeout=1)
            assert app.query_one(DataTable).cursor_row == 1
            await pilot.press("p")
            assert len(captures) == 1  # 第二列的 p 不能另外開一個競爭中的權限浮層。
        finally:
            release.set()
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert isinstance(app.screen, tui._PermissionModal)
        await pilot.press("escape")


@pytest.mark.asyncio
async def test_focus_jump_does_not_block_keyboard(monkeypatch: pytest.MonkeyPatch) -> None:
    sessions = [Session(str(i), f"/x/{i}", Status.WORKING, 0.0, "", "hook", tmux_target="main:1.0") for i in range(2)]
    started, release = threading.Event(), threading.Event()

    def focus(session: Session) -> tuple[bool, str]:
        started.set()
        assert release.wait(5)
        return True, "focused"

    monkeypatch.setattr(tui, "board", lambda show_all: sessions)
    monkeypatch.setattr(tui, "running_agent_pids", lambda: [])
    monkeypatch.setattr(tui, "focus_jump", focus)
    app = tui.RingApp(interval=60)
    async with app.run_test() as pilot:
        try:
            await asyncio.wait_for(pilot.press("enter"), timeout=1)
            assert await asyncio.to_thread(started.wait, 1)
            await asyncio.wait_for(pilot.press("j"), timeout=1)
            assert app.query_one(DataTable).cursor_row == 1
        finally:
            release.set()
        await app.workers.wait_for_complete()


@pytest.mark.asyncio
async def test_refresh_failure_keeps_previous_rows_and_recovers(monkeypatch: pytest.MonkeyPatch) -> None:
    failed = False
    sessions = [Session("a", "/x", Status.WORKING, 0.0, "", "scan")]

    def scan(show_all: bool) -> list[Session]:
        if failed:
            raise OSError("scan unavailable")
        return sessions

    monkeypatch.setattr(tui, "board", scan)
    monkeypatch.setattr(tui, "running_agent_pids", lambda: [])
    app = tui.RingApp(interval=60, lang="en")
    async with app.run_test() as pilot:
        failed = True
        app._reload()
        await app.workers.wait_for_complete()
        assert app.query_one(DataTable).row_count == 1
        assert app._sessions[0].session_id == "a"
        failed = False
        sessions.clear()
        await pilot.press("r")
        await app.workers.wait_for_complete()
        assert app.query_one(DataTable).row_count == 0


@pytest.mark.asyncio
async def test_codex_promoted_waiting_sends_system_notification(monkeypatch: pytest.MonkeyPatch) -> None:
    """codex 核可等待（讀取側逾時判定）沒有 hook 事件可發通知 → TUI 提醒排程器代發系統通知；
    claude 的等待照舊只響 in-app 鈴（系統通知由 hook 發過了，不重複）。"""
    state: dict[str, list[Session]] = {
        "sessions": [
            Session("codex:t1", "/x/p", Status.WORKING, 0.0, "-", "hook", provider="codex"),
            Session("c1", "/y/q", Status.WORKING, 0.0, "-", "hook", provider="claude-code"),
        ]
    }
    monkeypatch.setattr(tui, "board", lambda show_all: state["sessions"])
    monkeypatch.setattr(tui, "running_agent_pids", lambda: [1])
    sent: list[list[Session]] = []
    monkeypatch.setattr("ring.notify.notify_waiting", lambda sessions, **_kw: sent.append(sessions))

    app = tui.RingApp(lang="en")
    async with app.run_test():
        state["sessions"] = [
            Session(
                "codex:t1",
                "/x/p",
                Status.WAITING,
                0.0,
                "-",
                "hook",
                provider="codex",
                waiting_kind="permission",
                waiting_detail="Bash: cp /tmp/fix.py pelicanconf.py",
            ),
            Session(
                "c1",
                "/y/q",
                Status.WAITING,
                0.0,
                "-",
                "hook",
                provider="claude-code",
                waiting_kind="permission",
            ),
        ]
        app._reload()
        await app.workers.wait_for_complete()
        assert len(sent) == 1, "只有 codex 的逾時升紅要代發系統通知"
        assert [s.session_id for s in sent[0]] == ["codex:t1"]


# ---------------------------------------------------------------------------
# 響鈴規則：跟系統通知聲同一套（notify_sound 總開關 ＋ notify_sound_events 時機）
# ---------------------------------------------------------------------------


async def _bells_for(
    monkeypatch: pytest.MonkeyPatch,
    alerts: list[Session],
    *,
    repeated: frozenset[str] = frozenset(),
    system_active: bool,
    cfg: Config | None = None,
) -> tuple[list[int], list[tuple[list[Session], str]]]:
    """直接餵一批 alert 給 ``_ring_on_waiting_alerts``，回傳（響鈴次數, notify_waiting 呼叫）。"""
    monkeypatch.setattr(tui, "board", lambda show_all: [])
    monkeypatch.setattr(tui, "running_agent_pids", lambda: [1])
    monkeypatch.setattr(tui, "get_config", lambda: cfg or Config())
    monkeypatch.setattr("ring.notify.system_notifier_active", lambda: system_active)
    sent: list[tuple[list[Session], str]] = []

    def _fake_notify(sessions: list[Session], occasion: str = "waiting") -> None:
        sent.append((sessions, occasion))

    monkeypatch.setattr("ring.notify.notify_waiting", _fake_notify)
    app = tui.RingApp(lang="en")
    bells: list[int] = []
    async with app.run_test():
        monkeypatch.setattr(app, "bell", lambda: bells.append(1))
        app._alerts._repeated_ids = repeated
        await app._ring_on_waiting_alerts(alerts)
    return bells, sent


def _alert(sid: str = "a", provider: str = "claude-code", kind: str = "permission") -> Session:
    return Session(sid, "/x/p", Status.WAITING, 0.0, "-", "hook", provider=provider, waiting_kind=kind)


@pytest.mark.asyncio
async def test_first_alert_no_bell_when_system_notifier_already_sounded(monkeypatch: pytest.MonkeyPatch) -> None:
    bells, _ = await _bells_for(monkeypatch, [_alert()], system_active=True)
    assert bells == []


@pytest.mark.asyncio
async def test_first_alert_bells_when_no_system_notifier(monkeypatch: pytest.MonkeyPatch) -> None:
    bells, _ = await _bells_for(monkeypatch, [_alert()], system_active=False)
    assert bells == [1]


@pytest.mark.asyncio
async def test_repeat_alert_silent_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    bells, _ = await _bells_for(monkeypatch, [_alert()], repeated=frozenset({"a"}), system_active=True)
    assert bells == []


@pytest.mark.asyncio
async def test_repeat_alert_bells_when_listed(monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = Config(notify_sound_events=("waiting", "repeat"))
    bells, _ = await _bells_for(monkeypatch, [_alert()], repeated=frozenset({"a"}), system_active=True, cfg=cfg)
    assert bells == [1]


@pytest.mark.asyncio
async def test_notify_sound_off_never_bells(monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = Config(notify_sound=False, notify_sound_events=("waiting", "repeat"))
    bells, _ = await _bells_for(
        monkeypatch, [_alert("a"), _alert("b")], repeated=frozenset({"b"}), system_active=False, cfg=cfg
    )
    assert bells == []


@pytest.mark.asyncio
async def test_mixed_batch_bells_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """同一批同時有首次與重複提醒：只要有一個該響就響 1 次（不是每個 alert 各響）。"""
    cfg = Config(notify_sound_events=("waiting", "repeat"))
    bells, _ = await _bells_for(
        monkeypatch, [_alert("a"), _alert("b")], repeated=frozenset({"b"}), system_active=False, cfg=cfg
    )
    assert bells == [1]


@pytest.mark.asyncio
async def test_codex_repeat_passes_repeat_occasion(monkeypatch: pytest.MonkeyPatch) -> None:
    codex_first = _alert("c1", provider="codex")
    codex_again = _alert("c2", provider="codex")
    _, sent = await _bells_for(monkeypatch, [codex_first, codex_again], repeated=frozenset({"c2"}), system_active=True)
    assert sorted((o, [s.session_id for s in ss]) for ss, o in sent) == [("repeat", ["c2"]), ("waiting", ["c1"])]


# ---------------------------------------------------------------------------
# 離開等你 → TUI 撤回通知
# ---------------------------------------------------------------------------


# 快照開始時間（注入，不靠真實時鐘與 sleep 製造先後）。
_SNAP_AT = 1_000_000_000.0


def _write_row(registry: Path, status: str, mtime: float) -> None:
    import json
    import os

    path = registry / "a.json"
    path.write_text(json.dumps({"session_id": "a", "status": status}))
    os.utime(path, (mtime, mtime))


async def _withdraw_calls(
    monkeypatch: pytest.MonkeyPatch,
    registry: Path,
    after: list[Session],
    *,
    errors: dict[str, str],
    row_status: str = "waiting",
    row_rewritten_after_snapshot: bool = False,
    clock_advances_during_board: bool = False,
) -> list[list[str]]:
    """上一輪快照 a 在等你，這一輪快照換成 ``after``，回傳撤回呼叫。

    預設的 hook row 貼近現場：row 停在 waiting、最後寫入早於快照（session 等待中離場時，
    讀取側不改 row 檔）。``row_rewritten_after_snapshot`` 模擬 hook 在第二輪 ``board()``
    讀取期間才重寫 row（mtime 晚於快照開始時間）。``clock_advances_during_board`` 讓時鐘在
    該次 ``board()`` 寫完 row 之後前進到 row mtime 之後，用來區分「快照前取時間」與「快照後取時間」。
    """
    import ring.hook as hook

    monkeypatch.setattr(hook, "RING_REGISTRY", registry)
    board_wrote_row = [False]
    monkeypatch.setattr(
        tui,
        "_snapshot_clock",
        lambda: _SNAP_AT + 10 if clock_advances_during_board and board_wrote_row[0] else _SNAP_AT,
    )
    if not row_rewritten_after_snapshot:
        _write_row(registry, row_status, _SNAP_AT - 3600)
    state = {"sessions": [Session("a", "/x/p", Status.WAITING, 0.0, "-", "hook")]}

    def fake_board(show_all: bool) -> list[Session]:
        if state["sessions"] is after and row_rewritten_after_snapshot:
            _write_row(registry, row_status, _SNAP_AT + 5)
            board_wrote_row[0] = True
        return state["sessions"]

    monkeypatch.setattr(tui, "board", fake_board)
    monkeypatch.setattr(tui, "running_agent_pids", lambda: [1])
    monkeypatch.setattr("ring.sources.source_errors", lambda: errors)
    calls: list[list[str]] = []
    monkeypatch.setattr("ring.notify.withdraw_waiting", lambda ids: calls.append(list(ids)))
    app = tui.RingApp(lang="en")
    async with app.run_test():
        await app.workers.wait_for_complete()
        state["sessions"] = after
        app._reload()
        await app.workers.wait_for_complete()
    return calls


@pytest.mark.asyncio
async def test_waiting_to_working_withdraws(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    calls = await _withdraw_calls(
        monkeypatch, tmp_path, [Session("a", "/x/p", Status.WORKING, 0.0, "-", "hook")], errors={}
    )
    assert calls == [["a"]]


@pytest.mark.asyncio
async def test_vanished_with_stale_waiting_row_withdraws(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """session 等待中消失（row 停在 waiting、寫入早於快照）、沒有來源讀取錯誤 → 撤。"""
    assert await _withdraw_calls(monkeypatch, tmp_path, [], errors={}) == [["a"]]


@pytest.mark.asyncio
async def test_vanished_with_source_error_does_not_withdraw(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    assert await _withdraw_calls(monkeypatch, tmp_path, [], errors={"claude": "boom"}) == []


@pytest.mark.asyncio
async def test_snapshot_ended_with_stale_waiting_row_withdraws(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """看板判定離場（PID 死掉等，只改記憶體裡的 status），row 檔仍停在等待當時的 waiting → 撤。"""
    calls = await _withdraw_calls(
        monkeypatch, tmp_path, [Session("a", "/x/p", Status.ENDED, 0.0, "-", "hook")], errors={}
    )
    assert calls == [["a"]]


@pytest.mark.asyncio
async def test_row_rewaited_after_snapshot_does_not_withdraw(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """快照顯示 WORKING，但 hook 在快照開始之後又把 row 寫回 waiting（發了新通知）→ 不撤。"""
    calls = await _withdraw_calls(
        monkeypatch,
        tmp_path,
        [Session("a", "/x/p", Status.WORKING, 0.0, "-", "hook")],
        errors={},
        row_rewritten_after_snapshot=True,
    )
    assert calls == []


@pytest.mark.asyncio
async def test_snapshot_time_is_taken_before_board_reads(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """快照開始時間必須在 ``board()`` 讀取之前取：讀取期間落地的 waiting row（mtime SNAP+5）要算成
    快照之後的寫入而不撤；若在讀完才取時間（時鐘已到 SNAP+10），會把它當舊 row 誤撤。"""
    calls = await _withdraw_calls(
        monkeypatch,
        tmp_path,
        [Session("a", "/x/p", Status.WORKING, 0.0, "-", "hook")],
        errors={},
        row_rewritten_after_snapshot=True,
        clock_advances_during_board=True,
    )
    assert calls == []


@pytest.mark.asyncio
async def test_snapshot_working_and_row_working_withdraws(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    calls = await _withdraw_calls(
        monkeypatch,
        tmp_path,
        [Session("a", "/x/p", Status.WORKING, 0.0, "-", "hook")],
        errors={},
        row_status="working",
    )
    assert calls == [["a"]]


async def _retry_withdraw_calls(
    monkeypatch: pytest.MonkeyPatch,
    registry: Path,
    rounds: list[tuple[list[Session], dict[str, str], float]],
) -> list[list[str]]:
    """第一輪 a 在等你；之後每輪 ``(快照, source errors, 假時鐘秒數)``，回傳撤回呼叫。不靠真實時間。"""
    import ring.hook as hook

    monkeypatch.setattr(hook, "RING_REGISTRY", registry)
    monkeypatch.setattr(tui, "_snapshot_clock", lambda: _SNAP_AT)
    _write_row(registry, "waiting", _SNAP_AT - 3600)
    clock = [0.0]
    state: dict[str, Any] = {"sessions": [Session("a", "/x/p", Status.WAITING, 0.0, "-", "hook")], "errors": {}}
    monkeypatch.setattr(tui, "board", lambda show_all: state["sessions"])
    monkeypatch.setattr(tui, "running_agent_pids", lambda: [1])
    monkeypatch.setattr("ring.sources.source_errors", lambda: state["errors"])
    calls: list[list[str]] = []
    monkeypatch.setattr("ring.notify.withdraw_waiting", lambda ids: calls.append(list(ids)))
    app = tui.RingApp(lang="en")
    app._withdraw_retry = WithdrawRetry(now=lambda: clock[0])
    async with app.run_test():
        await app.workers.wait_for_complete()
        for sessions, errors, at in rounds:
            state["sessions"], state["errors"], clock[0] = sessions, errors, at
            app._reload()
            await app.workers.wait_for_complete()
    return calls


_WORKING_A = [Session("a", "/x/p", Status.WORKING, 0.0, "-", "hook")]


@pytest.mark.asyncio
async def test_withdraw_is_retried_after_delay(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """離開等你那輪撤一次；20 秒後仍不在等你 → 補撤同一個 id，60 秒再一次，之後不再撤。"""
    calls = await _retry_withdraw_calls(
        monkeypatch,
        tmp_path,
        [
            (_WORKING_A, {}, 0.0),
            (_WORKING_A, {}, 19.0),
            (_WORKING_A, {}, 20.0),
            (_WORKING_A, {}, 60.0),
            (_WORKING_A, {}, 500.0),
        ],
    )
    assert calls == [["a"], ["a"], ["a"]]


@pytest.mark.asyncio
async def test_withdraw_retry_skips_session_waiting_again(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """補撤到期時 session 又在等你 → 不撤（新通知不能被誤撤）；之後再離開是新的離開事件，照常撤。"""
    waiting_a = [Session("a", "/x/p", Status.WAITING, 0.0, "-", "hook")]
    calls = await _retry_withdraw_calls(
        monkeypatch,
        tmp_path,
        [(_WORKING_A, {}, 0.0), (waiting_a, {}, 10.0), (waiting_a, {}, 25.0), (_WORKING_A, {}, 30.0)],
    )
    # 第 0 秒撤一次；第 25 秒補撤到期但 session 在等你 → 略過；第 30 秒再度離開 → 撤一次。
    assert calls == [["a"], ["a"]]


@pytest.mark.asyncio
async def test_withdraw_retry_skipped_when_source_error_and_session_missing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls = await _retry_withdraw_calls(monkeypatch, tmp_path, [(_WORKING_A, {}, 0.0), ([], {"claude": "boom"}, 20.0)])
    assert calls == [["a"]]
