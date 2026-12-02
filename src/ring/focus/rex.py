"""透過本機 Rex CLI，依控制終端定位 Rex 分割窗格。"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from ring.i18n import gettext as _

if TYPE_CHECKING:
    from ring.registry import Session

_BUNDLE_CLI = Path("/Applications/Rex.app/Contents/Helpers/Rex Server.rex/Contents/MacOS/rex")
_SOCKET = Path("Library/Application Support/rex/server.sock")


def find_cli() -> str | None:
    if sys.platform != "darwin":
        return None
    return shutil.which("rex") or (str(_BUNDLE_CLI) if _BUNDLE_CLI.is_file() else None)


def _run_result(args: list[str]) -> subprocess.CompletedProcess[str] | None:
    try:
        return subprocess.run(args, capture_output=True, text=True, timeout=3)
    except (OSError, subprocess.SubprocessError):
        return None


def _run(args: list[str]) -> str | None:
    result = _run_result(args)
    return result.stdout if result is not None and result.returncode == 0 else None


def _read_json(args: list[str]) -> dict[str, object]:
    output = _run(args)
    if output is None:
        return {}
    try:
        data = json.loads(output)
    except json.JSONDecodeError:
        return {}
    return data if isinstance(data, dict) else {}


@dataclass(frozen=True)
class RexBlock:
    command: tuple[str, ...]
    session_id: str
    block_id: str

    def run(self, action: str, *args: str) -> str | None:
        return _run([*self.command, "block", action, "-s", self.session_id, "-b", self.block_id, *args])

    def read(self, method: str, *args: str) -> dict[str, object]:
        return _read_json([*self.command, "block", "call", "-s", self.session_id, "-b", self.block_id, method, *args])


def resolve_block(tty: str) -> RexBlock | None:
    """比對 Rex 回傳的本機程序 PID 與 tty，舊 session 只要有 tty 就能定位。"""
    executable = find_cli()
    if not executable or not tty:
        return None
    # 強制連本機 socket，避免拿遠端 Rex 的 PID 比對本機程序。
    server = (Path.home() / _SOCKET).as_uri().replace("file:", "unix:", 1)
    command = (executable, "--server", server, "--autostart=false")
    host_id = _read_json([*command, "whoami", "--json"]).get("host_id")
    if not host_id:
        return None
    pids_output = _run(["ps", "-t", Path(tty).name, "-o", "pid="])
    if not pids_output:
        return None
    pids = {int(pid) for pid in pids_output.split() if pid.isdecimal()}
    sessions = _read_json([*command, "session", "ls", "--json"]).get("sessions")
    if not isinstance(sessions, list):
        return None
    for session in sessions:
        session_id = session.get("session_id") if isinstance(session, dict) else None
        if not isinstance(session_id, str) or not session_id.startswith("session:"):
            continue
        blocks = _read_json([*command, "block", "ls", "-s", session_id, "--json"]).get("blocks")
        if not isinstance(blocks, list):
            continue
        for block in blocks:
            if not isinstance(block, dict) or block.get("host_id") != host_id:
                continue
            block_id = block.get("block_id")
            if not isinstance(block_id, str) or not block_id.startswith("block:"):
                continue
            target = RexBlock(command, session_id, block_id)
            process = target.read("process")
            for key in ("child", "foreground"):
                entry = process.get(key)
                pid = entry.get("pid") if isinstance(entry, dict) else None
                if isinstance(pid, int) and pid in pids:
                    return target
    return None


def _find_local_app(command: tuple[str, ...], owner: object) -> str | None:
    clients = _read_json([*command, "client", "ls", "--json"]).get("clients")
    if not isinstance(clients, list):
        return None
    local_apps: list[str] = []
    for client in clients:
        if not isinstance(client, dict) or client.get("connection_state") != "connected":
            continue
        client_id, info, principal = client.get("client_id"), client.get("info"), client.get("principal")
        if (
            isinstance(client_id, str)
            and client_id.startswith("client:")
            and isinstance(info, dict)
            and info.get("kind") == "app"
            and info.get("platform") == "macos"
            and isinstance(principal, dict)
            and principal.get("transport") == "unix"
        ):
            if client_id == owner:
                return client_id
            local_apps.append(client_id)
    return local_apps[0] if len(local_apps) == 1 else None


class RexFocuser:
    name = "Rex"

    def try_focus(self, session: Session) -> tuple[bool, str] | None:
        target = resolve_block(session.tty) if session.tty else None
        if target is None:
            return None
        block = _read_json(
            [*target.command, "block", "inspect", "-s", target.session_id, "--json", target.block_id]
        ).get("block")
        if not isinstance(block, dict):
            return False, _("Rex 找不到這個窗格所在的分頁")
        window_id = block.get("window_id")
        if not isinstance(window_id, str) or not window_id.startswith("window:"):
            return False, _("Rex 找不到這個窗格所在的分頁")
        client_id = _find_local_app(target.command, block.get("owner"))
        if client_id is None:
            return False, _("Rex 找不到已連線的本機應用程式")
        # block focus 只更新伺服器狀態。先請本機 app 顯示分頁，再聚焦指定的分割窗格。
        selected = _run_result(
            [
                *target.command,
                "--client",
                client_id,
                "do",
                "session.select",
                f"session_id={target.session_id}",
                f"window_id={window_id}",
            ]
        )
        if selected is None or selected.returncode != 0:
            if selected is not None and "not accepting actions" in selected.stderr:
                return False, _("請在 Rex 的 Settings → General → Client Info 開啟 Remote Control")
            return False, _("Rex 應用程式無法切換分頁")
        result = _run([*target.command, "block", "focus", "-s", target.session_id, target.block_id])
        if result is None:
            return False, "block focus failed"
        if _run(["/usr/bin/open", "-b", "com.superlogical.rex"]) is None:
            return False, "app activation failed"
        return True, f"{self.name} {session.tty}"


focuser = RexFocuser()
