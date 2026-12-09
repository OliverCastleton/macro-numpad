"""macOS: IOHIDManager seize (input), Quartz CGEvent (output), NSWorkspace (context).

Seizing a keyboard (``kIOHIDOptionsTypeSeizeDevice``) needs the *Input
Monitoring* permission and, on recent macOS versions, usually root. If that
is not acceptable use the Karabiner-Elements bridge instead
(``backend: udp`` + ``macropad karabiner``), which needs no root.
Emitting keys needs the *Accessibility* permission for the Python binary.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import logging
import sys

from ..config import WindowInfo
from ..engine import KeyState
from ..keys import HID_CONSUMER_USAGES, HID_KEYBOARD_USAGES
from .base import AdapterError, DeviceInfo, EventCallback, InputAdapter, KeyEmitter, WindowProbe

log = logging.getLogger(__name__)

if sys.platform != "darwin":  # pragma: no cover
    raise ImportError("macos backend only works on macOS")

cf = ctypes.CDLL(ctypes.util.find_library("CoreFoundation"))
iokit = ctypes.CDLL(ctypes.util.find_library("IOKit"))

vp = ctypes.c_void_p
kCFAllocatorDefault = None
kCFNumberSInt32Type = 3
kCFNumberSInt64Type = 4
kCFStringEncodingUTF8 = 0x08000100
kIOHIDOptionsTypeNone = 0
kIOHIDOptionsTypeSeizeDevice = 1
kIOReturnSuccess = 0

cf.CFDictionaryCreateMutable.restype = vp
cf.CFDictionaryCreateMutable.argtypes = [vp, ctypes.c_long, vp, vp]
cf.CFDictionarySetValue.argtypes = [vp, vp, vp]
cf.CFArrayCreateMutable.restype = vp
cf.CFArrayCreateMutable.argtypes = [vp, ctypes.c_long, vp]
cf.CFArrayAppendValue.argtypes = [vp, vp]
cf.CFNumberCreate.restype = vp
cf.CFNumberCreate.argtypes = [vp, ctypes.c_int, vp]
cf.CFNumberGetValue.argtypes = [vp, ctypes.c_int, vp]
cf.CFNumberGetValue.restype = ctypes.c_bool
cf.CFStringCreateWithCString.restype = vp
cf.CFStringCreateWithCString.argtypes = [vp, ctypes.c_char_p, ctypes.c_uint32]
cf.CFStringGetCString.argtypes = [vp, ctypes.c_char_p, ctypes.c_long, ctypes.c_uint32]
cf.CFStringGetCString.restype = ctypes.c_bool
cf.CFGetTypeID.argtypes = [vp]
cf.CFGetTypeID.restype = ctypes.c_ulong
cf.CFStringGetTypeID.restype = ctypes.c_ulong
cf.CFNumberGetTypeID.restype = ctypes.c_ulong
cf.CFSetGetCount.argtypes = [vp]
cf.CFSetGetCount.restype = ctypes.c_long
cf.CFSetGetValues.argtypes = [vp, vp]
cf.CFRelease.argtypes = [vp]
cf.CFRunLoopGetCurrent.restype = vp
cf.CFRunLoopRunInMode.argtypes = [vp, ctypes.c_double, ctypes.c_bool]
cf.CFRunLoopRunInMode.restype = ctypes.c_int32

kCFTypeDictionaryKeyCallBacks = ctypes.addressof(ctypes.c_char.in_dll(cf, "kCFTypeDictionaryKeyCallBacks"))
kCFTypeDictionaryValueCallBacks = ctypes.addressof(ctypes.c_char.in_dll(cf, "kCFTypeDictionaryValueCallBacks"))
kCFTypeArrayCallBacks = ctypes.addressof(ctypes.c_char.in_dll(cf, "kCFTypeArrayCallBacks"))
kCFRunLoopDefaultMode = vp.in_dll(cf, "kCFRunLoopDefaultMode")

IOHIDValueCallback = ctypes.CFUNCTYPE(None, vp, ctypes.c_int32, vp, vp)
IOHIDDeviceCallback = ctypes.CFUNCTYPE(None, vp, ctypes.c_int32, vp, vp)

iokit.IOHIDManagerCreate.restype = vp
iokit.IOHIDManagerCreate.argtypes = [vp, ctypes.c_uint32]
iokit.IOHIDManagerSetDeviceMatchingMultiple.argtypes = [vp, vp]
iokit.IOHIDManagerRegisterInputValueCallback.argtypes = [vp, IOHIDValueCallback, vp]
iokit.IOHIDManagerRegisterDeviceRemovalCallback.argtypes = [vp, IOHIDDeviceCallback, vp]
iokit.IOHIDManagerScheduleWithRunLoop.argtypes = [vp, vp, vp]
iokit.IOHIDManagerUnscheduleFromRunLoop.argtypes = [vp, vp, vp]
iokit.IOHIDManagerOpen.argtypes = [vp, ctypes.c_uint32]
iokit.IOHIDManagerOpen.restype = ctypes.c_int32
iokit.IOHIDManagerClose.argtypes = [vp, ctypes.c_uint32]
iokit.IOHIDManagerCopyDevices.restype = vp
iokit.IOHIDManagerCopyDevices.argtypes = [vp]
iokit.IOHIDDeviceGetProperty.restype = vp
iokit.IOHIDDeviceGetProperty.argtypes = [vp, vp]
iokit.IOHIDValueGetElement.restype = vp
iokit.IOHIDValueGetElement.argtypes = [vp]
iokit.IOHIDValueGetIntegerValue.restype = ctypes.c_long
iokit.IOHIDValueGetIntegerValue.argtypes = [vp]
iokit.IOHIDElementGetUsagePage.restype = ctypes.c_uint32
iokit.IOHIDElementGetUsagePage.argtypes = [vp]
iokit.IOHIDElementGetUsage.restype = ctypes.c_uint32
iokit.IOHIDElementGetUsage.argtypes = [vp]


def _cfstr(s: str):
    return cf.CFStringCreateWithCString(None, s.encode(), kCFStringEncodingUTF8)


def _cfnum(n: int):
    v = ctypes.c_int32(n)
    return cf.CFNumberCreate(None, kCFNumberSInt32Type, ctypes.byref(v))


def _py(ref) -> str | int | None:
    if not ref:
        return None
    tid = cf.CFGetTypeID(ref)
    if tid == cf.CFStringGetTypeID():
        buf = ctypes.create_string_buffer(512)
        return buf.value.decode(errors="replace") if cf.CFStringGetCString(ref, buf, 512, kCFStringEncodingUTF8) else None
    if tid == cf.CFNumberGetTypeID():
        v = ctypes.c_int64()
        return v.value if cf.CFNumberGetValue(ref, kCFNumberSInt64Type, ctypes.byref(v)) else None
    return None


def _prop(device, key: str):
    k = _cfstr(key)
    try:
        return _py(iokit.IOHIDDeviceGetProperty(device, k))
    finally:
        cf.CFRelease(k)


def _matching(entries: list[dict]) -> int:
    arr = cf.CFArrayCreateMutable(None, 0, kCFTypeArrayCallBacks)
    for e in entries:
        d = cf.CFDictionaryCreateMutable(None, 0, kCFTypeDictionaryKeyCallBacks, kCFTypeDictionaryValueCallBacks)
        for k, v in e.items():
            ck = _cfstr(k)
            cv = _cfnum(v) if isinstance(v, int) else _cfstr(v)
            cf.CFDictionarySetValue(d, ck, cv)
            cf.CFRelease(ck)
            cf.CFRelease(cv)
        cf.CFArrayAppendValue(arr, d)
        cf.CFRelease(d)
    return arr


HID_USAGES = HID_KEYBOARD_USAGES  # keyboard page 0x07 -> canonical keys


class IOHIDAdapter(InputAdapter):
    def _entries(self) -> list[dict]:
        out = []
        for m in self.matches:
            # An empty IOKit matching dict matches (and would seize) every HID device.
            if m.vid is None and not m.name:
                raise AdapterError(f"device match {m.describe()}: on macOS give vid/pid or the exact product name")
            if m.hardware_id:
                log.warning("hardware_id is ignored on macOS (%s)", m.describe())
            e: dict = {}
            if m.vid is not None:
                e["VendorID"] = m.vid
            if m.pid is not None:
                e["ProductID"] = m.pid
            if m.name:
                e["Product"] = m.name   # exact product name on macOS
            out.append(e)
        return out

    def run(self, on_event: EventCallback) -> None:
        mgr = iokit.IOHIDManagerCreate(None, kIOHIDOptionsTypeNone)
        arr = _matching(self._entries())
        iokit.IOHIDManagerSetDeviceMatchingMultiple(mgr, arr)
        cf.CFRelease(arr)
        down: set[str] = set()

        def callback(_ctx, _result, _sender, value):
            try:
                el = iokit.IOHIDValueGetElement(value)
                page = iokit.IOHIDElementGetUsagePage(el)
                usage = iokit.IOHIDElementGetUsage(el)
                if page == 0x07:
                    if not 0x04 <= usage <= 0xE7:
                        return
                    key = HID_USAGES.get(usage, f"HID_{usage:02X}")
                elif page == 0x0C and usage in HID_CONSUMER_USAGES:
                    key = HID_CONSUMER_USAGES[usage]   # media keys (e.g. K380s top row)
                else:
                    return
                pressed = iokit.IOHIDValueGetIntegerValue(value) != 0
                if pressed:
                    state = KeyState.REPEAT if key in down else KeyState.DOWN
                    down.add(key)
                else:
                    down.discard(key)
                    state = KeyState.UP
                on_event(key, state)
            except Exception:
                log.exception("HID callback failed")

        def removed(_ctx, _result, _sender, _device):
            # Release everything the vanished device was holding so nothing sticks.
            for key in list(down):
                down.discard(key)
                try:
                    on_event(key, KeyState.UP)
                except Exception:
                    log.exception("HID removal handler failed")
            log.warning("numpad disconnected")

        self._cb = IOHIDValueCallback(callback)  # keep alive
        self._rm_cb = IOHIDDeviceCallback(removed)
        iokit.IOHIDManagerRegisterInputValueCallback(mgr, self._cb, None)
        iokit.IOHIDManagerRegisterDeviceRemovalCallback(mgr, self._rm_cb, None)
        loop = cf.CFRunLoopGetCurrent()
        iokit.IOHIDManagerScheduleWithRunLoop(mgr, loop, kCFRunLoopDefaultMode)
        rc = iokit.IOHIDManagerOpen(mgr, kIOHIDOptionsTypeSeizeDevice)
        if rc != kIOReturnSuccess:
            raise AdapterError(
                f"IOHIDManagerOpen(seize) failed (0x{rc & 0xFFFFFFFF:08x}). Grant Input Monitoring "
                "to your terminal/python, run with sudo, or use the Karabiner bridge (backend: udp)."
            )
        log.info("IOHIDManager seized devices matching %s", ", ".join(m.describe() for m in self.matches))
        try:
            while not self._stop.is_set():
                cf.CFRunLoopRunInMode(kCFRunLoopDefaultMode, 0.25, False)
        finally:
            iokit.IOHIDManagerUnscheduleFromRunLoop(mgr, loop, kCFRunLoopDefaultMode)
            iokit.IOHIDManagerClose(mgr, kIOHIDOptionsTypeNone)
            cf.CFRelease(mgr)

    @staticmethod
    def list_devices() -> list[DeviceInfo]:
        mgr = iokit.IOHIDManagerCreate(None, kIOHIDOptionsTypeNone)
        arr = _matching([{"DeviceUsagePage": 0x01, "DeviceUsage": 0x06},   # keyboards
                         {"DeviceUsagePage": 0x01, "DeviceUsage": 0x07}])  # keypads
        iokit.IOHIDManagerSetDeviceMatchingMultiple(mgr, arr)
        cf.CFRelease(arr)
        iokit.IOHIDManagerOpen(mgr, kIOHIDOptionsTypeNone)
        out = []
        devset = iokit.IOHIDManagerCopyDevices(mgr)
        if devset:
            n = cf.CFSetGetCount(devset)
            values = (vp * n)()
            cf.CFSetGetValues(devset, values)
            for dev in values:
                out.append(DeviceInfo(
                    str(_prop(dev, "Product") or "?"), _prop(dev, "VendorID"), _prop(dev, "ProductID"),
                    f"location=0x{(_prop(dev, 'LocationID') or 0):x}", str(_prop(dev, "Transport") or ""),
                ))
            cf.CFRelease(devset)
        iokit.IOHIDManagerClose(mgr, kIOHIDOptionsTypeNone)
        cf.CFRelease(mgr)
        return out


# --------------------------------------------------------------------------
# Quartz emitter
# --------------------------------------------------------------------------

try:
    import Quartz
    from AppKit import NSEvent, NSWorkspace
except ImportError as e:  # pragma: no cover
    raise AdapterError("pyobjc is required on macOS: pip install pyobjc-framework-Quartz pyobjc-framework-Cocoa") from e

MAC_KEYCODES = {
    "a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6, "x": 7, "c": 8, "v": 9, "b": 11,
    "q": 12, "w": 13, "e": 14, "r": 15, "y": 16, "t": 17, "1": 18, "2": 19, "3": 20, "4": 21,
    "6": 22, "5": 23, "equal": 24, "9": 25, "7": 26, "minus": 27, "8": 28, "0": 29,
    "rightbracket": 30, "o": 31, "u": 32, "leftbracket": 33, "i": 34, "p": 35, "enter": 36,
    "l": 37, "j": 38, "quote": 39, "k": 40, "semicolon": 41, "backslash": 42, "comma": 43,
    "slash": 44, "iso102": 10, "n": 45, "m": 46, "period": 47, "tab": 48, "space": 49, "grave": 50,
    "backspace": 51, "esc": 53, "super": 55, "shift": 56, "capslock": 57, "alt": 58, "ctrl": 59,
    "kpdot": 65, "kpmultiply": 67, "kpplus": 69, "numlock": 71, "kpdivide": 75, "kpenter": 76,
    "kpminus": 78, "kpequal": 81, "kp0": 82, "kp1": 83, "kp2": 84, "kp3": 85, "kp4": 86,
    "kp5": 87, "kp6": 88, "kp7": 89, "kp8": 91, "kp9": 92,
    "f1": 122, "f2": 120, "f3": 99, "f4": 118, "f5": 96, "f6": 97, "f7": 98, "f8": 100,
    "f9": 101, "f10": 109, "f11": 103, "f12": 111, "f13": 105, "f14": 107, "f15": 113,
    "f16": 106, "f17": 64, "f18": 79, "f19": 80, "f20": 90,
    "insert": 114, "home": 115, "pageup": 116, "delete": 117, "end": 119, "pagedown": 121,
    "left": 123, "right": 124, "down": 125, "up": 126, "menu": 110,
}
# NX_KEYTYPE_* values for media keys (sent as NSSystemDefined events).
MEDIA_KEYS = {"volumeup": 0, "volumedown": 1, "brightnessup": 2, "brightnessdown": 3, "mute": 7,
              "playpause": 16, "nexttrack": 17, "prevtrack": 18}
MOD_FLAGS = {"shift": Quartz.kCGEventFlagMaskShift, "ctrl": Quartz.kCGEventFlagMaskControl,
             "alt": Quartz.kCGEventFlagMaskAlternate, "super": Quartz.kCGEventFlagMaskCommand}


class QuartzEmitter(KeyEmitter):
    def __init__(self):
        self._mods = 0
        self._src = Quartz.CGEventSourceCreate(Quartz.kCGEventSourceStateHIDSystemState)

    def key(self, name: str, down: bool) -> None:
        if name in MEDIA_KEYS:
            self._media(MEDIA_KEYS[name], down)
            return
        code = MAC_KEYCODES.get(name)
        if code is None:
            log.warning("no macOS mapping for key %r", name)
            return
        if name in MOD_FLAGS:
            self._mods = self._mods | MOD_FLAGS[name] if down else self._mods & ~MOD_FLAGS[name]
        ev = Quartz.CGEventCreateKeyboardEvent(self._src, code, down)
        # Keep modifiers physically held on the main keyboard (e.g. Cmd + numpad +).
        flags = Quartz.CGEventSourceFlagsState(Quartz.kCGEventSourceStateHIDSystemState) | self._mods
        if name in MOD_FLAGS and not down:
            flags &= ~MOD_FLAGS[name]
        if name.startswith("kp"):
            flags |= Quartz.kCGEventFlagMaskNumericPad
        Quartz.CGEventSetFlags(ev, flags)
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev)

    @staticmethod
    def _media(key_type: int, down: bool) -> None:
        flags = 0xA00 if down else 0xB00
        data1 = (key_type << 16) | ((0xA if down else 0xB) << 8)
        ev = NSEvent.otherEventWithType_location_modifierFlags_timestamp_windowNumber_context_subtype_data1_data2_(
            14, (0, 0), flags, 0, 0, None, 8, data1, -1)
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev.CGEvent())

    def type_text(self, text: str) -> None:
        for ch in text:
            for down in (True, False):
                ev = Quartz.CGEventCreateKeyboardEvent(self._src, 0, down)
                Quartz.CGEventKeyboardSetUnicodeString(ev, len(ch.encode("utf-16-le")) // 2, ch)
                Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev)


class MacWindowProbe(WindowProbe):
    def active(self) -> WindowInfo | None:
        from AppKit import NSRunningApplication
        # The window list is ordered front-to-back and, unlike
        # NSWorkspace.frontmostApplication, does not depend on the main run loop
        # being pumped (it is not in --no-hud mode).
        wins = Quartz.CGWindowListCopyWindowInfo(
            Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements,
            Quartz.kCGNullWindowID) or []
        front = next((w for w in wins if w.get("kCGWindowLayer") == 0), None)
        app = None
        if front is not None:
            app = NSRunningApplication.runningApplicationWithProcessIdentifier_(front.get("kCGWindowOwnerPID"))
        if app is None:
            app = NSWorkspace.sharedWorkspace().frontmostApplication()
        if app is None:
            return None
        pid = int(app.processIdentifier())
        # Window titles need the Screen Recording permission; empty otherwise.
        title = (front.get("kCGWindowName") or "") if front is not None and front.get("kCGWindowOwnerPID") == pid else ""
        exe = str(app.executableURL().lastPathComponent()) if app.executableURL() else ""
        return WindowInfo(app=exe, title=title, pid=pid, bundle_id=str(app.bundleIdentifier() or ""),
                          app_name=str(app.localizedName() or ""))
