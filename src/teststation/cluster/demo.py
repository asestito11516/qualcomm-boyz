"""Launch four isolated nodes and verify end-to-end delivery and restarts."""
import argparse
import json
import platform
import os
from datetime import datetime, timezone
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


def wait_for(callback, timeout=None):
    if timeout is None:
        timeout = 180 if os.environ.get("GCP_API_KEY") else 15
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
    evidence = {"platform": platform.platform(), "machine": platform.machine(),
                "python": platform.python_version(),
                "board_time_utc": datetime.now(timezone.utc).isoformat(),
                "io_mode": "simulation", "llm_mode": "gcp_vertex" if os.environ.get("GCP_API_KEY") else "template", "checks": []}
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
                 "--config", str(config_path), "--data-dir", directory],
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
            evidence['checks'].append({'check': 'four_role_pipeline', 'status': 'passed',
                                       'payload': result['payload']})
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
                evidence['checks'].append({'check': 'restart_' + role, 'status': 'passed',
                                           'queued_delivery': True, 'deduplicated': True})
                print(f"PASS: abrupt restart of {role}, queued delivery, prior results intact")
            # Duplicate requests must not create another downstream result.
            assert len(request(urls[ROLES[-1]] + "/results")) == 5
            print("PASS: four-node hello-world and all four restart checks")
            # These are real node processes with simulated measurements, not pin writes.
            expected_faults = {'out_of_range': 'dut_defect', 'intermittent': 'intermittent',
                               'no_signal': 'unknown', 'noisy': 'unknown', 'bad_probe': 'station_setup'}
            for fault, expected in expected_faults.items():
                message = envelope('fault-' + fault, 'executor', {'simulated_fault': fault})
                request(urls['executor'] + '/messages', message)
                def fault_result():
                    return next((row for row in request(urls[ROLES[-1]] + '/results')
                                 if row['state'] == 'done' and row['payload'].get('simulated_fault') == fault), None)
                result = wait_for(fault_result)
                assert result['payload']['triage']['classification'] == expected
                evidence['checks'].append({'check': 'fault_' + fault, 'status': 'passed',
                                           'triage': result['payload']['triage'],
                                           'report': result['payload']['report']})
            for action, expected in (('start_hardware', 'awaiting_approval'),
                                     ('unknown_action', 'error'), ('read_pin', 'error')):
                message = envelope('guard-' + action, 'executor', {'action': action, 'arguments': {'pin': 2}})
                request(urls['executor'] + '/messages', message)
                def guarded_result():
                    return next((row for row in request(urls['executor'] + '/results')
                                 if row['message_id'] == message['message_id'] and row['state'] == expected), None)
                row = wait_for(guarded_result)
                evidence['checks'].append({'check': 'guard_' + action, 'status': 'passed',
                                           'state': row['state'], 'reason': row['error']})
            assert len(request(urls[ROLES[-1]] + '/results')) == 10
            print('PASS: five simulated faults and approval/unknown-action/station guards')
            evidence['status'] = 'passed'
            return evidence
        finally:
            for role in list(processes):
                stop(role)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="teststation cluster-demo", description=__doc__)
    parser.add_argument('--report', type=Path, help='write machine-readable test evidence')
    args = parser.parse_args(argv)
    evidence = run_demo()
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(evidence, indent=2) + '\n', encoding='utf-8')


if __name__ == "__main__":
    main()
