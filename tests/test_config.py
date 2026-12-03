import tomllib
from pathlib import Path

import pytest

from ring.config import Config, ConfigError, dump_toml, load, set_value


def test_missing_file_returns_defaults(tmp_path: Path) -> None:
    assert load(tmp_path / "nope.toml") == Config()


def test_parses_values(tmp_path: Path) -> None:
    p = tmp_path / "config.toml"
    p.write_text(
        'lang = "en"\n'
        "interval = 1.5\n"
        "show_all = true\n"
        "working_threshold_seconds = 30\n"
        "notify_sound = false\n"
        'notify_sound_name = "Ping"\n'
        "notify_ignore_dnd = true\n"
        "notify_repeat_seconds = [10, 20, 60]\n"
        "notify_repeat_max = 0\n"
        'focusers = ["Terminal", "iTerm2"]\n'
    )
    cfg = load(p)
    assert cfg.lang == "en"
    assert cfg.interval == 1.5
    assert cfg.show_all is True
    assert cfg.working_threshold_seconds == 30
    assert cfg.notify_sound is False
    assert cfg.notify_sound_name == "Ping"
    assert cfg.notify_ignore_dnd is True
    assert cfg.notify_repeat_seconds == (10, 20, 60)
    assert cfg.notify_repeat_max == 0
    assert cfg.focusers == ("Terminal", "iTerm2")


def test_waiting_cooldown_seconds_parses_and_defaults(tmp_path: Path) -> None:
    p = tmp_path / "config.toml"
    p.write_text("waiting_cooldown_seconds = 60\n")
    assert load(p).waiting_cooldown_seconds == 60
    # 沒設 → 預設 180（非 0），確保新使用者一開始就有冷卻期保護，不是要手動開啟。
    assert load(tmp_path / "nope.toml").waiting_cooldown_seconds == 180


def test_waiting_cooldown_seconds_negative_clamped_to_zero(tmp_path: Path) -> None:
    p = tmp_path / "config.toml"
    p.write_text("waiting_cooldown_seconds = -5\n")
    assert load(p).waiting_cooldown_seconds == 0


def test_notify_debounce_seconds_defaults_to_zero(tmp_path: Path) -> None:
    """沒設 → 預設 0（關閉，向後相容：每次轉入都各自發）。"""
    assert load(tmp_path / "nope.toml").notify_debounce_seconds == 0


def test_notify_debounce_seconds_parses_positive(tmp_path: Path) -> None:
    p = tmp_path / "config.toml"
    p.write_text("notify_debounce_seconds = 5\n")
    assert load(p).notify_debounce_seconds == 5


def test_notify_debounce_seconds_negative_clamped_to_zero(tmp_path: Path) -> None:
    p = tmp_path / "config.toml"
    p.write_text("notify_debounce_seconds = -5\n")
    assert load(p).notify_debounce_seconds == 0


def test_notify_debounce_seconds_bad_type_falls_back_to_zero(tmp_path: Path) -> None:
    p = tmp_path / "config.toml"
    p.write_text('notify_debounce_seconds = "soon"\n')
    assert load(p).notify_debounce_seconds == 0


def test_notify_backend_parses_valid(tmp_path: Path) -> None:
    p = tmp_path / "config.toml"
    p.write_text('notify_backend = "osascript"\n')
    assert load(p).notify_backend == "osascript"


def test_notify_backend_accepts_any_name(tmp_path: Path) -> None:
    """後端名稱由 notify registry 決定，config 不寫死——任意名稱原樣保留（執行期才退回 auto）。"""
    p = tmp_path / "config.toml"
    p.write_text('notify_backend = "notify-send"\n')
    assert load(p).notify_backend == "notify-send"


def test_notify_backend_non_string_falls_back_to_auto(tmp_path: Path) -> None:
    p = tmp_path / "config.toml"
    p.write_text("notify_backend = 123\n")
    assert load(p).notify_backend == "auto"


def test_bad_types_fall_back_to_defaults(tmp_path: Path) -> None:
    p = tmp_path / "config.toml"
    p.write_text('interval = "fast"\nfocusers = "nope"\n')
    cfg = load(p)
    assert cfg.interval == Config().interval
    assert cfg.focusers == ()
    assert cfg.notify_repeat_seconds == Config().notify_repeat_seconds


def test_invalid_toml_returns_defaults(tmp_path: Path) -> None:
    p = tmp_path / "config.toml"
    p.write_text("[unclosed")
    assert load(p) == Config()


def test_colors_merge_over_defaults(tmp_path: Path) -> None:
    p = tmp_path / "config.toml"
    p.write_text('[colors]\nwaiting = "magenta"\n')
    cfg = load(p)
    assert cfg.colors["waiting"] == "magenta"  # 覆寫
    assert cfg.colors["working"] == "green"  # 未覆寫 → 預設


def test_colors_default_when_absent(tmp_path: Path) -> None:
    assert load(tmp_path / "none.toml").colors["waiting"] == "bold red"


# --------------------------------------------------------------------------- set_value / dump_toml


def test_set_value_coerces_types(tmp_path: Path) -> None:
    p = tmp_path / "config.toml"
    set_value("interval", "1.5", p)
    set_value("show_all", "true", p)
    set_value("notify_ignore_dnd", "true", p)
    set_value("notify_repeat_max", "5", p)
    set_value("notify_repeat_seconds", "10, 20, 30", p)
    set_value("waiting_cooldown_seconds", "90", p)
    set_value("focusers", "tmux, iTerm2", p)
    cfg = load(p)
    assert cfg.interval == 1.5
    assert cfg.show_all is True
    assert cfg.notify_ignore_dnd is True
    assert cfg.notify_repeat_max == 5
    assert cfg.notify_repeat_seconds == (10, 20, 30)
    assert cfg.waiting_cooldown_seconds == 90
    assert cfg.focusers == ("tmux", "iTerm2")


def test_set_value_preserves_other_keys(tmp_path: Path) -> None:
    p = tmp_path / "config.toml"
    p.write_text('notify_backend = "osascript"\n')
    set_value("interval", "3", p)
    raw = tomllib.loads(p.read_text())
    assert raw["notify_backend"] == "osascript"  # 沒被洗掉
    assert raw["interval"] == 3


def test_set_value_colors_dotted_key(tmp_path: Path) -> None:
    p = tmp_path / "config.toml"
    set_value("colors.waiting", "bold magenta", p)
    assert load(p).colors["waiting"] == "bold magenta"


def test_set_value_unknown_key_raises(tmp_path: Path) -> None:
    with pytest.raises(ConfigError):
        set_value("bogus", "x", tmp_path / "config.toml")


def test_set_value_bad_value_raises(tmp_path: Path) -> None:
    with pytest.raises(ConfigError):
        set_value("interval", "not-a-number", tmp_path / "config.toml")


def test_dump_toml_roundtrips_via_tomllib() -> None:
    data: dict[str, object] = {
        "interval": 2.0,
        "show_all": True,
        "notify_backend": "agent-hooks",
        "notify_repeat_seconds": [30, 120],
        "colors": {"waiting": "bold red"},
    }
    assert tomllib.loads(dump_toml(data)) == data


def test_codex_permission_wait_seconds_parses_and_defaults(tmp_path: Path) -> None:
    p = tmp_path / "config.toml"
    p.write_text("codex_permission_wait_seconds = 3\n")
    assert load(p).codex_permission_wait_seconds == 3
    assert load(tmp_path / "nope.toml").codex_permission_wait_seconds == 10


def test_detect_stop_questions_parses_and_defaults(tmp_path: Path) -> None:
    p = tmp_path / "config.toml"
    p.write_text("detect_stop_questions = false\n")
    assert load(p).detect_stop_questions is False
    assert load(tmp_path / "nope.toml").detect_stop_questions is True


def test_unknown_key_warns_and_still_loads(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """打錯字的鍵（未知鍵）→ stderr 印一次警告，config 仍正常載入（不 raise）。"""
    p = tmp_path / "config.toml"
    p.write_text('intervl = 1.5\nlang = "en"\n')
    cfg = load(p)
    err = capsys.readouterr().err
    assert cfg.lang == "en"  # 已知鍵仍照常生效
    assert cfg.interval == Config().interval  # 打錯字的鍵被忽略，用預設值
    assert "intervl" in err
    assert str(p) in err


def test_known_keys_do_not_warn(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """全部合法鍵（含巢狀 [colors] table）→ 不印任何警告。"""
    p = tmp_path / "config.toml"
    p.write_text('lang = "en"\ninterval = 1.5\n\n[colors]\nwaiting = "bold magenta"\n')
    load(p)
    assert capsys.readouterr().err == ""


# --------------------------------------------------------------------------- notify_sound_events


def test_notify_sound_events_defaults_to_waiting_only(tmp_path: Path) -> None:
    assert load(tmp_path / "nope.toml").notify_sound_events == ("waiting",)


@pytest.mark.parametrize(
    ("toml_line", "expected"),
    [
        ("notify_sound_events = []\n", ()),
        ('notify_sound_events = ["repeat", "bogus"]\n', ("repeat",)),
        ('notify_sound_events = ["bogus"]\n', ("waiting",)),
        ('notify_sound_events = "waiting"\n', ("waiting",)),
        ('notify_sound_events = ["waiting", "repeat", "summary"]\n', ("waiting", "repeat", "summary")),
    ],
)
def test_notify_sound_events_parsing(tmp_path: Path, toml_line: str, expected: tuple[str, ...]) -> None:
    p = tmp_path / "config.toml"
    p.write_text(toml_line)
    assert load(p).notify_sound_events == expected


def test_set_value_notify_sound_events_round_trips(tmp_path: Path) -> None:
    p = tmp_path / "config.toml"
    set_value("notify_sound_events", "waiting,repeat", p)
    assert load(p).notify_sound_events == ("waiting", "repeat")
