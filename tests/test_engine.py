import pytest

from macropad.config import parse_config
from macropad.engine import Engine, KeyState

D, U, R = KeyState.DOWN, KeyState.UP, KeyState.REPEAT

CFG = {
    "device": {"match": ["1234:5678"], "ignore_keys": ["num"]},
    "timing": {"hold_ms": 300, "chord_ms": 50, "hud_delay_ms": 150},
    "profiles": {
        "default": {
            "bindings": {
                "1": "a",
                "2": "b",
                "1+2": {"keys": "ctrl+c", "label": "chord12"},
                "4+5+6": {"keys": "ctrl+x", "label": "chord456"},
                "4+5": {"keys": "ctrl+y", "label": "chord45"},
                "7": "c",
                "7:hold": {"keys": "ctrl+z", "label": "hold7"},
                "8:hold": {"keys": "f8", "label": "hold8"},
                "0+1": {"keys": "f1", "label": "layer1"},
                "0+9": {"keys": "f9", "label": "layer9"},
            }
        },
        "other": {"match": {"app": ["x"]}, "bindings": {"3": "f3"}},
    },
}


class Harness:
    def __init__(self, data=CFG, passthrough=True):
        data = {**data, "passthrough_unbound": passthrough}
        self.cfg = parse_config(data)
        self.e = Engine(self.cfg.settings, self.cfg.default)
        self.t = 0.0
        self.log: list[str] = []

    def _record(self, outs):
        for o in outs:
            if o.kind == "action":
                self.log.append(o.action.display())
            elif o.kind == "pass":
                self.log.append(f"pass{'v' if o.down else '^'}{o.key}")
            elif o.kind == "hud":
                self.log.append("hud-on" if o.down else "hud-off")

    def at(self, ms):
        assert ms >= self.t * 1000
        self.t = ms / 1000
        self._record(self.e.poll(self.t))
        return self

    def ev(self, ms, key, state):
        self.t = ms / 1000
        self._record(self.e.on_key(key, state, self.t))
        return self


def test_simple_tap_fires_on_press():
    h = Harness().ev(0, "KP_3", D)
    assert h.log == ["passvKP_3"]  # unbound in default -> pass through
    h.ev(30, "KP_3", U)
    assert h.log == ["passvKP_3", "pass^KP_3"]


def test_passthrough_forwards_repeats():
    h = Harness().ev(0, "KP_3", D).ev(400, "KP_3", R).ev(430, "KP_3", R).ev(450, "KP_3", U)
    assert h.log == ["passvKP_3", "passvKP_3", "passvKP_3", "pass^KP_3"]


def test_passthrough_disabled_swallows_unbound():
    h = Harness(passthrough=False).ev(0, "KP_3", D).ev(30, "KP_3", U)
    assert h.log == []


def test_chord_fires_when_both_held():
    h = Harness().ev(0, "KP_1", D).ev(20, "KP_2", D)
    assert h.log == ["chord12"]
    h.ev(60, "KP_1", U).ev(70, "KP_2", U)
    assert h.log == ["chord12"]  # releases swallowed


def test_chord_member_tap_resolves_on_release():
    h = Harness().ev(0, "KP_1", D)
    assert h.log == []
    h.ev(25, "KP_1", U)
    assert h.log == ["a"]


def test_chord_member_resolves_on_timeout_while_held():
    h = Harness().ev(0, "KP_1", D).at(49)
    assert h.log == []
    h.at(50)
    assert h.log == ["a"]
    h.ev(200, "KP_1", U)
    assert h.log == ["a"]


def test_chord_too_slow_becomes_two_taps():
    h = Harness().ev(0, "KP_1", D).at(60).ev(80, "KP_2", D)
    assert h.log == ["a"]
    h.at(140)
    assert h.log == ["a", "b"]


def test_subset_chord_waits_for_superset_then_falls_back():
    h = Harness().ev(0, "KP_4", D).ev(10, "KP_5", D)
    assert h.log == []  # 4+5 is a subset of 4+5+6 -> wait
    h.at(50)
    assert h.log == ["chord45"]


def test_superset_chord_fires_immediately():
    h = Harness().ev(0, "KP_4", D).ev(10, "KP_5", D).ev(20, "KP_6", D)
    assert h.log == ["chord456"]


def test_non_chord_key_flushes_pending():
    h = Harness().ev(0, "KP_1", D).ev(10, "KP_3", D)
    assert h.log == ["a", "passvKP_3"]


def test_hold_and_tap_on_same_key():
    h = Harness().ev(0, "KP_7", D).ev(100, "KP_7", U)
    assert h.log == ["c"]
    h.ev(1000, "KP_7", D).at(1299)
    assert h.log == ["c"]
    h.at(1300)
    assert h.log == ["c", "hold7"]
    h.ev(1500, "KP_7", U)
    assert h.log == ["c", "hold7"]
    assert h.e.next_deadline() is None


def test_hold_only_key_passes_through_on_short_tap():
    h = Harness().ev(0, "KP_8", D).ev(100, "KP_8", U)
    assert h.log == ["passvKP_8", "pass^KP_8"]


def test_hold_fires_via_event_timestamp_without_poll():
    # An event arriving after the deadline processes the expired timer first.
    h = Harness().ev(0, "KP_8", D).ev(500, "KP_3", D)
    assert h.log == ["hold8", "passvKP_3"]


def test_layer_and_hud():
    h = Harness().ev(0, "KP_0", D).at(100)
    assert h.log == []
    h.at(150)
    assert h.log == ["hud-on"]
    h.ev(200, "KP_1", D).ev(250, "KP_1", U).ev(300, "KP_9", D).ev(320, "KP_9", U)
    assert h.log == ["hud-on", "layer1", "layer9"]
    h.ev(400, "KP_0", U)
    assert h.log == ["hud-on", "layer1", "layer9", "hud-off"]


def test_layer_suppresses_unbound_keys():
    h = Harness().ev(0, "KP_0", D).ev(20, "KP_5", D).ev(40, "KP_5", U).ev(60, "KP_0", U)
    assert h.log == []


def test_layer_key_released_after_hud_key():
    h = Harness().ev(0, "KP_0", D).ev(20, "KP_1", D).ev(40, "KP_0", U).ev(60, "KP_1", U)
    assert h.log == ["layer1"]


def test_quick_tap_of_hud_key_passes_zero():
    h = Harness().ev(0, "KP_0", D).ev(80, "KP_0", U)
    assert h.log == ["passvKP_0", "pass^KP_0"]


def test_peek_hud_without_action_types_nothing():
    h = Harness().ev(0, "KP_0", D).at(200).ev(500, "KP_0", U)
    assert h.log == ["hud-on", "hud-off"]


def test_hud_key_flushes_pending_chord():
    h = Harness().ev(0, "KP_1", D).ev(10, "KP_0", D)
    assert h.log == ["a"]


def test_ignored_keys_are_dropped():
    h = Harness().ev(0, "NUMLOCK", D).ev(5, "NUMLOCK", U)
    assert h.log == []


def test_profile_switch_changes_bindings():
    h = Harness()
    h.e.set_profile(h.cfg.profile("other"))
    h.ev(0, "KP_3", D).ev(20, "KP_3", U)
    assert h.log == ["f3"]
    # inherited from default
    h.ev(100, "KP_1", D).ev(120, "KP_2", D)
    assert h.log == ["f3", "chord12"]


def test_reset_releases_passed_keys():
    h = Harness().ev(0, "KP_3", D)
    outs = h.e.reset()
    assert [(o.kind, o.key, o.down) for o in outs] == [("pass", "KP_3", False)]


@pytest.mark.parametrize("seq", [
    [("KP_1", D), ("KP_1", U)] * 3,
    [("KP_0", D), ("KP_1", D), ("KP_1", U), ("KP_0", U)] * 2,
])
def test_no_deadline_leaks(seq):
    h = Harness()
    t = 0
    for k, s in seq:
        h.ev(t, k, s)
        t += 20
    h.at(t + 1000)
    assert h.e.next_deadline() is None
    assert not h.e.layer_active
