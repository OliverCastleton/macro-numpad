"""Deterministic input state machine.

The engine is a pure object: it never sleeps, spawns threads or reads the clock.
Callers feed it physical key events with timestamps (``on_key``) and call
``poll(now)`` whenever ``next_deadline()`` is reached. Each call returns a list
of :class:`Output` records describing what should happen (fire an action,
pass a key through, show/hide the HUD...). The daemon owns the locking and the
timer thread; tests drive the engine with a fake clock.

Semantics
---------
* **HUD key (default KP_0)** - pressing it opens the *layer*: every other key
  pressed while it is held triggers its ``0+K`` binding (or nothing) and never
  produces normal input. After ``hud_delay_ms`` the HUD is shown; it hides on
  release. A quick tap of the HUD key with nothing else pressed fires its own
  tap binding (or passes ``0`` through).
* **Chords** - keys that belong to a chord are buffered for up to ``chord_ms``.
  If the held set equals a chord it fires; otherwise the buffered keys are
  replayed as individual presses. Releasing a buffered key resolves the buffer
  immediately, so plain taps of chord-member keys are not delayed further.
* **Tap / hold** - a key with a ``:hold`` binding waits ``hold_ms``; release
  before that is a tap, otherwise the hold action fires and the release is
  swallowed. Keys without a hold binding fire their tap action on press.
* **Unbound keys** are passed through untouched (down / repeat / up) when
  ``passthrough_unbound`` is enabled, so the numpad still types numbers.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum

from .config import Action, Profile, Settings


class KeyState(Enum):
    DOWN = "down"
    UP = "up"
    REPEAT = "repeat"


@dataclass(frozen=True)
class Output:
    kind: str                 # "action" | "pass" | "hud" | "key"
    action: Action | None = None
    key: str | None = None
    down: bool = False        # for "pass" / "hud" / "key"
    trigger: str = ""         # human readable trigger, for logs


@dataclass
class _Hold:
    t_press: float
    deadline: float
    fired: bool = False


@dataclass
class _Layer:
    t_press: float
    hud_deadline: float
    used: bool = False
    hud_shown: bool = False


@dataclass
class _Pending:
    keys: list = field(default_factory=list)     # [(key, t_press)]
    released: set = field(default_factory=set)
    deadline: float = 0.0


class Engine:
    def __init__(self, settings: Settings, profile: Profile):
        self.s = settings
        self.profile = profile
        self._down: set[str] = set()          # physically held keys (as seen by engine)
        self._consumed: set[str] = set()      # releases to swallow
        self._passing: set[str] = set()       # keys currently passed through (down sent)
        self._holds: dict[str, _Hold] = {}
        self._layer: _Layer | None = None
        self._pending = _Pending()
        self._chord_members: frozenset = frozenset()
        self._refresh_chord_members()

    # ------------------------------------------------------------------ api

    def set_profile(self, profile: Profile) -> None:
        self.profile = profile
        self._refresh_chord_members()

    @property
    def layer_active(self) -> bool:
        return self._layer is not None

    def next_deadline(self) -> float | None:
        ds = [h.deadline for h in self._holds.values() if not h.fired]
        if self._pending.keys:
            ds.append(self._pending.deadline)
        if self._layer and not self._layer.hud_shown:
            ds.append(self._layer.hud_deadline)
        return min(ds) if ds else None

    def on_key(self, key: str, state: KeyState, t: float) -> list[Output]:
        out: list[Output] = []
        if key in self.s.ignore_keys:
            return out
        # Process any timers that expired before this event, in order.
        out += self.poll(t)

        if state is KeyState.REPEAT:
            if key in self._passing:
                out.append(Output("pass", key=key, down=True))
            return out

        if state is KeyState.DOWN:
            if key in self._down:          # duplicate down without up (adapter glitch)
                return out
            self._down.add(key)
            out.append(Output("key", key=key, down=True))
            if key == self.s.hud_key:
                self._open_layer(t, out)
            elif self._layer is not None:
                self._layer_press(key, out)
            else:
                self._press(key, t, out)
        else:
            if key not in self._down:
                return out
            self._down.discard(key)
            out.append(Output("key", key=key, down=False))
            if key == self.s.hud_key and self._layer is not None:
                self._close_layer(out)
            else:
                self._release(key, t, out)
        return out

    def poll(self, now: float) -> list[Output]:
        out: list[Output] = []
        if self._pending.keys and now >= self._pending.deadline:
            self._resolve_pending(now, out)
        for key, h in list(self._holds.items()):
            if not h.fired and now >= h.deadline:
                h.fired = True
                act = self.profile.holds.get(key)
                if act is not None:
                    self._fire(act, f"{key}:hold", out)
        if self._layer and not self._layer.hud_shown and now >= self._layer.hud_deadline:
            self._layer.hud_shown = True
            out.append(Output("hud", down=True))
        return out

    def reset(self) -> list[Output]:
        """Release everything (used on shutdown / device loss)."""
        out = [Output("pass", key=k, down=False) for k in sorted(self._passing)]
        if self._layer and self._layer.hud_shown:
            out.append(Output("hud", down=False))
        self.__init__(self.s, self.profile)
        return out

    # ------------------------------------------------------------- internals

    def _refresh_chord_members(self) -> None:
        self._chord_members = frozenset().union(*self.profile.chords) if self.profile.chords else frozenset()

    def _fire(self, action: Action, trigger: str, out: list[Output]) -> None:
        out.append(Output("action", action=action, trigger=trigger))

    # layer ------------------------------------------------------------

    def _open_layer(self, t: float, out: list[Output]) -> None:
        if self._pending.keys:
            self._resolve_pending(t, out)
        self._layer = _Layer(t_press=t, hud_deadline=t + self.s.hud_delay_ms / 1000)

    def _layer_press(self, key: str, out: list[Output]) -> None:
        assert self._layer is not None
        self._layer.used = True
        self._consumed.add(key)
        act = self.profile.layer.get(key)
        if act is not None:
            self._fire(act, f"{self.s.hud_key}+{key}", out)

    def _close_layer(self, out: list[Output]) -> None:
        assert self._layer is not None
        layer, self._layer = self._layer, None
        if layer.hud_shown:
            out.append(Output("hud", down=False))
        elif not layer.used:
            self._single_tap(self.s.hud_key, out)

    # normal keys ------------------------------------------------------

    def _could_chord(self, keys: set[str]) -> bool:
        return any(keys <= c for c in self.profile.chords)

    def _press(self, key: str, t: float, out: list[Output]) -> None:
        if key in self._chord_members:
            cand = {k for k, _ in self._pending.keys} | {key}
            if self._pending.keys and not self._could_chord(cand):
                self._resolve_pending(t, out)
                cand = {key}
            if self._could_chord(cand):
                if not self._pending.keys:
                    self._pending.deadline = t + self.s.chord_ms / 1000
                self._pending.keys.append((key, t))
                fs = frozenset(cand)
                if len(fs) > 1 and fs in self.profile.chords and not any(fs < c for c in self.profile.chords):
                    self._resolve_pending(t, out)
                return
        elif self._pending.keys:
            self._resolve_pending(t, out)
        self._start_single(key, t, out)

    def _release(self, key: str, t: float, out: list[Output]) -> None:
        if any(k == key for k, _ in self._pending.keys):
            self._pending.released.add(key)
            # A released key can no longer take part in a chord: resolve now.
            self._resolve_pending(t, out)
            return
        if key in self._consumed:
            self._consumed.discard(key)
            return
        h = self._holds.pop(key, None)
        if h is not None:
            if not h.fired:
                self._single_tap(key, out)
            return
        if key in self._passing:
            self._passing.discard(key)
            out.append(Output("pass", key=key, down=False))

    def _resolve_pending(self, now: float, out: list[Output]) -> None:
        pend, self._pending = self._pending, _Pending()
        keys = frozenset(k for k, _ in pend.keys)
        if len(keys) > 1 and keys in self.profile.chords:
            self._fire(self.profile.chords[keys], "+".join(k for k, _ in pend.keys), out)
            self._consumed |= {k for k in keys if k not in pend.released}
            return
        for k, tp in pend.keys:
            self._start_single(k, tp, out)
            if k in pend.released:
                self._release(k, now, out)

    def _start_single(self, key: str, t_press: float, out: list[Output]) -> None:
        p = self.profile
        if key in p.holds:
            self._holds[key] = _Hold(t_press, t_press + self.s.hold_ms / 1000)
        elif key in p.taps:
            self._consumed.add(key)
            self._fire(p.taps[key], key, out)
        elif self.s.passthrough_unbound:
            self._passing.add(key)
            out.append(Output("pass", key=key, down=True))
        else:
            self._consumed.add(key)

    def _single_tap(self, key: str, out: list[Output]) -> None:
        """A completed short press (down+up already happened)."""
        act = self.profile.taps.get(key)
        if act is not None:
            self._fire(act, key, out)
        elif self.s.passthrough_unbound:
            out.append(Output("pass", key=key, down=True))
            out.append(Output("pass", key=key, down=False))
