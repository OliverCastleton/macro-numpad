# Changelog

All notable changes to this project are documented here.
The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.1.0] - 2026-12-09

### Added
- Daemon that grabs a single numpad or spare keyboard exclusively and turns it into a
  macropad on Windows 11 (Interception), Linux (evdev/uinput) and macOS (IOHIDManager
  or a Karabiner bridge).
- Deterministic engine with taps, holds, chords and a HUD-key layer; unbound keys pass through.
- Automatic profiles by focused app, window title or running process, with inheritance.
- Actions: key combos and sequences, typed text, shell, Python functions, HTTP, profile switching.
- Click-through HUD overlay (PySide6) and offscreen `hud-preview` rendering.
- `macropad edit`: GUI keybinding editor with device key capture and shortcut recording.
- Tray icon (edit, pause, open config/log, quit) and `pause`/`resume`/`status`/`stop` commands.
- Localhost control socket protected by a per-run token readable only by the current user.
- Templates for a numpad and for a spare full keyboard (Logitech K380s); Windows autostart.

[Unreleased]: https://github.com/OliverCastleton/macro-numpad/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/OliverCastleton/macro-numpad/releases/tag/v0.1.0
