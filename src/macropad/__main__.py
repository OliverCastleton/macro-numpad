"""Command line entry point: ``macropad <command>``."""

from __future__ import annotations

import argparse
import json
import logging
import shutil
import signal
import socket
import sys
import threading
import time
from importlib import resources
from pathlib import Path

from . import __version__
from .config import ConfigError, default_config_path, load_config
from .keys import cap

log = logging.getLogger("macropad")

TEMPLATES = {"numpad": "example.yaml", "k380s": "k380s.yaml"}


def _load(args) -> "Config":  # noqa: F821
    path = Path(args.config) if args.config else default_config_path()
    if not path.exists():
        sys.exit(f"config not found: {path}\nrun `macropad init` to create one")
    try:
        return load_config(path)
    except ConfigError as e:
        sys.exit(f"config error: {e}")


# ---------------------------------------------------------------- commands

def _fail(msg: str) -> "NoReturn":  # noqa: F821
    log.error(msg)                   # visible in the log file under pythonw
    sys.exit(f"error: {msg}")


def cmd_stop(args) -> int:
    from .control import send_command
    reply = send_command("stop")
    if reply is None:
        print("macropad is not running")
        return 1
    if reply.startswith("error"):
        print(f"macropad refused to stop ({reply})")
        return 1
    print("macropad stopped")
    return 0


def cmd_pause(args) -> int:
    from .control import send_command
    reply = send_command(args.cmd)
    if reply is None:
        print("macropad is not running")
        return 1
    if reply.startswith("error"):
        print(f"macropad refused the request ({reply})")
        return 1
    print("paused" if args.cmd == "pause" else "resumed")
    return 0


def cmd_status(args) -> int:
    from .control import send_command
    reply = send_command("status")
    if reply is None:
        print("not running")
        return 1
    if reply.startswith("error"):
        print(f"macropad is running but refused the request ({reply}). "
              "Restart it with `macropad stop` and start it again.")
        return 1
    print(reply or "running (older version: restart it for full status)")
    return 0


def _config_path(args) -> Path:
    return Path(args.config) if args.config else default_config_path()


def _launch_editor(cfg_path: Path) -> None:
    import subprocess
    exe = Path(sys.executable)
    gui = exe.with_name("pythonw.exe")
    if sys.platform == "win32" and gui.exists():
        exe = gui
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
    subprocess.Popen([str(exe), "-m", "macropad", "edit", "-c", str(cfg_path)],
                     creationflags=flags, close_fds=True)


def _open_path(path: Path) -> None:
    import os
    import subprocess
    if sys.platform == "win32":
        os.startfile(str(path))  # noqa: S606
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(path)])
    else:
        subprocess.Popen(["xdg-open", str(path)])


def _tray_icon_pixmap():
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QColor, QFont, QPainter, QPixmap
    pm = QPixmap(64, 64)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.setBrush(QColor("#7c4dff"))
    p.setPen(Qt.NoPen)
    p.drawRoundedRect(2, 2, 60, 60, 14, 14)
    p.setPen(QColor("white"))
    f = QFont()
    f.setBold(True)
    f.setPixelSize(30)
    p.setFont(f)
    p.drawText(pm.rect(), Qt.AlignCenter, "MP")
    p.end()
    return pm


def _make_tray(app, daemon, cfg_path: Path, server):
    from PySide6.QtGui import QAction, QIcon
    from PySide6.QtWidgets import QMenu, QSystemTrayIcon
    if not QSystemTrayIcon.isSystemTrayAvailable():
        log.info("no system tray available; skipping tray icon")
        return None
    tray = QSystemTrayIcon(QIcon(_tray_icon_pixmap()), app)
    menu = QMenu()
    edit = QAction("Edit keybindings…", menu)
    edit.triggered.connect(lambda: _launch_editor(cfg_path))
    pause = QAction("Pause macros", menu)
    pause.setCheckable(True)

    def refresh(paused: bool) -> None:
        pause.blockSignals(True)
        pause.setChecked(paused)
        pause.blockSignals(False)
        tray.setToolTip("macropad (paused)" if paused else "macropad")

    pause.toggled.connect(lambda on: (daemon.set_paused(on), refresh(on)))
    # Pause/resume via the control socket arrives on another thread: poll instead of signalling.
    tray._last_paused = False
    def poll():
        if daemon.paused != tray._last_paused:
            tray._last_paused = daemon.paused
            refresh(daemon.paused)
    tray._poll = poll
    open_cfg = QAction("Open config file", menu)
    open_cfg.triggered.connect(lambda: _open_path(cfg_path))
    open_log = QAction("Open log", menu)
    log_path = cfg_path.parent / "macropad.log"
    open_log.triggered.connect(lambda: _open_path(log_path if log_path.exists() else cfg_path.parent))
    quit_ = QAction("Quit macropad", menu)
    quit_.triggered.connect(app.quit)
    for a in (edit, pause):
        menu.addAction(a)
    menu.addSeparator()
    menu.addAction(open_cfg)
    menu.addAction(open_log)
    menu.addSeparator()
    menu.addAction(quit_)
    tray.setContextMenu(menu)
    tray.activated.connect(
        lambda reason: _launch_editor(cfg_path)
        if reason == QSystemTrayIcon.DoubleClick else None)
    tray._menu = menu  # keep a reference
    refresh(False)
    tray.show()
    return tray


def cmd_edit(args) -> int:
    path = _config_path(args)
    if not path.exists():
        _fail(f"config not found: {path} (run `macropad init` to create one)")
    from .editor import run_editor
    return run_editor(path)


def cmd_run(args) -> int:
    from .app import Daemon
    from .control import AlreadyRunning, ControlServer
    from .platforms import AdapterError, create_adapter, create_emitter, create_probe
    from .platforms.base import LogEmitter

    config = _load(args)
    stop = threading.Event()
    try:
        server = ControlServer(stop.set)
    except AlreadyRunning as e:
        _fail(str(e))
    try:
        adapter = create_adapter(config.settings)
        emitter = LogEmitter(log.info) if args.dry_run else create_emitter()
    except AdapterError as e:
        server.close()
        _fail(str(e))
    probe = create_probe()

    use_hud = config.settings.hud.enabled and not args.no_hud
    if use_hud:
        try:
            from PySide6.QtCore import QTimer
            from PySide6.QtWidgets import QApplication
            from .hud import HudBridge
        except ImportError:
            log.warning("PySide6 not installed; running without HUD (pip install PySide6)")
            use_hud = False

    if not use_hud:
        daemon = Daemon(config, adapter, emitter, probe)
        server.daemon = daemon
        daemon.start()
        log.info("macropad running (no HUD). Ctrl+C to quit.")
        try:
            while daemon.alive and not stop.is_set():
                time.sleep(0.3)
        except KeyboardInterrupt:
            pass
        finally:
            daemon.stop()
            server.close()
        if daemon.error:
            _fail(str(daemon.error))
        return 0

    app = QApplication(sys.argv[:1])
    app.setQuitOnLastWindowClosed(False)
    _hide_dock_icon()
    bridge = HudBridge(config)
    daemon = Daemon(config, adapter, emitter, probe, bridge)
    server.daemon = daemon
    daemon.start()
    tray = None
    try:
        tray = _make_tray(app, daemon, Path(config.source), server)
    except Exception:  # never let the tray take the daemon down
        log.exception("tray icon failed")
    log.info("macropad running. Hold %s for the HUD. Ctrl+C to quit.",
             cap(config.settings.hud_key))

    signal.signal(signal.SIGINT, lambda *_: app.quit())

    def tick():
        if not daemon.alive or stop.is_set():
            app.quit()
        elif tray is not None:
            tray._poll()

    watchdog = QTimer()
    # Polling also lets Python see SIGINT while Qt's event loop runs.
    watchdog.timeout.connect(tick)
    watchdog.start(250)
    try:
        app.exec()
    finally:
        if tray is not None:
            tray.hide()
        daemon.stop()
        server.close()
    if daemon.error:
        _fail(str(daemon.error))
    return 0


def _hide_dock_icon() -> None:
    if sys.platform == "darwin":
        try:
            from AppKit import NSApplication, NSApplicationActivationPolicyAccessory
            NSApplication.sharedApplication().setActivationPolicy_(NSApplicationActivationPolicyAccessory)
        except ImportError:
            pass


def cmd_check(args) -> int:
    cfg = _load(args)
    s = cfg.settings
    print(f"config:   {cfg.source}")
    print(f"devices:  {', '.join(d.describe() for d in s.devices) or '(none)'}  backend={s.backend}")
    print(f"kind:     {s.kind}")
    print(f"hud key:  {s.hud_key}   hold={s.hold_ms}ms chord={s.chord_ms}ms hud_delay={s.hud_delay_ms}ms")
    for p in cfg.profiles:
        m = p.match
        rule = []
        if m.apps:
            rule.append("app=" + "|".join(m.apps))
        if m.title:
            rule.append(f"title~/{m.title.pattern}/")
        if m.processes:
            rule.append("running=" + "|".join(m.processes))
        print(f"\n[{p.name}]  {' & '.join(rule) or ('fallback' if p.name == 'default' else 'manual only')}")
        for k, a in sorted(p.taps.items()):
            print(f"  {cap(k):>8}        {a.display()}")
        for k, a in sorted(p.holds.items()):
            print(f"  {cap(k):>8} hold   {a.display()}")
        for ks, a in sorted(p.chords.items(), key=lambda kv: sorted(kv[0])):
            print(f"  {'+'.join(cap(k) for k in sorted(ks)):>8} chord  {a.display()}")
        for k, a in sorted(p.layer.items()):
            print(f"  {cap(s.hud_key) + '+' + cap(k):>8} layer  {a.display()}")
    print("\nOK")
    return 0


def cmd_devices(args) -> int:
    from .platforms import AdapterError, list_devices
    try:
        devs = list_devices()
    except AdapterError as e:
        sys.exit(f"error: {e}")
    if not devs:
        print("no keyboard-like devices found (permissions?)")
    for d in devs:
        print(f"  {d}")
    if sys.platform == "win32":
        print("\nTip: `macropad identify` then press a key on the numpad to see which entry it is.")
    return 0


def cmd_identify(args) -> int:
    if sys.platform != "win32":
        print("identify is only needed on Windows; use `macropad devices` (names are shown).")
        return 0
    from .platforms.windows import InterceptionAdapter
    print(f"Press any key on the numpad within {args.timeout:.0f}s ...")
    d = InterceptionAdapter.identify(args.timeout)
    if d is None:
        print("no key press seen")
        return 1
    print(f"  {d}")
    if d.vid is not None:
        print(f"\nconfig:\n  device:\n    match:\n      - {{vid: 0x{d.vid:04x}, pid: 0x{d.pid:04x}}}")
    return 0


def cmd_window(args) -> int:
    from .platforms import create_probe
    probe = create_probe()
    print("Printing the focused window every second (Ctrl+C to stop):")
    last = None
    try:
        while True:
            w = probe.active()
            if w != last:
                print(f"  app={w.app!r} name={w.app_name!r} bundle={w.bundle_id!r} title={w.title!r}" if w else "  <unknown>")
                last = w
            time.sleep(1)
    except KeyboardInterrupt:
        return 0


def cmd_init(args) -> int:
    dest = Path(args.config) if args.config else default_config_path()
    if dest.exists() and not args.force:
        sys.exit(f"{dest} already exists (use --force to overwrite)")
    dest.parent.mkdir(parents=True, exist_ok=True)
    src = resources.files("macropad").joinpath(f"data/{TEMPLATES[args.template]}")
    dest.write_text(src.read_text(encoding="utf-8"), encoding="utf-8")
    macros = dest.parent / "macros"
    macros.mkdir(exist_ok=True)
    demo = macros / "demo_macros.py"
    if not demo.exists():
        demo.write_text(resources.files("macropad").joinpath("data/demo_macros.py").read_text(encoding="utf-8"),
                        encoding="utf-8")
    print(f"wrote {dest}\nnext: `macropad devices`, put your device's vid/pid (or name) under device.match, then `macropad run`")
    return 0


def cmd_send(args) -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.sendto(f"{args.state} {args.key}".encode(), ("127.0.0.1", args.port))
    return 0


def cmd_karabiner(args) -> int:
    cfg = _load(args)
    if not cfg.settings.devices:
        sys.exit("add your numpad under device.match first")
    keymap = {
        **{f"KP_{i}": f"keypad_{i}" for i in range(10)},
        "KP_DOT": "keypad_period", "KP_ENTER": "keypad_enter", "KP_PLUS": "keypad_plus",
        "KP_MINUS": "keypad_hyphen", "KP_MULTIPLY": "keypad_asterisk", "KP_DIVIDE": "keypad_slash",
        "KP_EQUAL": "keypad_equal_sign", "NUMLOCK": "keypad_num_lock",
        "BACKSPACE": "delete_or_backspace", "ESC": "escape", "TAB": "tab",
    }
    ids = []
    for d in cfg.settings.devices:
        e = {}
        if d.vid is not None:
            e["vendor_id"] = d.vid
        if d.pid is not None:
            e["product_id"] = d.pid
        if e:
            ids.append(e)
    if not ids:
        sys.exit("the Karabiner bridge needs vid/pid device matches")
    nc = shutil.which("nc") or "/usr/bin/nc"
    port = cfg.settings.udp_port
    manipulators = []
    for key, kc in keymap.items():
        manipulators.append({
            "type": "basic",
            "from": {"key_code": kc, "modifiers": {"optional": ["any"]}},
            "to": [{"shell_command": f"printf 'd {key}' | {nc} -u -w0 127.0.0.1 {port}"}],
            "to_after_key_up": [{"shell_command": f"printf 'u {key}' | {nc} -u -w0 127.0.0.1 {port}"}],
            "conditions": [{"type": "device_if", "identifiers": ids}],
        })
    rules = {"title": "macropad bridge",
             "rules": [{"description": "Send numpad events to macropad (UDP)", "manipulators": manipulators}]}
    print(json.dumps(rules, indent=2))
    return 0


def cmd_hud_preview(args) -> int:
    from PySide6.QtWidgets import QApplication
    from .hud import render_png
    from .keys import parse_input_key
    cfg = _load(args)
    prof = cfg.profile(args.profile) if args.profile else cfg.default
    if prof is None:
        sys.exit(f"no profile {args.profile!r}")
    _app = QApplication.instance() or QApplication(sys.argv[:1])
    pressed = {parse_input_key(k) for k in args.pressed.split(",")} if args.pressed else {cfg.settings.hud_key}
    render_png(cfg, prof, args.out, pressed)
    print(f"wrote {args.out}")
    return 0


def log_path() -> Path:
    return default_config_path().parent / "macropad.log"


def _setup_logging(verbose: bool) -> None:
    fmt = logging.Formatter("%(asctime)s %(levelname).1s %(name)s: %(message)s", "%H:%M:%S")
    root = logging.getLogger()
    root.setLevel(logging.DEBUG if verbose else logging.INFO)
    if sys.stderr is not None:          # None under pythonw (no console)
        h = logging.StreamHandler()
        h.setFormatter(fmt)
        root.addHandler(h)
    else:
        from logging.handlers import RotatingFileHandler
        log_path().parent.mkdir(parents=True, exist_ok=True)
        fh = RotatingFileHandler(log_path(), maxBytes=1_000_000, backupCount=2, encoding="utf-8")
        fh.setFormatter(logging.Formatter("%(asctime)s %(levelname).1s %(name)s: %(message)s"))
        root.addHandler(fh)


def _autostart_entry() -> Path:
    if sys.platform == "win32":
        import os
        return Path(os.environ["APPDATA"]) / "Microsoft/Windows/Start Menu/Programs/Startup/macropad.vbs"
    if sys.platform == "darwin":
        return Path.home() / "Library/LaunchAgents/com.macropad.daemon.plist"
    return Path.home() / ".config/autostart/macropad.desktop"


def cmd_autostart(args) -> int:
    entry = _autostart_entry()
    if args.action == "status":
        print(f"autostart {'on' if entry.exists() else 'off'}  ({entry})")
        return 0
    if args.action == "off":
        entry.unlink(missing_ok=True)
        print(f"removed {entry}")
        return 0
    cfg = Path(args.config).resolve() if args.config else default_config_path()
    if not cfg.exists():
        sys.exit(f"config not found: {cfg} (run `macropad init` first)")
    entry.parent.mkdir(parents=True, exist_ok=True)
    if sys.platform == "win32":
        # pythonw = no console window; the .vbs launcher keeps it fully hidden.
        pyw = Path(sys.executable).with_name("pythonw.exe")
        exe = pyw if pyw.exists() else Path(sys.executable)
        cmd = f'"{exe}" -m macropad -c "{cfg}" run'
        entry.write_text('CreateObject("WScript.Shell").Run "' + cmd.replace('"', '""') + '", 0, False\n',
                         encoding="utf-8")
    elif sys.platform == "darwin":
        entry.write_text(f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>com.macropad.daemon</string>
  <key>ProgramArguments</key><array><string>{sys.executable}</string><string>-m</string><string>macropad</string>
    <string>-c</string><string>{cfg}</string><string>run</string></array>
  <key>RunAtLoad</key><true/><key>KeepAlive</key><dict><key>SuccessfulExit</key><false/></dict>
  <key>StandardErrorPath</key><string>{log_path()}</string>
</dict></plist>
""", encoding="utf-8")
    else:
        entry.write_text(f"[Desktop Entry]\nType=Application\nName=macropad\n"
                         f"Exec={sys.executable} -m macropad -c {cfg} run\nX-GNOME-Autostart-enabled=true\n",
                         encoding="utf-8")
    print(f"wrote {entry}\nmacropad will start at your next login (log: {log_path()})")
    return 0


# ---------------------------------------------------------------- main

def main(argv: list[str] | None = None) -> int:
    # Global options are accepted before or after the subcommand.
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("-c", "--config", default=argparse.SUPPRESS,
                        help=f"config file (default: {default_config_path()})")
    common.add_argument("-v", "--verbose", action="store_true", default=argparse.SUPPRESS)
    ap = argparse.ArgumentParser(prog="macropad", parents=[common],
                                 description="Context-aware macropad daemon for a USB/BT numpad.")
    ap.add_argument("--version", action="version", version=__version__)
    _sub = ap.add_subparsers(dest="cmd")

    class _Sub:
        def add_parser(self, *a, **kw):
            return _sub.add_parser(*a, parents=[common], **kw)

    sub = _Sub()

    r = sub.add_parser("run", help="run the daemon (default)")
    r.add_argument("--no-hud", action="store_true", help="disable the overlay")
    r.add_argument("--dry-run", action="store_true", help="log emitted keys instead of sending them")
    sub.add_parser("check", help="validate the config and print all bindings")
    sub.add_parser("stop", help="stop a running macropad (e.g. the autostarted one)")
    sub.add_parser("pause", help="pause macros: the device types normally until `resume`")
    sub.add_parser("resume", help="resume macros after `pause`")
    sub.add_parser("status", help="show whether macropad is running and the active profile")
    sub.add_parser("edit", help="open the keybinding editor")
    sub.add_parser("devices", help="list keyboard devices and their VID:PID")
    i = sub.add_parser("identify", help="(Windows) press a numpad key to find its hardware id")
    i.add_argument("--timeout", type=float, default=15)
    sub.add_parser("window", help="print the focused app/window (for writing match rules)")
    n = sub.add_parser("init", help="write an example config")
    n.add_argument("--force", action="store_true")
    n.add_argument("--template", choices=sorted(TEMPLATES), default="numpad",
                   help="numpad (default) or k380s (a spare full keyboard as the macro device)")
    s = sub.add_parser("send", help="send a fake key event to a `backend: udp` daemon")
    s.add_argument("state", choices=["d", "u", "r"])
    s.add_argument("key", help="canonical key, e.g. KP_0")
    s.add_argument("--port", type=int, default=47800)
    sub.add_parser("karabiner", help="(macOS) print Karabiner-Elements rules for the UDP bridge")
    h = sub.add_parser("hud-preview", help="render the HUD for a profile to a PNG")
    h.add_argument("--profile")
    h.add_argument("--pressed", help="comma separated keys to show as pressed (default: HUD key)")
    h.add_argument("--out", default="hud-preview.png")
    a = sub.add_parser("autostart", help="start macropad automatically at login (on|off|status)")
    a.add_argument("action", choices=["on", "off", "status"])

    for stream in (sys.stdout, sys.stderr):
        # Legacy Windows consoles (cp1252) cannot print labels such as "⏯".
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    args = ap.parse_args(argv)
    args.config = getattr(args, "config", None)
    args.verbose = getattr(args, "verbose", False)
    _setup_logging(args.verbose)
    if not args.cmd:
        args.cmd = "run"
        args.no_hud = False
        args.dry_run = False
    handler = {
        "run": cmd_run, "check": cmd_check, "devices": cmd_devices, "identify": cmd_identify,
        "window": cmd_window, "init": cmd_init, "send": cmd_send, "karabiner": cmd_karabiner,
        "hud-preview": cmd_hud_preview, "autostart": cmd_autostart, "stop": cmd_stop,
        "pause": cmd_pause, "resume": cmd_pause, "status": cmd_status, "edit": cmd_edit,
    }[args.cmd]
    return handler(args) or 0


if __name__ == "__main__":
    sys.exit(main())
