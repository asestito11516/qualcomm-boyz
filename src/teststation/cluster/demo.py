"""Launch four isolated nodes and verify end-to-end delivery and restarts."""
import argparse
import json
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from .contract import ROLES, envelope
from .protocol import request


def wait_for(callback, timeout=15):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            result = callback()
            if result:
                return result
        except OSError:
            pass
        time.sleep(0.1)
    raise TimeoutError("node did not reach expected state")


def run_demo(host="127.0.0.1"):
    processes = {}
    scratch = Path("data")
    scratch.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="demo-", dir=scratch) as directory:
        # Reserve distinct ports together, then release them for child servers.
        sockets = [socket.socket() for _ in ROLES]
        try:
            unavailable = "127.0.0.2" if host == "127.0.0.1" else "127.0.0.1"
            for sock in sockets:
                sock.bind((host, 0))
            # Every role advertises an unavailable primary address. Forwarding
            # must fall back to the alternate address on the actual listener.
            config = {role: {"host": unavailable, "alternate_hosts": [host],
                             "bind": host, "port": sock.getsockname()[1]}
                      for role, sock in zip(ROLES, sockets)}
        finally:
            for sock in sockets:
                sock.close()
        config_path = Path(directory) / "cluster.json"
        config_path.write_text(json.dumps(config))
        urls = {role: f"http://{host}:{config[role]['port']}" for role in ROLES}

        def start(role):
            processes[role] = subprocess.Popen(
                [sys.executable, "-m", "teststation.cluster.node", "--role", role,
                 "--config", str(config_path), "--data-dir", directory,
                 # This demo queues runs while nodes are down on purpose, to
                 # test delivery; the pre-run health check would block them.
                 "--no-preflight"],
                stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
            def ready():
                child = processes[role]
                if child.poll() is not None:
                    raise RuntimeError(f"{role} failed to start: {child.stderr.read().decode(errors='replace')}")
                return request(urls[role] + "/health")
            wait_for(ready)

        def stop(role):
            child = processes.pop(role)
            child.kill()  # Exercise abrupt process loss, not just graceful shutdown.
            child.communicate(timeout=5)

        def completed(count):
            results = request(urls[ROLES[-1]] + "/results")
            return results if len(results) == count and all(row["state"] == "done" for row in results) else None

        try:
            for role in ROLES:
                start(role)
            message = envelope("hello-world", "executor", {"greeting": "hello", "trace": []})
            request(urls["executor"] + "/messages", message)
            result = wait_for(lambda: completed(1))[0]
            assert result["payload"]["trace"] == list(ROLES)
            print(json.dumps(result["payload"], indent=2))
            for index, role in enumerate(ROLES, start=1):
                stop(role)
                # A new run queues while this role is unavailable.
                fresh = envelope(f"restart-{role}", "executor", {"trace": []})
                if role != "executor":
                    request(urls["executor"] + "/messages", fresh)
                    predecessor = ROLES[ROLES.index(role) - 1]
                    wait_for(lambda: len(request(urls[predecessor] + "/results")) == index + 1
                             and request(urls[predecessor] + "/results")[-1]["state"] == "done")
                start(role)
                if role == "executor":
                    request(urls["executor"] + "/messages", fresh)
                rows = wait_for(lambda: completed(index + 1))
                assert all(row["payload"]["trace"] == list(ROLES) for row in rows)
                ack = request(urls["executor"] + "/messages", message)
                assert ack["duplicate"] is True
                print(f"PASS: abrupt restart of {role}, queued delivery, prior results intact")
            # Duplicate requests must not create another downstream result.
            assert len(request(urls[ROLES[-1]] + "/results")) == 5
            print("PASS: four-node delivery via alternate addresses and all four restart checks")
        finally:
            for role in list(processes):
                stop(role)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="teststation cluster-demo", description=__doc__)
    parser.add_argument("--host", default="127.0.0.1", help="local IPv4 address for all demo listeners")
    args = parser.parse_args(argv)
    run_demo(args.host)


if __name__ == "__main__":
    main()
