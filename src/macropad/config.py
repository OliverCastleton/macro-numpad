"""YAML/JSON profile schema -> immutable runtime objects."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from .keys import LAYOUT_PRESETS, parse_combo, parse_input_key


class ConfigError(ValueError):
    pass


# --------------------------------------------------------------------------
# Actions
# --------------------------------------------------------------------------

ACTION_KINDS = ("keys", "type", "shell", "python", "http", "sequence", "delay", "profile", "none")


@dataclass(frozen=True)
class Action:
    kind: str
    data: Any
    label: str = ""
    icon: str | None = None

    def display(self) -> str:
        return self.label or _default_label(self)


def _default_label(a: Action) -> str:
    if a.kind == "keys":
        return " ".join("+".join(c) for c in a.data)
    if a.kind == "type":
        t = a.data
        return f"“{t[:12]}…”" if len(t) > 12 else f"“{t}”"
    if a.kind == "shell":
        cmd = a.data["cmd"]
        first = cmd if isinstance(cmd, str) else " ".join(cmd)
        return "$ " + first.split()[0] if first.split() else "$"
    if a.kind == "python":
        return a.data["call"].split(":")[-1] + "()"
    if a.kind == "http":
        return a.data["method"] + " " + re.sub(r"^https?://", "", a.data["url"])[:16]
    if a.kind == "sequence":
        return "macro"
    if a.kind == "profile":
        return f"→ {a.data}" if a.data else "auto profile"
    if a.kind == "none":
        return "—"
    return a.kind


def parse_action(spec: Any, where: str) -> Action:
    """Accepts the shorthand string form (``"ctrl+c"``) or a mapping with one action key."""
    if spec is None or spec == "none":
        return Action("none", None)
    if isinstance(spec, str):
        try:
            return Action("keys", parse_combo(spec))
        except ValueError as e:
            raise ConfigError(f"{where}: {e}") from None
    if isinstance(spec, list):
        return Action("sequence", tuple(parse_action(s, f"{where}[{i}]") for i, s in enumerate(spec)))
    if not isinstance(spec, dict):
        raise ConfigError(f"{where}: action must be a string, list or mapping")

    label = str(spec.get("label", ""))
    icon = spec.get("icon")
    kinds = [k for k in ACTION_KINDS if k in spec]
    if len(kinds) != 1:
        raise ConfigError(f"{where}: expected exactly one of {', '.join(ACTION_KINDS)}; got {sorted(spec)}")
    kind = kinds[0]
    v = spec[kind]
    try:
        if kind == "keys":
            combos = parse_combo(v if isinstance(v, str) else " ".join(v))
            return Action("keys", combos, label, icon)
        if kind == "type":
            return Action("type", str(v), label, icon)
        if kind == "shell":
            return Action("shell", {
                "cmd": v,
                "cwd": spec.get("cwd"),
                "wait": bool(spec.get("wait", False)),
                "env": dict(spec.get("env") or {}),
            }, label, icon)
        if kind == "python":
            call = v if isinstance(v, str) else v.get("call")
            if not isinstance(call, str) or ":" not in call:
                raise ValueError("python action must be 'module:function'")
            args = spec.get("args") if isinstance(v, str) else v.get("args")
            return Action("python", {"call": call, "args": dict(args or {})}, label, icon)
        if kind == "http":
            h = {"url": v} if isinstance(v, str) else dict(v)
            if "url" not in h:
                raise ValueError("http action needs a url")
            h.setdefault("method", "POST" if "json" in h or "body" in h else "GET")
            h["method"] = str(h["method"]).upper()
            h.setdefault("timeout", 5)
            return Action("http", h, label, icon)
        if kind == "sequence":
            if not isinstance(v, list):
                raise ValueError("sequence must be a list")
            steps = tuple(parse_action(s, f"{where}.sequence[{i}]") for i, s in enumerate(v))
            return Action("sequence", steps, label, icon)
        if kind == "delay":
            return Action("delay", float(v), label, icon)
        if kind == "profile":
            return Action("profile", v, label, icon)
        return Action("none", None, label, icon)
    except (ValueError, TypeError) as e:
        raise ConfigError(f"{where}: {e}") from None


# --------------------------------------------------------------------------
# Context matching
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class WindowInfo:
    app: str = ""          # process executable name, e.g. "code", "Code.exe"
    title: str = ""
    pid: int | None = None
    bundle_id: str = ""    # macOS bundle identifier
    app_name: str = ""     # human readable application name

    def app_names(self) -> set[str]:
        return {_norm_app(n) for n in (self.app, self.bundle_id, self.app_name) if n}


def _norm_app(name: str) -> str:
    """Case-insensitive, ``.exe`` optional, so one rule works on every OS."""
    n = name.lower()
    return n[:-4] if n.endswith(".exe") else n


@dataclass(frozen=True)
class Matcher:
    apps: tuple[str, ...] = ()
    title: re.Pattern | None = None
    processes: tuple[str, ...] = ()

    @property
    def empty(self) -> bool:
        return not (self.apps or self.title or self.processes)

    def matches(self, win: WindowInfo | None, running: set[str]) -> bool:
        if self.empty:
            return False
        if self.apps:
            if win is None or not (win.app_names() & {_norm_app(a) for a in self.apps}):
                return False
        if self.title is not None:
            if win is None or not self.title.search(win.title or ""):
                return False
        if self.processes:
            if not any(_norm_app(p) in running for p in self.processes):
                return False
        return True


def _as_list(v: Any) -> tuple[str, ...]:
    if v is None:
        return ()
    if isinstance(v, (list, tuple)):
        return tuple(str(x) for x in v)
    return (str(v),)


def parse_matcher(spec: Any, where: str) -> Matcher:
    if not spec:
        return Matcher()
    if not isinstance(spec, dict):
        raise ConfigError(f"{where}: match must be a mapping")
    title = spec.get("title")
    try:
        pat = re.compile(title, re.IGNORECASE) if title else None
    except re.error as e:
        raise ConfigError(f"{where}.title: {e}") from None
    return Matcher(_as_list(spec.get("app")), pat, _as_list(spec.get("process_running")))


# --------------------------------------------------------------------------
# Profiles
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class Profile:
    name: str
    taps: dict[str, Action] = field(default_factory=dict)
    holds: dict[str, Action] = field(default_factory=dict)
    chords: dict[frozenset, Action] = field(default_factory=dict)
    layer: dict[str, Action] = field(default_factory=dict)
    match: Matcher = Matcher()
    description: str = ""

    def chord_label(self, keys: frozenset) -> str:
        return self.chords[keys].display()


def parse_bindings(raw: dict, hud_key: str, where: str, kind: str = "numpad") -> dict[str, dict]:
    """Split a flat ``bindings`` mapping into taps / holds / chords / layer."""
    out: dict[str, dict] = {"taps": {}, "holds": {}, "chords": {}, "layer": {}}
    if not isinstance(raw, dict):
        raise ConfigError(f"{where}: bindings must be a mapping")
    for trig, spec in raw.items():
        trig_s = str(trig).strip()
        w = f"{where}[{trig_s!r}]"
        try:
            hold = trig_s.endswith(":hold")
            if hold:
                trig_s = trig_s[: -len(":hold")]
            keys = [parse_input_key(p, kind) for p in trig_s.split("+")]
        except ValueError as e:
            raise ConfigError(f"{w}: {e}") from None
        if len(set(keys)) != len(keys):
            raise ConfigError(f"{w}: repeated key in trigger")
        action = parse_action(spec, w)

        if len(keys) == 1:
            k = keys[0]
            if hold and k == hud_key:
                raise ConfigError(f"{w}: holding the HUD key is reserved for the overlay")
            out["holds" if hold else "taps"][k] = action
        elif hold:
            raise ConfigError(f"{w}: ':hold' only applies to single keys")
        elif hud_key in keys:
            rest = [k for k in keys if k != hud_key]
            if len(rest) != 1:
                raise ConfigError(f"{w}: layer bindings are '<hud key>+<one key>'")
            out["layer"][rest[0]] = action
        else:
            out["chords"][frozenset(keys)] = action
    return out


# --------------------------------------------------------------------------
# Settings
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class DeviceMatch:
    vid: int | None = None
    pid: int | None = None
    name: str | None = None          # substring, case-insensitive
    hardware_id: str | None = None   # substring of the OS hardware id / phys path

    def describe(self) -> str:
        parts = []
        if self.vid is not None:
            parts.append(f"vid={self.vid:04x}")
        if self.pid is not None:
            parts.append(f"pid={self.pid:04x}")
        if self.name:
            parts.append(f"name~{self.name!r}")
        if self.hardware_id:
            parts.append(f"hwid~{self.hardware_id!r}")
        return " ".join(parts) or "<any>"

    def matches(self, vid: int | None, pid: int | None, name: str = "", hwid: str = "") -> bool:
        if self.vid is not None and vid != self.vid:
            return False
        if self.pid is not None and pid != self.pid:
            return False
        if self.name and self.name.lower() not in (name or "").lower():
            return False
        if self.hardware_id and self.hardware_id.lower() not in (hwid or "").lower():
            return False
        return True


@dataclass(frozen=True)
class HudSettings:
    enabled: bool = True
    position: str = "bottom-right"   # bottom-right|bottom-left|top-right|top-left|center|bottom-center
    margin: int = 40
    opacity: float = 0.92
    scale: float = 1.0
    layout: tuple[tuple[str | None, ...], ...] | None = None
    accent: str = "#7c3aed"


@dataclass(frozen=True)
class Settings:
    devices: tuple[DeviceMatch, ...]
    backend: str = "auto"            # auto|evdev|interception|iohid|udp
    udp_port: int = 47800
    kind: str = "numpad"           # numpad|keyboard: how bare names like "1" are read
    hud_key: str = "KP_0"
    hold_ms: int = 300
    chord_ms: int = 60
    hud_delay_ms: int = 180
    passthrough_unbound: bool = True
    ignore_keys: frozenset = frozenset()
    poll_ms: int = 250
    macros_dir: str | None = None
    hud: HudSettings = HudSettings()


@dataclass(frozen=True)
class Config:
    settings: Settings
    profiles: tuple[Profile, ...]    # in match priority order; "default" last
    source: Path | None = None

    def profile(self, name: str) -> Profile | None:
        return next((p for p in self.profiles if p.name == name), None)

    @property
    def default(self) -> Profile:
        p = self.profile("default")
        assert p is not None
        return p

    def select(self, win: WindowInfo | None, running: set[str]) -> Profile:
        for p in self.profiles:
            if p.name != "default" and p.match.matches(win, running):
                return p
        return self.default


def _int(v: Any, where: str) -> int:
    # YAML parses 0x1234 as an int already; strings are always read as hex
    # because that is how VID/PID values are printed everywhere.
    if isinstance(v, int):
        return v
    try:
        return int(str(v), 16)
    except ValueError:
        raise ConfigError(f"{where}: expected an integer or hex string, got {v!r}") from None


def _parse_device(d: Any, where: str) -> DeviceMatch:
    if isinstance(d, str):
        if re.fullmatch(r"[0-9a-fA-F]{4}:[0-9a-fA-F]{4}", d):
            v, p = d.split(":")
            return DeviceMatch(int(v, 16), int(p, 16))
        return DeviceMatch(name=d)
    if not isinstance(d, dict):
        raise ConfigError(f"{where}: device entry must be 'vvvv:pppp', a name, or a mapping")
    dm = DeviceMatch(
        vid=_int(d["vid"], f"{where}.vid") if "vid" in d else None,
        pid=_int(d["pid"], f"{where}.pid") if "pid" in d else None,
        name=d.get("name"),
        hardware_id=d.get("hardware_id"),
    )
    if dm.vid is None and dm.pid is None and not dm.name and not dm.hardware_id:
        raise ConfigError(f"{where}: device entry matches everything; give vid/pid, name or hardware_id")
    return dm


def parse_config(data: dict, source: Path | None = None) -> Config:
    if not isinstance(data, dict):
        raise ConfigError("config root must be a mapping")

    dev = data.get("device") or {}
    raw_matches = dev.get("match", [])
    if isinstance(raw_matches, (dict, str)):
        raw_matches = [raw_matches]
    devices = tuple(_parse_device(d, f"device.match[{i}]") for i, d in enumerate(raw_matches))

    t = data.get("timing") or {}
    h = data.get("hud") or {}
    kind = str(dev.get("kind", "numpad"))
    if kind not in ("numpad", "keyboard"):
        raise ConfigError("device.kind must be 'numpad' or 'keyboard'")
    try:
        hud_key = parse_input_key(str(data.get("hud_key", "0" if kind == "numpad" else "space")), kind)
    except ValueError as e:
        raise ConfigError(f"hud_key: {e}") from None

    layout = None
    raw_layout = h.get("layout")
    if isinstance(raw_layout, str):
        if raw_layout not in LAYOUT_PRESETS:
            raise ConfigError(f"hud.layout: unknown preset {raw_layout!r} (have: {', '.join(LAYOUT_PRESETS)})")
        layout = LAYOUT_PRESETS[raw_layout]
    elif raw_layout:
        try:
            layout = tuple(tuple(None if c in (None, "", "_") else parse_input_key(str(c), kind) for c in row)
                           for row in raw_layout)
        except ValueError as e:
            raise ConfigError(f"hud.layout: {e}") from None

    try:
        ignore = frozenset(parse_input_key(str(k), kind) for k in dev.get("ignore_keys", []) or [])
    except ValueError as e:
        raise ConfigError(f"device.ignore_keys: {e}") from None

    settings = Settings(
        devices=devices,
        backend=str(dev.get("backend", "auto")),
        udp_port=int(dev.get("udp_port", 47800)),
        kind=kind,
        hud_key=hud_key,
        hold_ms=int(t.get("hold_ms", 300)),
        chord_ms=int(t.get("chord_ms", 60)),
        hud_delay_ms=int(t.get("hud_delay_ms", 180)),
        passthrough_unbound=bool(data.get("passthrough_unbound", True)),
        ignore_keys=ignore,
        poll_ms=int(t.get("context_poll_ms", 250)),
        macros_dir=data.get("macros_dir"),
        hud=HudSettings(
            enabled=bool(h.get("enabled", True)),
            position=str(h.get("position", "bottom-right")),
            margin=int(h.get("margin", 40)),
            opacity=float(h.get("opacity", 0.92)),
            scale=float(h.get("scale", 1.0)),
            layout=layout,
            accent=str(h.get("accent", "#7c3aed")),
        ),
    )
    if settings.chord_ms >= settings.hold_ms:
        raise ConfigError("timing.chord_ms must be smaller than timing.hold_ms")

    raw_profiles = data.get("profiles") or {}
    if not isinstance(raw_profiles, dict) or "default" not in raw_profiles:
        raise ConfigError("profiles must be a mapping that contains a 'default' profile")

    parsed: dict[str, dict] = {}
    for name, p in raw_profiles.items():
        p = p or {}
        parsed[name] = {
            "bindings": parse_bindings(p.get("bindings") or {}, hud_key, f"profiles.{name}.bindings", kind),
            "extends": p.get("extends", None if name == "default" else "default"),
            "match": parse_matcher(p.get("match"), f"profiles.{name}.match"),
            "description": str(p.get("description", "")),
        }

    def resolve(name: str, stack: tuple[str, ...] = ()) -> dict[str, dict]:
        if name in stack:
            raise ConfigError(f"profile inheritance cycle: {' -> '.join(stack + (name,))}")
        if name not in parsed:
            raise ConfigError(f"profile {stack[-1]!r} extends unknown profile {name!r}")
        own = parsed[name]["bindings"]
        parent = parsed[name]["extends"]
        if not parent:
            return {k: dict(v) for k, v in own.items()}
        base = resolve(parent, stack + (name,))
        return {k: {**base[k], **own[k]} for k in own}

    profiles = []
    for name in raw_profiles:
        b = resolve(name)
        profiles.append(Profile(
            name=name, taps=b["taps"], holds=b["holds"], chords=b["chords"], layer=b["layer"],
            match=parsed[name]["match"], description=parsed[name]["description"],
        ))
    # "default" goes last so it acts as the fallback.
    profiles.sort(key=lambda p: p.name == "default")

    # Profiles without `match` are allowed: they are reachable via `profile:` actions.
    for p in profiles:
        for a in _walk_actions(p):
            if a.kind == "profile" and a.data and a.data not in raw_profiles:
                raise ConfigError(f"profiles.{p.name}: action switches to unknown profile {a.data!r}")

    return Config(settings, tuple(profiles), source)


def _walk_actions(p: Profile):
    stack = [*p.taps.values(), *p.holds.values(), *p.chords.values(), *p.layer.values()]
    while stack:
        a = stack.pop()
        yield a
        if a.kind == "sequence":
            stack.extend(a.data)


def load_config(path: str | Path) -> Config:
    path = Path(path).expanduser()
    try:
        # utf-8-sig: Notepad and PowerShell often add a byte-order mark.
        text = path.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError as e:
        raise ConfigError(f"{path}: not valid UTF-8 ({e.reason} at byte {e.start}); "
                          "re-save the file as UTF-8") from None
    try:
        data = json.loads(text) if path.suffix.lower() == ".json" else yaml.safe_load(text)
    except (yaml.YAMLError, json.JSONDecodeError) as e:
        raise ConfigError(f"{path}: {e}") from None
    return parse_config(data, path.resolve())


def user_dir() -> Path:
    """Per-user macropad directory, independent of ``-c`` / ``MACROPAD_CONFIG``."""
    import os
    import sys
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA", Path.home() / "AppData/Roaming"))
    elif sys.platform == "darwin":
        base = Path.home() / "Library/Application Support"
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    return base / "macropad"


def default_config_path() -> Path:
    import os
    if env := os.environ.get("MACROPAD_CONFIG"):
        return Path(env)
    return user_dir() / "config.yaml"
