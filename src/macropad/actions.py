"""Action execution.

Keystroke-type actions (``keys``, ``type``, ``sequence``) run on one serial
worker so emitted input never interleaves. ``shell`` / ``python`` / ``http``
run on a small thread pool so a slow script never blocks the keypad.
"""

from __future__ import annotations

import importlib
import json
import logging
import os
import shlex
import subprocess
import sys
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

from .config import Action, WindowInfo
from .keys import parse_combo

if TYPE_CHECKING:
    from .platforms.base import KeyEmitter

log = logging.getLogger(__name__)


class MacroContext:
    """Object handed to Python macros as their only argument (plus ``**args``)."""

    def __init__(self, runner: "ActionRunner", window: WindowInfo | None, profile: str):
        self._runner = runner
        self.window = window
        self.profile = profile

    def keys(self, spec: str) -> None:
        """Emit a combo / sequence such as ``"ctrl+shift+p"`` or ``"ctrl+k ctrl+s"``."""
        self._runner.emit_combos(parse_combo(spec))

    def type(self, text: str) -> None:
        self._runner.type_text(text)

    def key(self, name: str, down: bool) -> None:
        self._runner.emitter.key(name, down)

    def shell(self, cmd: str | list[str], wait: bool = True, **kw: Any) -> subprocess.CompletedProcess | subprocess.Popen:
        if wait:
            return subprocess.run(cmd, shell=isinstance(cmd, str), capture_output=True, text=True, **kw)
        return subprocess.Popen(cmd, shell=isinstance(cmd, str), **kw)

    def switch_profile(self, name: str | None) -> None:
        self._runner.on_profile(name)

    def sleep(self, ms: float) -> None:
        time.sleep(ms / 1000)


class ActionRunner:
    def __init__(self, emitter: "KeyEmitter", macros_dir: str | None = None,
                 on_profile: Callable[[str | None], None] = lambda _: None):
        self.emitter = emitter
        self.on_profile = on_profile
        # Held for one combo / one text burst so pass-through keys from the
        # input thread never land between a macro's modifier down and up.
        self.emit_lock = threading.RLock()
        self._serial = ThreadPoolExecutor(max_workers=1, thread_name_prefix="macropad-keys")
        self._pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="macropad-jobs")
        if macros_dir:
            p = str(Path(macros_dir).expanduser().resolve())
            if p not in sys.path:
                sys.path.insert(0, p)

    def shutdown(self) -> None:
        self._serial.shutdown(wait=False, cancel_futures=True)
        self._pool.shutdown(wait=False, cancel_futures=True)

    # ------------------------------------------------------------------

    def submit(self, action: Action, window: WindowInfo | None, profile: str) -> None:
        if action.kind in ("none",):
            return
        if action.kind == "profile":
            self.on_profile(action.data)
            return
        executor = self._serial if action.kind in ("keys", "type", "sequence", "delay") else self._pool
        executor.submit(self._safe_run, action, window, profile)

    def run_now(self, action: Action, window: WindowInfo | None = None, profile: str = "") -> None:
        """Synchronous execution (used by tests and the `simulate` command)."""
        self._run(action, window, profile)

    def _safe_run(self, action: Action, window: WindowInfo | None, profile: str) -> None:
        try:
            self._run(action, window, profile)
        except Exception:
            log.exception("action %s (%s) failed", action.display(), action.kind)

    def _run(self, a: Action, window: WindowInfo | None, profile: str) -> None:
        k = a.kind
        if k == "keys":
            self.emit_combos(a.data)
        elif k == "type":
            self.type_text(a.data)
        elif k == "delay":
            time.sleep(a.data / 1000)
        elif k == "sequence":
            for step in a.data:
                if step.kind == "profile":
                    self.on_profile(step.data)
                else:
                    self._run(step, window, profile)
        elif k == "shell":
            self._shell(a.data)
        elif k == "python":
            self._python(a.data, window, profile)
        elif k == "http":
            self._http(a.data)
        elif k == "profile":
            self.on_profile(a.data)

    def emit_combos(self, combos: list[list[str]]) -> None:
        for combo in combos:
            with self.emit_lock:
                pressed = []
                try:
                    for key in combo:
                        self.emitter.key(key, True)
                        pressed.append(key)
                finally:
                    for key in reversed(pressed):   # never leave a modifier stuck
                        self.emitter.key(key, False)

    def type_text(self, text: str) -> None:
        with self.emit_lock:
            self.emitter.type_text(text)

    # ------------------------------------------------------------------

    @staticmethod
    def _shell(d: dict) -> None:
        cmd = d["cmd"]
        env = {**os.environ, **{k: str(v) for k, v in d["env"].items()}} if d["env"] else None
        cwd = os.path.expanduser(d["cwd"]) if d["cwd"] else None
        use_shell = isinstance(cmd, str)
        log.info("shell: %s", cmd if use_shell else shlex.join(cmd))
        kwargs: dict[str, Any] = {"shell": use_shell, "cwd": cwd, "env": env}
        if not d["wait"]:
            # Detach so the child survives and never inherits our console input.
            if sys.platform == "win32":
                kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS
            else:
                kwargs["start_new_session"] = True
            subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, **kwargs)
            return
        r = subprocess.run(cmd, capture_output=True, text=True, **kwargs)
        if r.returncode:
            log.warning("shell exited %s: %s", r.returncode, (r.stderr or "").strip()[:500])

    def _python(self, d: dict, window: WindowInfo | None, profile: str) -> None:
        mod_name, func_name = d["call"].split(":", 1)
        mod = importlib.import_module(mod_name)
        func = getattr(mod, func_name)
        func(MacroContext(self, window, profile), **d["args"])

    @staticmethod
    def _http(d: dict) -> None:
        body = None
        headers = dict(d.get("headers") or {})
        if "json" in d:
            body = json.dumps(d["json"]).encode()
            headers.setdefault("Content-Type", "application/json")
        elif "body" in d:
            body = str(d["body"]).encode()
        req = urllib.request.Request(d["url"], data=body, method=d["method"], headers=headers)
        with urllib.request.urlopen(req, timeout=float(d["timeout"])) as resp:
            log.info("http %s %s -> %s", d["method"], d["url"], resp.status)
