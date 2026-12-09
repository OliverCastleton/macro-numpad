from importlib import resources

import pytest
import yaml

from macropad.config import ConfigError, WindowInfo, parse_config
from macropad.keys import parse_combo, parse_input_key


def base(**bindings):
    return {"device": {"match": [{"vid": 0x1234, "pid": 0x5678}]}, "profiles": {"default": {"bindings": bindings}}}


def test_example_config_parses():
    text = resources.files("macropad").joinpath("data/example.yaml").read_text(encoding="utf-8")
    cfg = parse_config(yaml.safe_load(text))
    assert cfg.profiles[-1].name == "default"
    code = cfg.profile("code")
    assert code.layer["KP_1"].label == "Palette"
    assert code.layer["KP_7"].label == "Copy"           # inherited
    assert frozenset({"KP_1", "KP_2"}) in code.chords
    assert cfg.default.holds["KP_ENTER"].label == "Save"


def test_input_key_aliases():
    assert parse_input_key("0") == "KP_0"
    assert parse_input_key("plus") == "KP_PLUS"
    assert parse_input_key("*") == "KP_MULTIPLY"
    assert parse_input_key("kp_5") == "KP_5"
    assert parse_input_key("SC_59") == "SC_59"


def test_combo_parsing():
    assert parse_combo("Shift+Ctrl+T") == [["shift", "ctrl", "t"]]
    assert parse_combo("ctrl+k ctrl+s") == [["ctrl", "k"], ["ctrl", "s"]]
    assert parse_combo("cmd+space") == [["super", "space"]]
    with pytest.raises(ValueError):
        parse_combo("ctrl+nosuchkey")


def test_trigger_kinds():
    cfg = parse_config(base(**{"1": "a", "1:hold": "b", "1+2": "c", "0+3": "d", "0": "e"}))
    p = cfg.default
    assert set(p.taps) == {"KP_1", "KP_0"}
    assert set(p.holds) == {"KP_1"}
    assert set(p.chords) == {frozenset({"KP_1", "KP_2"})}
    assert set(p.layer) == {"KP_3"}


def test_custom_hud_key():
    d = base(**{"plus+1": "a"})
    d["hud_key"] = "plus"
    assert set(parse_config(d).default.layer) == {"KP_1"}


@pytest.mark.parametrize("bindings, msg", [
    ({"0:hold": "a"}, "reserved"),
    ({"0+1+2": "a"}, "layer bindings"),
    ({"1+1": "a"}, "repeated"),
    ({"1": {"keys": "a", "shell": "b"}}, "exactly one"),
    ({"1": {"python": "nocolon"}}, "module:function"),
    ({"1": {"profile": "missing"}}, "unknown profile"),
    ({"zz!": "a"}, "unknown key"),
])
def test_invalid_bindings(bindings, msg):
    with pytest.raises(ConfigError, match=msg):
        parse_config(base(**bindings))


def test_inheritance_cycle_detected():
    d = base()
    d["profiles"]["a"] = {"extends": "b"}
    d["profiles"]["b"] = {"extends": "a"}
    with pytest.raises(ConfigError, match="cycle"):
        parse_config(d)


def test_device_forms():
    d = base()
    d["device"]["match"] = ["046d:c52b", {"vid": "0x05ac", "pid": "024f"}, "My Keypad", {"hardware_id": "MI_00"}]
    devs = parse_config(d).settings.devices
    assert (devs[0].vid, devs[0].pid) == (0x046D, 0xC52B)
    assert (devs[1].vid, devs[1].pid) == (0x05AC, 0x024F)
    assert devs[2].name == "My Keypad"
    assert devs[3].matches(1, 2, "", r"HID\VID_1&PID_2&MI_00")


def test_profile_selection():
    d = base()
    d["profiles"]["code"] = {"match": {"app": ["Code.exe"]}}
    d["profiles"]["docs"] = {"match": {"app": ["chrome"], "title": "google docs"}}
    d["profiles"]["obs"] = {"match": {"process_running": ["obs64"]}}
    cfg = parse_config(d)
    assert cfg.select(WindowInfo(app="Code.exe"), set()).name == "code"
    assert cfg.select(WindowInfo(app="code"), set()).name == "code"   # .exe optional
    assert cfg.select(WindowInfo(app="chrome.exe", title="Doc - Google Docs"), set()).name == "docs"
    assert cfg.select(WindowInfo(app="chrome.exe", title="YouTube"), set()).name == "default"
    assert cfg.select(WindowInfo(app="x"), {"obs64"}).name == "obs"
    assert cfg.select(None, set()).name == "default"


def test_macos_bundle_id_matching():
    d = base()
    d["profiles"]["code"] = {"match": {"app": ["com.microsoft.VSCode"]}}
    cfg = parse_config(d)
    assert cfg.select(WindowInfo(app="Electron", bundle_id="com.microsoft.VSCode"), set()).name == "code"


def test_load_config_accepts_bom_and_reports_bad_encoding(tmp_path):
    from macropad.config import load_config
    good = tmp_path / "bom.yaml"
    good.write_bytes(b"\xef\xbb\xbf" + yaml.safe_dump(base(**{"1": "a"})).encode())
    assert load_config(good).default.taps["KP_1"].kind == "keys"
    bad = tmp_path / "ansi.yaml"
    bad.write_bytes(b"# caf\xe9\n" + yaml.safe_dump(base()).encode())
    with pytest.raises(ConfigError, match="not valid UTF-8"):
        load_config(bad)
