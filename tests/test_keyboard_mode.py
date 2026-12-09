from importlib import resources

import pytest
import yaml

from macropad.config import ConfigError, parse_config
from macropad.engine import Engine, KeyState
from macropad.keys import (
    HID_CONSUMER_USAGES, HID_KEYBOARD_USAGES, INPUT_TO_OUTPUT, KNOWN_KEYS, LAYOUT_PRESETS,
    OUTPUT_KEYS, WIN_SCANCODES, parse_input_key,
)


def test_key_tables_use_known_names_and_can_pass_through():
    for table in (WIN_SCANCODES, HID_KEYBOARD_USAGES, HID_CONSUMER_USAGES):
        for code, name in table.items():
            assert name in KNOWN_KEYS, (hex(code), name)
            assert INPUT_TO_OUTPUT.get(name) in OUTPUT_KEYS, name


def test_no_duplicate_names_in_raw_tables():
    # Each canonical key comes from exactly one code (otherwise reinjection is ambiguous).
    for table in (WIN_SCANCODES, HID_KEYBOARD_USAGES):
        names = list(table.values())
        assert len(names) == len(set(names))


def test_spot_check_codes():
    assert WIN_SCANCODES[0x1E] == "A" and WIN_SCANCODES[0x02] == "DIGIT_1"
    assert WIN_SCANCODES[0x0B] == "DIGIT_0" and WIN_SCANCODES[0x39] == "SPACE"
    assert WIN_SCANCODES[0x148] == "UP" and WIN_SCANCODES[0x48] == "KP_8"
    assert HID_KEYBOARD_USAGES[0x04] == "A" and HID_KEYBOARD_USAGES[0x27] == "DIGIT_0"
    assert HID_KEYBOARD_USAGES[0x2C] == "SPACE" and HID_KEYBOARD_USAGES[0x62] == "KP_0"


def test_kind_changes_meaning_of_bare_names():
    assert parse_input_key("1") == "KP_1"
    assert parse_input_key("1", "keyboard") == "DIGIT_1"
    assert parse_input_key("enter", "keyboard") == "ENTER"
    assert parse_input_key("enter") == "KP_ENTER"
    assert parse_input_key("ENTER") == "ENTER"            # canonical wins in any mode
    assert parse_input_key("kp1", "keyboard") == "KP_1"
    assert parse_input_key("f5", "keyboard") == "F5"
    assert parse_input_key("left", "keyboard") == "LEFT"
    assert parse_input_key("cmd", "keyboard") == "LEFTMETA"


def test_layout_presets_are_rectangular():
    for name, rows in LAYOUT_PRESETS.items():
        assert len({len(r) for r in rows}) == 1, name
        for row in rows:
            assert all(k is None or k in KNOWN_KEYS for k in row), name


def test_k380s_template_parses():
    text = resources.files("macropad").joinpath("data/k380s.yaml").read_text(encoding="utf-8")
    cfg = parse_config(yaml.safe_load(text))
    s = cfg.settings
    assert s.kind == "keyboard" and s.hud_key == "SPACE"
    assert s.hud.layout == LAYOUT_PRESETS["compact"]
    assert cfg.default.layer["J"].label.endswith("Prev")
    assert cfg.profile("code").layer["GRAVE"].label == "Terminal"
    assert frozenset({"Q", "W"}) in cfg.default.chords
    assert "F1" in cfg.default.holds


def test_unknown_layout_preset_rejected():
    with pytest.raises(ConfigError, match="unknown preset"):
        parse_config({"device": {"match": ["1:2"]}, "hud": {"layout": "nope"},
                      "profiles": {"default": {}}})


def test_engine_with_space_layer():
    cfg = parse_config({
        "device": {"kind": "keyboard", "match": ["046d:0000"]},
        "hud_key": "space",
        "profiles": {"default": {"bindings": {"space+j": "playpause", "1": "f1"}}},
    })
    e = Engine(cfg.settings, cfg.default)
    outs = e.on_key("SPACE", KeyState.DOWN, 0.0) + e.on_key("J", KeyState.DOWN, 0.05)
    assert [o.action.display() for o in outs if o.kind == "action"] == ["playpause"]
    e.on_key("J", KeyState.UP, 0.1); e.on_key("SPACE", KeyState.UP, 0.15)
    outs = e.on_key("DIGIT_1", KeyState.DOWN, 1.0)
    assert [o.action.display() for o in outs if o.kind == "action"] == ["f1"]
    # quick tap of space passes a space through
    outs = e.on_key("SPACE", KeyState.DOWN, 2.0) + e.on_key("SPACE", KeyState.UP, 2.05)
    assert [(o.key, o.down) for o in outs if o.kind == "pass"] == [("SPACE", True), ("SPACE", False)]
