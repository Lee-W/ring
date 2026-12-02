"""session 所在 terminal 的偵測與看板顯示標籤。

兩件事：

- :func:`detect_terminal_info`：hook 事件當下，從環境變數認出 terminal 種類與視窗識別碼
  （純函式，吃 ``Mapping``）。
- :func:`terminal_labels`：看板顯示用。輸入全部 session，輸出 ``session_id → 標籤``；同一種
  terminal 底下分得出兩個以上視窗／分頁時才加短後綴。

環境變數的取用依據（以一手來源為準，查不到的不用）：

- kitty：``KITTY_WINDOW_ID``、``KITTY_PID``（kitty 官方 glossary 有寫）。
- iTerm2：``ITERM_SESSION_ID``（iTerm2 執行檔內可見此字串；格式未以官方文件確認，
  所以只當不透明字串用，不解析）。
- tmux：``TMUX`` / ``TMUX_PANE``。
- Rex：``REX_BLOCK`` 或 ``TERM_PROGRAM=rex``。
- 其餘（Terminal.app、Ghostty、WezTerm、VS Code）只用 ``TERM_PROGRAM``（沿用
  ``agent_notify.detect_terminal`` 既有的對照）；它們的視窗識別變數沒有一手實據，
  不使用——同種多視窗時改靠 tty 區分。
"""

from __future__ import annotations

import os
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Protocol

from ring.agent_notify import detect_terminal

TMUX = "tmux"

# detect_terminal() 的回傳值 → 正規化 key。
_NORMALIZE = {
    "kitty": "kitty",
    "iTerm2": "iterm2",
    "Terminal": "apple_terminal",
    "ghostty": "ghostty",
    "WezTerm": "wezterm",
    "VS Code": "vscode",
}

_DISPLAY = {
    "kitty": "kitty",
    "iterm2": "iTerm2",
    "apple_terminal": "Terminal",
    "ghostty": "Ghostty",
    "wezterm": "WezTerm",
    "vscode": "VS Code",
    "rex": "Rex",
    TMUX: "tmux",
}

EMPTY_LABEL = "—"
TERMINAL_KEY_MAX = 64
TERMINAL_ID_MAX = 128
TERMINAL_LABEL_MAX = 16
SUFFIX_MAX = 8


class _HasTerminal(Protocol):
    session_id: str
    terminal: str
    terminal_id: str
    tty: str | None


def _clean(value: str, limit: int) -> str:
    """去掉不可列印字元（含換行、ESC）、頭尾空白，並設長度上限；來源是使用者環境，不可信。"""
    return "".join(ch for ch in value if ch.isprintable()).strip()[:limit]


def detect_terminal_info(env: Mapping[str, str] | None = None) -> tuple[str, str]:
    """從環境變數認出 ``(terminal, terminal_id)``；認不出的部分是空字串。

    在 tmux 裡一律回 ``("tmux", "")``：hook 當下環境裡的外層 terminal 變數可能是
    繼承來的舊值，不可靠，不猜。
    """
    env = os.environ if env is None else env
    if env.get("TMUX") or env.get("TMUX_PANE"):
        return TMUX, ""
    if env.get("REX_BLOCK"):
        return "rex", ""
    raw = detect_terminal(env)
    if not raw and env.get("ITERM_SESSION_ID"):
        raw = "iTerm2"
    terminal = _clean(_NORMALIZE.get(raw, raw), TERMINAL_KEY_MAX)
    terminal_id = ""
    if terminal == "kitty":
        wid = env.get("KITTY_WINDOW_ID", "").strip()
        pid = env.get("KITTY_PID", "").strip()
        terminal_id = f"{pid}:{wid}" if wid and pid else wid
    elif terminal == "iterm2":
        terminal_id = env.get("ITERM_SESSION_ID", "").strip()
    terminal_id = _clean(terminal_id, TERMINAL_ID_MAX)
    if not terminal:
        return "", ""
    return terminal, terminal_id


def terminal_display_name(terminal: str) -> str:
    """正規化 key → 人類可讀名稱；沒登錄的（TERM_PROGRAM 原值）原樣回傳。"""
    return _DISPLAY.get(terminal, terminal)


def _short_id(terminal: str, terminal_id: str) -> str:
    """id 中人看得懂的最短部分。"""
    if terminal == "kitty":
        return terminal_id.rsplit(":", 1)[-1]
    if terminal == "iterm2":
        head = terminal_id.split(":", 1)[0]
        return head if 0 < len(head) <= 8 else terminal_id[:8]
    return terminal_id[:8]


def _tty_short(tty: str | None) -> str:
    return Path(tty).name if tty else ""


def _discriminator(s: _HasTerminal) -> tuple[str, str]:
    """``(完整分辨鍵, 短後綴)``。tmux 的座標已在「去哪」欄，不拿 tty 區分。"""
    if s.terminal_id:
        return f"id:{s.terminal_id}", _short_id(s.terminal, s.terminal_id)
    if s.terminal != TMUX and s.tty:
        return f"tty:{s.tty}", _tty_short(s.tty)
    return "", ""


def _pick_suffixes(variants: dict[str, str]) -> dict[str, str]:
    """同種 terminal 內 ``分辨鍵 → 後綴``。依序試：短後綴 → 完整值 → 穩定序號。

    任一方案要同時滿足「彼此不同」與「不超過 SUFFIX_MAX」才採用；序號依排序後的完整
    分辨鍵編號（1 起），同一批輸入每次結果相同，且永遠滿足兩個條件。
    """
    full = {key: key.split(":", 1)[1] for key in variants}
    for scheme in (variants, full):
        if len(set(scheme.values())) == len(scheme) and all(len(v) <= SUFFIX_MAX for v in scheme.values()):
            return dict(scheme)
    return {key: str(i) for i, key in enumerate(sorted(variants), 1)}


def _parts(sessions: Sequence[_HasTerminal]) -> dict[str, tuple[str, str]]:
    """``session_id → (名稱, 後綴)``，都還沒截斷。是否顯示欄位、是否加後綴都以它為準。"""
    variants: dict[str, dict[str, str]] = {}  # terminal → {分辨鍵: 短後綴}
    keyless: set[str] = set()
    for s in sessions:
        if not s.terminal:
            continue
        key, short = _discriminator(s)
        if key:
            variants.setdefault(s.terminal, {})[key] = short
        else:
            keyless.add(s.terminal)
    suffixes = {t: _pick_suffixes(v) for t, v in variants.items()}
    parts: dict[str, tuple[str, str]] = {}
    for s in sessions:
        if not s.terminal:
            parts[s.session_id] = (EMPTY_LABEL, "")
            continue
        name = terminal_display_name(s.terminal)
        key = _discriminator(s)[0]
        # 兩個以上可分辨的視窗，或「有 id／tty 的」與「什麼都沒有的」並存，才需要後綴；
        # 沒有 id 的 session 用 tty 短名，tty 也沒有才留光禿名稱。
        needs = len(variants.get(s.terminal, {})) >= 2 or s.terminal in keyless
        parts[s.session_id] = (name, suffixes[s.terminal][key] if key and needs else "")
    return parts


def _join(name: str, suffix: str) -> str:
    return f"{name}:{suffix}" if suffix else name


def _ellipsize(text: str, limit: int = TERMINAL_LABEL_MAX) -> str:
    """任何參數組合都不回傳超過 ``limit``（且不超過 MAX）的字串。"""
    limit = max(0, min(limit, TERMINAL_LABEL_MAX))
    if len(text) <= limit:
        return text
    return text[: limit - 1] + "…" if limit > 0 else ""


def _fit(name: str, suffix: str) -> str:
    """只縮名稱，後綴整段保留。"""
    if not suffix:
        return _ellipsize(name)
    room = TERMINAL_LABEL_MAX - 1 - len(suffix)
    return f"{_ellipsize(name, room)}:{suffix}" if room > 0 else _ellipsize(_join(name, suffix))


def terminal_labels(sessions: Sequence[_HasTerminal]) -> dict[str, str]:
    """每個 session 的「終端」欄標籤（``session_id → 文字``）。

    - ``terminal`` 為空 → ``—``；
    - 同種 terminal 底下有兩個以上可區分的視窗／分頁 → ``名稱:後綴``；否則只有名稱。
    - 不變量：輸出長度皆 ≤ ``TERMINAL_LABEL_MAX``；截斷前不同的標籤，截斷後仍不同。
      截斷只縮名稱；縮完仍相撞的，退路是「開頭 + … + 序號」。
    """
    parts = _parts(sessions)
    fitted = {p: _fit(*p) for p in set(parts.values())}
    count: dict[str, int] = {}
    for text in fitted.values():
        count[text] = count.get(text, 0) + 1
    used = set(fitted.values())
    for part in sorted(p for p, text in fitted.items() if count[text] > 1):
        full = _join(*part)
        n = 1
        while True:
            tag = str(n)
            candidate = full[: TERMINAL_LABEL_MAX - 1 - len(tag)] + "…" + tag
            if candidate not in used:
                break
            n += 1
        used.add(candidate)
        fitted[part] = candidate
    return {sid: fitted[p] for sid, p in parts.items()}


def show_terminal_column(sessions: Sequence[_HasTerminal]) -> bool:
    """在場 session 的標籤有兩種以上不同值時才需要「終端」欄（以截斷前的值判斷）。"""
    return len(set(_parts(sessions).values())) > 1
