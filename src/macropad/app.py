"""Daemon: wires adapter -> engine -> actions / HUD, plus the context watcher."""

from __future__ import annotations

import logging
import threading
import time
from pathlib import Path
from typing import Protocol

from .actions import ActionRunner
from .config import Config, ConfigError, Profile, WindowInfo, load_config
from .engine import Engine, KeyState, Output
from .keys import INPUT_TO_OUTPUT, OUTPUT_KEYS
from .platforms.base import InputAdapter, KeyEmitter, WindowProbe

log = logging.getLogger(__name__)


class HudSink(Protocol):
    """Implemented by the Qt HUD bridge; every method must be thread-safe."""

    def set_visible(self, visible: bool) -> None: ...
    def set_profile(self, profile: Profile, window: WindowInfo | None) -> None: ...
    def set_key(self, key: str, down: bool) -> None: ...
    def set_config(self, config: Config) -> None: ...


class NullHud:
    def set_visible(self, visible: bool) -> None: pass
    def set_profile(self, profile: Profile, window: WindowInfo | None) -> None: pass
    def set_key(self, key: str, down: bool) -> None: pass
    def set_config(self, config: Config) -> None: pass


class Daemon:
    def __init__(self, config: Config, adapter: InputAdapter, emitter: KeyEmitter,
                 probe: WindowProbe, hud: HudSink | None = None):
        self.config = config
        self.adapter = adapter
        self.emitter = emitter
        self.probe = probe
        self.hud: HudSink = hud or NullHud()
        self._cond = threading.Condition()
        self._running = False
        self._threads: list[threading.Thread] = []
        self._locked_profile: str | None = None
        self._window: WindowInfo | None = None
        self.error: BaseException | None = None
        self._warned: set[str] = set()
        # Set by the settings window to capture keys instead of running actions.
        self.learn_sink = None
        self.paused = False
        self.engine = Engine(config.settings, config.default)
        self.runner = ActionRunner(emitter, self._macros_dir(config), on_profile=self.lock_profile)

    @staticmethod
    def _macros_dir(config: Config) -> str | None:
        d = config.settings.macros_dir
        if d and config.source and not Path(d).expanduser().is_absolute():
            return str(config.source.parent / d)
        return d

    # ---------------------------------------------------------------- life

    def start(self) -> None:
        self._running = True
        self.hud.set_config(self.config)
        self.hud.set_profile(self.engine.profile, None)
        for name, target in (("input", self._input_loop), ("timer", self._timer_loop),
                             ("context", self._context_loop)):
            t = threading.Thread(target=target, name=f"macropad-{name}", daemon=True)
            t.start()
            self._threads.append(t)

    def stop(self) -> None:
        self._running = False
        self.adapter.stop()
        with self._cond:
            self._cond.notify_all()
        # Join first so the adapter has released its driver handle; reset()
        # then falls back to the emitter for any key-ups it needs to send.
        for t in self._threads:
            t.join(timeout=2)
        with self._cond:
            self._dispatch(self.engine.reset())
        self.runner.shutdown()
        self.emitter.close()

    @property
    def alive(self) -> bool:
        return self._running and all(t.is_alive() for t in self._threads)

    # ---------------------------------------------------------------- loops

    def _input_loop(self) -> None:
        try:
            self.adapter.run(self.on_event)
        except BaseException as e:  # surfaced to main thread
            self.error = e
            log.error("input adapter stopped: %s", e)
            self._running = False

    def on_event(self, key: str, state: KeyState) -> None:
        sink = self.learn_sink
        if sink is not None:
            if state is KeyState.DOWN:
                try:
                    sink(key)
                except Exception:
                    self.learn_sink = None
            return
        if self.paused:
            # Behave like a plain keyboard.
            with self._cond:
                self._dispatch([Output("pass", key=key, down=state is not KeyState.UP)])
            return
        with self._cond:
            outs = self.engine.on_key(key, state, time.monotonic())
            self._cond.notify()
            try:
                self._dispatch(outs)
            except Exception:
                log.exception("dispatch failed for %s %s", key, state.value)

    def _timer_loop(self) -> None:
        with self._cond:
            while self._running:
                deadline = self.engine.next_deadline()
                now = time.monotonic()
                if deadline is None:
                    self._cond.wait(0.5)
                elif deadline > now:
                    self._cond.wait(deadline - now)
                else:
                    try:
                        self._dispatch(self.engine.poll(now))
                    except Exception:
                        # A failing emitter/HUD must not kill timers (holds, chords, HUD).
                        log.exception("timer dispatch failed")

    def _context_loop(self) -> None:
        running_cache: set[str] = set()
        last_proc_scan = 0.0
        last_mtime = self._config_mtime()
        needs_procs = self._needs_process_list()
        while self._running:
            try:
                win = self.probe.active()
                if needs_procs and time.monotonic() - last_proc_scan > 2.0:
                    running_cache = _running_processes()
                    last_proc_scan = time.monotonic()
                self._window = win
                with self._cond:
                    if self._locked_profile is None:
                        self._apply_profile(self.config.select(win, running_cache), win)

                mtime = self._config_mtime()
                if mtime and mtime != last_mtime:
                    last_mtime = mtime
                    self.reload()
                    needs_procs = self._needs_process_list()
            except Exception:
                log.exception("context watcher error")
            time.sleep(self.config.settings.poll_ms / 1000)

    # ------------------------------------------------------------- helpers

    def _apply_profile(self, profile: Profile, win: WindowInfo | None) -> None:
        if profile is not self.engine.profile:
            log.info("profile -> %s%s", profile.name, f"  ({win.app}: {win.title[:60]})" if win else "")
            self.engine.set_profile(profile)
            self.hud.set_profile(profile, win)

    def set_learn_sink(self, sink) -> None:
        """Route device key presses to ``sink`` (the editor) instead of the engine; None restores."""
        with self._cond:
            if sink is not None:
                self._dispatch(self.engine.reset())   # release anything held before capture
            self.learn_sink = sink

    def set_paused(self, paused: bool) -> None:
        with self._cond:
            if paused and not self.paused:
                self._dispatch(self.engine.reset())   # release anything held first
            self.paused = paused
        log.info("macropad %s", "paused (keyboard acts normally)" if paused else "resumed")

    def lock_profile(self, name: str | None) -> None:
        """``profile: <name>`` action: pin a profile; ``profile: null`` returns to automatic."""
        with self._cond:
            self._locked_profile = name
            if name:
                p = self.config.profile(name)
                if p is not None:
                    self._apply_profile(p, self._window)
            log.info("profile lock: %s", name or "off (automatic)")

    def reload(self) -> None:
        if not self.config.source:
            return
        try:
            new = load_config(self.config.source)
        except (ConfigError, OSError) as e:
            log.error("config reload failed, keeping previous config: %s", e)
            return
        if new.settings.devices != self.config.settings.devices or new.settings.backend != self.config.settings.backend:
            log.warning("device settings changed; restart macropad to apply them")
        with self._cond:
            old = self.config.settings
            if (new.settings.hud_key, new.settings.ignore_keys) != (old.hud_key, old.ignore_keys):
                # Held keys would otherwise be interpreted under the new rules.
                self._dispatch(self.engine.reset())
            self.config = new
            name = self.engine.profile.name
            self.engine.s = new.settings
            self.engine.set_profile(new.profile(name) or new.default)
            self.hud.set_config(new)
            self.hud.set_profile(self.engine.profile, self._window)
        log.info("config reloaded (%d profiles)", len(new.profiles))

    def _config_mtime(self) -> float | None:
        try:
            return self.config.source.stat().st_mtime if self.config.source else None
        except OSError:
            return None

    def _needs_process_list(self) -> bool:
        return any(p.match.processes for p in self.config.profiles)

    def _dispatch(self, outs: list[Output]) -> None:
        for o in outs:
            if o.kind == "action":
                assert o.action is not None
                log.info("%-14s -> %s", o.trigger, o.action.display())
                self.runner.submit(o.action, self._window, self.engine.profile.name)
            elif o.kind == "pass":
                assert o.key is not None
                if not self.adapter.reinject(o.key, o.down):
                    out_key = INPUT_TO_OUTPUT.get(o.key)
                    if out_key is None and o.key.lower() in OUTPUT_KEYS:
                        out_key = o.key.lower()   # e.g. END / DOWN from keypads with NumLock off
                    if out_key:
                        with self.runner.emit_lock:  # never interleave with a running macro
                            self.emitter.key(out_key, o.down)
                    elif o.key not in self._warned:
                        self._warned.add(o.key)
                        log.warning("cannot pass through %s (no output mapping); bind it or ignore it", o.key)
            elif o.kind == "hud":
                self.hud.set_visible(o.down)
            elif o.kind == "key":
                assert o.key is not None
                self.hud.set_key(o.key, o.down)


def _running_processes() -> set[str]:
    try:
        import psutil
    except ImportError:
        return set()
    names = set()
    for p in psutil.process_iter(["name"]):
        n = (p.info.get("name") or "").lower()
        if n:
            names.add(n)
            if n.endswith(".exe"):
                names.add(n[:-4])
    return names
