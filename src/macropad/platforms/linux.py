"""Linux: evdev EVIOCGRAB (input), uinput (output), X11/Wayland IPC (context).

Permissions: the user needs read access to the numpad's ``/dev/input/event*``
nodes and write access to ``/dev/uinput``. See ``packaging/linux/99-macropad.rules``.
"""

from __future__ import annotations

import json
import logging
import os
import select
import shutil
import subprocess
import sys
import time
from pathlib import Path

from ..config import WindowInfo
from ..engine import KeyState
from ..keys import OUTPUT_KEYS
from .base import AdapterError, DeviceInfo, EventCallback, InputAdapter, KeyEmitter, WindowProbe

log = logging.getLogger(__name__)

if not sys.platform.startswith("linux"):  # pragma: no cover
    raise ImportError("linux backend only works on Linux")

try:
    import evdev
    from evdev import ecodes
except ImportError as e:  # pragma: no cover
    raise AdapterError("python-evdev is required on Linux: pip install evdev") from e

VIRTUAL_NAME = "macropad-virtual-keyboard"

EVDEV_TO_KEY = {
    **{f"KEY_KP{i}": f"KP_{i}" for i in range(10)},
    "KEY_KPDOT": "KP_DOT", "KEY_KPENTER": "KP_ENTER", "KEY_KPPLUS": "KP_PLUS",
    "KEY_KPMINUS": "KP_MINUS", "KEY_KPASTERISK": "KP_MULTIPLY", "KEY_KPSLASH": "KP_DIVIDE",
    "KEY_KPEQUAL": "KP_EQUAL", "KEY_NUMLOCK": "NUMLOCK", "KEY_BACKSPACE": "BACKSPACE",
    "KEY_ESC": "ESC", "KEY_TAB": "TAB",
    **{f"KEY_{i}": f"DIGIT_{i}" for i in range(10)},
    "KEY_COMPOSE": "MENU", "KEY_SYSRQ": "PRINT",
}


def _key_name(code: int) -> str:
    names = ecodes.KEY.get(code) or ecodes.BTN.get(code) or f"KEY_{code}"
    if isinstance(names, (list, tuple)):
        names = names[0]
    return EVDEV_TO_KEY.get(names, names.removeprefix("KEY_"))


class EvdevAdapter(InputAdapter):
    RESCAN_S = 2.0

    def _open_matching(self) -> list["evdev.InputDevice"]:
        devs = []
        for path in evdev.list_devices():
            try:
                d = evdev.InputDevice(path)
            except OSError:
                continue
            if d.name == VIRTUAL_NAME or ecodes.EV_KEY not in d.capabilities():
                d.close()
                continue
            if self.matches_device(d.info.vendor, d.info.product, d.name, d.phys or path):
                devs.append(d)
            else:
                d.close()
        return devs

    def run(self, on_event: EventCallback) -> None:
        devices: dict[int, evdev.InputDevice] = {}
        down: set[str] = set()
        last_scan = 0.0
        try:
            while not self._stop.is_set():
                if not devices and time.monotonic() - last_scan > self.RESCAN_S:
                    last_scan = time.monotonic()
                    for d in self._open_matching():
                        try:
                            d.grab()
                        except OSError as e:
                            log.error("cannot grab %s (%s): %s", d.path, d.name, e)
                            d.close()
                            continue
                        devices[d.fd] = d
                        log.info("grabbed %s %s", d.path, d.name)
                    if not devices:
                        log.debug("device not present (matching %s)",
                                  ", ".join(m.describe() for m in self.matches))
                if not devices:
                    self._stop.wait(0.5)
                    continue
                r, _, _ = select.select(list(devices), [], [], 0.5)
                for fd in r:
                    d = devices[fd]
                    try:
                        events = list(d.read())
                    except BlockingIOError:
                        continue
                    except OSError:
                        log.warning("lost device %s", d.path)
                        devices.pop(fd, None)
                        try:
                            d.close()
                        except OSError:
                            pass
                        if not devices:
                            for key in list(down):  # release so nothing sticks
                                try:
                                    on_event(key, KeyState.UP)
                                except Exception:
                                    log.exception("event handler failed")
                            down.clear()
                        continue
                    for ev in events:
                        if ev.type != ecodes.EV_KEY:
                            continue
                        state = {0: KeyState.UP, 1: KeyState.DOWN, 2: KeyState.REPEAT}.get(ev.value)
                        if state is None:
                            continue
                        key = _key_name(ev.code)
                        (down.discard if state is KeyState.UP else down.add)(key)
                        try:
                            on_event(key, state)
                        except Exception:
                            log.exception("event handler failed")
        finally:
            for d in devices.values():
                try:
                    d.ungrab()
                    d.close()
                except OSError:
                    pass

    @staticmethod
    def list_devices() -> list[DeviceInfo]:
        out = []
        for path in evdev.list_devices():
            try:
                d = evdev.InputDevice(path)
            except PermissionError:
                out.append(DeviceInfo("<permission denied>", None, None, path))
                continue
            caps = d.capabilities().get(ecodes.EV_KEY, [])
            if not caps:
                continue
            kp = ecodes.KEY_KP0 in caps
            bus = {ecodes.BUS_USB: "usb", ecodes.BUS_BLUETOOTH: "bluetooth"}.get(d.info.bustype, str(d.info.bustype))
            out.append(DeviceInfo(d.name, d.info.vendor, d.info.product, f"{path}  phys={d.phys}",
                                  f"{bus}{', has keypad keys' if kp else ''}"))
            d.close()
        return out


# --------------------------------------------------------------------------
# uinput emitter
# --------------------------------------------------------------------------

OUT_TO_EVDEV = {
    **{chr(c): f"KEY_{chr(c).upper()}" for c in range(ord("a"), ord("z") + 1)},
    **{str(i): f"KEY_{i}" for i in range(10)},
    **{f"f{i}": f"KEY_F{i}" for i in range(1, 25)},
    **{f"kp{i}": f"KEY_KP{i}" for i in range(10)},
    "enter": "KEY_ENTER", "esc": "KEY_ESC", "tab": "KEY_TAB", "space": "KEY_SPACE",
    "backspace": "KEY_BACKSPACE", "delete": "KEY_DELETE", "insert": "KEY_INSERT",
    "home": "KEY_HOME", "end": "KEY_END", "pageup": "KEY_PAGEUP", "pagedown": "KEY_PAGEDOWN",
    "left": "KEY_LEFT", "right": "KEY_RIGHT", "up": "KEY_UP", "down": "KEY_DOWN",
    "capslock": "KEY_CAPSLOCK", "printscreen": "KEY_SYSRQ", "pause": "KEY_PAUSE",
    "menu": "KEY_COMPOSE", "numlock": "KEY_NUMLOCK", "scrolllock": "KEY_SCROLLLOCK",
    "minus": "KEY_MINUS", "equal": "KEY_EQUAL", "leftbracket": "KEY_LEFTBRACE",
    "rightbracket": "KEY_RIGHTBRACE", "semicolon": "KEY_SEMICOLON", "quote": "KEY_APOSTROPHE",
    "grave": "KEY_GRAVE", "backslash": "KEY_BACKSLASH", "comma": "KEY_COMMA",
    "period": "KEY_DOT", "slash": "KEY_SLASH", "iso102": "KEY_102ND",
    "kpdot": "KEY_KPDOT", "kpenter": "KEY_KPENTER", "kpplus": "KEY_KPPLUS",
    "kpminus": "KEY_KPMINUS", "kpmultiply": "KEY_KPASTERISK", "kpdivide": "KEY_KPSLASH",
    "kpequal": "KEY_KPEQUAL",
    "mute": "KEY_MUTE", "volumeup": "KEY_VOLUMEUP", "volumedown": "KEY_VOLUMEDOWN",
    "playpause": "KEY_PLAYPAUSE", "nexttrack": "KEY_NEXTSONG", "prevtrack": "KEY_PREVIOUSSONG",
    "stop": "KEY_STOPCD", "browserback": "KEY_BACK", "browserforward": "KEY_FORWARD",
    "brightnessup": "KEY_BRIGHTNESSUP", "brightnessdown": "KEY_BRIGHTNESSDOWN",
    "ctrl": "KEY_LEFTCTRL", "shift": "KEY_LEFTSHIFT", "alt": "KEY_LEFTALT", "super": "KEY_LEFTMETA",
}


class UinputEmitter(KeyEmitter):
    def __init__(self):
        self._codes = {k: ecodes.ecodes[v] for k, v in OUT_TO_EVDEV.items() if v in ecodes.ecodes}
        missing = set(OUTPUT_KEYS) - set(self._codes)
        if missing:
            log.debug("no evdev code for %s", sorted(missing))
        try:
            self._ui = evdev.UInput({ecodes.EV_KEY: sorted(set(self._codes.values()))}, name=VIRTUAL_NAME)
        except (OSError, evdev.UInputError) as e:
            raise AdapterError(f"cannot open /dev/uinput ({e}); install the udev rule from packaging/linux") from e
        time.sleep(0.05)  # let the compositor pick up the new device

    def key(self, name: str, down: bool) -> None:
        code = self._codes.get(name)
        if code is None:
            log.warning("no evdev mapping for key %r", name)
            return
        self._ui.write(ecodes.EV_KEY, code, 1 if down else 0)
        self._ui.syn()

    def type_text(self, text: str) -> None:
        if text.isascii():
            super().type_text(text)
            return
        # Non-ASCII needs layout-aware typing: delegate to a helper tool.
        for tool, args in (("wtype", [text]), ("xdotool", ["type", "--", text]), ("ydotool", ["type", text])):
            if shutil.which(tool):
                subprocess.run([tool, *args], check=False)
                return
        log.warning("cannot type non-ASCII text without wtype/xdotool/ydotool installed")

    def close(self) -> None:
        self._ui.close()


# --------------------------------------------------------------------------
# Active window probe
# --------------------------------------------------------------------------

def _run(args: list[str]) -> str | None:
    try:
        r = subprocess.run(args, capture_output=True, text=True, timeout=0.5)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return r.stdout if r.returncode == 0 else None


def _comm(pid: int | None) -> str:
    if not pid:
        return ""
    try:
        return Path(f"/proc/{pid}/comm").read_text().strip()
    except OSError:
        return ""


class LinuxWindowProbe(WindowProbe):
    """Tries compositor-specific IPC first, then X11 (also covers XWayland apps)."""

    def __init__(self):
        self._method = None
        desktop = os.environ.get("XDG_CURRENT_DESKTOP", "").lower()
        order = []
        if os.environ.get("HYPRLAND_INSTANCE_SIGNATURE") and shutil.which("hyprctl"):
            order.append(self._hyprland)
        if os.environ.get("SWAYSOCK") and shutil.which("swaymsg"):
            order.append(self._sway)
        if "kde" in desktop and shutil.which("kdotool"):
            order.append(self._kde)
        if "gnome" in desktop and shutil.which("gdbus"):
            order.append(self._gnome)
        if os.environ.get("DISPLAY") and shutil.which("xdotool"):
            order.append(self._x11)
        self._order = order
        if not order:
            log.warning("no active-window method available (install xdotool, or kdotool / the GNOME "
                        "'Window Calls' extension on Wayland); only the default profile will be used")

    def active(self) -> WindowInfo | None:
        for m in ([self._method] if self._method else []) + self._order:
            info = m()
            if info is not None:
                self._method = m
                return info
        return None

    @staticmethod
    def _hyprland() -> WindowInfo | None:
        out = _run(["hyprctl", "activewindow", "-j"])
        if not out:
            return None
        d = json.loads(out or "{}")
        pid = d.get("pid")
        return WindowInfo(app=_comm(pid) or d.get("class", ""), title=d.get("title", ""),
                          pid=pid, app_name=d.get("class", ""))

    @staticmethod
    def _sway() -> WindowInfo | None:
        out = _run(["swaymsg", "-t", "get_tree"])
        if not out:
            return None
        stack = [json.loads(out)]
        while stack:
            n = stack.pop()
            if n.get("focused") and n.get("pid"):
                pid = n["pid"]
                cls = n.get("app_id") or (n.get("window_properties") or {}).get("class", "")
                return WindowInfo(app=_comm(pid) or cls, title=n.get("name") or "", pid=pid, app_name=cls)
            stack += n.get("nodes", []) + n.get("floating_nodes", [])
        return None

    @staticmethod
    def _kde() -> WindowInfo | None:
        wid = (_run(["kdotool", "getactivewindow"]) or "").strip()
        if not wid:
            return None
        title = (_run(["kdotool", "getwindowname", wid]) or "").strip()
        pid_s = (_run(["kdotool", "getwindowpid", wid]) or "").strip()
        pid = int(pid_s) if pid_s.isdigit() else None
        cls = (_run(["kdotool", "getwindowclassname", wid]) or "").strip()
        return WindowInfo(app=_comm(pid) or cls, title=title, pid=pid, app_name=cls)

    @staticmethod
    def _gnome() -> WindowInfo | None:
        # Requires the "Window Calls" GNOME Shell extension.
        out = _run(["gdbus", "call", "--session", "--dest", "org.gnome.Shell",
                    "--object-path", "/org/gnome/Shell/Extensions/Windows",
                    "--method", "org.gnome.Shell.Extensions.Windows.List"])
        if not out:
            return None
        start, end = out.find("["), out.rfind("]")
        if start < 0:
            return None
        try:
            wins = json.loads(out[start:end + 1].replace("\\'", "'"))
        except json.JSONDecodeError:
            return None
        for w in wins:
            if w.get("focus"):
                pid = w.get("pid")
                cls = w.get("wm_class", "")
                return WindowInfo(app=_comm(pid) or cls, title=w.get("title", ""), pid=pid, app_name=cls)
        return None

    @staticmethod
    def _x11() -> WindowInfo | None:
        out = _run(["xdotool", "getactivewindow", "getwindowname", "getwindowpid"])
        if not out:
            return None
        lines = out.splitlines()
        title = lines[0] if lines else ""
        pid = int(lines[1]) if len(lines) > 1 and lines[1].strip().isdigit() else None
        cls = (_run(["xdotool", "getactivewindow", "getwindowclassname"]) or "").strip()
        return WindowInfo(app=_comm(pid) or cls, title=title, pid=pid, app_name=cls)
