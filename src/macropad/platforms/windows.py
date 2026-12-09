"""Windows 11: Interception driver (input), SendInput (output), Win32 (context).

Interception (https://github.com/oblitum/Interception) is a signed keyboard /
mouse filter driver. It reports *which physical device* produced each stroke,
which is the only reliable way on Windows to swallow one keyboard while leaving
another untouched. The driver must be installed once with
``install-interception.exe /install`` (admin) followed by a reboot, and
``interception.dll`` must be findable (see ``_load_dll``).

The filter is applied **only to the numpad's device slot**, so the main
keyboard never passes through this process. The device list is re-scanned
every couple of seconds to survive reconnects (2.4 GHz sleep, Bluetooth).
"""

from __future__ import annotations

import ctypes
import logging
import os
import re
import sys
import time
from ctypes import wintypes
from pathlib import Path

from ..config import WindowInfo
from ..engine import KeyState
from ..keys import WIN_SCANCODES
from .base import AdapterError, DeviceInfo, EventCallback, InputAdapter, KeyEmitter, WindowProbe

log = logging.getLogger(__name__)

if sys.platform != "win32":  # pragma: no cover
    raise ImportError("windows backend only works on Windows")

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

# --------------------------------------------------------------------------
# Interception
# --------------------------------------------------------------------------

MAX_KEYBOARD = 10
FILTER_KEY_ALL = 0xFFFF
FILTER_KEY_NONE = 0x0000
KEY_UP, KEY_E0, KEY_E1 = 0x01, 0x02, 0x04


class KeyStroke(ctypes.Structure):
    _fields_ = [("code", ctypes.c_ushort), ("state", ctypes.c_ushort), ("information", ctypes.c_uint)]


class _StrokeBuf(ctypes.Union):
    # InterceptionStroke is sized for the (larger) mouse stroke.
    _fields_ = [("key", KeyStroke), ("raw", ctypes.c_char * 32)]


PREDICATE = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_int)

SCANCODES = WIN_SCANCODES  # set-1 make codes (| 0x100 with E0) -> canonical keys
SCANCODES_REV = {v: k for k, v in SCANCODES.items()}
FAKE_SHIFTS = {0x12A, 0x136}  # E0 2A / E0 36 emitted around extended keys

_VIDPID = [
    re.compile(r"VID_([0-9A-F]{4}).*?PID_([0-9A-F]{4})", re.I),                       # USB
    # Bluetooth: classic "VID&0002046d_PID&b342", BLE (HOGP) "DEV_VID&02046D_PID&B377".
    re.compile(r"VID&(?:[0-9A-F]{2}){1,2}?([0-9A-F]{4})_PID&([0-9A-F]{4})", re.I),
]


def _load_dll():
    candidates = []
    if env := os.environ.get("MACROPAD_INTERCEPTION_DLL"):
        candidates.append(Path(env))
    here = Path(__file__).resolve().parent
    from ..config import default_config_path
    cfg_dir = default_config_path().parent
    candidates += [cfg_dir / "interception.dll", here / "interception.dll", Path.cwd() / "interception.dll",
                   Path(sys.prefix) / "interception.dll"]
    for c in candidates:
        if c.is_file():
            dll = ctypes.CDLL(str(c))
            break
    else:
        try:
            dll = ctypes.CDLL("interception.dll")
        except OSError:
            raise AdapterError(
                "interception.dll not found. Download Interception from "
                "https://github.com/oblitum/Interception/releases, run "
                "'install-interception.exe /install' as admin, reboot, then put "
                "library/x64/interception.dll next to the config or set MACROPAD_INTERCEPTION_DLL."
            ) from None
    dll.interception_create_context.restype = ctypes.c_void_p
    dll.interception_destroy_context.argtypes = [ctypes.c_void_p]
    dll.interception_set_filter.argtypes = [ctypes.c_void_p, PREDICATE, ctypes.c_ushort]
    dll.interception_wait_with_timeout.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
    dll.interception_wait_with_timeout.restype = ctypes.c_int
    for fn in (dll.interception_receive, dll.interception_send):
        fn.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint]
        fn.restype = ctypes.c_int
    dll.interception_get_hardware_id.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint]
    dll.interception_get_hardware_id.restype = ctypes.c_uint
    return dll


def _hardware_id(dll, ctx, device: int) -> str:
    buf = ctypes.create_unicode_buffer(512)
    n = dll.interception_get_hardware_id(ctx, device, buf, ctypes.sizeof(buf))
    return buf.value if n else ""


def _vid_pid(hwid: str) -> tuple[int | None, int | None]:
    for rx in _VIDPID:
        if m := rx.search(hwid):
            return int(m.group(1), 16), int(m.group(2), 16)
    return None, None


class InterceptionAdapter(InputAdapter):
    RESCAN_S = 2.0

    def __init__(self, matches):
        super().__init__(matches)
        for m in matches:
            if m.vid is None and m.pid is None and not m.hardware_id:
                # Interception only exposes hardware ids, never product names.
                raise AdapterError(f"device match {m.describe()}: on Windows use vid/pid or hardware_id "
                                   "(see `macropad identify`)")
        self._dll = _load_dll()
        self._ctx = None
        self._targets: set[int] = set()
        self._last_device = 0
        self._pred = None

    # -- device selection --------------------------------------------------

    def _scan(self) -> set[int]:
        found = set()
        for dev in range(1, MAX_KEYBOARD + 1):
            hwid = _hardware_id(self._dll, self._ctx, dev)
            if not hwid:
                continue
            vid, pid = _vid_pid(hwid)
            if self.matches_device(vid, pid, "", hwid):
                found.add(dev)
        return found

    def _apply_filter(self, targets: set[int]) -> None:
        # Keep a reference: ctypes callbacks are freed when garbage collected.
        self._pred = PREDICATE(lambda d: 1 if d in targets else 0)
        self._dll.interception_set_filter(self._ctx, self._pred, FILTER_KEY_ALL)
        # Explicitly clear the filter on every other keyboard slot.
        others = PREDICATE(lambda d: 1 if 1 <= d <= MAX_KEYBOARD and d not in targets else 0)
        self._dll.interception_set_filter(self._ctx, others, FILTER_KEY_NONE)

    # -- main loop ---------------------------------------------------------

    def run(self, on_event: EventCallback) -> None:
        self._ctx = self._dll.interception_create_context()
        if not self._ctx:
            raise AdapterError("could not open the Interception driver (installed? rebooted after install?)")
        stroke = _StrokeBuf()
        down: set[str] = set()
        last_scan = 0.0
        try:
            while not self._stop.is_set():
                now = time.monotonic()
                if now - last_scan > self.RESCAN_S:
                    last_scan = now
                    targets = self._scan()
                    if targets != self._targets:
                        if not targets and down:
                            # Device vanished mid-press: release so nothing sticks.
                            for key in list(down):
                                try:
                                    on_event(key, KeyState.UP)
                                except Exception:
                                    log.exception("event handler failed")
                            down.clear()
                        if targets:
                            log.info("grabbed numpad on Interception keyboard slot(s) %s", sorted(targets))
                        else:
                            log.warning("device not connected yet (matching %s); waiting for it",
                                        ", ".join(m.describe() for m in self.matches))
                        self._targets = targets
                        self._apply_filter(targets)

                dev = self._dll.interception_wait_with_timeout(self._ctx, 250)
                if dev <= 0:
                    continue
                if self._dll.interception_receive(self._ctx, dev, ctypes.byref(stroke), 1) <= 0:
                    continue
                if dev not in self._targets:
                    # Stale filter after a reconnect: never eat another keyboard's input.
                    self._dll.interception_send(self._ctx, dev, ctypes.byref(stroke), 1)
                    continue
                self._last_device = dev
                ks = stroke.key
                if ks.state & KEY_E1:
                    continue
                code = ks.code | (0x100 if ks.state & KEY_E0 else 0)
                if code in FAKE_SHIFTS:
                    continue
                key = SCANCODES.get(code, f"SC_{code:02X}")
                if ks.state & KEY_UP:
                    down.discard(key)
                    state = KeyState.UP
                elif key in down:
                    state = KeyState.REPEAT
                else:
                    down.add(key)
                    state = KeyState.DOWN
                try:
                    on_event(key, state)
                except Exception:
                    log.exception("event handler failed")
        finally:
            try:
                self._apply_filter(set())
            finally:
                self._dll.interception_destroy_context(self._ctx)
                self._ctx = None

    def reinject(self, key: str, down: bool) -> bool:
        if not self._ctx or not self._last_device:
            return False
        code = SCANCODES_REV.get(key)
        if code is None:
            if m := re.fullmatch(r"SC_([0-9A-F]+)", key):
                code = int(m.group(1), 16)
            else:
                return False
        s = _StrokeBuf()
        s.key.code = code & 0xFF
        s.key.state = (0 if down else KEY_UP) | (KEY_E0 if code & 0x100 else 0)
        self._dll.interception_send(self._ctx, self._last_device, ctypes.byref(s), 1)
        return True

    # -- discovery ---------------------------------------------------------

    @staticmethod
    def list_devices() -> list[DeviceInfo]:
        dll = _load_dll()
        ctx = dll.interception_create_context()
        if not ctx:
            raise AdapterError("could not open the Interception driver")
        try:
            out = []
            for dev in range(1, MAX_KEYBOARD + 1):
                hwid = _hardware_id(dll, ctx, dev)
                if hwid:
                    vid, pid = _vid_pid(hwid)
                    out.append(DeviceInfo(f"keyboard slot {dev}", vid, pid, hwid))
            return out
        finally:
            dll.interception_destroy_context(ctx)

    @staticmethod
    def identify(timeout: float = 15.0) -> DeviceInfo | None:
        """Wait for a key press on any keyboard and report which device sent it."""
        dll = _load_dll()
        ctx = dll.interception_create_context()
        if not ctx:
            raise AdapterError("could not open the Interception driver")
        pred = PREDICATE(lambda d: 1 if 1 <= d <= MAX_KEYBOARD else 0)
        dll.interception_set_filter(ctx, pred, FILTER_KEY_ALL)
        stroke = _StrokeBuf()
        deadline = time.monotonic() + timeout
        try:
            while time.monotonic() < deadline:
                dev = dll.interception_wait_with_timeout(ctx, 200)
                if dev <= 0:
                    continue
                if dll.interception_receive(ctx, dev, ctypes.byref(stroke), 1) > 0:
                    dll.interception_send(ctx, dev, ctypes.byref(stroke), 1)  # never swallow
                    if not stroke.key.state & KEY_UP:
                        hwid = _hardware_id(dll, ctx, dev)
                        vid, pid = _vid_pid(hwid)
                        code = stroke.key.code | (0x100 if stroke.key.state & KEY_E0 else 0)
                        return DeviceInfo(f"keyboard slot {dev}", vid, pid, hwid,
                                          f"key {SCANCODES.get(code, hex(code))}")
            return None
        finally:
            dll.interception_set_filter(ctx, pred, FILTER_KEY_NONE)
            dll.interception_destroy_context(ctx)


# --------------------------------------------------------------------------
# SendInput emitter
# --------------------------------------------------------------------------

INPUT_KEYBOARD = 1
KEYEVENTF_EXTENDEDKEY, KEYEVENTF_KEYUP, KEYEVENTF_UNICODE = 0x0001, 0x0002, 0x0004
ULONG_PTR = ctypes.c_size_t


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD), ("wParamH", wintypes.WORD)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("ki", KEYBDINPUT), ("mi", MOUSEINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]


user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
user32.SendInput.restype = wintypes.UINT
user32.MapVirtualKeyW.argtypes = [wintypes.UINT, wintypes.UINT]
user32.MapVirtualKeyW.restype = wintypes.UINT

VK = {
    **{chr(c): ord(chr(c).upper()) for c in range(ord("a"), ord("z") + 1)},
    **{str(i): 0x30 + i for i in range(10)},
    **{f"f{i}": 0x6F + i for i in range(1, 25)},
    **{f"kp{i}": 0x60 + i for i in range(10)},
    "enter": 0x0D, "esc": 0x1B, "tab": 0x09, "space": 0x20, "backspace": 0x08,
    "delete": 0x2E, "insert": 0x2D, "home": 0x24, "end": 0x23, "pageup": 0x21, "pagedown": 0x22,
    "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28, "capslock": 0x14,
    "printscreen": 0x2C, "pause": 0x13, "menu": 0x5D, "numlock": 0x90, "scrolllock": 0x91,
    "minus": 0xBD, "equal": 0xBB, "leftbracket": 0xDB, "rightbracket": 0xDD,
    "semicolon": 0xBA, "quote": 0xDE, "grave": 0xC0, "backslash": 0xDC,
    "comma": 0xBC, "period": 0xBE, "slash": 0xBF, "iso102": 0xE2,
    "kpdot": 0x6E, "kpenter": 0x0D, "kpplus": 0x6B, "kpminus": 0x6D,
    "kpmultiply": 0x6A, "kpdivide": 0x6F, "kpequal": 0x92,
    "mute": 0xAD, "volumedown": 0xAE, "volumeup": 0xAF, "nexttrack": 0xB0,
    "prevtrack": 0xB1, "stop": 0xB2, "playpause": 0xB3,
    "browserback": 0xA6, "browserforward": 0xA7,
    "ctrl": 0xA2, "shift": 0xA0, "alt": 0xA4, "super": 0x5B,
}
EXTENDED = {"delete", "insert", "home", "end", "pageup", "pagedown", "left", "up", "right", "down",
            "printscreen", "menu", "numlock", "kpenter", "kpdivide", "super", "mute", "volumedown",
            "volumeup", "nexttrack", "prevtrack", "stop", "playpause", "browserback", "browserforward"}


class SendInputEmitter(KeyEmitter):
    def _send(self, *inputs: INPUT) -> None:
        arr = (INPUT * len(inputs))(*inputs)
        if user32.SendInput(len(inputs), arr, ctypes.sizeof(INPUT)) != len(inputs):
            log.warning("SendInput blocked (UIPI? target window runs elevated): %s",
                        ctypes.WinError(ctypes.get_last_error()))

    def key(self, name: str, down: bool) -> None:
        vk = VK.get(name)
        if vk is None:
            log.warning("no Windows mapping for key %r", name)
            return
        flags = 0 if down else KEYEVENTF_KEYUP
        if name in EXTENDED:
            flags |= KEYEVENTF_EXTENDEDKEY
        scan = user32.MapVirtualKeyW(vk, 0)
        self._send(INPUT(type=INPUT_KEYBOARD, ki=KEYBDINPUT(vk, scan, flags, 0, 0)))

    def type_text(self, text: str) -> None:
        for ch in text:
            if ch == "\n":
                self.key("enter", True); self.key("enter", False)
                continue
            if ch == "\t":
                self.key("tab", True); self.key("tab", False)
                continue
            data = ch.encode("utf-16-le")
            units = [int.from_bytes(data[i:i + 2], "little") for i in range(0, len(data), 2)]
            seq = []
            for u in units:
                seq.append(INPUT(type=INPUT_KEYBOARD, ki=KEYBDINPUT(0, u, KEYEVENTF_UNICODE, 0, 0)))
            for u in units:
                seq.append(INPUT(type=INPUT_KEYBOARD,
                                 ki=KEYBDINPUT(0, u, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP, 0, 0)))
            self._send(*seq)


# --------------------------------------------------------------------------
# Foreground window probe
# --------------------------------------------------------------------------

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
user32.GetForegroundWindow.restype = wintypes.HWND
user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
kernel32.OpenProcess.restype = wintypes.HANDLE
kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
kernel32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                                ctypes.POINTER(wintypes.DWORD)]
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
user32.EnumChildWindows.argtypes = [wintypes.HWND, WNDENUMPROC, wintypes.LPARAM]


def _pid_of(hwnd) -> int:
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value


def _exe_of(pid: int) -> str:
    h = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(1024)
        size = wintypes.DWORD(len(buf))
        if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            return Path(buf.value).name
        return ""
    finally:
        kernel32.CloseHandle(h)


class Win32WindowProbe(WindowProbe):
    def active(self) -> WindowInfo | None:
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return None
        n = user32.GetWindowTextLengthW(hwnd)
        buf = ctypes.create_unicode_buffer(n + 1)
        user32.GetWindowTextW(hwnd, buf, n + 1)
        pid = _pid_of(hwnd)
        exe = _exe_of(pid)
        if exe.lower() == "applicationframehost.exe":
            # UWP apps are hosted; the real process owns a child window.
            found: list[int] = []

            @WNDENUMPROC
            def cb(child, _lp):
                cpid = _pid_of(child)
                if cpid != pid:
                    found.append(cpid)
                    return False
                return True

            user32.EnumChildWindows(hwnd, cb, 0)
            if found:
                pid = found[0]
                exe = _exe_of(pid) or exe
        return WindowInfo(app=exe, title=buf.value, pid=pid, app_name=exe.rsplit(".", 1)[0])
