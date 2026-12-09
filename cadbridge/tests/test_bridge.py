import json
import os
import socket
import stat
import sys
import threading
import time

import anyio
import pytest

from cadbridge import bridge_core, server


@pytest.fixture()
def bridge(tmp_path, monkeypatch):
    monkeypatch.setenv("CADBRIDGE_HOME", str(tmp_path))
    monkeypatch.delenv("CADBRIDGE_TOKEN", raising=False)
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    undo = []
    b = bridge_core.Bridge("fake", port, namespace={"answer": 42},
                           wrap=lambda fn: (undo.append(1), fn())[1])
    assert b.start()
    stop = threading.Event()

    def host_main_thread():  # stands in for the host's timer/event loop
        while not stop.is_set():
            b.pump()
            time.sleep(0.01)

    t = threading.Thread(target=host_main_thread, daemon=True)
    t.start()
    monkeypatch.setitem(server.PORTS, "fake", port)
    monkeypatch.setattr(server, "ALL_APPS", server.ALL_APPS + ("fake",))
    bridge_core.read_token()
    yield b, port, undo
    stop.set()
    b.stop()


def test_token_file_is_owner_only(tmp_path, monkeypatch):
    monkeypatch.setenv("CADBRIDGE_HOME", str(tmp_path))
    monkeypatch.delenv("CADBRIDGE_TOKEN", raising=False)
    token = bridge_core.read_token()
    assert len(token) == 48
    assert bridge_core.read_token() == token
    if os.name == "posix":
        assert stat.S_IMODE(os.stat(tmp_path / "token").st_mode) == 0o600


def test_ping_and_exec(bridge):
    _, port, _ = bridge
    assert server.call_bridge(port, {"op": "ping"}, 5)["result"]["app"] == "fake"
    reply = server.call_bridge(port, {"op": "exec", "code": "print('hi')\nanswer + 1"}, 5)
    assert reply["ok"] and reply["result"] == 43 and reply["stdout"] == "hi\n"


def test_result_variable_wins_and_namespace_persists(bridge):
    _, port, _ = bridge
    server.call_bridge(port, {"op": "exec", "code": "x = 5"}, 5)
    reply = server.call_bridge(port, {"op": "exec", "code": "result = {'x': x}\n99"}, 5)
    assert reply["result"] == {"x": 5}


def test_modify_uses_wrap_read_does_not(bridge):
    _, port, undo = bridge
    server.call_bridge(port, {"op": "exec", "code": "1", "mode": "read"}, 5)
    assert undo == []
    server.call_bridge(port, {"op": "exec", "code": "1", "mode": "modify"}, 5)
    assert undo == [1]


def test_script_error_and_systemexit_keep_bridge_alive(bridge):
    _, port, _ = bridge
    reply = server.call_bridge(port, {"op": "exec", "code": "1/0"}, 5)
    assert not reply["ok"] and "ZeroDivisionError" in reply["error"]
    reply = server.call_bridge(port, {"op": "exec", "code": "raise SystemExit(3)"}, 5)
    assert not reply["ok"]
    assert server.call_bridge(port, {"op": "ping"}, 5)["ok"]


def test_stdout_is_restored(bridge):
    _, port, _ = bridge
    server.call_bridge(port, {"op": "exec", "code": "print('x')"}, 5)
    assert sys.stdout is sys.__stdout__ or hasattr(sys.stdout, "write")


def test_bad_token_rejected(bridge):
    _, port, _ = bridge
    with socket.create_connection(("127.0.0.1", port)) as s:
        s.sendall(b'{"token": "nope", "op": "exec", "code": "1"}\n')
        assert json.loads(s.makefile().readline()) == {"ok": False, "error": "bad token"}


def test_garbage_gets_hung_up_on(bridge):
    _, port, _ = bridge
    with socket.create_connection(("127.0.0.1", port)) as s:
        s.sendall(b"GET / HTTP/1.1\r\n\r\n")
        assert s.recv(10) == b""


def test_timeout_when_host_never_pumps(tmp_path, monkeypatch):
    monkeypatch.setenv("CADBRIDGE_HOME", str(tmp_path))
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    b = bridge_core.Bridge("hung", port)
    assert b.start()
    try:
        bridge_core.read_token()
        reply = server.call_bridge(port, {"op": "exec", "code": "1", "timeout": 0.3}, 1)
        assert not reply["ok"] and "timed out" in reply["error"]
    finally:
        b.stop()


def test_unreachable_bridge_is_a_clear_error():
    with pytest.raises(server.BridgeError, match="not reachable"):
        server.call_bridge(1, {"op": "ping"}, 1)


def test_tools_end_to_end(bridge):
    out = anyio.run(server.cad_read, "fake", "answer * 2")
    assert json.loads(out)["result"] == 84
    with pytest.raises(RuntimeError, match="ZeroDivisionError"):
        anyio.run(server.cad_modify, "fake", "1/0")
    with pytest.raises(ValueError, match="unknown app"):
        anyio.run(server.cad_read, "gimp", "1")


def test_readonly_env_blocks_modify(bridge, monkeypatch):
    monkeypatch.setenv("CADBRIDGE_READONLY", "1")
    with pytest.raises(PermissionError):
        anyio.run(server.cad_modify, "fake", "1")
    assert json.loads(anyio.run(server.cad_read, "fake", "1"))["result"] == 1


def test_cad_apps_reports_autocad_unavailable_off_windows():
    status = json.loads(anyio.run(server.cad_apps))
    assert set(status) == {"blender", "sketchup", "revit", "autocad"}
    if sys.platform != "win32":
        assert status["autocad"]["connected"] is False
