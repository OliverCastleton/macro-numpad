from importlib import resources

import pytest
import yaml

from macropad.config import load_config
from macropad.editor_model import (
    ConfigModel, Trigger, action_to_form, describe_action, form_to_action, make_trigger,
)


@pytest.fixture
def model(tmp_path):
    p = tmp_path / "config.yaml"
    p.write_text(resources.files("macropad").joinpath("data/k380s.yaml").read_text(encoding="utf-8"),
                 encoding="utf-8")
    return ConfigModel(p)


def test_parse_existing_triggers(model):
    own = model.own_bindings("default")
    assert Trigger("layer", ("J",)) in own
    assert Trigger("hold", ("F1",)) in own
    assert Trigger("chord", ("Q", "W")) in own
    eff = model.effective_bindings("code")
    assert eff[Trigger("layer", ("P",))][1] == "code"
    assert eff[Trigger("layer", ("J",))][1] == "default"      # inherited


def test_direct_tap_binding_roundtrip(model):
    model.set_binding("default", make_trigger("tap", ["J"]), form_to_action(
        {"type": "keys", "value": "playpause", "label": "Play"}))
    model.set_binding("code", make_trigger("chord", ["K", "J"]), {"keys": "mod+s"})
    assert model.validate() is None
    model.save()
    cfg = load_config(model.path)
    assert cfg.default.taps["J"].label == "Play"
    assert frozenset({"J", "K"}) in cfg.profile("code").chords
    assert model.path.with_suffix(".yaml.bak").exists()
    # untouched settings survive
    assert cfg.settings.kind == "keyboard" and cfg.settings.hud.layout is not None


def test_replace_changes_trigger(model):
    old = Trigger("layer", ("J",))
    spec = model.own_bindings("default")[old]
    model.set_binding("default", make_trigger("hold", ["J"]), spec, replacing=old)
    own = model.own_bindings("default")
    assert old not in own and Trigger("hold", ("J",)) in own


def test_remove_and_override(model):
    t = Trigger("layer", ("J",))
    assert not model.remove_binding("code", t)                # inherited, not own
    model.set_binding("code", t, {"none": None})               # block it in code only
    assert model.effective_bindings("code")[t][1] == "code"
    assert model.remove_binding("code", t)
    assert model.effective_bindings("code")[t][1] == "default"


def test_hud_key_change_rewrites_layer_triggers(model):
    model.set_hud_key("TAB")
    assert "TAB+J" in model.data["profiles"]["default"]["bindings"]
    assert model.validate() is None
    assert load_config_from(model).default.layer["J"]


def load_config_from(model):
    model.save()
    return load_config(model.path)


def test_profile_crud(model):
    model.add_profile("obs", copy_from="browser")
    assert "match" not in model.data["profiles"]["obs"]
    model.set_match("obs", ["obs64.exe"], "", [])
    model.set_binding("default", make_trigger("tap", ["F2"]), {"profile": "obs"})
    model.rename_profile("obs", "stream")
    assert model.data["profiles"]["default"]["bindings"]["F2"] == {"profile": "stream"}
    assert model.validate() is None
    model.delete_profile("stream")
    assert model.data["profiles"]["default"]["bindings"]["F2"] == {"profile": None}
    assert model.validate() is None
    with pytest.raises(ValueError):
        model.delete_profile("default")


def test_invalid_change_is_not_saved(model):
    model.set_binding("default", make_trigger("tap", ["A"]), {"keys": "ctrl+nosuchkey"})  # gitleaks:allow (not a secret)
    assert model.validate()
    before = model.path.read_text(encoding="utf-8")
    with pytest.raises(Exception):
        model.save()
    assert model.path.read_text(encoding="utf-8") == before


@pytest.mark.parametrize("spec", [
    "ctrl+c",
    {"keys": "mod+v", "label": "Paste"},
    {"type": "hello\n"},
    {"shell": "code .", "wait": True, "label": "VS"},
    {"python": "demo_macros:clipboard_timestamp"},
    {"http": {"url": "http://x/y", "method": "POST"}},
    {"profile": None, "label": "Auto"},
    {"none": None},
    {"sequence": [{"keys": "i"}, {"delay": 40}, {"keys": "o"}], "label": "In+Out"},
])
def test_action_form_roundtrip(spec):
    form = action_to_form(spec)
    back = form_to_action(form)
    norm = lambda s: {"keys": s} if isinstance(s, str) else s  # noqa: E731
    assert norm(back) == norm(spec)
    assert describe_action(spec)


def test_make_trigger_validation():
    with pytest.raises(ValueError):
        make_trigger("chord", ["A"])
    with pytest.raises(ValueError):
        make_trigger("tap", ["A", "B"])
    assert make_trigger("chord", ["W", "Q"]).keys == ("Q", "W")
