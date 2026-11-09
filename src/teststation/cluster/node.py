"""One role per process, durable inbox/outbox, HTTP delivery with retry."""
import argparse
import json
import sqlite3
import threading
import urllib.parse
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .contract import MAX_MESSAGE_BYTES, ROLES, envelope, validate
from .health import RunBlocked
from .roles import process, self_test
from .orchestrator import ApprovalRequired, Orchestrator
from ..safety import SafeCommandExecutor, SafetyValidator, load_limits
from ..safety.mock_hardware import MockHardware


class Node:
    def __init__(self, role, database, peers, limits=None, hardware=None, forward=True):
        self.role, self.peers = role, peers
        self.forward = forward
        # Physical commands pass the station's safety limits after the policy tier check.
        # No limits means fail-closed defaults; MockHardware stands in for Bridge RPC.
        self.station = SafeCommandExecutor(SafetyValidator(limits or load_limits()), hardware or MockHardware())
        self.lock = threading.RLock()
        self.stop = threading.Event()
        Path(database).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(database, check_same_thread=False)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS metadata (role TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS inbox (
                id TEXT PRIMARY KEY, body TEXT NOT NULL,
                state TEXT NOT NULL DEFAULT 'pending', result TEXT, error TEXT);
            CREATE TABLE IF NOT EXISTS outbox (
                id TEXT PRIMARY KEY, body TEXT NOT NULL, delivered INTEGER NOT NULL DEFAULT 0);
        """)
        saved = self.db.execute("SELECT role FROM metadata").fetchone()
        if saved and saved[0] != role:
            self.db.close()
            raise ValueError("database belongs to another role")
        if not saved:
            self.db.execute("INSERT INTO metadata VALUES (?)", (role,))
        self.db.commit()
        self.orchestrator = Orchestrator(self.db)

    def receive(self, message):
        validate(message)
        if message["target"] != self.role:
            raise ValueError("message addressed to another role")
        body = json.dumps(message, sort_keys=True, allow_nan=False)
        with self.lock, self.db:
            existing = self.db.execute("SELECT body FROM inbox WHERE id=?", (message["message_id"],)).fetchone()
            if existing and existing[0] != body:
                raise ValueError("message_id reused with different content")
            self.db.execute("INSERT OR IGNORE INTO inbox(id,body) VALUES (?,?)", (message["message_id"], body))
        return {"accepted": True, "duplicate": existing is not None, "message_id": message["message_id"]}

    def results(self):
        with self.lock:
            rows = self.db.execute("SELECT id,state,result,error,body FROM inbox ORDER BY rowid").fetchall()
        results = []
        for message_id, state, result, error, body in rows:
            message = json.loads(body)
            results.append({"message_id": message_id, "run_id": message["run_id"],
                            "received_at": message["timestamp"], "action": message["payload"].get("action"),
                            "state": state, "payload": json.loads(result) if result else None, "error": error})
        return results

    def audit(self, run_id=None, approver=None):
        # SCRUM-31: this node's audit log entries, read-only, for the web app.
        with self.lock:
            return self.orchestrator.audit.entries(run_id, approver)

    def tick(self):
        with self.lock:
            pending = self.db.execute("SELECT id,body FROM inbox WHERE state='pending'").fetchall()
        for message_id, body in pending:
            message = json.loads(body)
            try:
                payload = process(self.role, message, self.orchestrator, self.station)
                outgoing = None
                index = ROLES.index(self.role)
                if self.forward and index < len(ROLES) - 1:
                    outgoing = envelope(message["run_id"], ROLES[index + 1], payload, self.role,
                                        str(uuid.uuid5(uuid.NAMESPACE_URL, message_id + ':' + self.role)))
                with self.lock, self.db:
                    # Completion and the next message commit atomically.
                    if outgoing:
                        self.db.execute("INSERT OR IGNORE INTO outbox(id,body) VALUES (?,?)",
                                        (outgoing["message_id"], json.dumps(outgoing)))
                    self.db.execute("UPDATE inbox SET state='done',result=? WHERE id=?", (json.dumps(payload), message_id))
            except RunBlocked as exc:
                # Keeps the payload, so the record still holds the health result.
                with self.lock, self.db:
                    self.db.execute("UPDATE inbox SET state='blocked',result=?,error=? WHERE id=?",
                                    (json.dumps(message["payload"]), str(exc), message_id))
            except ApprovalRequired as exc:
                with self.lock, self.db:
                    self.db.execute("UPDATE inbox SET state='awaiting_approval',error=? WHERE id=?",
                                    (str(exc), message_id))
            except Exception as exc:
                with self.lock, self.db:
                    self.db.execute("UPDATE inbox SET state='error',error=? WHERE id=?", (str(exc), message_id))
        with self.lock:
            outgoing_rows = self.db.execute("SELECT id,body FROM outbox WHERE delivered=0").fetchall()
        for message_id, body in outgoing_rows:
            try:
                target = json.loads(body)["target"]
                request = urllib.request.Request(self.peers[target] + "/messages", data=body.encode(),
                                                 headers={"Content-Type": "application/json"})
                with urllib.request.urlopen(request, timeout=1) as response:
                    ack = json.load(response)
                if ack.get("accepted") is not True or ack.get("message_id") != message_id:
                    continue
                with self.lock, self.db:
                    self.db.execute("UPDATE outbox SET delivered=1 WHERE id=?", (message_id,))
            except (OSError, ValueError, KeyError):
                pass  # Durable outbox remains pending until the peer recovers.

    def work(self):
        while not self.stop.is_set():
            self.tick()
            self.stop.wait(0.2)


def handler_for(node):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def reply(self, status, value):
            body = json.dumps(value).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            url = urllib.parse.urlsplit(self.path)
            # /audit takes optional ?run=...&approver=... filters.
            query = {key: values[0] for key, values in urllib.parse.parse_qs(url.query).items()}
            if url.path == "/health":
                self.reply(200, {"role": node.role, "status": "ready"})
            elif url.path == "/selftest":
                # The node's part of the pre-run station health check.
                fault = urllib.parse.parse_qs(url.query).get("simulated_fault", ["none"])[0]
                try:
                    self.reply(200, self_test(node.role, node.station, fault))
                except ValueError as exc:
                    self.reply(400, {"error": str(exc)})
            elif self.path == "/results":
                self.reply(200, node.results())
            elif url.path == "/audit":
                self.reply(200, node.audit(query.get("run"), query.get("approver")))
            else:
                self.reply(404, {"error": "not found"})

        def do_POST(self):
            if self.path != "/messages":
                self.reply(404, {"error": "not found"})
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= MAX_MESSAGE_BYTES:
                    raise ValueError("invalid message size")
                message = json.loads(self.rfile.read(length),
                                    parse_constant=lambda value: (_ for _ in ()).throw(ValueError("non-finite JSON number")))
                self.reply(202, node.receive(message))
            except (ValueError, TypeError, KeyError) as exc:
                self.reply(400, {"error": str(exc)})
    return Handler


def main(argv=None):
    parser = argparse.ArgumentParser(prog="teststation node")
    parser.add_argument("--role", choices=ROLES, required=True)
    parser.add_argument("--config", default="config/cluster.json")
    parser.add_argument("--data-dir", default="data/nodes")
    parser.add_argument("--limits", help="station limits file, e.g. config/stations/station_1.json "
                                         "(default: fail-closed, no physical commands allowed)")
    args = parser.parse_args(argv)
    config = json.loads(Path(args.config).read_text())
    endpoint = config[args.role]
    peers = {role: f"http://{settings['host']}:{settings['port']}" for role, settings in config.items()}
    node = Node(args.role, str(Path(args.data_dir) / (args.role + ".sqlite3")), peers,
                load_limits(args.limits) if args.limits else None)
    server = ThreadingHTTPServer((endpoint.get("bind", endpoint["host"]), endpoint["port"]), handler_for(node))
    server.daemon_threads = True
    worker = threading.Thread(target=node.work, daemon=True)
    worker.start()
    print(f"{args.role} ready at {peers[args.role]}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        node.stop.set()
        worker.join()
        server.server_close()
        node.db.close()


if __name__ == "__main__":
    main()
