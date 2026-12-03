"""notify_waiting 測試——mock shutil.which + subprocess / osascript。"""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

import ring.notify_queue as notify_queue
from ring.config import Config
from ring.notify import notify_summary, notify_waiting, withdraw_waiting
from ring.notify.base import is_summary_session
from ring.registry import Session, Status


@pytest.fixture(autouse=True)
def _hermetic_config(monkeypatch: pytest.MonkeyPatch) -> None:
    """讓 notify 測試不受機器上 ~/.config/ring/config.toml 影響（預設 backend=auto）。

    backend 選擇讀 ``ring.notify.get_config``；實際送出讀各後端模組自己的 get_config，
    所以三個位置都要蓋成 hermetic 預設。需要特定 config 的測試再於內部 ``patch`` 對應位置。
    """
    for target in (
        "ring.notify.get_config",
        "ring.notify.terminal_notifier.get_config",
        "ring.notify.osascript_notifier.get_config",
        "ring.notify.ntfy.get_config",
        "ring.notify.webhook.get_config",
    ):
        monkeypatch.setattr(target, lambda: Config())


@pytest.fixture
def _hermetic_queue(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """把 debounce queue／quiet 狀態檔指到 tmp_path，避免測試碰到機器上的真實狀態。"""
    monkeypatch.setattr(notify_queue, "_QUEUE_PATH", tmp_path / "notify-queue.json")
    monkeypatch.setattr(notify_queue, "_QUIET_PATH", tmp_path / "quiet")


def _which_only(*available: str) -> Callable[[str], str | None]:
    """模擬 shutil.which：只有指定的 binary「裝了」，其餘回 None。"""
    avail = set(available)

    def _w(cmd: str) -> str | None:
        return f"/usr/bin/{cmd}" if cmd in avail else None

    return _w


def _s(sid: str, project_name: str = "proj", cwd: str | None = None) -> Session:
    resolved_cwd = cwd or f"/x/{project_name}"
    return Session(sid, resolved_cwd, Status.WAITING, 0.0, "→ Edit", "hook", origin_cwd=f"/x/{project_name}")


class TestNotifyWithTerminalNotifier:
    def test_uses_terminal_notifier_when_available(self) -> None:
        """有 terminal-notifier → 走 terminal-notifier 路徑。"""
        session = _s("uuid-1", "maigo")
        with (
            patch("shutil.which", return_value="/usr/local/bin/terminal-notifier"),
            patch("subprocess.run") as mock_run,
        ):
            mock_run.return_value = MagicMock(returncode=0)
            notify_waiting([session])
        mock_run.assert_called_once()
        args = mock_run.call_args[0][0]
        assert args[0] == "terminal-notifier"

    def test_execute_contains_ring_focus_session_id(self) -> None:
        """-execute 參數含 ring focus <session_id>。"""
        session = _s("test-uuid-123", "proj")
        with (
            patch("shutil.which", return_value="/usr/local/bin/terminal-notifier"),
            patch("ring.notify.terminal_notifier._ring_executable", return_value="/opt/ring/bin/ring"),
            patch("subprocess.run") as mock_run,
        ):
            mock_run.return_value = MagicMock(returncode=0)
            notify_waiting([session])
        args = mock_run.call_args[0][0]
        # 找 -execute 參數值
        execute_idx = args.index("-execute")
        execute_val = args[execute_idx + 1]
        assert execute_val == "/opt/ring/bin/ring focus test-uuid-123"

    def test_execute_quotes_session_id(self) -> None:
        """session id 可能含 provider prefix；click callback 要安全 quote。"""
        session = _s("codex:session with space", "proj")
        with (
            patch("shutil.which", return_value="/usr/local/bin/terminal-notifier"),
            patch("ring.notify.terminal_notifier._ring_executable", return_value="/opt/ring/bin/ring"),
            patch("subprocess.run") as mock_run,
        ):
            mock_run.return_value = MagicMock(returncode=0)
            notify_waiting([session])

        args = mock_run.call_args[0][0]
        execute_val = args[args.index("-execute") + 1]
        assert execute_val == "/opt/ring/bin/ring focus 'codex:session with space'"

    def test_each_session_gets_own_notification(self) -> None:
        """多個 session 時，每筆各發一則通知。"""
        sessions = [_s("uuid-1", "proj1"), _s("uuid-2", "proj2")]
        with (
            patch("shutil.which", return_value="/usr/local/bin/terminal-notifier"),
            patch("subprocess.run") as mock_run,
        ):
            mock_run.return_value = MagicMock(returncode=0)
            notify_waiting(sessions)
        assert mock_run.call_count == 2

    def test_subprocess_failure_is_silently_swallowed(self) -> None:
        """subprocess 拋例外 → 被吞、無例外外漏。"""
        session = _s("uuid-1")
        with (
            patch("shutil.which", return_value="/usr/local/bin/terminal-notifier"),
            patch("subprocess.run", side_effect=Exception("subprocess error")),
        ):
            notify_waiting([session])  # 不應拋例外

    def test_timeout_error_silently_swallowed(self) -> None:
        """subprocess TimeoutExpired → 被吞。"""
        import subprocess

        session = _s("uuid-1")
        with (
            patch("shutil.which", return_value="/usr/local/bin/terminal-notifier"),
            patch("subprocess.run", side_effect=subprocess.TimeoutExpired(cmd="terminal-notifier", timeout=10)),
        ):
            notify_waiting([session])  # 不應拋例外

    def test_title_contains_project(self) -> None:
        """terminal-notifier 的 -title 包含 project 名稱。"""
        session = _s("uuid-1", "myproject")
        with (
            patch("shutil.which", return_value="/usr/local/bin/terminal-notifier"),
            patch("subprocess.run") as mock_run,
        ):
            mock_run.return_value = MagicMock(returncode=0)
            notify_waiting([session])
        args = mock_run.call_args[0][0]
        title_idx = args.index("-title")
        title_val = args[title_idx + 1]
        assert "myproject" in title_val

    def test_message_shows_location(self) -> None:
        """terminal-notifier 的 -message 是「去哪」——完整路徑（重要訊息，不再冗長重複專案名）。"""
        session = _s("uuid-1", "myproject", cwd="/home/user/work/checkout-123")
        with (
            patch("shutil.which", return_value="/usr/local/bin/terminal-notifier"),
            patch("subprocess.run") as mock_run,
        ):
            mock_run.return_value = MagicMock(returncode=0)
            notify_waiting([session])
        args = mock_run.call_args[0][0]
        message_val = args[args.index("-message") + 1]
        assert "/home/user/work/checkout-123" in message_val  # 位置：完整路徑

    def test_terminal_notifier_uses_sound_when_enabled(self) -> None:
        session = _s("uuid-1", "maigo")
        with (
            patch("shutil.which", return_value="/usr/local/bin/terminal-notifier"),
            patch(
                "ring.notify.terminal_notifier.get_config",
                return_value=Config(notify_sound=True, notify_sound_name="Glass"),
            ),
            patch("subprocess.run") as mock_run,
        ):
            mock_run.return_value = MagicMock(returncode=0)
            notify_waiting([session])

        args = mock_run.call_args[0][0]
        assert args[args.index("-sound") + 1] == "Glass"

    def test_terminal_notifier_omits_sound_when_disabled(self) -> None:
        session = _s("uuid-1", "maigo")
        with (
            patch("shutil.which", return_value="/usr/local/bin/terminal-notifier"),
            patch("ring.notify.terminal_notifier.get_config", return_value=Config(notify_sound=False)),
            patch("subprocess.run") as mock_run,
        ):
            mock_run.return_value = MagicMock(returncode=0)
            notify_waiting([session])

        args = mock_run.call_args[0][0]
        assert "-sound" not in args

    def test_terminal_notifier_uses_ignore_dnd_when_enabled(self) -> None:
        session = _s("uuid-1", "maigo")
        with (
            patch("shutil.which", return_value="/usr/local/bin/terminal-notifier"),
            patch("ring.notify.terminal_notifier.get_config", return_value=Config(notify_ignore_dnd=True)),
            patch("subprocess.run") as mock_run,
        ):
            mock_run.return_value = MagicMock(returncode=0)
            notify_waiting([session])

        args = mock_run.call_args[0][0]
        assert "-ignoreDnD" in args

    def test_terminal_notifier_omits_ignore_dnd_by_default(self) -> None:
        session = _s("uuid-1", "maigo")
        with (
            patch("shutil.which", return_value="/usr/local/bin/terminal-notifier"),
            patch("subprocess.run") as mock_run,
        ):
            mock_run.return_value = MagicMock(returncode=0)
            notify_waiting([session])

        args = mock_run.call_args[0][0]
        assert "-ignoreDnD" not in args


class TestNotifyWithOsascript:
    def test_falls_back_to_osascript_when_no_terminal_notifier(self) -> None:
        """無 terminal-notifier → fallback osascript 路徑。"""
        session = _s("uuid-1", "maigo")
        with (
            patch("shutil.which", side_effect=_which_only("osascript")),
            patch("ring.notify.osascript_notifier.osascript") as mock_osa,
            patch("ring.notify._HINT_MARKER") as mock_marker,
        ):
            mock_osa.return_value = (0, "", "")
            mock_marker.exists.return_value = True  # suppress hint
            notify_waiting([session])
        mock_osa.assert_called_once()
        script = mock_osa.call_args[0][0]
        assert "display notification" in script

    def test_osascript_each_session_gets_own_call(self) -> None:
        """無 terminal-notifier 時，多 session 各自發一則 osascript（不再合併）。"""
        sessions = [_s("uuid-1", "proj1"), _s("uuid-2", "proj2")]
        with (
            patch("shutil.which", side_effect=_which_only("osascript")),
            patch("ring.notify.osascript_notifier.osascript") as mock_osa,
            patch("ring.notify._HINT_MARKER") as mock_marker,
        ):
            mock_osa.return_value = (0, "", "")
            mock_marker.exists.return_value = True  # suppress hint
            notify_waiting(sessions)
        assert mock_osa.call_count == 2

    def test_osascript_message_contains_project_and_tail(self) -> None:
        """osascript 的 script 包含 project + cwd 末段。"""
        session = _s("uuid-1", "myproject", cwd="/home/user/repos/myproject")
        with (
            patch("shutil.which", side_effect=_which_only("osascript")),
            patch("ring.notify.osascript_notifier.osascript") as mock_osa,
            patch("ring.notify._HINT_MARKER") as mock_marker,
        ):
            mock_osa.return_value = (0, "", "")
            mock_marker.exists.return_value = True  # suppress hint
            notify_waiting([session])
        script = mock_osa.call_args[0][0]
        assert "myproject" in script

    def test_osascript_uses_sound_when_enabled(self) -> None:
        session = _s("uuid-1", "maigo")
        with (
            patch("shutil.which", side_effect=_which_only("osascript")),
            patch(
                "ring.notify.osascript_notifier.get_config",
                return_value=Config(notify_sound=True, notify_sound_name="Glass"),
            ),
            patch("ring.notify.osascript_notifier.osascript") as mock_osa,
            patch("ring.notify._HINT_MARKER") as mock_marker,
        ):
            mock_osa.return_value = (0, "", "")
            mock_marker.exists.return_value = True
            notify_waiting([session])

        script = mock_osa.call_args[0][0]
        assert 'sound name "Glass"' in script

    def test_osascript_failure_silently_swallowed(self) -> None:
        """osascript 拋例外 → 被吞、無例外外漏。"""
        session = _s("uuid-1")
        with (
            patch("shutil.which", side_effect=_which_only("osascript")),
            patch("ring.notify.osascript_notifier.osascript", side_effect=Exception("osa error")),
            patch("ring.notify._HINT_MARKER") as mock_marker,
        ):
            mock_marker.exists.return_value = True
            notify_waiting([session])  # 不應拋例外


class TestInstallHint:
    def test_hint_shown_once(self, tmp_path: Path) -> None:
        """首次走 osascript → 回傳 hint 字串；之後不再重複（marker 防重複）。"""
        import ring.notify as notify_mod
        from ring.notify import _maybe_show_install_hint

        marker_path = tmp_path / ".tn-hint-shown"
        original = notify_mod._HINT_MARKER
        notify_mod._HINT_MARKER = marker_path
        try:
            first = _maybe_show_install_hint()
            second = _maybe_show_install_hint()

            assert first is not None
            assert "terminal-notifier" in first
            assert second is None  # 第二次 marker 已存在，回傳 None
            assert marker_path.exists()
        finally:
            notify_mod._HINT_MARKER = original

    def test_hint_not_shown_when_marker_exists(self, tmp_path: Path) -> None:
        """marker 已存在 → 回傳 None（不重複提示）。"""
        import ring.notify as notify_mod
        from ring.notify import _maybe_show_install_hint

        marker_path = tmp_path / ".tn-hint-shown"
        marker_path.touch()
        original = notify_mod._HINT_MARKER
        notify_mod._HINT_MARKER = marker_path
        try:
            result = _maybe_show_install_hint()
            assert result is None
        finally:
            notify_mod._HINT_MARKER = original


class TestNotifyBackend:
    def test_osascript_backend_forces_osascript_even_with_terminal_notifier(self) -> None:
        """notify_backend="osascript" → 即使裝了 terminal-notifier 也走 osascript。"""
        session = _s("uuid-1", "maigo")
        with (
            patch("shutil.which", return_value="/usr/local/bin/terminal-notifier"),
            patch("ring.notify.get_config", return_value=Config(notify_backend="osascript")),
            patch("ring.notify.osascript_notifier.osascript") as mock_osa,
            patch("subprocess.run") as mock_run,
            patch("ring.notify._HINT_MARKER") as mock_marker,
        ):
            mock_osa.return_value = (0, "", "")
            mock_marker.exists.return_value = True
            notify_waiting([session])
        mock_osa.assert_called_once()  # 走 osascript
        mock_run.assert_not_called()  # 不碰 terminal-notifier

    def test_osascript_backend_returns_no_install_hint(self) -> None:
        """明確選 osascript → 不回傳「裝 terminal-notifier」的提示。"""
        session = _s("uuid-1", "maigo")
        with (
            patch("shutil.which", side_effect=_which_only("osascript")),
            patch("ring.notify.get_config", return_value=Config(notify_backend="osascript")),
            patch("ring.notify.osascript_notifier.osascript", return_value=(0, "", "")),
        ):
            assert notify_waiting([session]) is None

    def test_terminal_notifier_backend_forces_tn(self) -> None:
        """notify_backend="terminal-notifier" → 走 terminal-notifier。"""
        session = _s("uuid-1", "maigo")
        with (
            patch("shutil.which", return_value="/usr/local/bin/terminal-notifier"),
            patch("ring.notify.get_config", return_value=Config(notify_backend="terminal-notifier")),
            patch("subprocess.run") as mock_run,
            patch("ring.notify.osascript_notifier.osascript") as mock_osa,
        ):
            mock_run.return_value = MagicMock(returncode=0)
            notify_waiting([session])
        mock_run.assert_called_once()
        mock_osa.assert_not_called()


class _FakeNotifier:
    def __init__(self, name: str, *, available: bool = True, click: bool = False) -> None:
        self.name = name
        self._available = available
        self._click = click
        self.sent: list[list[Session]] = []

    def available(self) -> bool:
        return self._available

    def supports_click(self) -> bool:
        return self._click

    def send(self, sessions: list[Session]) -> None:
        self.sent.append(list(sessions))


class TestNotifierAbstraction:
    """可插拔 Notifier registry——泛用、不綁特定平台。"""

    def test_auto_prefers_clickable_available(self, monkeypatch: pytest.MonkeyPatch) -> None:
        plain = _FakeNotifier("plain", click=False)
        clicky = _FakeNotifier("clicky", click=True)
        monkeypatch.setattr("ring.notify._NOTIFIERS", [plain, clicky])
        monkeypatch.setattr("ring.notify.get_config", lambda: Config(notify_backend="auto"))
        notify_waiting([_s("x")])
        assert clicky.sent and not plain.sent

    def test_auto_falls_to_non_clickable_when_no_clickable(self, monkeypatch: pytest.MonkeyPatch) -> None:
        plain = _FakeNotifier("plain", click=False)
        monkeypatch.setattr("ring.notify._NOTIFIERS", [plain])
        monkeypatch.setattr("ring.notify.get_config", lambda: Config(notify_backend="auto"))
        notify_waiting([_s("x")])
        assert plain.sent

    def test_explicit_backend_used(self, monkeypatch: pytest.MonkeyPatch) -> None:
        plain = _FakeNotifier("plain")
        clicky = _FakeNotifier("clicky", click=True)
        monkeypatch.setattr("ring.notify._NOTIFIERS", [plain, clicky])
        monkeypatch.setattr("ring.notify.get_config", lambda: Config(notify_backend="plain"))
        notify_waiting([_s("x")])
        assert plain.sent and not clicky.sent

    def test_unknown_backend_falls_back_to_auto(self, monkeypatch: pytest.MonkeyPatch) -> None:
        only = _FakeNotifier("only", click=True)
        monkeypatch.setattr("ring.notify._NOTIFIERS", [only])
        monkeypatch.setattr("ring.notify.get_config", lambda: Config(notify_backend="does-not-exist"))
        notify_waiting([_s("x")])
        assert only.sent  # 認不得的後端 → 退回 auto → 唯一可用

    def test_backend_none_disables_all_notifications(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """notify_backend="none" → 完全不發，即使有可用後端（RiNG 當純看板）。"""
        clicky = _FakeNotifier("clicky", click=True)
        plain = _FakeNotifier("plain")
        monkeypatch.setattr("ring.notify._NOTIFIERS", [clicky, plain])
        monkeypatch.setattr("ring.notify.get_config", lambda: Config(notify_backend="none"))
        assert notify_waiting([_s("x")]) is None
        assert not clicky.sent and not plain.sent

    def test_agent_hooks_backend_present_sends_nothing(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """notify_backend="agent-hooks" 且 agent-hooks 在 → watch 不發（agent-hooks 出 modal）。"""
        real = _FakeNotifier("real", click=True)
        monkeypatch.setattr("ring.notify._NOTIFIERS", [real])
        monkeypatch.setattr("ring.notify.get_config", lambda: Config(notify_backend="agent-hooks"))
        monkeypatch.setattr("shutil.which", _which_only("agent-hooks"))
        assert notify_waiting([_s("x")]) is None
        assert not real.sent

    def test_agent_hooks_backend_absent_falls_back_to_real_notifier(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """notify_backend="agent-hooks" 但 agent-hooks 沒裝 → 退回 auto，RiNG 自己通知（不會瞎）。"""
        real = _FakeNotifier("real", click=True)
        monkeypatch.setattr("ring.notify._NOTIFIERS", [real])
        monkeypatch.setattr("ring.notify.get_config", lambda: Config(notify_backend="agent-hooks"))
        monkeypatch.setattr("shutil.which", _which_only("real"))  # agent-hooks 不在
        notify_waiting([_s("x")])
        assert real.sent  # 退回 auto → 唯一可用的真 notifier

    def test_no_available_notifier_sends_nothing(self, monkeypatch: pytest.MonkeyPatch) -> None:
        dead = _FakeNotifier("dead", available=False)
        monkeypatch.setattr("ring.notify._NOTIFIERS", [dead])
        monkeypatch.setattr("ring.notify.get_config", lambda: Config())
        assert notify_waiting([_s("x")]) is None
        assert not dead.sent

    def test_register_notifier_extends_registry(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from ring.notify import notifiers, register_notifier

        monkeypatch.setattr("ring.notify._NOTIFIERS", [])
        custom = _FakeNotifier("custom")
        register_notifier(custom)
        assert notifiers()[-1] is custom
        first = _FakeNotifier("first")
        register_notifier(first, first=True)
        assert notifiers()[0] is first


class TestNotifySend:
    """notify-send 後端（Linux / libnotify 純文字）。"""

    def test_supports_click_is_false(self) -> None:
        from ring.notify.notify_send import notifier

        assert notifier.supports_click() is False

    def test_available_checks_notify_send_binary(self) -> None:
        from ring.notify.notify_send import notifier

        with patch("shutil.which", side_effect=_which_only("notify-send")):
            assert notifier.available() is True
        with patch("shutil.which", side_effect=_which_only()):
            assert notifier.available() is False

    def test_sends_one_notification_per_session(self) -> None:
        from ring.notify.notify_send import notifier

        sessions = [_s("a", "proj1"), _s("b", "proj2")]
        with patch("ring.notify.notify_send.subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(returncode=0)
            notifier.send(sessions)
        assert mock_run.call_count == 2
        first_cmd = mock_run.call_args_list[0][0][0]
        assert first_cmd[0] == "notify-send"
        assert "proj1" in first_cmd[1]  # title 含 project

    def test_subprocess_failure_is_swallowed(self) -> None:
        from ring.notify.notify_send import notifier

        with patch("ring.notify.notify_send.subprocess.run", side_effect=Exception("boom")):
            notifier.send([_s("a")])  # 不應拋例外


class TestNotifyEmpty:
    def test_empty_sessions_does_nothing(self) -> None:
        """空清單直接回傳，不呼叫任何通知機制。"""
        with (
            patch("shutil.which") as mock_which,
            patch("subprocess.run") as mock_run,
            patch("ring.notify.osascript_notifier.osascript") as mock_osa,
        ):
            notify_waiting([])
        mock_which.assert_not_called()
        mock_run.assert_not_called()
        mock_osa.assert_not_called()


class TestRemoteBackends:
    """ntfy / webhook 遠端後端：設了 URL 才可用，發送走 urllib、失敗安靜吞。"""

    def test_ntfy_unavailable_without_url(self) -> None:
        from ring.notify.ntfy import notifier as ntfy

        assert ntfy.available() is False

    def test_ntfy_posts_json_to_server_root(self) -> None:
        from ring.notify import ntfy as ntfy_mod

        cfg = Config(notify_ntfy_url="https://ntfy.sh/my-ring-topic")
        with (
            patch("ring.notify.ntfy.get_config", return_value=cfg),
            patch("urllib.request.urlopen") as mock_open,
        ):
            assert ntfy_mod.notifier.available() is True
            ntfy_mod.notifier.send([_s("uuid-1", "maigo")])
        mock_open.assert_called_once()
        req = mock_open.call_args[0][0]
        assert req.full_url == "https://ntfy.sh"
        import json

        body = json.loads(req.data.decode("utf-8"))
        assert body["topic"] == "my-ring-topic"
        assert "maigo" in body["title"]
        assert body["priority"] == 4

    def test_ntfy_http_failure_is_swallowed(self) -> None:
        from ring.notify import ntfy as ntfy_mod

        cfg = Config(notify_ntfy_url="https://ntfy.sh/topic")
        with (
            patch("ring.notify.ntfy.get_config", return_value=cfg),
            patch("urllib.request.urlopen", side_effect=OSError("net down")),
        ):
            ntfy_mod.notifier.send([_s("uuid-1")])  # 不炸即通過

    def test_webhook_unavailable_without_url(self) -> None:
        from ring.notify.webhook import notifier as webhook

        assert webhook.available() is False

    def test_webhook_posts_stable_json_payload(self) -> None:
        import json

        from ring.notify import webhook as webhook_mod

        cfg = Config(notify_webhook_url="https://example.com/hook")
        with (
            patch("ring.notify.webhook.get_config", return_value=cfg),
            patch("urllib.request.urlopen") as mock_open,
        ):
            webhook_mod.notifier.send([_s("uuid-9", "blog")])
        req = mock_open.call_args[0][0]
        assert req.full_url == "https://example.com/hook"
        body = json.loads(req.data.decode("utf-8"))
        assert body["source"] == "ring"
        assert body["event"] == "waiting"
        assert body["session_id"] == "uuid-9"
        assert body["project"] == "blog"

    def test_notify_backend_ntfy_forces_remote(self) -> None:
        """notify_backend = "ntfy" → 桌面後端都在也走 ntfy。"""
        cfg = Config(notify_backend="ntfy", notify_ntfy_url="https://ntfy.sh/topic")
        with (
            patch("ring.notify.get_config", return_value=cfg),
            patch("ring.notify.ntfy.get_config", return_value=cfg),
            patch("shutil.which", return_value="/usr/bin/whatever"),
            patch("urllib.request.urlopen") as mock_open,
            patch("subprocess.run") as mock_run,
        ):
            notify_waiting([_s("uuid-1")])
        mock_open.assert_called_once()
        mock_run.assert_not_called()

    def test_notify_also_sends_extra_copy(self) -> None:
        """主後端（terminal-notifier）照發，notify_also = ["ntfy"] 再推一份到手機。"""
        cfg = Config(notify_also=("ntfy",), notify_ntfy_url="https://ntfy.sh/topic")
        with (
            patch("ring.notify.get_config", return_value=cfg),
            patch("ring.notify.ntfy.get_config", return_value=cfg),
            patch("ring.notify.terminal_notifier.get_config", return_value=cfg),
            patch("shutil.which", side_effect=_which_only("terminal-notifier")),
            patch("urllib.request.urlopen") as mock_open,
            patch("subprocess.run") as mock_run,
        ):
            notify_waiting([_s("uuid-1")])
        mock_run.assert_called_once()  # 桌面通知
        mock_open.assert_called_once()  # ntfy 加發

    def test_notify_also_skips_primary_duplicate(self) -> None:
        """主後端已是 ntfy 時，notify_also 裡的 ntfy 不重複發。"""
        cfg = Config(notify_backend="ntfy", notify_also=("ntfy",), notify_ntfy_url="https://ntfy.sh/topic")
        with (
            patch("ring.notify.get_config", return_value=cfg),
            patch("ring.notify.ntfy.get_config", return_value=cfg),
            patch("shutil.which", return_value=None),
            patch("urllib.request.urlopen") as mock_open,
        ):
            notify_waiting([_s("uuid-1")])
        mock_open.assert_called_once()

    def test_backend_none_also_silences_notify_also(self) -> None:
        """backend=none =「完全不發通知」，notify_also 也不例外（要純手機用 backend="ntfy"）。"""
        cfg = Config(notify_backend="none", notify_also=("ntfy",), notify_ntfy_url="https://ntfy.sh/topic")
        with (
            patch("ring.notify.get_config", return_value=cfg),
            patch("ring.notify.ntfy.get_config", return_value=cfg),
            patch("urllib.request.urlopen") as mock_open,
        ):
            notify_waiting([_s("uuid-1")])
        mock_open.assert_not_called()


class TestMessageAndTitle:
    def test_message_includes_waiting_detail(self) -> None:
        from ring.notify.base import notify_message

        s = _s("uuid-1", "maigo")
        s.waiting_detail = "Bash: rm -rf node_modules"
        msg = notify_message(s)
        assert "Bash: rm -rf node_modules" in msg
        assert "📍" in msg

    def test_message_without_detail_is_location_only(self) -> None:
        from ring.notify.base import notify_message

        msg = notify_message(_s("uuid-1", "maigo"))
        assert msg.startswith("📍")
        assert "\n" not in msg

    def test_title_prefers_user_label(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """取過名的 session，通知標題用名字而非 workspace 名。"""
        from ring.notify import base

        monkeypatch.setattr(base, "get_label", lambda sid, **kw: "重構登入" if sid == "uuid-1" else "")
        title = base.notify_title(_s("uuid-1", "maigo"))
        assert "重構登入" in title
        assert "maigo" not in title

    def test_title_falls_back_to_project(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from ring.notify import base

        monkeypatch.setattr(base, "get_label", lambda sid, **kw: "")
        assert "maigo" in base.notify_title(_s("uuid-1", "maigo"))


class TestQuietGate:
    """notify_waiting 開頭的 quiet gate（求值順序見 notify_waiting docstring）。"""

    def test_quiet_active_enqueues_and_sends_nothing(self, _hermetic_queue: None) -> None:
        notify_queue.set_quiet(None)
        with (
            patch("shutil.which", return_value="/usr/local/bin/terminal-notifier"),
            patch("subprocess.run") as mock_run,
        ):
            notify_waiting([_s("a", "proj")])
        mock_run.assert_not_called()
        assert notify_queue.peek_count() == 1

    def test_quiet_inactive_sends_normally(self, _hermetic_queue: None) -> None:
        with (
            patch("shutil.which", return_value="/usr/local/bin/terminal-notifier"),
            patch("subprocess.run") as mock_run,
        ):
            mock_run.return_value = MagicMock(returncode=0)
            notify_waiting([_s("a", "proj")])
        mock_run.assert_called_once()
        assert notify_queue.peek_count() == 0


class TestDebounceGate:
    """notify_waiting 的 debounce leading-edge 合流。"""

    def test_debounce_disabled_sends_every_batch(self, _hermetic_queue: None) -> None:
        """debounce=0（預設）→ 行為與現況逐一致：每批各自發，不進 queue。"""
        with (
            patch("ring.notify.get_config", return_value=Config(notify_debounce_seconds=0)),
            patch("shutil.which", return_value="/usr/local/bin/terminal-notifier"),
            patch("subprocess.run") as mock_run,
        ):
            mock_run.return_value = MagicMock(returncode=0)
            notify_waiting([_s("a")])
            notify_waiting([_s("b")])
        assert mock_run.call_count == 2
        assert notify_queue.peek_count() == 0

    def test_first_batch_in_window_sends_leading_edge(self, _hermetic_queue: None) -> None:
        with (
            patch("ring.notify.get_config", return_value=Config(notify_debounce_seconds=30)),
            patch("shutil.which", return_value="/usr/local/bin/terminal-notifier"),
            patch("subprocess.run") as mock_run,
        ):
            mock_run.return_value = MagicMock(returncode=0)
            notify_waiting([_s("a")])
        mock_run.assert_called_once()

    def test_second_batch_within_window_is_enqueued_not_sent(self, _hermetic_queue: None) -> None:
        with (
            patch("ring.notify.get_config", return_value=Config(notify_debounce_seconds=30)),
            patch("shutil.which", return_value="/usr/local/bin/terminal-notifier"),
            patch("subprocess.run") as mock_run,
        ):
            mock_run.return_value = MagicMock(returncode=0)
            notify_waiting([_s("a")])
            notify_waiting([_s("b")])
        mock_run.assert_called_once()  # 只有第一批（leading edge）真的發了
        assert notify_queue.peek_count() == 1  # 第二批進 queue

    def test_batch_after_window_expires_sends_leading_edge_again(self, _hermetic_queue: None) -> None:
        with (
            patch("ring.notify.get_config", return_value=Config(notify_debounce_seconds=1)),
            patch("shutil.which", return_value="/usr/local/bin/terminal-notifier"),
            patch("subprocess.run") as mock_run,
        ):
            mock_run.return_value = MagicMock(returncode=0)
            notify_waiting([_s("a")])
            with patch("time.time", return_value=time.time() + 2):
                notify_waiting([_s("b")])
        assert mock_run.call_count == 2  # 視窗過期後新的一批又是 leading edge


class TestNotifySummary:
    def test_zero_or_negative_count_sends_nothing(self) -> None:
        with (
            patch("shutil.which", return_value="/usr/local/bin/terminal-notifier"),
            patch("subprocess.run") as mock_run,
        ):
            notify_summary(0, _s("a"))
        mock_run.assert_not_called()

    def test_sends_exactly_one_notification(self) -> None:
        with (
            patch("shutil.which", return_value="/usr/local/bin/terminal-notifier"),
            patch("subprocess.run") as mock_run,
        ):
            mock_run.return_value = MagicMock(returncode=0)
            notify_summary(3, _s("a", "proj"))
        mock_run.assert_called_once()

    def test_message_contains_count(self) -> None:
        with (
            patch("shutil.which", return_value="/usr/local/bin/terminal-notifier"),
            patch("subprocess.run") as mock_run,
        ):
            mock_run.return_value = MagicMock(returncode=0)
            notify_summary(4, _s("a", "proj"))
        args = mock_run.call_args[0][0]
        message_val = args[args.index("-message") + 1]
        assert "4" in message_val

    def test_marks_summary_but_keeps_real_session_id(self) -> None:
        """實際送給後端的 Session 標了 is_summary=True 走彙總句式，但 session_id 維持真實值
        （不覆寫成 sentinel）——點擊通知才能正確 focus 回那個仍在等你的 session，
        不會像舊版 sentinel id 那樣找不到 session 而靜默失敗。"""
        with (
            patch("shutil.which", return_value="/usr/local/bin/terminal-notifier"),
            patch("ring.notify.terminal_notifier._ring_executable", return_value="/opt/ring/bin/ring"),
            patch("ring.notify.terminal_notifier.notify_message") as mock_msg,
            patch("ring.notify.terminal_notifier.notify_title") as mock_title,
            patch("subprocess.run") as mock_run,
        ):
            mock_run.return_value = MagicMock(returncode=0)
            mock_msg.return_value = "x"
            mock_title.return_value = "y"
            notify_summary(2, _s("real-session-id", "proj"))
        sent_session = mock_msg.call_args[0][0]
        assert is_summary_session(sent_session)
        assert sent_session.session_id == "real-session-id"  # 沒被覆寫成 sentinel
        # -execute 也是拿真實 session_id 組的，點擊通知會確實嘗試 focus 這個 session。
        args = mock_run.call_args[0][0]
        assert args[args.index("-execute") + 1] == "/opt/ring/bin/ring focus real-session-id"

    def test_no_backend_available_does_not_raise(self) -> None:
        with patch("shutil.which", return_value=None):
            notify_summary(2, _s("a"))  # 不應拋

    def test_backend_none_sends_nothing(self) -> None:
        with (
            patch("ring.notify.get_config", return_value=Config(notify_backend="none")),
            patch("shutil.which", return_value="/usr/local/bin/terminal-notifier"),
            patch("subprocess.run") as mock_run,
        ):
            notify_summary(2, _s("a"))
        mock_run.assert_not_called()

    def test_ring_focus_resolves_summary_session_to_real_session(self) -> None:
        """`ring focus` 收到彙總通知帶出來的 session_id，要能正確解析到那個真實 session
        （不是像舊版 sentinel id 那樣「找不到 session」）——這是 #4 要修的行為本身，不只是
        「Session 物件標記對不對」。"""
        from ring.commands.focus import run_focus

        real_session = _s("real-session-id", "proj")
        with (
            patch("shutil.which", return_value="/usr/local/bin/terminal-notifier"),
            patch("ring.notify.terminal_notifier._ring_executable", return_value="/opt/ring/bin/ring"),
            patch("subprocess.run") as mock_run,
        ):
            mock_run.return_value = MagicMock(returncode=0)
            notify_summary(3, real_session)
        args = mock_run.call_args[0][0]
        focused_id = args[args.index("-execute") + 1].rsplit(" ", 1)[-1]
        assert focused_id == "real-session-id"

        # 通知帶出來的 session_id 送進 `ring focus`，要能正確解析回這個真實 session
        # （模擬點擊通知時的真實路徑：get_by_id 找到它、TUI 在跑 → write_focus_request）。
        with (
            patch("ring.sources.get_by_id", return_value=real_session),
            patch("ring.ipc.read_tui_presence", return_value={"tty": "", "pid": 1, "ts": 0.0}),
            patch("ring.ipc.write_focus_request") as mock_write_request,
        ):
            rc = run_focus([focused_id])
        assert rc == 0
        mock_write_request.assert_called_once_with("real-session-id")


class TestSoundOccasions:
    """notify_sound_events：依提醒時機決定系統通知帶不帶聲音。"""

    def _tn_args(self, cfg: Config, *, occasion: str = "waiting", summary: bool = False) -> list[str]:
        with (
            patch("shutil.which", return_value="/usr/local/bin/terminal-notifier"),
            patch("ring.notify.terminal_notifier.get_config", return_value=cfg),
            patch("ring.notify.get_config", return_value=cfg),
            patch("subprocess.run") as mock_run,
        ):
            mock_run.return_value = MagicMock(returncode=0)
            if summary:
                notify_summary(3, _s("a"))
            else:
                notify_waiting([_s("a")], occasion=occasion)
        args: list[str] = mock_run.call_args[0][0]
        return args

    def test_first_alert_sounds_by_default(self) -> None:
        assert "-sound" in self._tn_args(Config())

    def test_repeat_is_silent_by_default(self) -> None:
        assert "-sound" not in self._tn_args(Config(), occasion="repeat")

    def test_repeat_sounds_when_listed(self) -> None:
        cfg = Config(notify_sound_events=("waiting", "repeat"))
        assert "-sound" in self._tn_args(cfg, occasion="repeat")

    def test_summary_is_silent_by_default(self) -> None:
        assert "-sound" not in self._tn_args(Config(), summary=True)

    def test_summary_sounds_when_listed(self) -> None:
        assert "-sound" in self._tn_args(Config(notify_sound_events=("summary",)), summary=True)

    def test_master_switch_off_wins(self) -> None:
        assert "-sound" not in self._tn_args(Config(notify_sound=False, notify_sound_events=("waiting",)))

    def test_osascript_repeat_has_no_sound(self) -> None:
        with (
            patch("shutil.which", side_effect=_which_only("osascript")),
            patch("ring.notify.osascript_notifier.get_config", return_value=Config()),
            patch("ring.notify.osascript_notifier.osascript") as mock_osa,
            patch("ring.notify._HINT_MARKER") as mock_marker,
        ):
            mock_osa.return_value = (0, "", "")
            mock_marker.exists.return_value = True
            notify_waiting([_s("a")], occasion="repeat")
        assert "sound name" not in mock_osa.call_args[0][0]


class TestGroupAndWithdraw:
    def _tn_args(self, session: Session, *, summary: bool = False) -> list[str]:
        with (
            patch("shutil.which", return_value="/usr/local/bin/terminal-notifier"),
            patch("subprocess.run") as mock_run,
        ):
            mock_run.return_value = MagicMock(returncode=0)
            if summary:
                notify_summary(2, session)
            else:
                notify_waiting([session])
        args: list[str] = mock_run.call_args[0][0]
        return args

    def test_group_per_session(self) -> None:
        args = self._tn_args(_s("s1"))
        assert args[args.index("-group") + 1] == "ring:s1"

    def test_summary_uses_fixed_group(self) -> None:
        args = self._tn_args(_s("s1"), summary=True)
        assert args[args.index("-group") + 1] == "ring:summary"

    def test_withdraw_runs_remove_per_id_argv_verbatim(self) -> None:
        with (
            patch("shutil.which", return_value="/usr/local/bin/terminal-notifier"),
            patch("subprocess.run") as mock_run,
        ):
            withdraw_waiting(["s1", "codex:t 1"])
        assert [c[0][0] for c in mock_run.call_args_list] == [
            ["terminal-notifier", "-remove", "ring:s1"],
            ["terminal-notifier", "-remove", "ring:codex:t 1"],
        ]

    def test_withdraw_twice_does_not_raise(self) -> None:
        with (
            patch("shutil.which", return_value="/usr/local/bin/terminal-notifier"),
            patch("subprocess.run", return_value=MagicMock(returncode=0)),
        ):
            withdraw_waiting(["s1"])
            withdraw_waiting(["s1"])

    def test_withdraw_noop_for_osascript_none_and_empty(self) -> None:
        with patch("shutil.which", side_effect=_which_only("osascript")), patch("subprocess.run") as mock_run:
            withdraw_waiting(["s1"])
        with (
            patch("shutil.which", return_value="/usr/local/bin/terminal-notifier"),
            patch("ring.notify.get_config", return_value=Config(notify_backend="none")),
            patch("subprocess.run") as mock_run_none,
        ):
            withdraw_waiting(["s1"])
        with (
            patch("shutil.which", return_value="/usr/local/bin/terminal-notifier"),
            patch("subprocess.run") as mock_run_empty,
        ):
            withdraw_waiting([])
        assert mock_run.call_count == mock_run_none.call_count == mock_run_empty.call_count == 0

    def test_withdraw_swallows_timeout(self) -> None:
        import subprocess

        with (
            patch("shutil.which", return_value="/usr/local/bin/terminal-notifier"),
            patch("subprocess.run", side_effect=subprocess.TimeoutExpired("terminal-notifier", 3)),
        ):
            withdraw_waiting(["s1"])
