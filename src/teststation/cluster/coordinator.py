"""UNO Q coordinator and main-machine HTTP API for parallel station batches."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import copy
import json
import threading
import time
from pathlib import Path
from urllib.parse import quote, urlsplit

from .protocol import Audit, Handler, Server, batch, check, identifier, positive, request

TERMINAL = {"passed", "failed", "unreachable"}


class Coordinator:
    def __init__(self, stations, log, station_timeout=3, run_timeout=30, request_timeout=1):
        if not isinstance(stations, dict) or not stations:
            raise ValueError("configure at least one station")
        for sid, endpoint in stations.items():
            identifier(sid)
            url = urlsplit(endpoint)
            if url.scheme != "http" or not url.hostname or url.query or url.fragment or url.path not in ("", "/"):
                raise ValueError("station endpoints must be http://host:port")
        self.stations = {sid: url.rstrip('/') for sid, url in stations.items()}
        self.audit = Audit(log)
        self.station_timeout = positive(station_timeout)
        self.run_timeout = positive(run_timeout)
        self.request_timeout = min(positive(request_timeout), self.station_timeout)
        self.lock = threading.RLock()
        self.stop = threading.Event()
        self.runs = {}
        self.workers = []

    def discover(self):
        def probe(item):
            sid, url = item
            try:
                health = request(url + "/health", timeout=self.request_timeout)
                if (not isinstance(health, dict) or health.get("station_id") != sid
                        or type(health.get("version")) is not int or health.get("version") != 1 or health.get("status") != "ready"):
                    raise ValueError("station identity or version mismatch")
                return {"station_id": sid, "url": url, "status": "ready"}
            except (OSError, ValueError, TypeError) as exc:
                self.audit.write("discovery_failed", station_id=sid, reason=str(exc))
                return {"station_id": sid, "url": url, "status": "unreachable"}
        with ThreadPoolExecutor(max_workers=len(self.stations)) as pool:
            return sorted(pool.map(probe, self.stations.items()), key=lambda row: row["station_id"])

    def start(self, message):
        payload = check(message, "batch", "executor")
        if set(payload) != {"kind", "station_id", "commands"} or payload["station_id"] != "*":
            raise ValueError("host batch must address station_id '*'")
        # Share admission validation with stations, without touching an executor.
        from .station import validate_commands
        validate_commands(payload["commands"])
        body = json.dumps(message, sort_keys=True, allow_nan=False)
        with self.lock:
            run_id = message["run_id"]
            if run_id in self.runs:
                if self.runs[run_id]["body"] != body:
                    raise ValueError("run_id reused with different batch")
                return self.snapshot(run_id)
            now = time.monotonic()
            entries = {sid: {"state": "pending", "message": batch(run_id, sid, payload["commands"]),
                             "last_seen": now, "ack": None, "result": None}
                       for sid in sorted(self.stations)}
            self.runs[run_id] = {"body": body, "stations": entries, "finished": False, "started": now}
            self.audit.write("batch_started", run_id=run_id, stations=list(entries))
            worker = threading.Thread(target=self._run, args=(run_id,), daemon=True)
            self.workers.append(worker)
            worker.start()
            return self.snapshot(run_id)

    def ingest(self, message, expected_station=None, expected_run=None):
        from .contract import validate
        validate(message)
        p = message["payload"]
        kind = p.get("kind")
        if kind not in ("ack", "result"):
            raise ValueError("expected ack or result")
        check(message, kind, "monitor")
        sid, run_id = p["station_id"], message["run_id"]
        if (expected_station is not None and sid != expected_station
                or expected_run is not None and run_id != expected_run):
            raise ValueError("reply has wrong station_id or run_id")
        fields = {"kind", "station_id", "batch_message_id"}
        if kind == "result":
            fields |= {"status", "results"}
            results = p.get("results")
            if p.get("status") not in ("passed", "failed") or not isinstance(results, list) or not results:
                raise ValueError("invalid result status or results")
            for row in results:
                if (not isinstance(row, dict) or row.get("state") not in ("done", "error")
                        or not isinstance(row.get("message_id"), str)
                        or (row["state"] == "done" and not isinstance(row.get("payload"), dict))
                        or (row["state"] == "error" and not isinstance(row.get("error"), str))):
                    raise ValueError("invalid command result")
            status = "failed" if any(r["state"] == "error" for r in results) else "passed"
            if status != p["status"]:
                raise ValueError("result status disagrees with command results")
        if set(p) != fields:
            raise ValueError("invalid event fields")
        with self.lock:
            if run_id not in self.runs or sid not in self.runs[run_id]["stations"]:
                raise ValueError("unknown run or station")
            entry = self.runs[run_id]["stations"][sid]
            if p["batch_message_id"] != entry["message"]["message_id"]:
                raise ValueError("result belongs to a different batch")
            if entry[kind] is not None:
                if entry[kind] != message:
                    raise ValueError("conflicting duplicate event")
                return {"accepted": True, "duplicate": True}
            if entry["state"] in TERMINAL or (kind == "result" and entry["state"] != "acknowledged"):
                raise ValueError("out-of-order event")
            if kind == "result":
                import uuid
                expected = [str(uuid.uuid5(uuid.NAMESPACE_URL, entry["message"]["message_id"] + ':' + str(i)))
                            for i in range(len(entry["message"]["payload"]["commands"]))]
                if [r["message_id"] for r in p["results"]] != expected:
                    raise ValueError("result command IDs or ordering do not match batch")
            entry[kind] = copy.deepcopy(message)
            entry["state"] = "acknowledged" if kind == "ack" else p["status"]
            entry["last_seen"] = time.monotonic()
            self.audit.write(kind, run_id=run_id, station_id=sid, message=message)
            return {"accepted": True, "duplicate": False}

    def _request_timeout(self, run_id, sid):
        with self.lock:
            now = time.monotonic()
            return max(0.01, min(self.request_timeout,
                                self.station_timeout - (now - self.runs[run_id]["stations"][sid]["last_seen"]),
                                self.run_timeout - (now - self.runs[run_id]["started"])))

    def _run(self, run_id):
        try:
            self._drive(run_id)
        except Exception as exc:
            with self.lock:
                for entry in self.runs[run_id]["stations"].values():
                    if entry["state"] not in TERMINAL:
                        entry["state"] = "failed"
                self.runs[run_id]["finished"] = True
                self.audit.write("coordinator_error", run_id=run_id, reason=str(exc))
                self.audit.write("batch_finished", **self.snapshot(run_id))

    def _drive(self, run_id):
        entries = self.runs[run_id]["stations"]
        def dispatch(sid):
            try:
                ack = request(self.stations[sid] + "/messages", entries[sid]["message"], self._request_timeout(run_id, sid))
                self.ingest(ack, sid, run_id)
            except (OSError, ValueError, TypeError, KeyError) as exc:
                self.audit.write("dispatch_failed", run_id=run_id, station_id=sid, reason=str(exc))
        def poll(sid):
            try:
                message = request(self.stations[sid] + "/result?run_id=" + quote(run_id, safe=""),
                                  timeout=self._request_timeout(run_id, sid))
                if isinstance(message, dict) and message.get("pending") is True:
                    if message != {"pending": True, "run_id": run_id, "station_id": sid}:
                        raise ValueError("invalid pending response identity")
                    with self.lock:
                        entries[sid]["last_seen"] = time.monotonic()
                else:
                    self.ingest(message, sid, run_id)
            except (OSError, ValueError, TypeError, KeyError) as exc:
                self.audit.write("poll_failed", run_id=run_id, station_id=sid, reason=str(exc))
        with ThreadPoolExecutor(max_workers=len(entries)) as pool:
            list(pool.map(dispatch, entries))
            while not self.stop.is_set():
                with self.lock:
                    now = time.monotonic()
                    for sid, entry in entries.items():
                        if entry["state"] in TERMINAL:
                            continue
                        if now - entry["last_seen"] >= self.station_timeout:
                            entry["state"] = "unreachable"
                            self.audit.write("unreachable", run_id=run_id, station_id=sid,
                                             timeout_seconds=self.station_timeout)
                        elif now - self.runs[run_id]["started"] >= self.run_timeout:
                            entry["state"] = "failed"
                            self.audit.write("run_timeout", run_id=run_id, station_id=sid)
                    active = [sid for sid, entry in entries.items() if entry["state"] not in TERMINAL]
                    if not active:
                        self.runs[run_id]["finished"] = True
                        self.audit.write("batch_finished", **self.snapshot(run_id))
                        return
                    # Retry lost admissions with the same durable, idempotent message.
                    pending = [sid for sid in active if entries[sid]["state"] == "pending"]
                    acknowledged = [sid for sid in active if entries[sid]["state"] == "acknowledged"]
                list(pool.map(dispatch, pending))
                list(pool.map(poll, acknowledged))
                self.stop.wait(0.05)

    def snapshot(self, run_id):
        with self.lock:
            if run_id not in self.runs:
                raise ValueError("unknown run_id")
            run = self.runs[run_id]
            return {"run_id": run_id, "finished": run["finished"],
                    "status": ("running" if not run["finished"] else
                               "passed" if all(e["state"] == "passed" for e in run["stations"].values()) else "failed"),
                    "stations": [{"station_id": sid, "state": entry["state"],
                                  "ack": copy.deepcopy(entry["ack"]), "result": copy.deepcopy(entry["result"])}
                                 for sid, entry in run["stations"].items()]}

    def close(self):
        self.stop.set()
        for worker in self.workers:
            worker.join()


def handler_for(coordinator):
    class CoordinatorHandler(Handler):
        audit = coordinator.audit

        def get(self):
            if self.path == "/health":
                return {"status": "ready", "version": 1}
            if self.path == "/stations":
                return coordinator.discover()
            if self.path.startswith("/runs/"):
                from urllib.parse import unquote
                return coordinator.snapshot(unquote(self.path[len("/runs/"):]))
            raise ValueError("unknown endpoint")

        def post(self, message):
            if self.path == "/batches":
                return coordinator.start(message)
            if self.path == "/messages":
                return coordinator.ingest(message)
            raise ValueError("unknown endpoint")
    return CoordinatorHandler


def main(argv=None):
    parser = argparse.ArgumentParser(prog="teststation coordinator", description=__doc__)
    parser.add_argument("--config", default="config/network.json")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=9200)
    parser.add_argument("--log", default="data/network/coordinator.jsonl")
    parser.add_argument("--station-timeout", type=positive, default=3)
    parser.add_argument("--run-timeout", type=positive, default=30)
    parser.add_argument("--request-timeout", type=positive, default=0.5)
    args = parser.parse_args(argv)
    coordinator = Coordinator(json.loads(Path(args.config).read_text())["stations"], args.log,
                              args.station_timeout, args.run_timeout, args.request_timeout)
    server = Server((args.host, args.port), handler_for(coordinator))
    print(f"coordinator listening on {server.server_address}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        coordinator.close()


if __name__ == "__main__":
    main()
