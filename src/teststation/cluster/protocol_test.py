"""Repeatable real-TCP protocol acceptance test, with optional live-board smoke test."""
import argparse
import copy
import json
import socket
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import quote

from .contract import validate
from .protocol import Audit, Server, batch, event, request


def require(condition, reason):
    if not condition:
        raise AssertionError(reason)


def wait_for(callback, timeout=15):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        try:
            value = callback()
            if value:
                return value
        except OSError as exc:
            last = exc
        time.sleep(0.02)
    raise TimeoutError(f"condition not met within {timeout}s: {last}")


def rejected(url, message):
    try:
        request(url, message)
    except HTTPError as exc:
        require(exc.code == 400, f"expected rejection, got HTTP {exc.code}")
        exc.close()
    else:
        raise AssertionError("invalid message was accepted")


def verify_result(snapshot, station_ids, expected="passed"):
    require(snapshot["finished"], "batch did not finish")
    require([r["station_id"] for r in snapshot["stations"]] == sorted(station_ids), "station set changed")
    for row in snapshot["stations"]:
        require(row["state"] == expected, f"station {row['station_id']}: {row['state']}")
        for key, kind in (("ack", "ack"), ("result", "result")):
            message = row[key]
            validate(message)
            require(message["run_id"] == snapshot["run_id"], "wrong result run ID")
            require(message["payload"]["station_id"] == row["station_id"], "wrong result station ID")
            require(message["payload"]["kind"] == kind, "wrong message kind")
        require(row["result"]["payload"]["batch_message_id"] == row["ack"]["payload"]["batch_message_id"],
                "result is for another batch")


def _station_child(argv):
    """Test fixture: production station/handler, with file barriers around ACK and execution.

    These barriers make concurrency and mid-run process loss deterministic. No
    transport, contract, persistence, safety, or execution implementation is replaced.
    """
    from .station import Station, handler_for
    sid, port, directory = argv
    directory = Path(directory)
    station = Station(sid, str(directory / "station.sqlite3"), directory / "station.jsonl")
    production_handler = handler_for(station)

    class GatedHandler(production_handler):
        def post(self, message):
            ack = super().post(message)
            run_id = message["run_id"]
            (directory / (run_id + ".admitted")).touch()
            wait_for(lambda: (directory.parent / (run_id + ".ack-open")).exists(), 12)
            return ack

    def work():
        # Execution is enabled once by the suite, after its concurrency assertion.
        wait_for(lambda: (directory.parent / "execute-open").exists(), 30)
        station.work()
    threading.Thread(target=work, daemon=True).start()
    Server(("127.0.0.1", int(port)), GatedHandler).serve_forever()


def run_local(log, count=4):
    log = Path(log).resolve()
    log.parent.mkdir(parents=True, exist_ok=True)
    processes = {}
    outputs = []
    checks = []
    suite_id = "protocol-" + uuid.uuid4().hex
    audit = Audit(log)
    audit.write("protocol_test_started", run_id=suite_id, mode="local-tcp", stations=count)
    scratch = Path("data/network-tests")
    scratch.mkdir(parents=True, exist_ok=True)
    error = None
    try:
        require(count >= 2, "disconnect test needs at least two stations")
        with tempfile.TemporaryDirectory(prefix="suite-", dir=scratch) as temp:
            root = Path(temp).resolve()
            # Reserve distinct OS-assigned ports; child processes then bind them.
            sockets = [socket.socket() for _ in range(count + 1)]
            try:
                for sock in sockets:
                    sock.bind(("127.0.0.1", 0))
                ports = [sock.getsockname()[1] for sock in sockets]
            finally:
                for sock in sockets:
                    sock.close()
            ids = [f"station_{i+1}" for i in range(count)]
            urls = {sid: f"http://127.0.0.1:{port}" for sid, port in zip(ids, ports)}
            coordinator_url = f"http://127.0.0.1:{ports[-1]}"
            config = root / "network.json"
            config.write_text(json.dumps({"stations": urls}))

            def spawn(name, args):
                output = (root / (name + ".output")).open("w+", encoding="utf-8")
                outputs.append(output)
                child = subprocess.Popen([sys.executable, "-m", *args], stdout=output, stderr=output)
                processes[name] = child
                url = coordinator_url if name == "coordinator" else urls[name]
                def ready():
                    if child.poll() is not None:
                        output.seek(0)
                        raise RuntimeError(f"{name} exited: {output.read()}")
                    return request(url + "/health", timeout=0.3)
                wait_for(ready)

            def stop(name):
                child = processes.pop(name)
                child.kill()
                child.wait(timeout=5)

            try:
                for sid, port in zip(ids, ports):
                    directory = root / sid
                    directory.mkdir()
                    spawn(sid, ["teststation.cluster.protocol_test", "--station-child", sid, str(port), str(directory)])
                spawn("coordinator", ["teststation", "coordinator", "--config", str(config),
                      "--port", str(ports[-1]), "--log", str(log), "--station-timeout", "5",
                      "--request-timeout", "2", "--run-timeout", "20"])
                discovered = request(coordinator_url + "/stations")
                require([r["station_id"] for r in discovered] == sorted(ids), "discovery lost a station")
                require(all(r["status"] == "ready" for r in discovered), "station not reachable")
                checks.append("discovery_by_station_id")

                # Hold ACK responses until every station has received the batch.
                # A sequential dispatcher cannot pass this barrier within its HTTP timeout.
                run_id = suite_id + "-disconnect"
                request(coordinator_url + "/batches", batch(run_id, "*", [{"action": "simulate_dut"}]))
                wait_for(lambda: all((root / sid / (run_id + ".admitted")).exists() for sid in ids), 1.5)
                checks.append("concurrent_batch_dispatch")
                # Syntactically valid result before ACK for this active batch.
                admission = next(json.loads(line) for line in (root / ids[0] / "station.jsonl").read_text().splitlines()
                                 if json.loads(line)["event"] == "batch_accepted")
                bid = admission["message_id"]
                early = event(run_id, ids[0], "result", bid, status="passed", results=[{
                    "message_id": str(uuid.uuid5(uuid.NAMESPACE_URL, bid + ':0')),
                    "state": "done", "payload": {}, "error": None}])
                rejected(coordinator_url + "/messages", early)
                (root / (run_id + ".ack-open")).touch()
                snapshot = wait_for(lambda: (r if all(s["ack"] for s in r["stations"]) else None)
                                    if (r := request(coordinator_url + "/runs/" + run_id)) else None)
                checks.append("every_station_acknowledged")

                first = snapshot["stations"][0]
                ack = first["ack"]
                rejected(coordinator_url + "/messages", {"broken": True})
                wrong = copy.deepcopy(ack)
                wrong["run_id"] = "unknown-run"
                rejected(coordinator_url + "/messages", wrong)
                wrong = copy.deepcopy(ack)
                wrong["payload"]["station_id"] = "unknown-station"
                rejected(coordinator_url + "/messages", wrong)
                wrong = copy.deepcopy(ack)
                wrong["payload"]["batch_message_id"] = "wrong-batch"
                rejected(coordinator_url + "/messages", wrong)
                require(request(coordinator_url + "/messages", ack)["duplicate"], "ACK retry was not idempotent")
                rejected(urls[ids[0]] + "/messages", ack)  # Wrong protocol direction.
                rejected(urls[ids[0]] + "/messages", batch("wrong-station", "absent", [{"action": "simulate_dut"}]))
                checks.append("malformed_and_wrong_identity_rejected")

                # A result for an unadmitted run, and an ACK conflicting with the
                # accepted ACK, must never alter any station's state.
                early = event("not-admitted", ids[0], "result", "unknown", status="passed", results=[])
                rejected(coordinator_url + "/messages", early)
                wrong = copy.deepcopy(ack)
                wrong["message_id"] = str(uuid.uuid4())
                rejected(coordinator_url + "/messages", wrong)
                require(request(coordinator_url + "/runs/" + run_id) == snapshot, "rejected message changed run state")
                checks.append("out_of_order_rejected_without_processing")

                # Kill an acknowledged station while all execution remains gated.
                stopped = time.monotonic()
                stop(ids[-1])
                (root / "execute-open").touch()
                result = wait_for(lambda: r if (r := request(coordinator_url + "/runs/" + run_id))["finished"] else None, 8)
                elapsed = time.monotonic() - stopped
                require(elapsed <= 5.5, f"disconnect timeout exceeded: {elapsed:.2f}s")
                require(result["stations"][-1]["state"] == "unreachable", "disconnected station was not unreachable")
                verify_result({**result, "stations": result["stations"][:-1]}, ids[:-1])
                checks.append("disconnect_timeout_and_other_stations_finish")

                # Restart that station using its durable inbox, then test a fully
                # successful batch and an executor failure, over the same sockets.
                sid = ids[-1]
                spawn(sid, ["teststation.cluster.protocol_test", "--station-child", sid,
                            str(ports[count-1]), str(root / sid)])
                for suffix, command, expected in [
                    ("success", {"action": "simulate_dut"}, "passed"),
                    ("failure", {"action": "no_such_action"}, "failed"),
                ]:
                    rid = suite_id + '-' + suffix
                    (root / (rid + ".ack-open")).touch()
                    request(coordinator_url + "/batches", batch(rid, "*", [command]))
                    final = wait_for(lambda: r if (r := request(coordinator_url + "/runs/" + rid))["finished"] else None)
                    verify_result(final, ids, expected)
                    for row in final["stations"]:
                        require(request(coordinator_url + "/messages", row["result"])["duplicate"], "result replay changed state")
                        wrong = copy.deepcopy(row["result"])
                        wrong["payload"]["results"][0]["message_id"] = "not-this-command"
                        rejected(coordinator_url + "/messages", wrong)
                    checks.append(suffix + "_results_tagged_and_replay_safe")
                rows = [json.loads(line) for line in log.read_text().splitlines()]
                require(any(r["event"] == "rejected" for r in rows), "rejections were not logged")
                require(any(r["event"] == "unreachable" for r in rows), "disconnect was not logged")
                require(sum(r["event"] == "batch_finished" for r in rows) >= 3, "batch outcomes were not logged")
                checks.append("run_outcomes_and_rejections_logged")
            finally:
                if sys.exc_info()[0] is not None:
                    for sid in ids:
                        station_log = root / sid / "station.jsonl"
                        if station_log.exists():
                            audit.write("station_diagnostics", station_id=sid,
                                        lines=station_log.read_text().splitlines()[-10:])
                    for name, child in processes.items():
                        audit.write("process_diagnostics", process=name, exit_code=child.poll())
                    for output in outputs:
                        output.seek(0)
                        audit.write("child_output", process=Path(output.name).stem, output=output.read()[-12000:])
                for name in list(processes):
                    stop(name)
                for output in outputs:
                    output.close()
    except Exception as exc:
        error = f"{type(exc).__name__}: {exc}"
    report = {"run_id": suite_id, "status": "failed" if error else "passed", "checks": checks, "error": error}
    audit.write("protocol_test_finished", **report)
    return report


def run_live(url, log):
    """Non-destructive live smoke test. Full disconnect injection runs in local mode."""
    audit = Audit(log)
    rid = "live-protocol-" + uuid.uuid4().hex
    error = None
    checks = []
    audit.write("protocol_test_started", run_id=rid, mode="live-smoke")
    try:
        stations = request(url + "/stations")
        require(len(stations) >= 2 and all(s["status"] == "ready" for s in stations), "not all configured stations are ready")
        checks.append("discovery")
        request(url + "/batches", batch(rid, "*", [{"action": "simulate_dut"}]))
        result = wait_for(lambda: r if (r := request(url + "/runs/" + quote(rid, safe="")))["finished"] else None, 60)
        verify_result(result, [s["station_id"] for s in stations])
        checks.append("all_acks_and_tagged_results")
        rejected(url + "/messages", {"broken": True})
        checks.append("malformed_message_rejected")
    except Exception as exc:
        error = f"{type(exc).__name__}: {exc}"
    report = {"run_id": rid, "status": "failed" if error else "passed", "checks": checks, "error": error,
              "mode": "live-smoke", "disconnect_tested": False}
    audit.write("protocol_test_finished", **report)
    return report


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv and argv[0] == "--station-child":
        _station_child(argv[1:])
        return 0
    parser = argparse.ArgumentParser(prog="teststation protocol-test", description=__doc__)
    parser.add_argument("--log", default="data/network/protocol-test.jsonl")
    parser.add_argument("--stations", type=int, default=4, help="local station subprocesses (minimum 2)")
    parser.add_argument("--coordinator", help="live coordinator URL: smoke checks only, no process kill")
    args = parser.parse_args(argv)
    report = run_live(args.coordinator.rstrip('/'), args.log) if args.coordinator else run_local(args.log, args.stations)
    print(json.dumps(report, indent=2))
    return 0 if report["status"] == "passed" else 1


if __name__ == "__main__":
    sys.exit(main())
