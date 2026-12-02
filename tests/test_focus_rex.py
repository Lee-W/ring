import json
import subprocess
from pathlib import Path

import pytest

from ring.focus import rex
from ring.registry import Session, Status


@pytest.mark.parametrize("remote_control", [True, False], ids=["remote-control-on", "remote-control-off"])
def test_rex_focus_matches_legacy_tty_to_local_block(monkeypatch: pytest.MonkeyPatch, remote_control: bool) -> None:
    calls: list[list[str]] = []
    socket_uri = (Path.home() / "Library/Application Support/rex/server.sock").as_uri().replace("file:", "unix:", 1)
    command = ["rex", "--server", socket_uri]
    command.append("--autostart=false")
    replies = {
        ("ps", "-t", "ttys015", "-o", "pid="): "55\n",
        (*command, "whoami", "--json"): json.dumps({"host_id": "local"}),
        (*command, "session", "ls", "--json"): json.dumps({"sessions": [{"session_id": "session:sample"}]}),
        (*command, "block", "ls", "-s", "session:sample", "--json"): json.dumps(
            {
                "blocks": [
                    {"block_id": "block:remote", "host_id": "remote"},
                    {"block_id": "block:other", "host_id": "local"},
                    {"block_id": "block:match", "host_id": "local"},
                ]
            }
        ),
        (*command, "block", "call", "-s", "session:sample", "-b", "block:other", "process"): json.dumps(
            {"child": {"pid": 54}}
        ),
        (*command, "block", "call", "-s", "session:sample", "-b", "block:match", "process"): json.dumps(
            {"child": {"pid": 55}}
        ),
        (*command, "block", "inspect", "-s", "session:sample", "--json", "block:match"): json.dumps(
            {"block": {"window_id": "window:target", "owner": "client:remote"}}
        ),
        (*command, "client", "ls", "--json"): json.dumps(
            {
                "clients": [
                    {
                        "client_id": "client:remote",
                        "connection_state": "connected",
                        "info": {"kind": "app", "platform": "macos"},
                        "principal": {"transport": "tcp"},
                    },
                    {
                        "client_id": "client:local",
                        "connection_state": "connected",
                        "info": {"kind": "app", "platform": "macos"},
                        "principal": {"transport": "unix"},
                    },
                ]
            }
        ),
        (*command, "block", "focus", "-s", "session:sample", "block:match"): "",
        ("/usr/bin/open", "-b", "com.superlogical.rex"): "",
    }

    def fake_run(args: list[str]) -> str:
        calls.append(args)
        return replies[tuple(args)]

    select_call = [
        *command,
        "--client",
        "client:local",
        "do",
        "session.select",
        "session_id=session:sample",
        "window_id=window:target",
    ]

    def fake_select(args: list[str]) -> subprocess.CompletedProcess[str]:
        assert args == select_call
        calls.append(args)
        return subprocess.CompletedProcess(args, int(not remote_control), "", "Rex.app is not accepting actions")

    monkeypatch.setattr(rex, "find_cli", lambda: "rex")
    monkeypatch.setattr(rex, "_run", fake_run)
    monkeypatch.setattr(rex, "_run_result", fake_select)
    session = Session("agent", "/x", Status.IDLE, 0, "", "hook", tty="/dev/ttys015")

    if not remote_control:
        assert rex.focuser.try_focus(session) == (
            False,
            "請在 Rex 的 Settings → General → Client Info 開啟 Remote Control",
        )
        assert calls[-1] == select_call
        return

    assert rex.focuser.try_focus(session) == (True, "Rex /dev/ttys015")
    assert calls[-3:] == [
        select_call,
        [*command, "block", "focus", "-s", "session:sample", "block:match"],
        ["/usr/bin/open", "-b", "com.superlogical.rex"],
    ]
