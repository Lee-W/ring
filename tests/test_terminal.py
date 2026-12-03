"""terminal 偵測、顯示標籤與「終端」欄開關。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from rich.console import Console
from textual.widgets import DataTable

from ring import hook, registry, sources, tui
from ring.cli import _render_plain, _rich_renderable, render_json
from ring.i18n import set_lang
from ring.registry import Session, Status
from ring.terminal import TERMINAL_LABEL_MAX, detect_terminal_info, show_terminal_column, terminal_labels


@pytest.mark.parametrize(
    ("env", "expected"),
    [
        ({"KITTY_WINDOW_ID": "3", "KITTY_PID": "999"}, ("kitty", "999:3")),
        ({"KITTY_WINDOW_ID": "3"}, ("kitty", "3")),
        ({"TERM": "xterm-kitty"}, ("kitty", "")),
        (
            {"TERM_PROGRAM": "iTerm.app", "ITERM_SESSION_ID": "w0t1p0:ABC-123"},
            ("iterm2", "w0t1p0:ABC-123"),
        ),
        ({"ITERM_SESSION_ID": "w0t0p0:XYZ"}, ("iterm2", "w0t0p0:XYZ")),
        ({"TERM_PROGRAM": "Apple_Terminal", "TERM_SESSION_ID": "UUID"}, ("apple_terminal", "")),
        ({"TERM_PROGRAM": "ghostty"}, ("ghostty", "")),
        ({"TERM_PROGRAM": "WezTerm"}, ("wezterm", "")),
        ({"TERM_PROGRAM": "vscode"}, ("vscode", "")),
        ({"REX_BLOCK": "block:xyz"}, ("rex", "")),
        ({"TERM_PROGRAM": "rex"}, ("rex", "")),
        ({"TERM_PROGRAM": "SomeTerm"}, ("SomeTerm", "")),
        # tmux 內：外層變數不可靠，一律 tmux、不帶 id
        ({"TMUX": "/tmp/tmux-1/default,1,0", "KITTY_WINDOW_ID": "3", "TERM_PROGRAM": "vscode"}, ("tmux", "")),
        ({"TMUX_PANE": "%1", "TERM_PROGRAM": "iTerm.app"}, ("tmux", "")),
        ({}, ("", "")),
    ],
)
def test_detect_terminal_info(env: dict[str, str], expected: tuple[str, str]) -> None:
    assert detect_terminal_info(env) == expected


def _s(sid: str, terminal: str = "", terminal_id: str = "", tty: str | None = None) -> Session:
    return Session(
        sid, "/x/" + sid, Status.WORKING, 0.0, "-", "hook", tty=tty, terminal=terminal, terminal_id=terminal_id
    )


def test_labels_single_terminal_has_no_suffix() -> None:
    labels = terminal_labels([_s("a", "kitty", "1:3"), _s("b", "kitty", "1:3")])
    assert labels == {"a": "kitty", "b": "kitty"}
    assert show_terminal_column([_s("a", "kitty", "1:3"), _s("b", "kitty", "1:3")]) is False


def test_labels_multiple_terminals() -> None:
    ss = [_s("a", "kitty", "1:3"), _s("b", "iterm2", "w0t0p0:U"), _s("c", "vscode"), _s("d", "tmux")]
    assert terminal_labels(ss) == {"a": "kitty", "b": "iTerm2", "c": "VS Code", "d": "tmux"}
    assert show_terminal_column(ss) is True


def test_labels_same_terminal_multiple_windows_get_suffix() -> None:
    ss = [
        _s("a", "kitty", "1:3"),
        _s("b", "kitty", "1:7"),
        _s("c", "iterm2", "w0t0p0:U1"),
        _s("d", "iterm2", "w1t0p0:U2"),
    ]
    assert terminal_labels(ss) == {"a": "kitty", "b": "kitty", "c": "iTerm2:w0", "d": "iTerm2:w1"}


def test_pick_suffixes_short_collision_falls_back_to_full_value() -> None:
    from ring.terminal import _pick_suffixes

    assert _pick_suffixes({"id:1:3": "3", "id:2:3": "3"}) == {"id:1:3": "1:3", "id:2:3": "2:3"}


def test_labels_without_id_never_get_tty_suffix() -> None:
    ss = [_s("a", "ghostty", tty="/dev/ttys003"), _s("b", "ghostty", tty="/dev/ttys004")]
    assert terminal_labels(ss) == {"a": "Ghostty", "b": "Ghostty"}
    same = [_s("a", "ghostty", tty="/dev/ttys003"), _s("b", "ghostty", tty="/dev/ttys003")]
    assert terminal_labels(same) == {"a": "Ghostty", "b": "Ghostty"}
    rex = [_s("a", "rex", tty="/dev/ttys003"), _s("b", "rex", tty="/dev/ttys004")]
    assert terminal_labels(rex) == {"a": "Rex", "b": "Rex"}


def test_labels_tmux_never_split_by_tty() -> None:
    ss = [_s("a", "tmux", tty="/dev/ttys003"), _s("b", "tmux", tty="/dev/ttys004")]
    assert terminal_labels(ss) == {"a": "tmux", "b": "tmux"}


def test_labels_empty_terminal_uses_dash_but_does_not_trigger_column() -> None:
    ss = [_s("a"), _s("b", "kitty", "1:3")]
    assert terminal_labels(ss) == {"a": "—", "b": "kitty"}
    assert show_terminal_column(ss) is False
    assert show_terminal_column([_s("a"), _s("b", "kitty", "1:3"), _s("c", "iterm2", "w0t0p0:U")]) is True
    assert show_terminal_column([_s("a"), _s("b")]) is False
    assert show_terminal_column([]) is False


def test_column_hidden_for_single_terminal_many_tabs() -> None:
    ss = [_s(f"s{i}", "iterm2", f"w0t{i}p0:U{i}") for i in range(10)]
    assert show_terminal_column(ss) is False
    assert set(terminal_labels(ss).values()) == {"iTerm2"}


def test_column_hidden_for_single_terminal_many_windows() -> None:
    groups = [
        [_s("a", "iterm2", "w0t0p0:U1"), _s("b", "iterm2", "w1t0p0:U2")],
        [_s("a", "kitty", "1:3"), _s("b", "kitty", "1:7")],
        [_s("a", "ghostty", tty="/dev/ttys003"), _s("b", "ghostty", tty="/dev/ttys004")],
    ]
    assert [show_terminal_column(g) for g in groups] == [False, False, False]


def test_column_shown_for_two_terminal_kinds() -> None:
    pairs = [
        [_s("a", "iterm2", "w0t0p0:U"), _s("b", "kitty", "1:3")],
        [_s("a", "kitty", "1:3"), _s("b", "tmux")],
        [_s("a", "tmux"), _s("b", "rex")],
        [_s("a", "iterm2", "w0t0p0:U"), _s("b", "SomeTerm")],
    ]
    assert [show_terminal_column(p) for p in pairs] == [True, True, True, True]


def test_iterm_window_index_parse() -> None:
    from ring.terminal import _iterm_window

    assert _iterm_window("w0t7p0:UUID") == "w0"
    assert _iterm_window("w12t0p3:X") == "w12"
    assert _iterm_window("w1t0p0:X") != _iterm_window("w10t0p0:X")
    for bad in ("abc", "", "w0:X", "w0t0:X", "xw0t0p0:X"):
        assert _iterm_window(bad) == ""
    ss = [_s("a", "iterm2", "w1t0p0:X"), _s("b", "iterm2", "w10t0p0:X")]
    assert terminal_labels(ss) == {"a": "iTerm2:w1", "b": "iTerm2:w10"}


def test_iterm_same_window_tabs_share_label() -> None:
    ss = [_s("a", "iterm2", "w0t0p0:A"), _s("b", "iterm2", "w0t1p0:B"), _s("c", "iterm2", "w1t0p0:C")]
    assert terminal_labels(ss) == {"a": "iTerm2:w0", "b": "iTerm2:w0", "c": "iTerm2:w1"}


# ----------------------------------------------------------------------------- render
def _mixed() -> list[Session]:
    return [_s("a", "kitty", "1:3"), _s("b", "iterm2", "w0t0p0:U")]


def test_plain_terminal_column_only_when_requested() -> None:
    set_lang("zh-Hant")
    ss = _mixed()
    assert "終端" not in _render_plain(ss, show_legend=False, show_tool=False)
    out = _render_plain(ss, show_legend=False, show_tool=False, show_terminal=True)
    assert "終端" in out and "kitty" in out and "iTerm2" in out


def test_rich_terminal_column_only_when_requested() -> None:
    set_lang("zh-Hant")

    def render(show_terminal: bool) -> str:
        console = Console(width=200, record=True, force_terminal=False)
        console.print(_rich_renderable(_mixed(), show_legend=False, show_tool=False, show_terminal=show_terminal))
        return console.export_text()

    assert "終端" not in render(False)
    out = render(True)
    assert "終端" in out and "kitty" in out and "iTerm2" in out


def test_json_always_has_terminal_fields(monkeypatch: pytest.MonkeyPatch) -> None:
    from ring import cli

    monkeypatch.setattr(cli, "running_agent_pids", lambda: [])
    monkeypatch.setattr(cli, "load_labels", dict)
    data = json.loads(render_json([_s("a", "kitty", "1:3"), _s("b")]))
    by_id = {s["session_id"]: s for s in data["sessions"]}
    assert (by_id["a"]["terminal"], by_id["a"]["terminal_id"]) == ("kitty", "1:3")
    assert (by_id["b"]["terminal"], by_id["b"]["terminal_id"]) == ("", "")


@pytest.mark.asyncio
async def test_tui_terminal_column_appears_and_disappears(monkeypatch: pytest.MonkeyPatch) -> None:
    state = {"sessions": [_s("a", "kitty", "1:3"), _s("b", "kitty", "1:3")]}
    monkeypatch.setattr(tui, "board", lambda show_all: state["sessions"])
    monkeypatch.setattr(tui, "running_agent_pids", lambda: [1])
    app = tui.RingApp(lang="en")
    async with app.run_test():
        table = app.query_one(DataTable)
        assert len(table.columns) == 6  # 全同一個 terminal → 無終端欄

        state["sessions"] = _mixed()
        app._reload()
        await app.workers.wait_for_complete()
        assert len(table.columns) == 7
        assert "kitty" in [str(c) for c in table.get_row_at(0)]

        state["sessions"] = [_s("a", "kitty", "1:3")]
        app._reload()
        await app.workers.wait_for_complete()
        assert len(table.columns) == 6


# ----------------------------------------------------------------------------- hook / registry / merge
@pytest.fixture
def reg(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    monkeypatch.setattr(hook, "RING_REGISTRY", tmp_path)
    monkeypatch.setattr(registry, "RING_REGISTRY", tmp_path)
    monkeypatch.setattr(registry, "background_agent_session_ids", set)
    for key in ("TMUX", "TMUX_PANE", "KITTY_WINDOW_ID", "KITTY_PID", "ITERM_SESSION_ID", "TERM_PROGRAM"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("TERM", "xterm-256color")
    return tmp_path


def _record(event: str, **extra: str) -> dict[str, Any]:
    hook._record_session_state({"session_id": "s1", "cwd": "/w", "hook_event_name": event, **extra}, "claude-code")
    row: dict[str, Any] = json.loads((registry.RING_REGISTRY / "s1.json").read_text())
    return row


def test_hook_writes_terminal_and_keeps_it_when_undetectable(monkeypatch: pytest.MonkeyPatch, reg: Path) -> None:
    monkeypatch.setenv("KITTY_WINDOW_ID", "3")
    monkeypatch.setenv("KITTY_PID", "99")
    row = _record("PreToolUse")
    assert (row["terminal"], row["terminal_id"]) == ("kitty", "99:3")

    monkeypatch.delenv("KITTY_WINDOW_ID")
    monkeypatch.delenv("KITTY_PID")
    row = _record("PostToolUse")
    assert (row["terminal"], row["terminal_id"]) == ("kitty", "99:3")


def test_subagent_event_keeps_previous_terminal(monkeypatch: pytest.MonkeyPatch, reg: Path) -> None:
    monkeypatch.setenv("KITTY_WINDOW_ID", "3")
    _record("PreToolUse")
    monkeypatch.delenv("KITTY_WINDOW_ID")
    monkeypatch.setenv("TERM_PROGRAM", "vscode")
    row = _record("PostToolUse", agent_id="bg-1")
    assert (row["terminal"], row["terminal_id"]) == ("kitty", "3")


def test_hook_without_any_terminal_omits_keys(reg: Path) -> None:
    row = _record("Stop")
    assert "terminal" not in row


def test_registry_reads_terminal_and_old_rows_without_keys(reg: Path) -> None:
    (reg / "new.json").write_text(
        json.dumps({"session_id": "new", "status": "idle", "terminal": "kitty", "terminal_id": "1:3"})
    )
    (reg / "old.json").write_text(json.dumps({"session_id": "old", "status": "idle"}))
    got = {s.session_id: s for s in registry._hook_sessions(procs=[])}
    assert (got["new"].terminal, got["new"].terminal_id) == ("kitty", "1:3")
    assert (got["old"].terminal, got["old"].terminal_id) == ("", "")


def test_merge_duplicate_session_keeps_terminal_fields() -> None:
    from dataclasses import replace

    current = Session(
        "s1",
        "/w",
        Status.WAITING,
        10.0,
        "x",
        "hook",
        tty="/dev/ttys001",
        terminal="kitty",
        terminal_id="1:3",
        provider="claude-code",
        waiting_kind="permission",
    )
    scan = Session("s1", "/w", Status.WORKING, 20.0, "y", "scan", provider="claude-code", _tail_kind="working")
    merged = sources._merge_duplicate_session(replace(current), scan)
    assert merged.source == "scan"
    assert (merged.terminal, merged.terminal_id, merged.tty) == ("kitty", "1:3", "/dev/ttys001")


# ----------------------------------------------------------------------------- review fixes
@pytest.mark.parametrize(
    "env",
    [
        {"TERM_PROGRAM": "x[/red]y\nz\x1b[31m"},
        {"TERM_PROGRAM": "A" * 500},
    ],
)
def test_detect_sanitizes_terminal_name(env: dict[str, str]) -> None:
    terminal, _ = detect_terminal_info(env)
    assert terminal.isprintable() and "\n" not in terminal and "\x1b" not in terminal
    assert len(terminal) <= 64


def test_detect_sanitizes_terminal_id_and_empty_after_clean() -> None:
    _, tid = detect_terminal_info({"KITTY_WINDOW_ID": "3\n\x1b[0m" + "9" * 500})
    assert tid.isprintable() and len(tid) <= 128
    assert detect_terminal_info({"TERM_PROGRAM": "\x1b\n\t"}) == ("", "")
    assert detect_terminal_info({"KITTY_WINDOW_ID": "\x1b\n"}) == ("kitty", "")


def test_rich_and_plain_render_markup_like_label_without_error() -> None:
    set_lang("zh-Hant")
    ss = [_s("a", "x[/red]y"), _s("b", "kitty", "1:3")]
    console = Console(width=200, record=True, force_terminal=False)
    console.print(_rich_renderable(ss, show_legend=False, show_tool=False, show_terminal=True))
    assert "x[/red]y" in console.export_text()
    assert "x[/red]y" in _render_plain(ss, show_legend=False, show_tool=False, show_terminal=True)


@pytest.mark.asyncio
async def test_tui_renders_markup_like_label_literally(monkeypatch: pytest.MonkeyPatch) -> None:
    ss = [_s("a", "x[/red]y"), _s("b", "kitty", "1:3")]
    monkeypatch.setattr(tui, "board", lambda show_all: ss)
    monkeypatch.setattr(tui, "running_agent_pids", lambda: [1])
    app = tui.RingApp(lang="en")
    async with app.run_test():
        cells = [str(c) for c in app.query_one(DataTable).get_row_at(0)]
        assert "x[/red]y" in cells


def test_labels_differing_only_after_truncation_stay_distinct_and_column_shows() -> None:
    ss = [_s("a", "A" * 20 + "x"), _s("b", "A" * 20 + "y")]
    assert show_terminal_column(ss) is True
    labels = terminal_labels(ss)
    assert labels["a"] != labels["b"]
    assert all(len(v) <= 16 for v in labels.values())


def test_fit_keeps_suffix_when_name_truncated() -> None:
    from ring.terminal import _fit

    fitted = _fit("B" * 30, "w1")
    assert fitted.endswith(":w1") and len(fitted) <= TERMINAL_LABEL_MAX


def test_hook_keeps_previous_id_when_same_terminal_has_no_id_now(monkeypatch: pytest.MonkeyPatch, reg: Path) -> None:
    monkeypatch.setenv("KITTY_WINDOW_ID", "3")
    monkeypatch.setenv("KITTY_PID", "99")
    _record("PreToolUse")
    monkeypatch.delenv("KITTY_WINDOW_ID")
    monkeypatch.delenv("KITTY_PID")
    monkeypatch.setenv("TERM", "xterm-kitty")
    row = _record("PostToolUse")
    assert (row["terminal"], row["terminal_id"]) == ("kitty", "99:3")


def test_hook_drops_previous_id_when_terminal_kind_changes(monkeypatch: pytest.MonkeyPatch, reg: Path) -> None:
    monkeypatch.setenv("KITTY_WINDOW_ID", "3")
    _record("PreToolUse")
    monkeypatch.delenv("KITTY_WINDOW_ID")
    monkeypatch.setenv("TERM_PROGRAM", "ghostty")
    row = _record("PostToolUse")
    assert row["terminal"] == "ghostty" and "terminal_id" not in row


def test_labels_iterm_window_and_unparsable_id_mix() -> None:
    ss = [_s("a", "iterm2", "w0t0p0:A"), _s("b", "iterm2", "abc"), _s("c", "iterm2", "w1t0p0:C"), _s("d", "iterm2")]
    assert terminal_labels(ss) == {"a": "iTerm2:w0", "b": "iTerm2", "c": "iTerm2:w1", "d": "iTerm2"}


def test_labels_iterm_unparsable_ids_only_stay_bare() -> None:
    ss = [_s("a", "iterm2", "abc"), _s("b", "iterm2")]
    assert terminal_labels(ss) == {"a": "iTerm2", "b": "iTerm2"}


def test_labels_tmux_not_split_even_with_ids_mixed() -> None:
    ss = [_s("a", "tmux", "x"), _s("b", "tmux", tty="/dev/ttys009")]
    assert terminal_labels(ss)["b"] == "tmux"


# ----------------------------------------------------------------------------- N1：長度與可分辨不變量
def test_serial_suffix_used_when_short_and_full_suffixes_are_too_long() -> None:
    from ring.terminal import _pick_suffixes

    long_a, long_b = "id:" + "X" * 30 + "1", "id:" + "X" * 30 + "2"
    assert _pick_suffixes({long_a: "XXXXXXXX", long_b: "XXXXXXXX"}) == {long_a: "1", long_b: "2"}


def test_unknown_long_names_differing_in_the_middle_get_fallback_serial() -> None:
    ss = [_s("a", "N" * 10 + "a" + "N" * 30), _s("b", "N" * 10 + "b" + "N" * 30)]
    labels = terminal_labels(ss)
    assert max(len(v) for v in labels.values()) <= TERMINAL_LABEL_MAX
    assert labels["a"] != labels["b"]


def test_ellipsize_never_exceeds_limit() -> None:
    from ring.terminal import _ellipsize

    for limit in (-5, 0, 1, 2, 16, 99):
        for text in ("", "a", "x" * 50):
            assert len(_ellipsize(text, limit)) <= TERMINAL_LABEL_MAX
            assert len(_ellipsize(text, limit)) <= max(limit, 0) or len(text) <= max(limit, 0)


def test_label_invariants_hold_for_random_inputs() -> None:
    import random

    rng = random.Random(20261201)
    kinds = ["kitty", "iterm2", "ghostty", "wezterm", "tmux", "vscode", "", "apple_terminal"]
    pieces = ["a", "U", "w0t0p0:", "0", "Z" * 9, "/dev/ttys", "X" * 25]

    def word() -> str:
        return "".join(rng.choice(pieces) for _ in range(rng.randint(0, 6)))

    for _ in range(300):
        ss: list[Session] = []
        for i in range(rng.randint(1, 40)):
            base = rng.choice(kinds)
            terminal = base if rng.random() < 0.8 else base + word()  # 偶爾長名稱／只差中段的名稱
            ss.append(
                _s(
                    f"s{i}",
                    terminal,
                    word() if rng.random() < 0.6 else "",
                    tty=f"/dev/ttys{rng.randint(0, 99):03d}" if rng.random() < 0.5 else None,
                )
            )
        labels = terminal_labels(ss)
        assert all(len(v) <= TERMINAL_LABEL_MAX for v in labels.values())
        # I2：截斷前不同 → 截斷後不同
        from ring.terminal import _join, _parts

        parts = _parts(ss)
        before: dict[str, str] = {}
        for sid, part in parts.items():
            assert before.setdefault(labels[sid], _join(*part)) == _join(*part)
