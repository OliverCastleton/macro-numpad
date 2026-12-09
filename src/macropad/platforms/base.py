"""Interfaces implemented by each OS adapter."""

from __future__ import annotations

import socket
import threading
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Callable

from ..config import DeviceMatch, WindowInfo
from ..engine import KeyState
from ..keys import US_CHARS

EventCallback = Callable[[str, KeyState], None]


class AdapterError(RuntimeError):
    """Raised for setup problems the user must fix (missing driver, permissions...)."""


@dataclass
class DeviceInfo:
    name: str
    vid: int | None
    pid: int | None
    hwid: str = ""          # path / hardware id / location
    extra: str = ""

    def __str__(self) -> str:
        ids = f"{self.vid:04x}:{self.pid:04x}" if self.vid is not None and self.pid is not None else "????:????"
        s = f"{ids}  {self.name}"
        if self.hwid:
            s += f"\n           {self.hwid}"
        if self.extra:
            s += f"  [{self.extra}]"
        return s


class InputAdapter(ABC):
    """Exclusively grabs the numpad and reports canonical key events."""

    def __init__(self, matches: tuple[DeviceMatch, ...]):
        self.matches = matches
        self._stop = threading.Event()

    def matches_device(self, vid: int | None, pid: int | None, name: str = "", hwid: str = "") -> bool:
        return any(m.matches(vid, pid, name, hwid) for m in self.matches)

    @abstractmethod
    def run(self, on_event: EventCallback) -> None:
        """Block, delivering events until :meth:`stop` is called."""

    def stop(self) -> None:
        self._stop.set()

    def reinject(self, key: str, down: bool) -> bool:
        """Re-send a swallowed key natively. Return False to fall back to the emitter."""
        return False

    @staticmethod
    def list_devices() -> list[DeviceInfo]:
        return []


class KeyEmitter(ABC):
    """Synthesises keyboard input on the host OS (output-key vocabulary)."""

    @abstractmethod
    def key(self, name: str, down: bool) -> None: ...

    def type_text(self, text: str) -> None:
        """Default: US-layout key presses. Platforms with Unicode injection override this."""
        for ch in text:
            spec = US_CHARS.get(ch)
            if spec is None:
                continue
            k, shift = spec
            if shift:
                self.key("shift", True)
            self.key(k, True)
            self.key(k, False)
            if shift:
                self.key("shift", False)

    def close(self) -> None:
        pass


class WindowProbe(ABC):
    @abstractmethod
    def active(self) -> WindowInfo | None: ...


class NullProbe(WindowProbe):
    def active(self) -> WindowInfo | None:
        return None


class LogEmitter(KeyEmitter):
    """Prints instead of emitting - used for `--dry-run` and tests."""

    def __init__(self, sink: Callable[[str], None] = print):
        self.sink = sink
        self.events: list[tuple[str, bool]] = []

    def key(self, name: str, down: bool) -> None:
        self.events.append((name, down))
        self.sink(f"  emit {'v' if down else '^'} {name}")

    def type_text(self, text: str) -> None:
        self.events.append((f"type:{text}", True))
        self.sink(f"  type {text!r}")


class UdpAdapter(InputAdapter):
    """Receives ``d KP_1`` / ``u KP_1`` / ``r KP_1`` datagrams on localhost.

    Used with Karabiner-Elements on macOS (no root needed), for testing without
    hardware (``macropad send``) and as a generic bridge for other tools.
    """

    def __init__(self, matches: tuple[DeviceMatch, ...], port: int):
        super().__init__(matches)
        self.port = port

    def run(self, on_event: EventCallback) -> None:
        states = {"d": KeyState.DOWN, "u": KeyState.UP, "r": KeyState.REPEAT}
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.bind(("127.0.0.1", self.port))
            sock.settimeout(0.3)
            while not self._stop.is_set():
                try:
                    data = sock.recv(256)
                except TimeoutError:
                    continue
                except OSError:
                    continue
                for line in data.decode(errors="ignore").splitlines():
                    parts = line.split()
                    if len(parts) == 2 and parts[0] in states:
                        on_event(parts[1].upper(), states[parts[0]])
