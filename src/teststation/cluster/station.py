"""Network batch station, backed by the existing durable, safety-gated executor."""
import argparse
import json
import threading
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from .contract import envelope, next_message_id
from .node import Node
from .protocol import (
    Audit, Handler, Server, check, check_pending, check_result, event, identifier,
    result_path, station_endpoints, station_request,
)
from ..safety import load_limits


def validate_commands(commands):
    if not isinstance(commands, list) or not 1 <= len(commands) <= 16:
        raise ValueError("batch must contain 1..16 commands")
    for command in commands:
        if (not isinstance(command, dict) or set(command) - {"action", "arguments", "simulated_fault"}
                or not isinstance(command.get("action"), str)
                or not isinstance(command.get("arguments", {}), dict)):
            raise ValueError("invalid executor command")


class Station:
    def __init__(self, station_id, database, log, limits=None, peers=None):
        self.station_id = identifier(station_id)
        self.peers = station_endpoints({} if peers is None else peers)
        self.peers.pop(self.station_id, None)
        self.database = database
        self.audit = Audit(log)
        self.node = Node("executor", database, {}, limits=limits, forward=False)
        self.node.db.executescript('''
            CREATE TABLE IF NOT EXISTS batches (
                id TEXT PRIMARY KEY, run_id TEXT UNIQUE NOT NULL, body TEXT NOT NULL,
                children TEXT NOT NULL, ack TEXT NOT NULL, result TEXT);
            CREATE TABLE IF NOT EXISTS station_identity (station_id TEXT NOT NULL);
        ''')
        saved = self.node.db.execute("SELECT station_id FROM station_identity").fetchone()
        if saved and saved[0] != station_id:
            self.node.db.close()
            raise ValueError("database belongs to another station")
        if not saved:
            self.node.db.execute("INSERT INTO station_identity VALUES (?)", (station_id,))
        self.node.db.commit()

    def work(self):
        # The executor owns a separate SQLite connection. A slow hardware action
        # must not block HTTP admission or pending/liveness replies, and HTTP
        # threads must not accidentally commit its action-audit transactions.
        worker = Node("executor", self.database, {},
                      limits=self.node.station.validator.limits,
                      hardware=self.node.station.hardware, forward=False)
        try:
            while not self.node.stop.is_set():
                worker.tick()
                self.node.stop.wait(0.05)
        finally:
            worker.db.close()

    def receive(self, message):
        payload = check(message, "batch", "executor")
        if set(payload) != {"kind", "station_id", "commands"} or payload["station_id"] != self.station_id:
            raise ValueError("batch addressed to another station or invalid fields")
        commands = payload["commands"]
        validate_commands(commands)
        children = []
        for index, command in enumerate(commands):
            child_id = next_message_id(message["message_id"], str(index))
            children.append(envelope(message["run_id"], "executor", command, message_id=child_id))
        body = json.dumps(message, sort_keys=True, allow_nan=False)
        with self.node.lock:
            previous = self.node.db.execute("SELECT body,ack FROM batches WHERE id=?", (message["message_id"],)).fetchone()
            if previous:
                if previous[0] != body:
                    raise ValueError("message_id reused with different content")
                return json.loads(previous[1])
            if self.node.db.execute("SELECT 1 FROM batches WHERE run_id=?", (message["run_id"],)).fetchone():
                raise ValueError("run_id already has a different batch")
            ack = event(message["run_id"], self.station_id, "ack", message["message_id"])
            # Batch admission and every executor inbox entry commit together.
            with self.node.db:
                for child in children:
                    self.node.db.execute("INSERT INTO inbox(id,body) VALUES (?,?)",
                                         (child["message_id"], json.dumps(child)))
                self.node.db.execute("INSERT INTO batches VALUES (?,?,?,?,?,NULL)",
                    (message["message_id"], message["run_id"], body,
                     json.dumps([c["message_id"] for c in children]), json.dumps(ack)))
            self.audit.write("batch_accepted", run_id=message["run_id"], station_id=self.station_id,
                             message_id=message["message_id"])
            return ack

    def result(self, run_id):
        with self.node.lock:
            row = self.node.db.execute("SELECT id,children,result FROM batches WHERE run_id=?", (run_id,)).fetchone()
            if not row:
                raise ValueError("unknown run_id")
            if row[2]:
                return json.loads(row[2])
            results = []
            for child_id in json.loads(row[1]):
                state, payload, error = self.node.db.execute(
                    "SELECT state,result,error FROM inbox WHERE id=?", (child_id,)).fetchone()
                if state in ("pending", "awaiting_approval"):
                    return {"pending": True, "run_id": run_id, "station_id": self.station_id}
                # Newer executors persist preflight denials as "blocked".
                # Preserve that evidence while reporting a v1 error result.
                if state == "blocked":
                    state, error = "error", error or "Run blocked by station health check"
                results.append({"message_id": child_id, "state": state,
                                "payload": json.loads(payload) if payload else None, "error": error})
            try:
                result = event(run_id, self.station_id, "result", row[0], results=results,
                               status="failed" if any(r["state"] == "error" for r in results) else "passed")
            except ValueError:
                result = event(run_id, self.station_id, "result", row[0], status="failed",
                               results=[{"message_id": child_id, "state": "error", "payload": None,
                                         "error": "batch results exceed wire size limit"}
                                        for child_id in json.loads(row[1])])
            with self.node.db:
                self.node.db.execute("UPDATE batches SET result=? WHERE id=?", (json.dumps(result), row[0]))
            self.audit.write("batch_result", run_id=run_id, station_id=self.station_id, message=result)
            return result


    def peer_result(self, station_id, run_id):
        identifier(station_id)
        if station_id not in self.peers:
            raise ValueError("unknown peer station ID")
        with self.node.lock:
            admitted = self.node.db.execute("SELECT 1 FROM batches WHERE run_id=?", (run_id,)).fetchone()
        if not admitted:
            raise ValueError("unknown local run_id")

        url, reply = station_request(self.peers[station_id], result_path(run_id))
        if isinstance(reply, dict) and reply.get("pending") is True:
            check_pending(reply, run_id, station_id)
        else:
            payload = check(reply, "result", "monitor")
            if reply["run_id"] != run_id or payload["station_id"] != station_id:
                raise ValueError("peer reply has wrong station_id or run_id")
            check_result(payload)
            self.audit.write("peer_result", run_id=run_id, station_id=self.station_id,
                             peer_station_id=station_id, url=url, message_id=reply["message_id"])
        return reply


def handler_for(station):
    class StationHandler(Handler):
        audit = station.audit

        def get(self):
            url = urlsplit(self.path)
            if url.path == "/health":
                return {"station_id": station.station_id, "version": 1, "status": "ready"}
            params = parse_qs(url.query)
            run_id = params.get("run_id", [None])[0]
            if url.path == "/result":
                return station.result(run_id)
            if url.path == "/peer-result":
                return station.peer_result(params.get("station_id", [None])[0], run_id)
            raise ValueError("unknown endpoint")

        def post(self, message):
            if self.path != "/messages":
                raise ValueError("unknown endpoint")
            return station.receive(message)
    return StationHandler


def main(argv=None):
    parser = argparse.ArgumentParser(prog="teststation station", description=__doc__)
    parser.add_argument("--station-id", required=True)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=9100)
    parser.add_argument("--config", help="network JSON with station addresses for direct peer reads")
    parser.add_argument("--data-dir", default="data/station")
    parser.add_argument("--limits", help="existing station safety limits JSON; omitted means fail closed")
    args = parser.parse_args(argv)
    directory = Path(args.data_dir)
    peers = json.loads(Path(args.config).read_text(encoding="utf-8"))["stations"] if args.config else None
    station = Station(args.station_id, str(directory / "station.sqlite3"), directory / "station.jsonl",
                      load_limits(args.limits) if args.limits else None, peers=peers)
    server = Server((args.host, args.port), handler_for(station))
    worker = threading.Thread(target=station.work, daemon=True)
    worker.start()
    print(f"station {args.station_id} listening on {server.server_address}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        station.node.stop.set()
        worker.join()
        station.node.db.close()


if __name__ == "__main__":
    main()
