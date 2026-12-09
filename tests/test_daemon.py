"""End-to-end: fake adapter -> daemon threads -> LogEmitter / fake HUD."""

import threading
import time

from macropad.app import Daemon
from macropad.config import WindowInfo, parse_config
from macropad.engine import KeyState
from macropad.platforms.base import InputAdapter, LogEmitter, WindowProbe

CFG = {
    "device": {"match": ["1234:5678"]},
    "timing": {"hold_ms": 120, "chord_ms": 30, "hud_delay_ms": 60, "context_poll_ms": 20},
    "profiles": {
        "default": {"bindings": {"1": "a", "0+1": "f1", "5:hold": "f5", "9": {"profile": "pinned"}}},
        "code": {"match": {"app": ["code"]}, "bindings": {"1": "b"}},
        "pinned": {"bindings": {"1": "c"}},
    },
}


class FakeAdapter(InputAdapter):
    def __init__(self):
        super().__init__(())
        self.cb = None
        self.ready = threading.Event()
        self.reinjected = []

    def run(self, on_event):
        self.cb = on_event
        self.ready.set()
        self._stop.wait()

    def reinject(self, key, down):
        self.reinjected.append((key, down))
        return True


class FakeProbe(WindowProbe):
    def __init__(self):
        self.win = WindowInfo(app="explorer")

    def active(self):
        return self.win


class FakeHud:
    def __init__(self):
        self.visible = []
        self.profiles = []

    def set_visible(self, v): self.visible.append(v)
    def set_profile(self, p, w): self.profiles.append(p.name)
    def set_key(self, k, d): pass
    def set_config(self, c): pass


def wait_for(pred, timeout=2.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.01)
    return False


def make():
    cfg = parse_config(CFG)
    adapter, emitter, probe, hud = FakeAdapter(), LogEmitter(lambda _: None), FakeProbe(), FakeHud()
    d = Daemon(cfg, adapter, emitter, probe, hud)
    d.start()
    assert adapter.ready.wait(1)
    return d, adapter, emitter, probe, hud


def tap(adapter, key, hold_s=0.01):
    adapter.cb(key, KeyState.DOWN)
    time.sleep(hold_s)
    adapter.cb(key, KeyState.UP)


def test_end_to_end():
    d, adapter, emitter, probe, hud = make()
    try:
        tap(adapter, "KP_1")
        assert wait_for(lambda: ("a", False) in emitter.events)

        # passthrough uses native re-injection
        tap(adapter, "KP_3")
        assert wait_for(lambda: adapter.reinjected == [("KP_3", True), ("KP_3", False)])

        # hold fires from the timer thread with no further events
        adapter.cb("KP_5", KeyState.DOWN)
        assert wait_for(lambda: ("f5", True) in emitter.events)
        adapter.cb("KP_5", KeyState.UP)

        # HUD shows after delay, layer action fires, HUD hides on release
        adapter.cb("KP_0", KeyState.DOWN)
        assert wait_for(lambda: hud.visible == [True])
        tap(adapter, "KP_1")
        assert wait_for(lambda: ("f1", True) in emitter.events)
        adapter.cb("KP_0", KeyState.UP)
        assert wait_for(lambda: hud.visible == [True, False])

        # context switch
        probe.win = WindowInfo(app="code")
        assert wait_for(lambda: d.engine.profile.name == "code")
        tap(adapter, "KP_1")
        assert wait_for(lambda: ("b", False) in emitter.events)

        # manual pin overrides context
        tap(adapter, "KP_9")
        assert wait_for(lambda: d.engine.profile.name == "pinned")
        time.sleep(0.1)
        assert d.engine.profile.name == "pinned"
    finally:
        d.stop()


class NoReinjectAdapter(FakeAdapter):
    def reinject(self, key, down):
        return False


class FlakyEmitter(LogEmitter):
    """Fails on 's' to simulate an OS emit error mid-combo."""

    def key(self, name, down):
        if name == "s" and down:
            raise OSError("emit failed")
        super().key(name, down)


def test_passthrough_fallback_and_emitter_failures():
    cfg = parse_config({**CFG, "profiles": {"default": {"bindings": {"5:hold": "ctrl+s", "1": "a"}}}})
    adapter, emitter = NoReinjectAdapter(), FlakyEmitter(lambda _: None)
    d = Daemon(cfg, adapter, emitter, FakeProbe(), FakeHud())
    d.start()
    try:
        assert adapter.ready.wait(1)
        tap(adapter, "KP_3")            # canonical key -> kp3 via emitter
        tap(adapter, "END")             # NumLock-off nav key -> 'end'
        assert wait_for(lambda: ("kp3", False) in emitter.events and ("end", False) in emitter.events)

        # hold fires from the timer; emitter raises on 's' -> ctrl must still be released,
        # and the timer thread must survive for the next hold.
        adapter.cb("KP_5", KeyState.DOWN)
        assert wait_for(lambda: ("ctrl", False) in emitter.events)
        adapter.cb("KP_5", KeyState.UP)
        assert d.alive
        tap(adapter, "KP_1")
        assert wait_for(lambda: ("a", False) in emitter.events)
    finally:
        d.stop()
