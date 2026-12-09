"""Qt-free editing model behind ``macropad edit``.

Works on the raw YAML mapping (so settings the editor doesn't know about are
kept) and validates every save with the real config parser.
"""

from __future__ import annotations

import copy
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from .config import ConfigError, parse_config
from .keys import cap, parse_input_key

TRIGGER_KINDS = {
    "tap": "Tap",
    "hold": "Hold",
    "layer": "While HUD key held",
    "chord": "Chord (keys together)",
}

ACTION_TYPES = {
    "keys": "Press keys",
    "type": "Type text",
    "shell": "Run command",
    "python": "Python function",
    "http": "HTTP request",
    "profile": "Switch profile",
    "none": "Block key (do nothing)",
    "yaml": "Advanced (YAML)",
}


@dataclass(frozen=True)
class Trigger:
    kind: str                 # tap | hold | layer | chord
    keys: tuple[str, ...]     # canonical names; chord keys sorted

    def to_yaml(self, hud_key: str) -> str:
        if self.kind == "hold":
            return f"{self.keys[0]}:hold"
        if self.kind == "layer":
            return f"{hud_key}+{self.keys[0]}"
        return "+".join(self.keys)

    def describe(self, hud_key: str) -> str:
        names = " + ".join(cap(k) for k in self.keys)
        if self.kind == "hold":
            return f"Hold {names}"
        if self.kind == "layer":
            return f"{cap(hud_key)} + {names}"
        if self.kind == "chord":
            return f"Chord {names}"
        return f"Tap {names}"

    def involves(self, key: str) -> bool:
        return key in self.keys


def make_trigger(kind: str, keys: list[str] | tuple[str, ...]) -> Trigger:
    if kind not in TRIGGER_KINDS:
        raise ValueError(f"unknown trigger kind {kind!r}")
    keys = tuple(dict.fromkeys(keys))
    if kind == "chord":
        if len(keys) < 2:
            raise ValueError("a chord needs at least two keys")
        return Trigger("chord", tuple(sorted(keys)))
    if len(keys) != 1:
        raise ValueError(f"a {TRIGGER_KINDS[kind].lower()} binding uses exactly one key")
    return Trigger(kind, keys)


# --------------------------------------------------------------------------
# Action <-> form fields
# --------------------------------------------------------------------------

def action_to_form(spec: Any) -> dict:
    """Flatten an action spec into simple fields for the dialog."""
    if spec is None or spec == "none":
        return {"type": "none", "value": "", "label": ""}
    if isinstance(spec, str):
        return {"type": "keys", "value": spec, "label": ""}
    if isinstance(spec, dict):
        label = str(spec.get("label", ""))
        simple = {"keys", "type", "shell", "python", "profile", "none"}
        kinds = [k for k in ("keys", "type", "shell", "python", "http", "profile", "none") if k in spec]
        extra = set(spec) - set(kinds) - {"label"}
        if len(kinds) == 1:
            k = kinds[0]
            v = spec[k]
            if k == "keys" and isinstance(v, str) and not extra:
                return {"type": "keys", "value": v, "label": label}
            if k == "type" and not extra:
                return {"type": "type", "value": str(v), "label": label}
            if k == "shell" and isinstance(v, str) and extra <= {"wait"}:
                return {"type": "shell", "value": v, "wait": bool(spec.get("wait", False)), "label": label}
            if k == "python" and isinstance(v, str) and not extra:
                return {"type": "python", "value": v, "label": label}
            if k == "http" and not extra and (isinstance(v, str) or set(v) <= {"url", "method"}):
                url = v if isinstance(v, str) else v.get("url", "")
                method = "GET" if isinstance(v, str) else str(v.get("method", "GET"))
                return {"type": "http", "value": url, "method": method.upper(), "label": label}
            if k == "profile" and not extra:
                return {"type": "profile", "value": v or "", "label": label}
            if k == "none" and k in simple and not extra:
                return {"type": "none", "value": "", "label": label}
    # Sequences, env/cwd options, json bodies...: edit as YAML.
    return {"type": "yaml", "value": yaml.safe_dump(spec, sort_keys=False, allow_unicode=True).strip(), "label": ""}


def form_to_action(form: dict) -> Any:
    t = form["type"]
    value = (form.get("value") or "").strip() if isinstance(form.get("value"), str) else form.get("value")
    label = (form.get("label") or "").strip()
    if t == "yaml":
        try:
            spec = yaml.safe_load(value)
        except yaml.YAMLError as e:
            raise ValueError(f"invalid YAML: {e}") from None
        return spec
    if t == "none":
        spec: dict = {"none": None}
    elif t in ("keys", "type", "python"):
        if not value:
            raise ValueError(f"{ACTION_TYPES[t]}: value is empty")
        spec = {t: form.get("value") if t == "type" else value}
    elif t == "shell":
        if not value:
            raise ValueError("Run command: command is empty")
        spec = {"shell": value}
        if form.get("wait"):
            spec["wait"] = True
    elif t == "http":
        if not value:
            raise ValueError("HTTP request: URL is empty")
        spec = {"http": {"url": value, "method": form.get("method", "GET")}}
    elif t == "profile":
        spec = {"profile": value or None}
    else:
        raise ValueError(f"unknown action type {t!r}")
    if label:
        spec["label"] = label
    return spec


def describe_action(spec: Any) -> str:
    f = action_to_form(spec)
    if f.get("label"):
        return f["label"]
    t, v = f["type"], f.get("value", "")
    if t == "keys":
        return v
    if t == "type":
        return f"type “{v[:20]}”"
    if t == "shell":
        return f"$ {v[:30]}"
    if t == "python":
        return f"{v.split(':')[-1]}()"
    if t == "http":
        return f"{f.get('method', 'GET')} {v[:30]}"
    if t == "profile":
        return f"→ {v}" if v else "auto profile"
    if t == "none":
        return "blocked"
    return "custom action"


# --------------------------------------------------------------------------
# Model
# --------------------------------------------------------------------------

class ConfigModel:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.data: dict = yaml.safe_load(self.path.read_text(encoding="utf-8-sig")) or {}
        self.dirty = False
        self.data.setdefault("profiles", {}).setdefault("default", {})

    # ---- settings -------------------------------------------------------

    @property
    def kind(self) -> str:
        return str((self.data.get("device") or {}).get("kind", "numpad"))

    @property
    def hud_key(self) -> str:
        default = "0" if self.kind == "numpad" else "space"
        return parse_input_key(str(self.data.get("hud_key", default)), self.kind)

    def set_hud_key(self, key: str) -> None:
        old = self.hud_key
        if key == old:
            return
        # Layer triggers are stored as "<hud>+<key>": rewrite them.
        for prof in self.profile_names():
            b = self._bindings(prof)
            for t_str in list(b):
                t = self.parse_trigger(t_str)
                if t and t.kind == "layer":
                    spec = b.pop(t_str)
                    b[f"{key}+{t.keys[0]}"] = spec
        self.data["hud_key"] = key
        self.dirty = True

    def timing(self, name: str, default: int) -> int:
        return int((self.data.get("timing") or {}).get(name, default))

    def set_timing(self, name: str, value: int) -> None:
        self.data.setdefault("timing", {})[name] = int(value)
        self.dirty = True

    @property
    def passthrough(self) -> bool:
        return bool(self.data.get("passthrough_unbound", True))

    def set_passthrough(self, on: bool) -> None:
        self.data["passthrough_unbound"] = bool(on)
        self.dirty = True

    def layout(self):
        from .keys import LAYOUT_PRESETS
        raw = (self.data.get("hud") or {}).get("layout")
        if isinstance(raw, str) and raw in LAYOUT_PRESETS:
            return LAYOUT_PRESETS[raw]
        if isinstance(raw, list):
            return tuple(tuple(None if c in (None, "", "_") else parse_input_key(str(c), self.kind) for c in row)
                         for row in raw)
        return LAYOUT_PRESETS["compact" if self.kind == "keyboard" else "numpad"]

    # ---- profiles -------------------------------------------------------

    def profile_names(self) -> list[str]:
        names = list(self.data["profiles"])
        names.remove("default")
        return ["default", *names]

    def _profile(self, name: str) -> dict:
        p = self.data["profiles"].get(name)
        if p is None:
            p = self.data["profiles"][name] = {}
        return p

    def _bindings(self, name: str) -> dict:
        p = self._profile(name)
        if not isinstance(p.get("bindings"), dict):
            p["bindings"] = {}
        return p["bindings"]

    def parent(self, name: str) -> str | None:
        if name == "default":
            return None
        return (self.data["profiles"].get(name) or {}).get("extends", "default")

    def add_profile(self, name: str, copy_from: str | None = None) -> None:
        name = name.strip()
        if not name or name in self.data["profiles"]:
            raise ValueError(f"profile {name!r} already exists or is empty")
        if copy_from:
            self.data["profiles"][name] = copy.deepcopy(self.data["profiles"][copy_from])
            self.data["profiles"][name].pop("match", None)
        else:
            self.data["profiles"][name] = {"bindings": {}}
        self.dirty = True

    def rename_profile(self, old: str, new: str) -> None:
        new = new.strip()
        if old == "default":
            raise ValueError("the default profile cannot be renamed")
        if not new or new in self.data["profiles"]:
            raise ValueError(f"profile {new!r} already exists or is empty")
        self.data["profiles"] = {(new if k == old else k): v for k, v in self.data["profiles"].items()}
        for p in self.data["profiles"].values():
            if (p or {}).get("extends") == old:
                p["extends"] = new
        self._rewrite_profile_refs(old, new)
        self.dirty = True

    def delete_profile(self, name: str) -> None:
        if name == "default":
            raise ValueError("the default profile cannot be deleted")
        del self.data["profiles"][name]
        for p in self.data["profiles"].values():
            if (p or {}).get("extends") == name:
                p.pop("extends")
        self._rewrite_profile_refs(name, None)
        self.dirty = True

    def _rewrite_profile_refs(self, old: str, new: str | None) -> None:
        def fix(spec):
            if isinstance(spec, dict):
                if spec.get("profile") == old:
                    spec["profile"] = new
                for v in spec.values():
                    fix(v)
            elif isinstance(spec, list):
                for v in spec:
                    fix(v)
        for p in self.data["profiles"].values():
            for spec in ((p or {}).get("bindings") or {}).values():
                fix(spec)

    def match(self, name: str) -> dict:
        m = self._profile(name).get("match") or {}
        as_list = lambda v: [str(x) for x in v] if isinstance(v, list) else ([str(v)] if v else [])  # noqa: E731
        return {"app": as_list(m.get("app")), "title": str(m.get("title") or ""),
                "process_running": as_list(m.get("process_running"))}

    def set_match(self, name: str, apps: list[str], title: str, processes: list[str]) -> None:
        m = {}
        if apps:
            m["app"] = apps
        if title:
            m["title"] = title
        if processes:
            m["process_running"] = processes
        p = self._profile(name)
        if m:
            p["match"] = m
        else:
            p.pop("match", None)
        self.dirty = True

    # ---- bindings -------------------------------------------------------

    def parse_trigger(self, s: str) -> Trigger | None:
        s = str(s).strip()
        try:
            hold = s.endswith(":hold")
            keys = [parse_input_key(p, self.kind) for p in (s[:-5] if hold else s).split("+")]
        except ValueError:
            return None
        hud = self.hud_key
        if hold and len(keys) == 1:
            return Trigger("hold", tuple(keys))
        if len(keys) == 1:
            return Trigger("tap", tuple(keys))
        if hud in keys and len(keys) == 2:
            return Trigger("layer", tuple(k for k in keys if k != hud))
        return Trigger("chord", tuple(sorted(keys)))

    def own_bindings(self, profile: str) -> dict[Trigger, Any]:
        out = {}
        for t_str, spec in self._bindings(profile).items():
            t = self.parse_trigger(t_str)
            if t is not None:
                out[t] = spec
        return out

    def effective_bindings(self, profile: str) -> dict[Trigger, tuple[Any, str]]:
        """Trigger -> (spec, profile it comes from), following ``extends``."""
        chain, cur = [], profile
        while cur and cur not in chain and cur in self.data["profiles"]:
            chain.append(cur)
            cur = self.parent(cur)
        out: dict[Trigger, tuple[Any, str]] = {}
        for name in reversed(chain):
            for t, spec in self.own_bindings(name).items():
                out[t] = (spec, name)
        return out

    def _find_key(self, profile: str, trigger: Trigger) -> str | None:
        for t_str in self._bindings(profile):
            if self.parse_trigger(t_str) == trigger:
                return t_str
        return None

    def set_binding(self, profile: str, trigger: Trigger, spec: Any, replacing: Trigger | None = None) -> None:
        b = self._bindings(profile)
        for t in {replacing, trigger} - {None}:
            k = self._find_key(profile, t)
            if k is not None:
                del b[k]
        b[trigger.to_yaml(self.hud_key)] = spec
        self.dirty = True

    def remove_binding(self, profile: str, trigger: Trigger) -> bool:
        k = self._find_key(profile, trigger)
        if k is None:
            return False
        del self._bindings(profile)[k]
        self.dirty = True
        return True

    # ---- persistence ----------------------------------------------------

    def validate(self) -> str | None:
        try:
            parse_config(copy.deepcopy(self.data), self.path)
        except ConfigError as e:
            return str(e)
        return None

    def save(self) -> None:
        err = self.validate()
        if err:
            raise ConfigError(err)
        backup = self.path.with_suffix(self.path.suffix + ".bak")
        if self.path.exists() and not backup.exists():
            shutil.copy2(self.path, backup)   # keep the original (with its comments) once
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        tmp.write_text("# Edited with `macropad edit`. Original kept as config.yaml.bak\n"
                       + yaml.safe_dump(self.data, sort_keys=False, allow_unicode=True, width=120),
                       encoding="utf-8")
        tmp.replace(self.path)               # atomic: the daemon never reads half a file
        self.dirty = False
