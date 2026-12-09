"""Key vocabularies.

Two separate namespaces are used throughout the project:

* **Input keys** - canonical names for the physical keys on the numpad
  (``KP_0`` ... ``KP_9``, ``KP_ENTER``, ...). Platform adapters translate raw
  scan codes / evdev codes / HID usages into these names. Unknown keys get a
  platform-prefixed fallback name (``SC_59``, ``HID_67``, ``CALC``...).
* **Output keys** - portable names for keys the daemon *emits* (``ctrl``,
  ``a``, ``f5``, ``volumeup``...). Each platform emitter maps these to native
  virtual key codes.
"""

from __future__ import annotations

import re
import sys

# --------------------------------------------------------------------------
# Input keys (physical device)
# --------------------------------------------------------------------------
# Numpad keys are KP_*. Full-keyboard keys use evdev-style names (KEY_ prefix
# dropped) except the number row, which is DIGIT_0..DIGIT_9 so "1" can never be
# confused with the keypad 1.

INPUT_KEYS = [
    "KP_0", "KP_1", "KP_2", "KP_3", "KP_4", "KP_5", "KP_6", "KP_7", "KP_8", "KP_9",
    "KP_DOT", "KP_ENTER", "KP_PLUS", "KP_MINUS", "KP_MULTIPLY", "KP_DIVIDE",
    "KP_EQUAL", "NUMLOCK", "BACKSPACE", "ESC", "TAB",
]

KEYBOARD_KEYS = (
    [chr(c) for c in range(ord("A"), ord("Z") + 1)]
    + [f"DIGIT_{i}" for i in range(10)]
    + [f"F{i}" for i in range(1, 25)]
    + [
        "SPACE", "ENTER", "MINUS", "EQUAL", "LEFTBRACE", "RIGHTBRACE", "BACKSLASH",
        "SEMICOLON", "APOSTROPHE", "GRAVE", "COMMA", "DOT", "SLASH", "102ND",
        "CAPSLOCK", "LEFTSHIFT", "RIGHTSHIFT", "LEFTCTRL", "RIGHTCTRL",
        "LEFTALT", "RIGHTALT", "LEFTMETA", "RIGHTMETA", "MENU",
        "INSERT", "DELETE", "HOME", "END", "PAGEUP", "PAGEDOWN",
        "LEFT", "RIGHT", "UP", "DOWN", "PRINT", "SCROLLLOCK", "PAUSE",
        "MUTE", "VOLUMEUP", "VOLUMEDOWN", "PLAYPAUSE", "NEXTSONG", "PREVIOUSSONG",
    ]
)
KNOWN_KEYS = frozenset(INPUT_KEYS) | frozenset(KEYBOARD_KEYS)

# Config short names, numpad mode (default). ``+`` is the chord separator, so the
# plus key must be written as ``plus``.
NUMPAD_ALIASES = {
    **{str(i): f"KP_{i}" for i in range(10)},
    ".": "KP_DOT", "dot": "KP_DOT", "del": "KP_DOT",
    "enter": "KP_ENTER", "ent": "KP_ENTER",
    "plus": "KP_PLUS", "add": "KP_PLUS",
    "-": "KP_MINUS", "minus": "KP_MINUS", "sub": "KP_MINUS",
    "*": "KP_MULTIPLY", "mul": "KP_MULTIPLY", "star": "KP_MULTIPLY",
    "/": "KP_DIVIDE", "div": "KP_DIVIDE", "slash": "KP_DIVIDE",
    "=": "KP_EQUAL", "eq": "KP_EQUAL",
    "num": "NUMLOCK", "numlock": "NUMLOCK",
    "bksp": "BACKSPACE", "backspace": "BACKSPACE",
    "esc": "ESC", "tab": "TAB",
}
INPUT_ALIASES = NUMPAD_ALIASES  # backwards-compatible name

# Config short names, keyboard mode (``device.kind: keyboard``).
KEYBOARD_ALIASES = {
    **{str(i): f"DIGIT_{i}" for i in range(10)},
    "enter": "ENTER", "return": "ENTER", "space": "SPACE", "spc": "SPACE",
    "-": "MINUS", "minus": "MINUS", "=": "EQUAL", "equal": "EQUAL",
    "[": "LEFTBRACE", "]": "RIGHTBRACE", "\\": "BACKSLASH", ";": "SEMICOLON",
    "'": "APOSTROPHE", "quote": "APOSTROPHE", "`": "GRAVE", "grave": "GRAVE",
    ",": "COMMA", "comma": "COMMA", ".": "DOT", "dot": "DOT", "period": "DOT",
    "/": "SLASH", "slash": "SLASH",
    "shift": "LEFTSHIFT", "lshift": "LEFTSHIFT", "rshift": "RIGHTSHIFT",
    "ctrl": "LEFTCTRL", "lctrl": "LEFTCTRL", "rctrl": "RIGHTCTRL",
    "alt": "LEFTALT", "opt": "LEFTALT", "option": "LEFTALT", "lalt": "LEFTALT",
    "ralt": "RIGHTALT", "altgr": "RIGHTALT",
    "cmd": "LEFTMETA", "win": "LEFTMETA", "super": "LEFTMETA", "meta": "LEFTMETA",
    "rcmd": "RIGHTMETA", "rwin": "RIGHTMETA",
    "caps": "CAPSLOCK", "capslock": "CAPSLOCK", "menu": "MENU", "apps": "MENU",
    "del": "DELETE", "delete": "DELETE", "ins": "INSERT", "insert": "INSERT",
    "pgup": "PAGEUP", "pgdn": "PAGEDOWN", "prtsc": "PRINT", "print": "PRINT",
    "bksp": "BACKSPACE", "backspace": "BACKSPACE", "esc": "ESC", "tab": "TAB",
    "num": "NUMLOCK", "numlock": "NUMLOCK",
}
# Keypad keys are always reachable as kp0..kp9 etc., in either mode.
_KP_ALIASES = {
    **{f"kp{i}": f"KP_{i}" for i in range(10)},
    "kpdot": "KP_DOT", "kpenter": "KP_ENTER", "kpplus": "KP_PLUS", "kpminus": "KP_MINUS",
    "kpmul": "KP_MULTIPLY", "kpdiv": "KP_DIVIDE", "kpeq": "KP_EQUAL",
}

# Short labels drawn on the HUD key caps.
INPUT_CAPS = {
    **{f"KP_{i}": str(i) for i in range(10)},
    "KP_DOT": ".", "KP_ENTER": "Enter", "KP_PLUS": "+", "KP_MINUS": "-",
    "KP_MULTIPLY": "*", "KP_DIVIDE": "/", "KP_EQUAL": "=", "NUMLOCK": "Num",
    "BACKSPACE": "Bksp", "ESC": "Esc", "TAB": "Tab",
    **{f"DIGIT_{i}": str(i) for i in range(10)},
    "SPACE": "Space", "ENTER": "Enter", "MINUS": "-", "EQUAL": "=", "LEFTBRACE": "[",
    "RIGHTBRACE": "]", "BACKSLASH": "\\", "SEMICOLON": ";", "APOSTROPHE": "'",
    "GRAVE": "`", "COMMA": ",", "DOT": ".", "SLASH": "/", "102ND": "<>",
    "CAPSLOCK": "Caps", "LEFTSHIFT": "Shift", "RIGHTSHIFT": "Shift",
    "LEFTCTRL": "Ctrl", "RIGHTCTRL": "Ctrl", "LEFTALT": "Alt", "RIGHTALT": "Alt",
    "LEFTMETA": "Cmd" if sys.platform == "darwin" else "Win",
    "RIGHTMETA": "Cmd" if sys.platform == "darwin" else "Win", "MENU": "Menu", "INSERT": "Ins",
    "DELETE": "Del", "HOME": "Home", "END": "End", "PAGEUP": "PgUp", "PAGEDOWN": "PgDn",
    "LEFT": "←", "RIGHT": "→", "UP": "↑", "DOWN": "↓",
    "PRINT": "PrtSc", "SCROLLLOCK": "ScrLk", "PAUSE": "Pause",
    "MUTE": "Mute", "VOLUMEUP": "Vol+", "VOLUMEDOWN": "Vol-", "PLAYPAUSE": "Play",
    "NEXTSONG": "Next", "PREVIOUSSONG": "Prev",
}


def cap(key: str) -> str:
    """HUD / CLI label for a canonical input key."""
    return INPUT_CAPS.get(key, key)


# Canonical input key -> output key used when an unbound key is passed through
# via the virtual keyboard (platforms that can re-inject the raw event do so
# instead).
INPUT_TO_OUTPUT = {
    **{f"KP_{i}": f"kp{i}" for i in range(10)},
    "KP_DOT": "kpdot", "KP_ENTER": "kpenter", "KP_PLUS": "kpplus",
    "KP_MINUS": "kpminus", "KP_MULTIPLY": "kpmultiply", "KP_DIVIDE": "kpdivide",
    "KP_EQUAL": "kpequal", "NUMLOCK": "numlock", "BACKSPACE": "backspace",
    "ESC": "esc", "TAB": "tab",
    **{chr(c): chr(c).lower() for c in range(ord("A"), ord("Z") + 1)},
    **{f"DIGIT_{i}": str(i) for i in range(10)},
    **{f"F{i}": f"f{i}" for i in range(1, 25)},
    "SPACE": "space", "ENTER": "enter", "MINUS": "minus", "EQUAL": "equal",
    "LEFTBRACE": "leftbracket", "RIGHTBRACE": "rightbracket", "BACKSLASH": "backslash",
    "SEMICOLON": "semicolon", "APOSTROPHE": "quote", "GRAVE": "grave", "COMMA": "comma",
    "DOT": "period", "SLASH": "slash", "102ND": "iso102", "CAPSLOCK": "capslock",
    "LEFTSHIFT": "shift", "RIGHTSHIFT": "shift", "LEFTCTRL": "ctrl", "RIGHTCTRL": "ctrl",
    "LEFTALT": "alt", "RIGHTALT": "alt", "LEFTMETA": "super", "RIGHTMETA": "super",
    "MENU": "menu", "INSERT": "insert", "DELETE": "delete", "HOME": "home", "END": "end",
    "PAGEUP": "pageup", "PAGEDOWN": "pagedown", "LEFT": "left", "RIGHT": "right",
    "UP": "up", "DOWN": "down", "PRINT": "printscreen", "SCROLLLOCK": "scrolllock",
    "PAUSE": "pause", "MUTE": "mute", "VOLUMEUP": "volumeup", "VOLUMEDOWN": "volumedown",
    "PLAYPAUSE": "playpause", "NEXTSONG": "nexttrack", "PREVIOUSSONG": "prevtrack",
}


def parse_input_key(name: str, kind: str = "numpad") -> str:
    """Resolve a config key name to its canonical name.

    ``kind`` is ``device.kind``: in ``numpad`` mode ``"1"`` is keypad 1, in
    ``keyboard`` mode it is the number-row 1. Canonical names (``KP_1``,
    ``DIGIT_1``, ``SPACE``) work in both modes.
    """
    raw = str(name).strip()
    aliases = KEYBOARD_ALIASES if kind == "keyboard" else NUMPAD_ALIASES
    if raw in aliases:
        return aliases[raw]
    if raw in KNOWN_KEYS:           # exact canonical (upper case) wins over aliases
        return raw
    low = raw.lower()
    if low in aliases:
        return aliases[low]
    if low in _KP_ALIASES:
        return _KP_ALIASES[low]
    up = raw.upper()
    if up in KNOWN_KEYS or re.fullmatch(r"(SC|HID)_[0-9A-F]+", up) or re.fullmatch(r"[A-Z][A-Z0-9_]*", up):
        # Canonical name, or a platform fallback such as SC_59 / HID_67 / CALC.
        return up
    raise ValueError(f"unknown key {name!r}")


# --------------------------------------------------------------------------
# Raw code tables (pure data so they can be unit-tested on any OS)
# --------------------------------------------------------------------------

# Windows / Interception: set-1 make codes, | 0x100 when the E0 prefix is set.
_LETTER_ROWS = {0x10: "QWERTYUIOP", 0x1E: "ASDFGHJKL", 0x2C: "ZXCVBNM"}
WIN_SCANCODES: dict[int, str] = {
    0x52: "KP_0", 0x4F: "KP_1", 0x50: "KP_2", 0x51: "KP_3", 0x4B: "KP_4",
    0x4C: "KP_5", 0x4D: "KP_6", 0x47: "KP_7", 0x48: "KP_8", 0x49: "KP_9",
    0x53: "KP_DOT", 0x11C: "KP_ENTER", 0x4E: "KP_PLUS", 0x4A: "KP_MINUS",
    0x37: "KP_MULTIPLY", 0x135: "KP_DIVIDE", 0x59: "KP_EQUAL", 0x45: "NUMLOCK",
    0x0E: "BACKSPACE", 0x01: "ESC", 0x0F: "TAB",
    **{0x02 + i: f"DIGIT_{(i + 1) % 10}" for i in range(10)},
    **{base + i: ch for base, row in _LETTER_ROWS.items() for i, ch in enumerate(row)},
    **{0x3B + i: f"F{i + 1}" for i in range(10)}, 0x57: "F11", 0x58: "F12",
    **{0x64 + i: f"F{13 + i}" for i in range(11)}, 0x76: "F24",
    0x0C: "MINUS", 0x0D: "EQUAL", 0x1A: "LEFTBRACE", 0x1B: "RIGHTBRACE", 0x1C: "ENTER",
    0x1D: "LEFTCTRL", 0x27: "SEMICOLON", 0x28: "APOSTROPHE", 0x29: "GRAVE",
    0x2A: "LEFTSHIFT", 0x2B: "BACKSLASH", 0x33: "COMMA", 0x34: "DOT", 0x35: "SLASH",
    0x36: "RIGHTSHIFT", 0x38: "LEFTALT", 0x39: "SPACE", 0x3A: "CAPSLOCK",
    0x46: "SCROLLLOCK", 0x56: "102ND",
    0x11D: "RIGHTCTRL", 0x137: "PRINT", 0x138: "RIGHTALT", 0x147: "HOME", 0x148: "UP",
    0x149: "PAGEUP", 0x14B: "LEFT", 0x14D: "RIGHT", 0x14F: "END", 0x150: "DOWN",
    0x151: "PAGEDOWN", 0x152: "INSERT", 0x153: "DELETE", 0x15B: "LEFTMETA",
    0x15C: "RIGHTMETA", 0x15D: "MENU", 0x120: "MUTE", 0x12E: "VOLUMEDOWN",
    0x130: "VOLUMEUP", 0x122: "PLAYPAUSE", 0x119: "NEXTSONG", 0x110: "PREVIOUSSONG",
}

# macOS / USB HID keyboard page (0x07) usages.
HID_KEYBOARD_USAGES: dict[int, str] = {
    **{0x04 + i: chr(ord("A") + i) for i in range(26)},
    **{0x1E + i: f"DIGIT_{(i + 1) % 10}" for i in range(10)},
    0x28: "ENTER", 0x29: "ESC", 0x2A: "BACKSPACE", 0x2B: "TAB", 0x2C: "SPACE",
    0x2D: "MINUS", 0x2E: "EQUAL", 0x2F: "LEFTBRACE", 0x30: "RIGHTBRACE", 0x31: "BACKSLASH",
    0x33: "SEMICOLON", 0x34: "APOSTROPHE", 0x35: "GRAVE", 0x36: "COMMA", 0x37: "DOT",
    0x38: "SLASH", 0x39: "CAPSLOCK", **{0x3A + i: f"F{i + 1}" for i in range(12)},
    0x46: "PRINT", 0x47: "SCROLLLOCK", 0x48: "PAUSE", 0x49: "INSERT", 0x4A: "HOME",
    0x4B: "PAGEUP", 0x4C: "DELETE", 0x4D: "END", 0x4E: "PAGEDOWN", 0x4F: "RIGHT",
    0x50: "LEFT", 0x51: "DOWN", 0x52: "UP",
    0x53: "NUMLOCK", 0x54: "KP_DIVIDE", 0x55: "KP_MULTIPLY", 0x56: "KP_MINUS",
    0x57: "KP_PLUS", 0x58: "KP_ENTER", **{0x59 + i: f"KP_{i + 1}" for i in range(9)},
    0x62: "KP_0", 0x63: "KP_DOT", 0x64: "102ND", 0x65: "MENU", 0x67: "KP_EQUAL",
    **{0x68 + i: f"F{13 + i}" for i in range(12)},
    0xE0: "LEFTCTRL", 0xE1: "LEFTSHIFT", 0xE2: "LEFTALT", 0xE3: "LEFTMETA",
    0xE4: "RIGHTCTRL", 0xE5: "RIGHTSHIFT", 0xE6: "RIGHTALT", 0xE7: "RIGHTMETA",
}
# HID consumer page (0x0C): media keys (e.g. the K380s top row without Fn-lock).
HID_CONSUMER_USAGES: dict[int, str] = {
    0xE2: "MUTE", 0xE9: "VOLUMEUP", 0xEA: "VOLUMEDOWN", 0xCD: "PLAYPAUSE",
    0xB5: "NEXTSONG", 0xB6: "PREVIOUSSONG",
}

# Built-in HUD layouts (canonical names; repeat a key to span cells).
_N = None
LAYOUT_PRESETS: dict[str, tuple[tuple[str | None, ...], ...]] = {
    "numpad": (
        ("NUMLOCK", "KP_DIVIDE", "KP_MULTIPLY", "KP_MINUS"),
        ("KP_7", "KP_8", "KP_9", "KP_PLUS"),
        ("KP_4", "KP_5", "KP_6", "KP_PLUS"),
        ("KP_1", "KP_2", "KP_3", "KP_ENTER"),
        ("KP_0", "KP_0", "KP_DOT", "KP_ENTER"),
    ),
    # Compact 75%-style board such as the Logitech K380s (approximate).
    "compact": (
        ("ESC", "F1", "F2", "F3", "F4", "F5", "F6", "F7", "F8", "F9", "F10", "F11", "F12", "PRINT", "DELETE"),
        ("GRAVE", *(f"DIGIT_{i}" for i in (1, 2, 3, 4, 5, 6, 7, 8, 9, 0)), "MINUS", "EQUAL", "BACKSPACE", "BACKSPACE"),
        ("TAB", "TAB", *"QWERTYUIOP", "LEFTBRACE", "RIGHTBRACE", "BACKSLASH"),
        ("CAPSLOCK", "CAPSLOCK", *"ASDFGHJKL", "SEMICOLON", "APOSTROPHE", "ENTER", "ENTER"),
        ("LEFTSHIFT", "LEFTSHIFT", *"ZXCVBNM", "COMMA", "DOT", "SLASH", "RIGHTSHIFT", "UP", _N),
        ("LEFTCTRL", "LEFTMETA", "LEFTALT", "SPACE", "SPACE", "SPACE", "SPACE", "SPACE", "SPACE",
         "RIGHTALT", "RIGHTMETA", "RIGHTCTRL", "LEFT", "DOWN", "RIGHT"),
    ),
}


# --------------------------------------------------------------------------
# Output keys (emitted)
# --------------------------------------------------------------------------

OUTPUT_KEYS = (
    [chr(c) for c in range(ord("a"), ord("z") + 1)]
    + [str(i) for i in range(10)]
    + [f"f{i}" for i in range(1, 25)]
    + [
        "enter", "esc", "tab", "space", "backspace", "delete", "insert",
        "home", "end", "pageup", "pagedown", "left", "right", "up", "down",
        "capslock", "printscreen", "pause", "menu", "numlock", "scrolllock",
        "minus", "equal", "leftbracket", "rightbracket", "semicolon", "quote",
        "grave", "backslash", "comma", "period", "slash", "iso102",
        "kp0", "kp1", "kp2", "kp3", "kp4", "kp5", "kp6", "kp7", "kp8", "kp9",
        "kpdot", "kpenter", "kpplus", "kpminus", "kpmultiply", "kpdivide", "kpequal",
        "mute", "volumeup", "volumedown", "playpause", "nexttrack", "prevtrack",
        "stop", "browserback", "browserforward", "brightnessup", "brightnessdown",
        "ctrl", "shift", "alt", "super",
    ]
)
MODIFIERS = ("ctrl", "shift", "alt", "super")

OUTPUT_ALIASES = {
    "return": "enter", "escape": "esc", "del": "delete", "ins": "insert",
    "pgup": "pageup", "pgdn": "pagedown", "pagedn": "pagedown",
    "control": "ctrl", "ctl": "ctrl", "option": "alt", "opt": "alt",
    "cmd": "super", "command": "super", "win": "super", "meta": "super", "windows": "super",
    "-": "minus", "=": "equal", "[": "leftbracket", "]": "rightbracket",
    ";": "semicolon", "'": "quote", "`": "grave", "\\": "backslash",
    ",": "comma", ".": "period", "/": "slash", "spacebar": "space",
    "prev": "prevtrack", "previous": "prevtrack", "next": "nexttrack",
    "play": "playpause", "volup": "volumeup", "voldown": "volumedown",
    "prtsc": "printscreen", "print": "printscreen", "apps": "menu",
    "back": "browserback", "forward": "browserforward",
    "102nd": "iso102", "<>": "iso102", "intlbackslash": "iso102",
}


def platform_mod() -> str:
    """``mod`` means Command on macOS and Ctrl everywhere else."""
    return "super" if sys.platform == "darwin" else "ctrl"


def parse_output_key(name: str) -> str:
    k = name.strip().lower()
    if k == "mod":
        return platform_mod()
    k = OUTPUT_ALIASES.get(k, k)
    if k not in OUTPUT_KEYS:
        raise ValueError(f"unknown output key {name!r}")
    return k


def parse_combo(spec: str) -> list[list[str]]:
    """Parse ``"ctrl+shift+t"`` or a space separated sequence ``"ctrl+k ctrl+s"``.

    Returns a list of combos, each combo a list of output keys (modifiers first).
    """
    combos: list[list[str]] = []
    for chunk in spec.split():
        parts = chunk.split("+")
        # A trailing '+' means the literal plus key is not supported here; use 'equal' with shift.
        keys = [parse_output_key(p) for p in parts if p]
        if not keys:
            raise ValueError(f"empty key combo in {spec!r}")
        mods = [k for k in keys if k in MODIFIERS]
        rest = [k for k in keys if k not in MODIFIERS]
        combos.append(mods + rest)
    if not combos:
        raise ValueError("empty key combo")
    return combos


# US-layout character table used by emitters that cannot inject Unicode
# directly (Linux uinput). Maps char -> (output key, needs shift).
US_CHARS: dict[str, tuple[str, bool]] = {}
for _c in "abcdefghijklmnopqrstuvwxyz":
    US_CHARS[_c] = (_c, False)
    US_CHARS[_c.upper()] = (_c, True)
for _c in "0123456789":
    US_CHARS[_c] = (_c, False)
for _c, _k in zip(")!@#$%^&*(", "0123456789"):
    US_CHARS[_c] = (_k, True)
US_CHARS.update({
    " ": ("space", False), "\n": ("enter", False), "\t": ("tab", False),
    "-": ("minus", False), "_": ("minus", True), "=": ("equal", False), "+": ("equal", True),
    "[": ("leftbracket", False), "{": ("leftbracket", True),
    "]": ("rightbracket", False), "}": ("rightbracket", True),
    ";": ("semicolon", False), ":": ("semicolon", True),
    "'": ("quote", False), '"': ("quote", True), "`": ("grave", False), "~": ("grave", True),
    "\\": ("backslash", False), "|": ("backslash", True), ",": ("comma", False), "<": ("comma", True),
    ".": ("period", False), ">": ("period", True), "/": ("slash", False), "?": ("slash", True),
})
