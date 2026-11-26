"""Use real processes to check one-command startup, wiring and cleanup."""
import json
from pathlib import Path
import socket
import subprocess
import sys
import time

import pytest

from teststation.cluster.launcher import LocalCluster
from teststation.cluster.protocol import request

ROOT = Path(__file__).resolve().parents[1]


def wait_for(function, timeout=25):
    deadline, last = time.monotonic() + timeout, None
    while time.monotonic() < deadline:
        try:
            value = function()
            if value:
                return value
        except (OSError, ValueError, KeyError) as exc:
            last = exc
        time.sleep(0.1)
    raise AssertionError(f"condition not reached: {last}")


@pytest.fixture
def settings(tmp_path):
    sockets = [socket.socket() for _ in range(4)]
    for sock in sockets:
        sock.bind(("127.0.0.1", 0))
    ports = [sock.getsockname()[1] for sock in sockets]
    config = {"members": {p: f"http://127.0.0.1:{port}" for p, port in zip("abc", ports)}}
    path = tmp_path / "mesh.json"
    path.write_text(json.dumps(config), encoding="utf-8")
    for sock in sockets:
        sock.close()
    return config, path, tmp_path / "state", ports[-1]


def assert_ports_closed(config, web_port):
    ports = [int(url.rsplit(":", 1)[1]) for url in config["members"].values()] + [web_port]
    for port in ports:
        def closed():
            with socket.socket() as sock:
                sock.settimeout(0.1)
                return sock.connect_ex(("127.0.0.1", port)) != 0
        wait_for(closed, timeout=8)


def test_busy_port_fails_before_starting_any_peer(settings):
    config, path, directory, port = settings
    cluster = LocalCluster(config, path, directory)
    with socket.socket() as busy:
        busy.bind(("127.0.0.1", port))
        busy.listen()
        with pytest.raises(ValueError, match="unavailable"):
            cluster.preflight("127.0.0.1", port)
        assert not cluster.processes
        assert not directory.exists()


def test_remote_configuration_does_not_launch_fake_local_boards(settings):
    config, path, directory, port = settings
    config["members"]["a"] = "http://192.0.2.1:9301"
    with pytest.raises(ValueError, match="remote board"):
        LocalCluster(config, path, directory).preflight("127.0.0.1", port)


def test_web_workflows_start_and_restart_with_one_command(settings):
    config, path, directory, port = settings
    command = [sys.executable, "-m", "teststation", "start", "--config", str(path),
               "--data-dir", str(directory), "--port", str(port), "--check", "--no-browser"]
    for _ in range(2):
        result = subprocess.run(command, cwd=ROOT, input="", text=True,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=65)
        assert result.returncode == 0, result.stdout
        assert "PASS: web app" in result.stdout
        assert_ports_closed(config, port)
    state = json.loads((directory / "session.json").read_text())
    assert state["running"] is False
    assert len(list(directory.glob("nodes/*/journal.sqlite3"))) == 3


def test_managed_stop_closes_children_and_restores_failed_peer(settings):
    config, path, directory, port = settings
    log = directory.parent / "console.log"
    with log.open("w", encoding="utf-8") as output:
        process = subprocess.Popen([sys.executable, "-m", "teststation", "start", "--config", str(path),
            "--data-dir", str(directory), "--port", str(port), "--no-browser"], cwd=ROOT,
            stdin=subprocess.PIPE, stdout=output, stderr=subprocess.STDOUT)
        try:
            wait_for(lambda: request(f"http://127.0.0.1:{port}/api/communication/connection")["managed"])
            connection = request(f"http://127.0.0.1:{port}/api/communication/connection")
            assert connection["coordinator"] == f"http://127.0.0.1:{port}/_mesh"
            assert request(connection["coordinator"] + "/health", timeout=6)["status"] == "ready"
            state = json.loads((directory / "session.json").read_text())
            peer, pid = next(iter(state["peers"].items()))
            # The supervisor must restart a failed peer with its existing database.
            if sys.platform == "win32":
                import ctypes
                kernel = ctypes.windll.kernel32
                kernel.OpenProcess.restype = ctypes.c_void_p
                handle = kernel.OpenProcess(1, False, pid)
                assert handle
                try:
                    assert kernel.TerminateProcess(ctypes.c_void_p(handle), 9)
                finally:
                    kernel.CloseHandle(ctypes.c_void_p(handle))
            else:
                import os
                import signal
                os.kill(pid, signal.SIGKILL)
            wait_for(lambda: json.loads((directory / "session.json").read_text())["peers"][peer] != pid)
            wait_for(lambda: request(f"http://127.0.0.1:{port}/_mesh/cluster", timeout=5)
                     if peer in request(f"http://127.0.0.1:{port}/_mesh/cluster", timeout=5)["reachable"] else None)
            process.communicate(b"stop\n", timeout=15)
            assert process.returncode == 0, log.read_text(encoding="utf-8")
            assert_ports_closed(config, port)
        finally:
            if process.poll() is None:
                process.communicate(b"stop\n", timeout=20)


def test_unknown_config_cleans_up_and_reports_actionable_error(tmp_path):
    result = subprocess.run([sys.executable, "-m", "teststation", "start", "--config", str(tmp_path / "missing.json")],
                            cwd=ROOT, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=10)
    assert result.returncode == 1
    assert "Could not start" in result.stdout


def test_checkout_entry_point_runs_outside_repo_and_forwards_stop(settings, tmp_path):
    config, path, directory, port = settings
    log = tmp_path / "bootstrap.log"
    with log.open("w", encoding="utf-8") as output:
        process = subprocess.Popen([sys.executable, str(ROOT / "start.py"), "--local", "--config", str(path),
            "--data-dir", str(directory), "--port", str(port), "--no-browser"], cwd=tmp_path,
            stdin=subprocess.PIPE, stdout=output, stderr=subprocess.STDOUT)
        try:
            wait_for(lambda: request(f"http://127.0.0.1:{port}/api/communication/connection")["managed"])
            process.communicate(b"stop\n", timeout=20)
            assert process.returncode == 0, log.read_text(encoding="utf-8")
            assert_ports_closed(config, port)
            assert json.loads((directory / "session.json").read_text())["running"] is False
            assert "READY:" in log.read_text(encoding="utf-8")
        finally:
            if process.poll() is None:
                process.communicate(b"stop\n", timeout=20)


def test_connection_settings_preserve_manual_mode():
    from teststation.server import create_app
    client = create_app().test_client()
    assert client.get("/api/communication/connection").get_json() == {"managed": False, "coordinator": None}


def test_checkout_demo_stop_does_not_leave_peer_processes(tmp_path):
    log = tmp_path / "demo.log"
    with log.open("w", encoding="utf-8") as output:
        process = subprocess.Popen([sys.executable, str(ROOT / "start.py"), "--local", "--demo",
            "--pace", "0", "--data-dir", str(tmp_path / "demo")], cwd=ROOT,
            stdin=subprocess.PIPE, stdout=output, stderr=subprocess.STDOUT)
        try:
            wait_for(lambda: "FOUR INDEPENDENT PEERS" in log.read_text(encoding="utf-8"), timeout=25)
            process.communicate(b"stop\n", timeout=20)
            assert process.returncode == 130, log.read_text(encoding="utf-8")
            config = json.loads(next((tmp_path / "demo").glob("*/mesh.json")).read_text())
            for url in config["members"].values():
                with socket.socket() as sock:
                    sock.settimeout(0.2)
                    assert sock.connect_ex(("127.0.0.1", int(url.rsplit(":", 1)[1]))) != 0
        finally:
            if process.poll() is None:
                process.communicate(b"stop\n", timeout=20)
