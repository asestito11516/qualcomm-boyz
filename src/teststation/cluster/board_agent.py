"""Standalone, standard-library-only installer sent to a board over SSH.

Nothing is installed at import time. Only this launcher's deployment directory,
SSH key entry and named user service are managed; project checkouts are untouched.
"""
import base64
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import socket
import subprocess
import sys
import uuid
import zipfile

RESULT = "TESTSTATION_RESULT:"
DEPLOYMENT = re.compile(r"[a-f0-9]{32}\Z")
NODE = re.compile(r"[A-Za-z0-9_-]{1,64}\Z")
MACHINE_ID = Path("/etc/machine-id")
BOOT_ID = Path("/proc/sys/kernel/random/boot_id")


def unit_quote(value):
    return '"' + str(value).replace("%", "%%").replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n") + '"'


def unit_text(base, release, node_id, deployment):
    working_directory = str(release).replace("%", "%%")
    if any(c in working_directory for c in "\r\n\0"):
        raise ValueError("invalid service working directory")
    command = [base / "venv/bin/python", "-m", "teststation", "peer", "--node-id", node_id,
               "--config", base / "mesh.json", "--data-dir", base / "data", "--host", "0.0.0.0"]
    return (f"# Managed by teststation; deployment={deployment}\n[Unit]\n"
            "Description=Distributed test station peer\nStartLimitIntervalSec=0\n\n[Service]\nType=simple\n"
            f"WorkingDirectory={working_directory}\n"
            f"Environment={unit_quote('PYTHONPATH=' + str(release / 'src'))}\n"
            f"ExecStart={' '.join(unit_quote(part) for part in command)}\n"
            "Restart=on-failure\nRestartSec=2\nKillSignal=SIGINT\nTimeoutStopSec=15\n\n"
            "[Install]\nWantedBy=default.target\n")


class BoardAgent:
    def __init__(self, home=None, runner=None):
        self.home = Path(home) if home is not None else Path.home()
        self.root = self.home / ".local/share/teststation"
        self.active = self.root / "active.json"
        self.runner = runner or subprocess.run
        self.env = os.environ.copy()
        uid = os.getuid() if hasattr(os, "getuid") else 0
        self.env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{uid}")
        self.env.setdefault("DBUS_SESSION_BUS_ADDRESS", f"unix:path=/run/user/{uid}/bus")

    def run(self, args, check=True, capture=False):
        return self.runner([str(a) for a in args], env=self.env, check=check, text=True,
                           stdout=subprocess.PIPE if capture else sys.stderr, stderr=sys.stderr)

    def control(self, *args, check=True, capture=False):
        return self.run(["systemctl", "--user", *args], check=check, capture=capture)

    def enrollment(self):
        return json.loads(self.active.read_text()) if self.active.is_file() else None

    def board_identity(self):
        # Factory/cloned images may ship identical /etc/machine-id values.
        # Keep an application-owned ID instead; never rewrite the OS identity.
        identity_path = self.root / "board-id"
        self.root.mkdir(parents=True, exist_ok=True)
        try:
            descriptor = os.open(identity_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            pass
        else:
            with os.fdopen(descriptor, "w") as stream:
                stream.write(uuid.uuid4().hex + "\n")
        identity = identity_path.read_text().strip()
        if not DEPLOYMENT.fullmatch(identity):
            raise ValueError("invalid saved teststation board identity; existing files were left intact")
        legacy = MACHINE_ID.read_text().strip() if MACHINE_ID.exists() else socket.gethostname()
        boot = BOOT_ID.read_text().strip() if BOOT_ID.exists() else None
        return {"machine_id": hashlib.sha256(("teststation-board-v2:" + identity).encode()).hexdigest(),
                "identity_version": 2,
                "legacy_machine_id": hashlib.sha256(legacy.encode()).hexdigest(),
                "boot_id": hashlib.sha256(boot.encode()).hexdigest() if boot else None}

    def probe(self, payload):
        if sys.version_info < (3, 10):
            raise ValueError("Python 3.10+ is required on this board")
        if not shutil.which("systemctl") or not shutil.which("loginctl"):
            raise ValueError("This launcher requires Debian/Linux with systemd on the boards")
        public_key = payload.get("public_key")
        if public_key:
            if not re.fullmatch(r"ssh-ed25519 [A-Za-z0-9+/=]+(?: [^\r\n]+)?", public_key):
                raise ValueError("invalid launcher SSH public key")
            directory = self.home / ".ssh"
            directory.mkdir(mode=0o700, exist_ok=True)
            directory.chmod(0o700)
            keys = directory / "authorized_keys"
            existing = keys.read_text() if keys.exists() else ""
            identity = public_key.split()[:2]
            if not any(line.split()[:2] == identity for line in existing.splitlines()):
                with keys.open("a") as stream:
                    stream.write(("\n" if existing and not existing.endswith("\n") else "") + public_key + "\n")
            keys.chmod(0o600)
        import getpass
        user = getpass.getuser()
        linger = self.run(["loginctl", "show-user", user, "-p", "Linger", "--value"], check=False, capture=True)
        if linger.stdout.strip() != "yes":
            self.run(["loginctl", "enable-linger", user], check=False, capture=True)
            linger = self.run(["loginctl", "show-user", user, "-p", "Linger", "--value"], check=False, capture=True)
        connection = os.environ.get("SSH_CONNECTION", "").split()
        if len(connection) != 4:
            raise ValueError("SSH did not report the board's reachable address")
        return {"user": user, "address": connection[2], **self.board_identity(),
                "linger": linger.stdout.strip() == "yes", "enrollment": self.enrollment()}

    def paths(self, payload):
        deployment, node_id = payload["deployment"], payload["node_id"]
        if not DEPLOYMENT.fullmatch(deployment) or not NODE.fullmatch(node_id):
            raise ValueError("invalid deployment or node identity")
        old = self.enrollment()
        if old and (old["deployment"] != deployment or old["node_id"] != node_id):
            raise ValueError("board already belongs to another deployment; existing service and data were left intact")
        base = self.root / deployment
        name = f"teststation-{deployment}.service"
        return base, name

    def install(self, payload):
        base, name = self.paths(payload)
        digest = payload["digest"]
        if not re.fullmatch(r"[a-f0-9]{64}", digest):
            raise ValueError("invalid package digest")
        archive = base64.b64decode(payload["archive"], validate=True)
        if hashlib.sha256(archive).hexdigest() != digest:
            raise ValueError("package checksum mismatch")
        config = payload["config"]
        if payload["node_id"] not in config["members"]:
            raise ValueError("node missing from generated membership")
        old = self.enrollment()
        if old and set(old["members"]) != set(config["members"]):
            raise ValueError("voting membership changed; refusing to reset an existing cluster")
        release = base / "releases" / digest
        if not (release / ".complete").exists():
            with zipfile.ZipFile(io.BytesIO(archive)) as package:
                for entry in package.infolist():
                    path = PurePosixPath(entry.filename)
                    if path.is_absolute() or ".." in path.parts or "\\" in entry.filename:
                        raise ValueError("unsafe source archive path")
                    if ((entry.external_attr >> 16) & 0o170000) == 0o120000:
                        raise ValueError("source archive cannot contain symbolic links")
                release.mkdir(parents=True, exist_ok=True)
                for entry in package.infolist():
                    target = release.joinpath(*PurePosixPath(entry.filename).parts)
                    if entry.is_dir():
                        target.mkdir(parents=True, exist_ok=True)
                    else:
                        target.parent.mkdir(parents=True, exist_ok=True)
                        target.write_bytes(package.read(entry))
            (release / ".complete").write_text(digest)
        python = base / "venv/bin/python"
        if not python.exists():
            created = self.run([sys.executable, "-m", "venv", base / "venv"], check=False)
            if created.returncode:
                return {"needs_venv": True}
        dependencies = hashlib.sha256((release / "pyproject.toml").read_bytes()).hexdigest()
        marker = base / "dependencies.ready"
        if not marker.exists() or marker.read_text() != dependencies:
            self.run([python, "-m", "pip", "install", str(release)])
            marker.write_text(dependencies)
        unit = self.home / ".config/systemd/user" / name
        text = unit_text(base, release, payload["node_id"], payload["deployment"])
        if unit.exists() and not unit.read_text().startswith(f"# Managed by teststation; deployment={payload['deployment']}\n"):
            raise ValueError("refusing to overwrite an unrelated systemd service")
        encoded = json.dumps(config, sort_keys=True, indent=2) + "\n"
        config_path = base / "mesh.json"
        changed = not config_path.exists() or config_path.read_text() != encoded or not unit.exists() or unit.read_text() != text
        unit.parent.mkdir(parents=True, exist_ok=True)
        unit.write_text(text)
        self.run(["systemd-analyze", "--user", "verify", unit])
        temp = config_path.with_suffix(".tmp")
        temp.write_text(encoded)
        temp.replace(config_path)
        self.active.parent.mkdir(parents=True, exist_ok=True)
        active_temp = self.active.with_suffix(".tmp")
        active_temp.write_text(json.dumps({"deployment": payload["deployment"], "node_id": payload["node_id"],
                                           "members": config["members"], "digest": digest}))
        active_temp.replace(self.active)
        self.control("daemon-reload")
        self.control("enable", name)
        active = self.control("is-active", name, check=False, capture=True).returncode == 0
        if changed or not active:
            self.control("restart", name)
        return {"service": name, "changed": changed, "active": True}

    def execute(self, payload):
        action = payload["action"]
        if action == "probe":
            return self.probe(payload)
        if action == "install":
            return self.install(payload)
        _, name = self.paths(payload)
        if action == "status":
            result = self.control("is-active", name, check=False, capture=True)
            return {"active": result.returncode == 0, "state": result.stdout.strip()}
        if action == "logs":
            result = self.run(["journalctl", "--user", "-u", name, "-n", "20", "--no-pager"], check=False, capture=True)
            return {"text": result.stdout[-8000:]}
        if action in ("start", "stop"):
            self.control(action, name)
            return {"active": action == "start"}
        if action == "crash":
            self.control("kill", "--signal=SIGKILL", name, check=False)
            self.control("stop", name)
            return {"active": False}
        if action == "failover":
            # Recovery is armed in systemd BEFORE stopping the peer. It survives
            # an SSH disconnect or the laptop/web process exiting mid-demo.
            recovery = "teststation-recover-" + uuid.uuid4().hex
            self.run(["systemd-run", "--user", "--quiet", "--collect", "--unit", recovery,
                      "--on-active=25s", shutil.which("systemctl") or "/usr/bin/systemctl", "--user", "start", name])
            self.control("kill", "--signal=SIGKILL", name, check=False)
            self.control("stop", name)
            return {"active": False, "automatic_recovery_seconds": 25}
        if action == "check-network":
            import urllib.request
            checks = []
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            for peer, url in payload["members"].items():
                try:
                    with opener.open(url + "/health", timeout=2) as response:
                        health = json.load(response)
                    checks.append({"node_id": peer, "ok": health.get("node_id") == peer})
                except (OSError, ValueError) as exc:
                    checks.append({"node_id": peer, "ok": False, "error": str(exc)})
            return {"checks": checks}
        raise ValueError("unknown board management action")


if __name__ == "__main__":
    try:
        print(RESULT + json.dumps({"ok": True, "result": BoardAgent().execute(json.load(sys.stdin))}), flush=True)
    except Exception as exc:
        print(RESULT + json.dumps({"ok": False, "error": str(exc)}), flush=True)
        raise SystemExit(1)
