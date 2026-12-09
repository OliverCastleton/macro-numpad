"""Localhost control channel: single-instance lock, stop / pause / learn.

Protocol: one ``"<token> <command>"`` line per TCP connection on
127.0.0.1:CONTROL_PORT. The token is random per daemon run and stored in a file
only the current user can read, so other local users can't control the daemon
or capture keys. ``learn`` keeps the connection open and streams one canonical
key name per line for every key pressed on the device, until the client
disconnects.
"""

from __future__ import annotations

import hmac
import logging
import os
import secrets
import socket
import sys
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Iterator

if TYPE_CHECKING:
    from .app import Daemon

log = logging.getLogger(__name__)
CONTROL_PORT = 47899


def default_token_path() -> Path:
    # Fixed per-user location: a daemon started with `-c other.yaml` must still be reachable.
    from .config import user_dir
    return user_dir() / "control.token"


def _write_private(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        path.unlink()
    except FileNotFoundError:
        pass
    # 0600 on POSIX; on Windows the per-user profile directory's ACL protects it.
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="ascii") as f:
        f.write(text)


def _read_token(path: Path | None) -> str:
    try:
        return (path or default_token_path()).read_text(encoding="ascii").strip()
    except OSError:
        return ""


class AlreadyRunning(RuntimeError):
    pass


class ControlServer:
    def __init__(self, on_stop: Callable[[], None], port: int = CONTROL_PORT,
                 token_path: Path | None = None):
        self.on_stop = on_stop
        self.token = secrets.token_hex(16)
        self.token_path = token_path or default_token_path()
        self.daemon: Daemon | None = None
        self.on_pause_changed: Callable[[bool], None] = lambda _p: None
        self._srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        if sys.platform == "win32":
            self._srv.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            # Allow a quick restart while old connections sit in TIME_WAIT. A second
            # *listening* instance still can't bind, so the single-instance lock holds.
            self._srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            self._srv.bind(("127.0.0.1", port))
        except OSError:
            self._srv.close()
            raise AlreadyRunning("macropad is already running (use `macropad stop` first)") from None
        _write_private(self.token_path, self.token)
        self._srv.listen(4)
        # Poll instead of blocking forever: on POSIX, closing a socket from another
        # thread doesn't wake accept(), and the port would stay bound.
        self._srv.settimeout(0.2)
        self._closed = threading.Event()
        self._thread = threading.Thread(target=self._accept_loop, name="macropad-control", daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._closed.set()
        if self._thread is not threading.current_thread():
            self._thread.join(2)
        try:
            self._srv.close()
        except OSError:
            pass
        try:
            if _read_token(self.token_path) == self.token:
                self.token_path.unlink()
        except OSError:
            pass

    def _accept_loop(self) -> None:
        while not self._closed.is_set():
            try:
                conn, _ = self._srv.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            conn.setblocking(True)
            threading.Thread(target=self._handle, args=(conn,), daemon=True).start()

    def _handle(self, conn: socket.socket) -> None:
        with conn:
            try:
                conn.settimeout(5)
                token, _, cmd = conn.recv(128).decode(errors="ignore").strip().partition(" ")
            except OSError:
                return
            if not hmac.compare_digest(token.encode(), self.token.encode()):
                conn.sendall(b"error unauthorized\n")
                return
            d = self.daemon
            if cmd == "stop":
                conn.sendall(b"ok\n")
                log.info("stop requested")
                self.on_stop()
            elif cmd == "status":
                state = "paused" if d and d.paused else "running"
                prof = d.engine.profile.name if d else "-"
                conn.sendall(f"{state} {prof}\n".encode())
            elif cmd in ("pause", "resume") and d:
                d.set_paused(cmd == "pause")
                self.on_pause_changed(d.paused)
                conn.sendall(b"ok\n")
            elif cmd == "learn" and d:
                self._learn(conn, d)
            else:
                conn.sendall(b"error unknown command\n")

    @staticmethod
    def _learn(conn: socket.socket, d: Daemon) -> None:
        def sink(key: str) -> None:
            conn.sendall(f"{key}\n".encode())
        d.set_learn_sink(sink)
        log.info("settings window is capturing keys")
        try:
            conn.sendall(b"ok\n")
            conn.settimeout(None)
            while conn.recv(16):      # returns b"" when the client disconnects
                pass
        except OSError:
            pass
        finally:
            if d.learn_sink is sink:
                d.set_learn_sink(None)
            log.info("key capture ended")


# ---------------------------------------------------------------- client

def send_command(cmd: str, timeout: float = 2.0, port: int = CONTROL_PORT,
                 token_path: Path | None = None) -> str | None:
    """Send one command; returns the reply line, or None if macropad isn't running."""
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=timeout) as c:
            c.sendall(f"{_read_token(token_path)} {cmd}".encode())
            return c.recv(256).decode(errors="ignore").strip()
    except OSError:
        return None


def learn_stream(stop: threading.Event, port: int = CONTROL_PORT,
                 token_path: Path | None = None) -> Iterator[str]:
    """Yield keys pressed on the device until ``stop`` is set. Raises OSError if not running."""
    c = socket.create_connection(("127.0.0.1", port), timeout=2)
    try:
        c.sendall(f"{_read_token(token_path)} learn".encode())
        buf = b""
        c.settimeout(0.2)
        while not stop.is_set():
            try:
                chunk = c.recv(256)
            except TimeoutError:
                continue
            if not chunk:
                return
            buf += chunk
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                text = line.decode(errors="ignore").strip()
                if text.startswith("error"):
                    raise OSError(text)
                if text and text != "ok":
                    yield text
    finally:
        c.close()
