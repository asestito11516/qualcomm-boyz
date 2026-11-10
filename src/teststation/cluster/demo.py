"""Launch four isolated nodes and verify end-to-end delivery and restarts."""
import argparse
import json
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

from .contract import ROLES, envelope



def request(url, message=None):
    data = json.dumps(message).encode() if message is not None else None
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=2) as response:
        return json.load(response)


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


def run_demo():
    processes = {}
    scratch = Path("data")
    scratch.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="demo-", dir=scratch) as directory:
        # Reserve distinct ports together, then release them for child servers.
        sockets = [socket.socket() for _ in ROLES]
        try:
            for sock in sockets:
                sock.bind(("127.0.0.1", 0))
            config = {role: {"host": "127.0.0.1", "port": sock.getsockname()[1]}
                      for role, sock in zip(ROLES, sockets)}
        finally:
            for sock in sockets:
                sock.close()
        config_path = Path(directory) / "cluster.json"
        config_path.write_text(json.dumps(config))
        urls = {role: f"http://127.0.0.1:{config[role]['port']}" for role in ROLES}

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
            print("PASS: four-node hello-world and all four restart checks")
        finally:
            for role in list(processes):
                stop(role)


def main(argv=None):
    argparse.ArgumentParser(prog="teststation cluster-demo", description=__doc__).parse_args(argv)
    run_demo()


if __name__ == "__main__":
    main()
