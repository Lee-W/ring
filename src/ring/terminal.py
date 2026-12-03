"""session 所在 terminal 的偵測與看板顯示標籤。

兩件事：

- :func:`detect_terminal_info`：hook 事件當下，從環境變數認出 terminal 種類與視窗識別碼
  （純函式，吃 ``Mapping``）。
- :func:`terminal_labels`：看板顯示用。輸入全部 session，輸出 ``session_id → 標籤``；同一種
  terminal 底下分得出兩個以上視窗時才加短後綴；後綴只有 iTerm2 有。

環境變數的取用依據（以一手來源為準，查不到的不用）：

- kitty：``KITTY_WINDOW_ID``、``KITTY_PID``（kitty 官方 glossary 有寫）。
- iTerm2：``ITERM_SESSION_ID``（iTerm2 執行檔內可見此字串；格式未以官方文件確認，
  只有本機一個實測樣本 ``w0t7p0:<UUID>``）。顯示時只解析開頭的 ``w<N>`` 當視窗索引，
  其餘不解析；解析不出就不加後綴。
- tmux：``TMUX`` / ``TMUX_PANE``。
- Rex：``REX_BLOCK`` 或 ``TERM_PROGRAM=rex``。
- 其餘（Terminal.app、Ghostty、WezTerm、VS Code）只用 ``TERM_PROGRAM``（沿用
  ``agent_notify.detect_terminal`` 既有的對照）；它們的視窗識別變數沒有一手實據，
  不使用；也不用 tty 區分（tty 是分頁／pane 層級，不是視窗），只顯示名稱。
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping, Sequence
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


_ITERM_WINDOW = re.compile(r"^(w\d+)t\d+p\d+:")


def _iterm_window(terminal_id: str) -> str:
    """iTerm2 ``ITERM_SESSION_ID`` 開頭的視窗索引 ``w<N>``；格式不符回空字串。"""
    match = _ITERM_WINDOW.match(terminal_id)
    return match.group(1) if match else ""


def _discriminator(s: _HasTerminal) -> tuple[str, str]:
    """``(完整分辨鍵, 短後綴)``。只有 iTerm2 以視窗索引區分；其餘 terminal 不加後綴。"""
    if s.terminal == "iterm2":
        window = _iterm_window(s.terminal_id)
        if window:
            return f"id:{window}", window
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
        # 兩個以上可分辨的視窗，或「有視窗鍵的」與「沒有的」並存，才需要後綴；
        # 沒有視窗鍵的留光禿名稱。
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
    - 只有 iTerm2 底下有兩個以上不同視窗 → ``名稱:w<N>``；其餘一律只有名稱。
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
    """在場 session 的非空 ``terminal`` 有兩種以上不同值時才需要「終端」欄。

    空 terminal（顯示 ``—``）不算一種；與後綴無關，以截斷前的原始值判斷。
    """
    return len({s.terminal for s in sessions if s.terminal}) >= 2
