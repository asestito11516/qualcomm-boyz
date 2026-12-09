"""Exercise the actual board installer with a simulated SSH/systemd transport.

The services run real peer processes with separate homes/databases. These tests
do not claim to exercise an actual SSH server, systemd, sudo or physical boards.
"""
import base64
import copy
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path, PurePosixPath
import socket
import subprocess
import sys
import tempfile
import time
import zipfile

import pytest

from teststation.cluster import board_agent, boards
from teststation.cluster.board_agent import BoardAgent, unit_text
from teststation.cluster.contract import envelope
from teststation.cluster.mesh import Mesh, mesh_request
from teststation.cluster.protocol import batch
from teststation.server import create_app


class VirtualBoard:
    def __init__(self, home, name):
        self.name = name
        self.agent = BoardAgent(home, runner=self.run)
        self.process, self.stream = None, None
        self.starts, self.installs = 0, 0
        self.address = "127.0.0.1"

    def stop(self):
        if self.process is not None:
            if self.process.poll() is None:
                self.process.kill()
            self.process.wait(timeout=8)
        if self.stream:
            self.stream.close()

    def start(self):
        self.stop()
        active = self.agent.enrollment()
        base = self.agent.root / active["deployment"]
        release = base / "releases" / active["digest"]
        self.stream = (self.agent.home / "peer.log").open("a")
        env = os.environ.copy()
        env["PYTHONPATH"] = str(release / "src")
        self.process = subprocess.Popen([sys.executable, "-m", "teststation", "peer", "--node-id", active["node_id"],
            "--config", str(base / "mesh.json"), "--data-dir", str(base / "data"), "--host", "0.0.0.0"],
            cwd=release, env=env, stdin=subprocess.DEVNULL, stdout=self.stream, stderr=subprocess.STDOUT,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
        self.starts += 1

    def run(self, args, **kwargs):
        rc, out = 0, ""
        if args[1:3] == ["-m", "venv"]:
            python = Path(args[-1]) / "bin/python"
            python.parent.mkdir(parents=True, exist_ok=True)
            python.touch()
        elif args[1:4] == ["-m", "pip", "install"]:
            self.installs += 1
        elif args[:2] == ["systemctl", "--user"]:
            action = args[2]
            if action == "is-active":
                active = self.process is not None and self.process.poll() is None
                rc, out = (0, "active") if active else (3, "inactive")
            elif action in ("restart", "start"):
                if action == "restart" or self.process is None or self.process.poll() is not None:
                    self.start()
            elif action in ("stop", "kill"):
                self.stop()
        return subprocess.CompletedProcess(args, rc, stdout=out)


class VirtualSSH:
    def __init__(self, nodes):
        self.nodes, self.calls = nodes, []
        self.unreachable = set()

    def call(self, target, payload):
        self.calls.append((target, payload["action"]))
        if target in self.unreachable:
            raise OSError("SSH connection unavailable")
        node = self.nodes[target]
        if payload["action"] == "probe":
            return {"address": node.address, "machine_id": node.name, "linger": True,
                    "user": "arduino", "enrollment": node.agent.enrollment()}
        return node.agent.execute(payload)

    def privileged(self, target, command):
        raise AssertionError("virtual test does not authorize system package changes")


@pytest.fixture
def fleet(tmp_path):
    names = ["arduino@board1.local", "arduino@board2.local", "arduino@board3.local"]
    # Model Linux homes in a short workspace path; Windows' legacy path limit
    # cannot represent the long sandbox pytest directory plus release hashes.
    scratch = (boards.ROOT / "data/board-test").resolve()
    scratch.mkdir(parents=True, exist_ok=True)
    temporary = Path(tempfile.mkdtemp(prefix="b-", dir=scratch))
    assert temporary.resolve().is_relative_to(scratch)
    nodes = {name: VirtualBoard(temporary / f"b{i}", f"hardware-{i}") for i, name in enumerate(names)}
    reservations = [socket.socket() for _ in names]
    for sock in reservations:
        sock.bind(("127.0.0.1", 0))
    saved = {"boards": [{"ssh": name, "port": sock.getsockname()[1]} for name, sock in zip(names, reservations)]}
    path = tmp_path / "laptop/boards.json"
    boards.save_json(path, saved)
    key = path.parent / "id_ed25519"
    key.touch()
    key.with_suffix(".pub").write_text("ssh-ed25519 AAAA test-only\n")
    ssh = VirtualSSH(nodes)
    for sock in reservations:
        sock.close()
    controller = boards.Fleet(path, ssh=ssh, key=key)
    yield controller, nodes, ssh
    for node in nodes.values():
        node.stop()


def test_laptop_configures_starts_and_reuses_all_boards_without_board_commands(fleet):
    controller, nodes, ssh = fleet
    config = controller.prepare()
    state = controller.wait_ready(timeout=25)
    assert len(state["reachable"]) == 3
    assert all(node.process.poll() is None for node in nodes.values())
    client = create_app(mesh_members=config["members"]).test_client()
    assert client.get("/api/health").get_json()["healthy"]
    assert client.post("/api/communication/batches", json={"scenario": "success"}).status_code == 202
    accepted = client.post("/api/cluster/submit", json={"action": "simulate_dut", "run_id": "board-start"})
    assert accepted.status_code == 202, accepted.get_json()
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        if any(r["run_id"] == "board-start" and r["state"] == "done"
               for r in mesh_request(config["members"], "/results?role=reasoner_reporter")):
            break
        time.sleep(0.1)
    else:
        pytest.fail("pipeline did not complete through remotely installed services")
    controller.prepare()
    assert all(node.starts == 1 and node.installs == 1 for node in nodes.values())
    for node in nodes.values():
        unit = next((node.agent.home / ".config/systemd/user").glob("teststation-*.service")).read_text()
        assert "Restart=on-failure" in unit and "WantedBy=default.target" in unit
        assert "--node-id" in unit


def test_second_laptop_recognizes_existing_board_identity_and_preserves_data(fleet, tmp_path):
    controller, nodes, ssh = fleet
    config = controller.prepare()
    controller.wait_ready(timeout=25)
    message = envelope("saved-on-boards", "executor", {})
    mesh_request(config["members"], "/messages", message)
    second = boards.Fleet(tmp_path / "other-laptop/boards.json", list(nodes), ssh=ssh, key=controller.key)
    second.prepare()
    assert second.saved["deployment"] == controller.saved["deployment"]
    assert second.config == controller.config
    assert mesh_request(second.config["members"], "/messages", message)["duplicate"]
    assert all(node.starts == 1 for node in nodes.values())


def test_detects_duplicate_hardware_and_does_not_install(fleet):
    controller, nodes, ssh = fleet
    values = list(nodes.values())
    values[1].name = values[0].name
    with pytest.raises(ValueError, match="same physical board"):
        controller.prepare()
    assert not any(action == "install" for _, action in ssh.calls)


def test_identical_os_image_ids_do_not_make_separate_boards_duplicates(tmp_path, monkeypatch):
    machine = tmp_path / "cloned-machine-id"
    machine.write_text("same-factory-image-id\n")
    boot = tmp_path / "boot-id"
    monkeypatch.setattr(board_agent, "MACHINE_ID", machine)
    monkeypatch.setattr(board_agent, "BOOT_ID", boot)
    boot.write_text("boot-of-first-board")
    first = BoardAgent(tmp_path / "board1").board_identity()
    boot.write_text("boot-of-second-board")
    second = BoardAgent(tmp_path / "board2").board_identity()
    assert first["legacy_machine_id"] == second["legacy_machine_id"]
    assert first["machine_id"] != second["machine_id"] and first["boot_id"] != second["boot_id"]
    boot.write_text("first-board-after-reboot")
    again = BoardAgent(tmp_path / "board1").board_identity()
    assert again["machine_id"] == first["machine_id"] and again["boot_id"] != first["boot_id"]
    assert machine.read_text() == "same-factory-image-id\n"


def test_two_accounts_or_aliases_on_same_boot_are_still_rejected(fleet):
    controller, _, ssh = fleet
    original = ssh.call
    def probe(target, payload):
        result = original(target, payload)
        if payload["action"] == "probe":
            result["boot_id"] = "the-same-running-kernel"
        return result
    ssh.call = probe
    with pytest.raises(ValueError, match="same physical board"):
        controller.prepare()
    assert not any(action == "install" for _, action in ssh.calls)


def test_legacy_saved_identity_migrates_without_resetting_deployment(fleet):
    controller, _, ssh = fleet
    controller.prepare()
    deployment = controller.saved["deployment"]
    original = ssh.call
    def probe(target, payload):
        result = original(target, payload)
        if payload["action"] == "probe":
            result.update(legacy_machine_id=result["machine_id"], identity_version=2,
                          machine_id="new-identity-" + result["machine_id"])
        return result
    ssh.call = probe
    controller.prepare()
    assert controller.saved["deployment"] == deployment
    assert all(b["identity_version"] == 2 for b in controller.saved["boards"])


def test_saved_fleet_starts_with_one_board_offline_and_retains_its_vote(fleet):
    controller, nodes, ssh = fleet
    controller.prepare()
    controller.wait_ready(timeout=25)
    target = next(iter(nodes))
    nodes[target].stop()
    ssh.unreachable.add(target)
    config = controller.prepare()
    state = controller.wait_ready(timeout=25)
    assert len(config["members"]) == 3 and len(state["reachable"]) == 2
    assert controller.offline == {controller.saved["boards"][0]["node_id"]}
    client = create_app(mesh_members=config["members"]).test_client()
    assert client.get("/api/health").get_json()["healthy"]


def test_agent_probe_preserves_existing_ssh_keys_and_reports_ssh_address(tmp_path, monkeypatch):
    monkeypatch.setenv("SSH_CONNECTION", "192.168.1.10 44000 192.168.1.21 22")
    monkeypatch.setattr(board_agent.shutil, "which", lambda _: "/usr/bin/systemctl")
    agent = BoardAgent(tmp_path, runner=lambda args, **kw: subprocess.CompletedProcess(args, 0, stdout="yes\n"))
    keys = tmp_path / ".ssh/authorized_keys"
    keys.parent.mkdir()
    keys.write_text("ssh-ed25519 AAAA existing\n")
    first = agent.probe({"public_key": "ssh-ed25519 BBBB launcher"})
    agent.probe({"public_key": "ssh-ed25519 BBBB launcher"})
    assert keys.read_text() == "ssh-ed25519 AAAA existing\nssh-ed25519 BBBB launcher\n"
    assert first["address"] == "192.168.1.21" and first["linger"]
    with pytest.raises(ValueError, match="public key"):
        agent.probe({"public_key": "ssh-ed25519 AAAA\nmalformed"})


def test_real_board_recording_restores_crashed_services(fleet):
    controller, nodes, _ = fleet
    controller.prepare()
    controller.wait_ready(timeout=25)
    boards.recording_demo(controller, pace=0)
    assert all(node.process is not None and node.process.poll() is None for node in nodes.values())
    assert (controller.path.parent / "last-demo.json").exists()


def test_board_dhcp_change_reuses_journal_without_wiping_committed_runs(fleet):
    controller, nodes, _ = fleet
    config = controller.prepare()
    controller.wait_ready(timeout=25)
    message = envelope("survive-dhcp", "executor", {})
    mesh_request(config["members"], "/messages", message)
    next(iter(nodes.values())).address = "127.0.0.2"
    new_config = controller.prepare()
    controller.wait_ready(timeout=25)
    assert mesh_request(new_config["members"], "/messages", message)["duplicate"]
    assert all(node.starts == 2 for node in nodes.values())


def test_changed_voting_membership_still_cannot_open_existing_journal(tmp_path):
    config = {"cluster_name": "stable", "stable_peer_identity": True,
              "members": {p: f"http://127.0.0.1:{9600+i}" for i, p in enumerate("abc")}}
    peer = Mesh("a", config, tmp_path)
    peer.close()
    updated = copy.deepcopy(config)
    updated["members"]["a"] = "http://127.0.0.2:9600"
    peer = Mesh("a", updated, tmp_path)
    peer.close()
    updated["members"]["d"] = "http://127.0.0.1:9605"
    with pytest.raises(ValueError, match="different peer or cluster"):
        Mesh("a", updated, tmp_path)


def test_source_bundle_excludes_private_data_git_and_frontend():
    digest, encoded = boards.source_package()
    raw = base64.b64decode(encoded)
    assert hashlib.sha256(raw).hexdigest() == digest
    with zipfile.ZipFile(io.BytesIO(raw)) as package:
        names = package.namelist()
        assert "src/teststation/cluster/mesh.py" in names and "pyproject.toml" in names
        assert not any(n.startswith(("data/", ".git/", ".venv/", "frontend/")) or "/web/" in n for n in names)
    assert boards.source_package() == (digest, encoded)


def test_agent_rejects_archive_traversal_and_does_not_touch_other_files(tmp_path):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as package:
        package.writestr("../../escape.txt", "unsafe")
    raw = stream.getvalue()
    agent = BoardAgent(tmp_path)
    with pytest.raises(ValueError, match="unsafe source archive"):
        agent.install({"deployment": "a" * 32, "node_id": "uno_1", "config": {"members": {"uno_1": "http://127.0.0.1:9300"}},
                       "digest": hashlib.sha256(raw).hexdigest(), "archive": base64.b64encode(raw).decode()})
    assert not list(tmp_path.rglob("escape.txt"))


def test_agent_does_not_replace_a_different_enrolled_cluster(tmp_path):
    agent = BoardAgent(tmp_path)
    boards.save_json(agent.active, {"deployment": "b" * 32, "node_id": "uno_1"})
    with pytest.raises(ValueError, match="another deployment"):
        agent.paths({"deployment": "a" * 32, "node_id": "uno_1"})


def test_ssh_payload_is_data_and_target_cannot_inject_shell(tmp_path, monkeypatch):
    monkeypatch.setattr(boards.shutil, "which", lambda _: "ssh")
    seen = []
    def runner(args, **kwargs):
        seen.append((args, kwargs))
        return subprocess.CompletedProcess(args, 0, stdout=board_agent.RESULT + '{"ok":true,"result":{"active":true}}')
    ssh = boards.SSH(tmp_path / "key with spaces", runner)
    assert ssh.call("arduino@board.local", {"action": "status", "text": "$(do-not-execute)"})["active"]
    assert "$(do-not-execute)" not in " ".join(seen[0][0])
    assert json.loads(seen[0][1]["input"])["text"] == "$(do-not-execute)"
    assert "-4" in seen[0][0]  # Generated peer URLs use the discovered IPv4 LAN address.
    assert len(ssh.command) < 30000
    with pytest.raises(ValueError):
        ssh.call("-oProxyCommand=bad", {})


def test_default_checkout_command_targets_physical_boards(monkeypatch):
    path = boards.ROOT / "start.py"
    spec = importlib.util.spec_from_file_location("checkout_start", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "prepare_python", lambda: Path(sys.executable))
    monkeypatch.setattr(module, "prepare_web", lambda: None)
    seen = []
    class Process:
        stdin = stdout = None
        def __init__(self, args, **kwargs):
            seen.append((args, kwargs))
        def wait(self, **kwargs):
            return 0
        def poll(self):
            return 0
    monkeypatch.setattr(module.subprocess, "Popen", Process)
    assert module.main([]) == 0
    assert "teststation.cluster.boards" in seen[0][0]
    assert "stdin" not in seen[0][1]  # SSH authentication uses the existing laptop terminal.


def test_shared_inventory_never_places_private_key_in_config_directory(tmp_path, monkeypatch):
    shared = tmp_path / "shared-config/boards.json"
    boards.save_json(shared, {"boards": [{"ssh": f"board{i}.local"} for i in range(3)]})
    seen = []
    monkeypatch.setattr(boards, "ensure_key", lambda path: seen.append(path) or Path("unused-key"))
    monkeypatch.setattr(boards, "SSH", lambda key: None)
    boards.Fleet(shared)
    assert seen[0].is_relative_to(boards.ROOT / "data/boards/keys")
    assert not (shared.parent / "id_ed25519").exists()


def test_unit_quotes_paths_and_keeps_data_outside_release():
    unit = unit_text(PurePosixPath('/home/a name/100%/station'), PurePosixPath('/home/a name/release'), "uno_1", "a" * 32)
    assert '"/home/a name/100%%/station/venv/bin/python"' in unit
    # systemd accepts quotes for ExecStart/Environment, but treats them as
    # literal path characters for WorkingDirectory and refuses the service.
    assert "WorkingDirectory=/home/a name/release\n" in unit
    assert "--data-dir" in unit and "KillSignal=SIGINT" in unit
