"""A recordable, real-process demonstration; no frontend build required."""
import argparse
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time

from .contract import envelope
from .mesh import mesh_request
from .protocol import batch


def wait_for(function, timeout=18):
    deadline, error = time.monotonic() + timeout, None
    while time.monotonic() < deadline:
        try:
            result = function()
            if result:
                return result
        except (OSError, ValueError) as exc:
            error = exc
        time.sleep(0.1)
    raise RuntimeError(f"demo condition not reached: {error}")


def main(argv=None):
    parser = argparse.ArgumentParser(prog="teststation distributed-demo", description=__doc__)
    parser.add_argument("--pace", type=float, default=1, help="seconds to hold each caption (0 for automated verification)")
    parser.add_argument("--data-dir", default="data/distributed-demo")
    args = parser.parse_args(argv)
    if not 0 <= args.pace <= 10:
        parser.error("pace must be between 0 and 10 seconds")
    root = Path(args.data_dir).resolve()
    root.mkdir(parents=True, exist_ok=True)
    directory = Path(tempfile.mkdtemp(prefix="recording-", dir=root))
    # Reserve distinct ports until the complete configuration has been assembled.
    sockets = [socket.socket() for _ in range(4)]
    for sock in sockets:
        sock.bind(("127.0.0.1", 0))
    members = {f"uno_{i + 1}": f"http://127.0.0.1:{s.getsockname()[1]}" for i, s in enumerate(sockets)}
    config = {"cluster_name": "recording", "members": members, "simulation_delay_s": 0.6,
              "roles": dict(zip(("executor", "monitor", "triage", "reasoner_reporter"), members))}
    config_path = directory / "mesh.json"
    config_path.write_text(json.dumps(config, indent=2), encoding="utf-8")
    for sock in sockets:
        sock.close()
    processes, streams, captions = {}, [], []
    started = time.monotonic()

    def say(title, detail=""):
        line = f"\n  [{time.monotonic() - started:04.1f}s] {title}\n  {detail}\n"
        print(line, flush=True)
        captions.append(line)
        if args.pace:
            time.sleep(args.pace)

    def start(peer):
        stream = (directory / f"{peer}.log").open("a", encoding="utf-8")
        streams.append(stream)
        processes[peer] = subprocess.Popen(
            [sys.executable, "-m", "teststation", "peer", "--node-id", peer,
             "--config", str(config_path), "--data-dir", str(directory / "nodes")],
            stdin=subprocess.DEVNULL, stdout=stream, stderr=subprocess.STDOUT,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)

    def kill(peer):
        processes[peer].kill()
        processes[peer].wait(timeout=5)

    def call(path, message=None):
        live = {p: url for p, url in members.items() if processes[p].poll() is None}
        return mesh_request(live, path, message, timeout=8)

    def pipeline_done(run_id):
        rows = call("/results?run_id=" + run_id)
        errors = [r for r in rows if r["state"] in ("error", "blocked")]
        if errors:
            raise RuntimeError(f"pipeline failed: {errors}")
        return next((r for r in rows if r["role"] == "reasoner_reporter" and r["state"] == "done"), None)

    try:
        for peer in members:
            start(peer)
        status = wait_for(lambda: call("/cluster"))
        say("FOUR INDEPENDENT PEERS", f"Leader: {status['leader']} | majority: 3/4 | separate SQLite stores")
        chosen = next(p for p in members if p != status["roles"]["triage"])
        call("/roles", {"role": "triage", "node_id": chosen})
        say("CHANGE A ROLE WHILE RUNNING", f"Triage moved to {chosen}; processes stay running")
        call("/messages", envelope("leader-failover", "executor", {"trace": []}))
        call("/batches", batch("batch-failover", "*", [{"action": "simulate_dut"}]))
        leader = call("/cluster")["leader"]
        kill(leader)
        say("KILL THE COORDINATOR PROCESS", f"{leader} is gone. Both workflows were admitted before the crash.")
        status = wait_for(lambda: (s if (s := call("/cluster"))["leader"] != leader else None))
        say("AUTOMATIC LEADER ELECTION", f"New leader: {status['leader']} | committed jobs recovered from surviving peers")
        report = wait_for(lambda: pipeline_done("leader-failover"))
        result = wait_for(lambda: (r if (r := call("/runs/batch-failover"))["finished"] else None))
        assert report["payload"]["trace"] == ["executor", "monitor", "triage", "reasoner_reporter"]
        assert result["status"] == "passed" and len(result["stations"]) == 4
        say("BOTH WORKFLOWS FINISHED", "Pipeline: all four stages | Parallel batch: 4/4 virtual stations passed")
        start(leader)
        wait_for(lambda: len(call("/cluster")["reachable"]) == 4)
        say("REJOIN WITH THE SAME DATABASE", f"{leader} caught up; no manual resubmission of either run")
        status = call("/cluster")
        worker = next(p for p in members if p != status["leader"])
        call("/roles", {"role": "monitor", "node_id": worker})
        call("/messages", envelope("worker-failover", "executor", {"trace": []}))
        # Kill a worker, separately from coordinator loss. Pending monitor work moves automatically.
        kill(worker)
        say("KILL AN ASSIGNED WORKER", f"Monitor owner {worker} is offline; surviving peers take its role")
        report2 = wait_for(lambda: pipeline_done("worker-failover"))
        status = call("/cluster")
        assert status["roles"]["monitor"] != worker
        say("WORKER FAILOVER VERIFIED", f"Monitor now on {status['roles']['monitor']} | full pipeline completed again")
        # Lose the majority: requests must fail instead of creating a second independent cluster.
        victim = next(p for p in members if processes[p].poll() is None and p != status["leader"])
        kill(victim)
        try:
            live = {p: url for p, url in members.items() if processes[p].poll() is None}
            mesh_request(live, "/messages", envelope("no-quorum", "executor", {}), timeout=1.5)
        except OSError:
            say("MAJORITY LOST: WORK PAUSES", "Two survivors cannot acknowledge new work. No split-brain processing.")
        else:
            raise AssertionError("cluster accepted work without a majority")
        (directory / "verified-results.json").write_text(json.dumps(
            {"pipeline": report, "batch": result, "worker_failover": report2}, indent=2), encoding="utf-8")
        print(f"\n  PASS - real process crashes, role changes, recovery and quorum verified.\n  Evidence: {directory}\n", flush=True)
        return 0
    finally:
        for process in processes.values():
            if process.poll() is None:
                process.kill()
                process.wait(timeout=5)
        for stream in streams:
            stream.close()
        (directory / "captions.txt").write_text("".join(captions), encoding="utf-8")


if __name__ == "__main__":
    raise SystemExit(main())
