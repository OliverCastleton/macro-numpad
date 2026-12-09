"""Platform selection."""

from __future__ import annotations

import sys

from ..config import Settings
from .base import AdapterError, InputAdapter, KeyEmitter, NullProbe, UdpAdapter, WindowProbe


def create_adapter(settings: Settings) -> InputAdapter:
    backend = settings.backend
    if backend == "auto":
        backend = {"linux": "evdev", "win32": "interception", "darwin": "iohid"}.get(sys.platform, "udp")
    if backend == "udp":
        return UdpAdapter(settings.devices, settings.udp_port)
    if not settings.devices:
        raise AdapterError("no `device.match` entries in the config; run `macropad devices` to find your numpad")
    if backend == "evdev":
        from .linux import EvdevAdapter
        return EvdevAdapter(settings.devices)
    if backend == "interception":
        from .windows import InterceptionAdapter
        return InterceptionAdapter(settings.devices)
    if backend == "iohid":
        from .macos import IOHIDAdapter
        return IOHIDAdapter(settings.devices)
    raise AdapterError(f"unknown backend {backend!r}")


def create_emitter() -> KeyEmitter:
    if sys.platform == "linux":
        from .linux import UinputEmitter
        return UinputEmitter()
    if sys.platform == "win32":
        from .windows import SendInputEmitter
        return SendInputEmitter()
    if sys.platform == "darwin":
        from .macos import QuartzEmitter
        return QuartzEmitter()
    raise AdapterError(f"unsupported platform {sys.platform}")


def create_probe() -> WindowProbe:
    try:
        if sys.platform == "linux":
            from .linux import LinuxWindowProbe
            return LinuxWindowProbe()
        if sys.platform == "win32":
            from .windows import Win32WindowProbe
            return Win32WindowProbe()
        if sys.platform == "darwin":
            from .macos import MacWindowProbe
            return MacWindowProbe()
    except ImportError:
        pass
    return NullProbe()


def list_devices():
    if sys.platform == "linux":
        from .linux import EvdevAdapter
        return EvdevAdapter.list_devices()
    if sys.platform == "win32":
        from .windows import InterceptionAdapter
        return InterceptionAdapter.list_devices()
    if sys.platform == "darwin":
        from .macos import IOHIDAdapter
        return IOHIDAdapter.list_devices()
    return []


__all__ = ["AdapterError", "InputAdapter", "KeyEmitter", "WindowProbe", "create_adapter",
           "create_emitter", "create_probe", "list_devices"]
