"""Control socket: stop / status / pause / learn against a real daemon with fake I/O."""

import threading

import pytest

from macropad.control import AlreadyRunning, ControlServer, learn_stream, send_command
from macropad.engine import KeyState

from test_daemon import make, tap, wait_for

PORT = 47917   # not the real daemon's port


@pytest.fixture
def setup(tmp_path, monkeypatch):
    import macropad.control as control
    tok = tmp_path / "control.token"
    monkeypatch.setattr(control, "default_token_path", lambda: tok)
    d, adapter, emitter, probe, hud = make()
    stopped = threading.Event()
    srv = ControlServer(stopped.set, port=PORT)
    srv.daemon = d
    yield d, adapter, emitter, srv, stopped
    srv.close()
    d.stop()


def test_single_instance(setup):
    with pytest.raises(AlreadyRunning):
        ControlServer(lambda: None, port=PORT)


def test_rejects_wrong_or_missing_token(setup):
    import socket
    d, *_ = setup
    for payload in (b"stop", b"deadbeef stop", b" learn"):
        with socket.create_connection(("127.0.0.1", PORT), timeout=2) as c:
            c.sendall(payload)
            assert c.recv(64).startswith(b"error unauthorized")
    assert d.alive and d.learn_sink is None


def test_token_file_removed_on_close(setup):
    *_, srv, _ = setup
    assert srv.token_path.read_text() == srv.token
    srv.close()
    assert not srv.token_path.exists()


def test_status_pause_resume_stop(setup):
    d, adapter, emitter, srv, stopped = setup
    assert send_command("status", port=PORT) == "running default"

    assert send_command("pause", port=PORT) == "ok"
    assert d.paused
    tap(adapter, "KP_1")             # bound to "a", but paused -> passes through natively
    assert wait_for(lambda: adapter.reinjected[-2:] == [("KP_1", True), ("KP_1", False)])
    assert ("a", True) not in emitter.events
    assert send_command("status", port=PORT).startswith("paused")

    assert send_command("resume", port=PORT) == "ok"
    tap(adapter, "KP_1")
    assert wait_for(lambda: ("a", False) in emitter.events)

    assert send_command("bogus", port=PORT).startswith("error")
    assert send_command("stop", port=PORT) == "ok"
    assert stopped.wait(1)


def test_learn_captures_and_swallows_keys(setup):
    d, adapter, emitter, srv, _ = setup
    stop = threading.Event()
    got: list[str] = []

    def reader():
        for k in learn_stream(stop, port=PORT):
            got.append(k)

    t = threading.Thread(target=reader, daemon=True)
    t.start()
    assert wait_for(lambda: d.learn_sink is not None)
    tap(adapter, "KP_1")
    tap(adapter, "KP_3")
    assert wait_for(lambda: got == ["KP_1", "KP_3"])
    assert ("a", True) not in emitter.events and not adapter.reinjected   # swallowed

    stop.set()
    t.join(2)
    assert wait_for(lambda: d.learn_sink is None)       # cleared when the editor disconnects
    tap(adapter, "KP_1")
    assert wait_for(lambda: ("a", False) in emitter.events)


def test_learn_releases_held_passthrough_key(setup):
    d, adapter, emitter, srv, _ = setup
    adapter.cb("KP_3", KeyState.DOWN)                 # unbound -> passing through, held
    assert wait_for(lambda: adapter.reinjected == [("KP_3", True)])
    stop = threading.Event()
    it = learn_stream(stop, port=PORT)
    threading.Thread(target=lambda: list(it), daemon=True).start()
    assert wait_for(lambda: d.learn_sink is not None)
    assert wait_for(lambda: adapter.reinjected == [("KP_3", True), ("KP_3", False)])
    stop.set()


def test_port_is_released_on_close(tmp_path):
    tok = tmp_path / "t"
    for _ in range(3):                      # restart must not report "already running"
        srv = ControlServer(lambda: None, port=PORT + 1, token_path=tok)
        assert send_command("status", port=PORT + 1, token_path=tok) == "running -"
        srv.close()
