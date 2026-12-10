"""Start, configure and manage the physical boards from one laptop terminal."""
import argparse
import base64
import hashlib
import io
import ipaddress
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import time
import uuid
import zipfile
from urllib.parse import urlsplit

from . import board_agent
from .contract import ROLES, envelope
from .mesh import mesh_request
from .protocol import batch

ROOT = Path(__file__).resolve().parents[3]
TARGET = re.compile(r"(?:[A-Za-z0-9_][A-Za-z0-9_.-]*@)?[A-Za-z0-9][A-Za-z0-9_.-]*\Z")


def save_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def inventory(path, targets=None, prompt=input):
    path = Path(path)
    saved = json.loads(path.read_text(encoding="utf-8")) if path.exists() else None
    if targets:
        if saved and targets != [p["ssh"] for p in saved["boards"]]:
            raise ValueError("This inventory already describes a cluster. Use a different --boards-file for another cluster.")
        saved = saved or {"boards": [{"ssh": target} for target in targets]}
    if saved is None:
        print("First-time board setup. Enter each board's SSH address, separated by spaces.\n"
              "Example: arduino@board1.local arduino@board2.local arduino@board3.local arduino@board4.local\n"
              "SSH/board passwords may be requested here; they are not saved.", flush=True)
        saved = {"boards": [{"ssh": target} for target in prompt("Board SSH addresses: ").split()]}
    boards = saved.get("boards")
    if not isinstance(boards, list) or len(boards) < 3:
        raise ValueError("Enter at least three board SSH addresses for a majority-based cluster")
    targets = [board.get("ssh", "") for board in boards]
    if len(set(targets)) != len(targets) or any(not isinstance(t, str) or not TARGET.fullmatch(t) for t in targets):
        raise ValueError("Use unique SSH aliases, hostnames or user@hostname/IPv4 addresses, without shell syntax")
    save_json(path, saved)
    return saved


def source_package(root=ROOT):
    root = Path(root)
    paths = [root / "pyproject.toml"]
    paths.extend(p for p in (root / "src/teststation").rglob("*")
                 if p.is_file() and p.suffix in (".py", ".json") and "web" not in p.relative_to(root / "src/teststation").parts
                 and "__pycache__" not in p.parts)
    paths.extend((root / "config/stations").glob("*.json"))
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_DEFLATED) as package:
        for path in sorted(paths):
            name = path.relative_to(root).as_posix()
            entry = zipfile.ZipInfo(name, date_time=(2020, 1, 1, 0, 0, 0))
            entry.compress_type = zipfile.ZIP_DEFLATED
            package.writestr(entry, path.read_bytes())
    raw = stream.getvalue()
    return hashlib.sha256(raw).hexdigest(), base64.b64encode(raw).decode("ascii")


class SSH:
    def __init__(self, key, runner=subprocess.run):
        self.key, self.runner = Path(key), runner
        self.executable = shutil.which("ssh")
        if not self.executable:
            raise ValueError("Install the OpenSSH client on this laptop, then rerun this command")
        encoded = base64.b64encode(Path(board_agent.__file__).read_bytes()).decode("ascii")
        self.command = "python3 -c " + shlex.quote("import base64;exec(compile(base64.b64decode('" + encoded + "'), '<board-agent>', 'exec'))")

    def arguments(self, target, interactive=False):
        if not TARGET.fullmatch(target):
            raise ValueError("invalid SSH address")
        return [self.executable, "-4", "-o", "StrictHostKeyChecking=accept-new", "-o", "ConnectTimeout=10",
                "-o", "ServerAliveInterval=15", "-i", str(self.key), *( ["-tt"] if interactive else ["-T"]), target]

    def call(self, target, payload):
        arguments = self.arguments(target)
        timeout = 900 if payload.get("action") == "install" else 120 if payload.get("action") == "probe" else 30
        result = self.runner([*arguments, self.command], input=json.dumps(payload),
                             text=True, encoding="utf-8", stdout=subprocess.PIPE, timeout=timeout)
        responses = [line[len(board_agent.RESULT):] for line in result.stdout.splitlines()
                     if line.startswith(board_agent.RESULT)]
        if not responses:
            raise RuntimeError(f"{target}: SSH did not run the board installer (exit {result.returncode}). "
                               "Check its address, SSH access and Python 3 installation; retry from this laptop.")
        response = json.loads(responses[-1])
        if result.returncode or not response["ok"]:
            raise RuntimeError(f"{target}: {response.get('error', 'remote operation failed')}")
        return response["result"]

    def privileged(self, target, command):
        # An SSH TTY lets sudo ask in this same laptop terminal, once during setup.
        result = self.runner([*self.arguments(target, interactive=True), command], timeout=900)
        if result.returncode:
            raise RuntimeError(f"{target}: initial system setup was not completed; rerun from this laptop")


def ensure_key(directory, runner=subprocess.run):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    key = directory / "id_ed25519"
    if not key.exists():
        executable = shutil.which("ssh-keygen")
        if not executable:
            raise ValueError("Install the OpenSSH client (including ssh-keygen), then rerun")
        runner([executable, "-q", "-t", "ed25519", "-N", "", "-C", "teststation-board-launcher", "-f", str(key)], check=True)
        if os.name != "nt":
            key.chmod(0o600)
    if not key.with_suffix(".pub").exists():
        raise ValueError(f"Missing public key for {key}; restore the .pub file before continuing")
    return key


class Fleet:
    def __init__(self, path, targets=None, ssh=None, key=None):
        self.path = Path(path).resolve()
        self.saved = inventory(self.path, targets)
        # Inventories can be shared in config/; private keys must always stay
        # in the ignored local data directory, never beside a shared inventory.
        key_directory = ROOT / "data/boards/keys" / hashlib.sha256(str(self.path).encode()).hexdigest()[:12]
        self.key = Path(key) if key else ensure_key(key_directory)
        self.ssh = ssh or SSH(self.key)
        self.config = None
        self.offline = set()

    def prepare(self):
        probes = []
        self.offline.clear()
        public_key = self.key.with_suffix(".pub").read_text().strip()
        for board in self.saved["boards"]:
            print(f"Checking {board['ssh']}...", flush=True)
            try:
                probe = self.ssh.call(board["ssh"], {"action": "probe", "public_key": public_key})
            except (OSError, RuntimeError, subprocess.SubprocessError):
                if not self.saved.get("deployment") or not all(k in board for k in ("machine_id", "address", "node_id")):
                    raise
                self.offline.add(board["node_id"])
                print(f"SSH to {board['ssh']} is unavailable; retaining its identity and last address. Using the surviving majority.", flush=True)
                probes.append({"machine_id": board["machine_id"], "address": board["address"], "linger": True,
                               "identity_version": board.get("identity_version", 1),
                               "enrollment": {"deployment": self.saved["deployment"], "node_id": board["node_id"],
                                              "members": [b["node_id"] for b in self.saved["boards"]]}})
                continue
            if board.get("machine_id"):
                previous = board["machine_id"]
                compatible = previous == probe["machine_id"]
                if board.get("identity_version", 1) < 2:
                    compatible = compatible or previous == probe.get("legacy_machine_id")
                if not compatible:
                    raise ValueError(f"{board['ssh']} is a different board from the saved inventory; refusing to replace its identity")
            probes.append(probe)
        if len(self.saved["boards"]) - len(self.offline) < len(self.saved["boards"]) // 2 + 1:
            raise RuntimeError("Too few boards are reachable to form a majority. No voting members were removed.")
        seen_boards, seen_boots = {}, {}
        for board, probe in zip(self.saved["boards"], probes):
            identity, boot = probe["machine_id"], probe.get("boot_id")
            other = seen_boards.get(identity) or (seen_boots.get(boot) if boot else None)
            if other:
                raise ValueError(f"{other} and {board['ssh']} reach the same physical board or a copied launcher identity "
                                 f"(reported address {probe['address']}). Check these two addresses; no services were installed.")
            seen_boards[identity] = board["ssh"]
            if boot:
                seen_boots[boot] = board["ssh"]
        enrolled = [p["enrollment"] for p in probes if p["enrollment"]]
        deployment_ids = {p["deployment"] for p in enrolled}
        if self.saved.get("deployment"):
            deployment_ids.add(self.saved["deployment"])
        if len(deployment_ids) > 1:
            raise ValueError("These boards already belong to different clusters; existing data was left intact")
        deployment = next(iter(deployment_ids), uuid.uuid4().hex)
        nodes = []
        for index, (board, probe) in enumerate(zip(self.saved["boards"], probes)):
            node = board.get("node_id") or (probe["enrollment"]["node_id"] if probe["enrollment"] else f"uno_{index + 1}")
            if probe["enrollment"] and probe["enrollment"]["node_id"] != node:
                raise ValueError("A board's existing node identity does not match this inventory")
            if not board_agent.NODE.fullmatch(node):
                raise ValueError("invalid saved node ID")
            address = str(ipaddress.IPv4Address(probe["address"]))
            previous = (probe["enrollment"] or {}).get("members", {})
            previous_port = urlsplit(previous[node]).port if isinstance(previous, dict) and node in previous else 9300
            port = board.get("port", previous_port or 9300)
            if type(port) is not int or not 1 <= port <= 65535:
                raise ValueError("invalid board peer port")
            board.update(node_id=node, machine_id=probe["machine_id"], address=address, port=port,
                         identity_version=probe.get("identity_version", 1))
            nodes.append(node)
        if len(set(nodes)) != len(nodes):
            raise ValueError("Each board must have a different node ID")
        if any(set(p["members"]) != set(nodes) for p in enrolled):
            raise ValueError("The board set changed. Live voting membership changes are not supported; no stored state was reset.")
        self.saved["deployment"] = deployment
        save_json(self.path, self.saved)
        members = {b["node_id"]: f"http://{b['address']}:{b['port']}" for b in self.saved["boards"]}
        self.config = {"cluster_name": deployment, "stable_peer_identity": True, "members": members,
                       "roles": {r: sorted(nodes)[i % len(nodes)] for i, r in enumerate(ROLES)}}
        save_json(self.path.parent / "mesh.json", self.config)
        digest, archive = source_package()
        for board, probe in zip(self.saved["boards"], probes):
            if board["node_id"] in self.offline:
                continue
            if not probe["linger"]:
                print(f"Enabling board startup on {board['ssh']}; sudo may ask for its password here.", flush=True)
                self.ssh.privileged(board["ssh"], shlex.join(["sudo", "loginctl", "enable-linger", probe["user"]]))
            print(f"Preparing and starting {board['node_id']} on {board['ssh']}...", flush=True)
            payload = {"action": "install", "deployment": deployment, "node_id": board["node_id"],
                       "config": self.config, "digest": digest, "archive": archive}
            result = self.ssh.call(board["ssh"], payload)
            if result.get("needs_venv"):
                print(f"Installing Python venv support on {board['ssh']}; sudo may ask for its password here.", flush=True)
                self.ssh.privileged(board["ssh"], "sudo apt-get update && sudo apt-get install -y python3-venv")
                self.ssh.call(board["ssh"], payload)
        return self.config

    def control(self, node, action):
        board = next(b for b in self.saved["boards"] if b["node_id"] == node)
        return self.ssh.call(board["ssh"], {"action": action, "deployment": self.saved["deployment"], "node_id": node})

    def wait_ready(self, timeout=50):
        deadline, error = time.monotonic() + timeout, None
        majority_since = None
        while time.monotonic() < deadline:
            try:
                state = mesh_request(self.config["members"], "/cluster?summary=1", timeout=4)
                expected = {b["node_id"] for b in self.saved["boards"]} - self.offline
                if expected.issubset(state["reachable"]):
                    break
                # A lagging peer must not prevent a usable majority from serving
                # the UI. Give it a short chance to catch up, then start degraded.
                majority_since = majority_since or time.monotonic()
                if time.monotonic() - majority_since >= 2:
                    print(f"Starting with a confirmed majority ({len(state['reachable'])}/{len(self.config['members'])} peers); "
                          "remaining peers will rejoin automatically.", flush=True)
                    break
            except (OSError, ValueError) as exc:
                error = exc
            time.sleep(0.25)
        else:
            for board in self.saved["boards"]:
                if board["node_id"] in self.offline:
                    continue
                try:
                    logs = self.control(board["node_id"], "logs")
                    print(f"{board['ssh']} service diagnostics:\n{logs['text']}", file=sys.stderr, flush=True)
                except (OSError, RuntimeError, subprocess.SubprocessError):
                    pass
            raise RuntimeError(f"Boards did not form a cluster: {error}. Check that LAN clients can reach each other on TCP 9300.")
        for board in self.saved["boards"]:
            if board["node_id"] in self.offline or board["node_id"] not in state["reachable"]:
                continue
            try:
                response = self.ssh.call(board["ssh"], {"action": "check-network", "deployment": self.saved["deployment"],
                                          "node_id": board["node_id"], "members": self.config["members"]})
            except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
                print(f"Network diagnostic unavailable for {board['ssh']}: {exc}. The confirmed majority remains available.", flush=True)
                continue
            failed = [c for c in response["checks"] if not c["ok"] and c["node_id"] not in self.offline]
            if failed:
                print(f"Warning: {board['ssh']} could not reach {failed}; starting with the confirmed majority.", flush=True)
        return state


def recording_demo(fleet, pace=1):
    members, stopped = fleet.config["members"], set()
    started = time.monotonic()
    suffix = uuid.uuid4().hex[:8]
    def say(title, detail):
        print(f"\n[{time.monotonic() - started:04.1f}s] {title}\n{detail}\n", flush=True)
        time.sleep(pace)
    def call(path, message=None):
        return mesh_request({p: url for p, url in members.items() if p not in stopped}, path, message, timeout=8)
    def until(function):
        deadline = time.monotonic() + 35
        while time.monotonic() < deadline:
            try:
                value = function()
                if value:
                    return value
            except OSError:
                pass
            time.sleep(0.15)
        raise RuntimeError("Board demo timed out")
    def pause(node):
        stopped.add(node)
        fleet.control(node, "crash")
    def resume(node):
        fleet.control(node, "start")
        stopped.discard(node)
    def report(run_id):
        return next((r for r in call("/results?run_id=" + run_id)
                     if r["role"] == "reasoner_reporter" and r["state"] == "done"), None)
    try:
        state = call("/cluster")
        if any(j["state"] == "pending" and j["message"]["target"] == "executor"
               and j["message"]["payload"].get("action", "simulate_dut") not in ("simulate_dut", "set_simulated_voltage")
               for j in state["jobs"]):
            raise RuntimeError("Finish pending physical/approval-gated work before running a crash demo")
        say("REAL BOARDS CONNECTED", f"{len(members)} physical peers; elected coordinator: {state['leader']}")
        chosen = next(p for p in members if p != state["roles"]["triage"])
        call("/roles", {"role": "triage", "node_id": chosen})
        say("LIVE ROLE CHANGE", f"Triage reassigned to {chosen}")
        run_id, batch_id = "boards-pipeline-" + suffix, "boards-batch-" + suffix
        call("/messages", envelope(run_id, "executor", {"trace": []}))
        call("/batches", batch(batch_id, "*", [{"action": "simulate_dut"}]))
        leader = call("/cluster")["leader"]
        pause(leader)
        say("COORDINATOR PROCESS CRASHED", f"{leader} stopped remotely; no board terminal opened")
        state = until(lambda: (s if (s := call("/cluster"))["leader"] != leader else None))
        result = until(lambda: report(run_id))
        batch_result = until(lambda: (s if (s := call("/runs/" + batch_id))["finished"] else None))
        if result["payload"]["trace"] != list(ROLES) or batch_result["status"] != "passed":
            raise RuntimeError("A workflow did not finish successfully after coordinator loss")
        say("BOTH WORKFLOWS RECOVERED", f"New coordinator: {state['leader']}; all stages and {len(members)} batch stations finished")
        resume(leader)
        until(lambda: len(call("/cluster")["reachable"]) == len(members))
        state = call("/cluster")
        worker = next(p for p in members if p != state["leader"])
        call("/roles", {"role": "monitor", "node_id": worker})
        second = "boards-worker-" + suffix
        call("/messages", envelope(second, "executor", {"trace": []}))
        pause(worker)
        say("WORKER PROCESS CRASHED", f"Monitor owner {worker} stopped remotely")
        until(lambda: report(second))
        say("WORKER RECOVERY VERIFIED", f"Monitor now assigned to {call('/cluster')['roles']['monitor']}")
        save_json(fleet.path.parent / "last-demo.json", {"pipeline": result, "batch": batch_result})
        print("PASS: physical-board role changes and process failover verified. Restoring all peers.", flush=True)
    finally:
        for node in list(stopped):
            try:
                resume(node)
            except Exception as exc:
                print(f"Could not restore {node}: {exc}. Rerun python start.py from this laptop.", file=sys.stderr)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--boards", nargs="*", metavar="USER@HOST")
    parser.add_argument("--boards-file", default="data/boards/boards.json")
    parser.add_argument("--stop", action="store_true", help="stop this deployment's board services from the laptop")
    parser.add_argument("--status", action="store_true")
    parser.add_argument("--demo", action="store_true", help="record a failover demo on the actual boards")
    parser.add_argument("--pace", type=float, default=1)
    args, web_args = parser.parse_known_args(argv)
    if args.pace < 0 or args.pace > 10:
        parser.error("pace must be between 0 and 10")
    try:
        fleet = Fleet(args.boards_file, args.boards)
        if args.stop or args.status:
            if not fleet.saved.get("deployment"):
                raise ValueError("Complete initial board setup before requesting status or stop")
            failed = False
            for board in fleet.saved["boards"]:
                try:
                    result = fleet.control(board["node_id"], "stop" if args.stop else "status")
                    print(f"{board['ssh']}: {result}", flush=True)
                except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
                    failed = True
                    print(str(exc), file=sys.stderr, flush=True)
            return int(failed)
        fleet.prepare()
        state = fleet.wait_ready()
        print(f"READY: {len(state['reachable'])}/{len(fleet.saved['boards'])} real boards; coordinator: {state['leader']}.\n"
              "Board services run independently and start at boot. No board shells need to stay open.", flush=True)
        if args.demo:
            if fleet.offline:
                raise RuntimeError("Bring all enrolled boards online before deliberately crashing peers for a recording")
            recording_demo(fleet, args.pace)
            return 0
        from .launcher import main as launch_web
        labels = {b["node_id"]: b["ssh"].split("@")[-1].removesuffix(".local") for b in fleet.saved["boards"]}
        return launch_web(["--connect", "--config", str(fleet.path.parent / "mesh.json"), *web_args],
                          controller=fleet, member_labels=labels)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        print(f"Board setup failed: {exc}", file=sys.stderr, flush=True)
        return 1
    except KeyboardInterrupt:
        print("Stopped laptop setup. Already-installed board services remain independent.", flush=True)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
