"""One role per process, durable inbox/outbox, HTTP delivery with retry."""
import argparse
import json
import sqlite3
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .approve import ApprovalRefused, DashboardApproval, request_digest
from .contract import MAX_MESSAGE_BYTES, ROLES, envelope, next_message_id, validate
from .health import RunBlocked, check_station
from .protocol import cluster_endpoints, station_request
from .longrun import LongRun
from .roles import process, self_test
from .orchestrator import ApprovalRequired, Orchestrator
from .retry import MAX_RETRIES, backoff_seconds, eligible
from ..safety import SafeCommandExecutor, SafetyValidator, SafetyViolation, load_limits
from ..safety.mock_hardware import MockHardware


class Node:
    def __init__(self, role, database, peers, limits=None, hardware=None, forward=True, approval=None, preflight=False):
        self.role, self.peers = role, peers
        # Dashboard approval of tier 3 actions; only the executor holds
        # them (approve.py).
        self.approval = approval or DashboardApproval(enabled=None if role == "executor" else False)
        self.forward = forward
        # With preflight on, an executor runs the station health check itself
        # for any new run that arrives without one (e.g. sent straight to
        # /messages rather than through the web API), attaches the result,
        # and blocks the run when the station is unhealthy (SCRUM-19).
        self.preflight = preflight and role == "executor" and all(r in peers for r in ROLES)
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
            CREATE TABLE IF NOT EXISTS delivery_receipts (
                message_id TEXT PRIMARY KEY, run_id TEXT NOT NULL,
                target TEXT NOT NULL, url TEXT NOT NULL, alternate INTEGER NOT NULL);
            CREATE INDEX IF NOT EXISTS delivery_receipts_run ON delivery_receipts(run_id);
            CREATE TABLE IF NOT EXISTS retry_jobs (
                id TEXT PRIMARY KEY, ready_at REAL NOT NULL, started INTEGER NOT NULL DEFAULT 0);
        """)
        saved = self.db.execute("SELECT role FROM metadata").fetchone()
        if saved and saved[0] != role:
            self.db.close()
            raise ValueError("database belongs to another role")
        if not saved:
            self.db.execute("INSERT INTO metadata VALUES (?)", (role,))
        self.db.commit()
        self.orchestrator = Orchestrator(self.db)
        # SCRUM-46: long-duration runs, kept in this node's database.
        self.longrun = LongRun(self.db, role)

    def receive(self, message):
        validate(message)
        if message["target"] != self.role or (message["step"] == "retry" and not self.forward):
            raise ValueError("message addressed to another role")
        body = json.dumps(message, sort_keys=True, allow_nan=False)
        with self.lock, self.db:
            existing = self.db.execute("SELECT body FROM inbox WHERE id=?", (message["message_id"],)).fetchone()
            if existing and existing[0] != body:
                raise ValueError("message_id reused with different content")
            if not existing and message["step"] == "retry":
                self._validate_retry_feedback(message)
            self.db.execute("INSERT OR IGNORE INTO inbox(id,body) VALUES (?,?)", (message["message_id"], body))
        return {"accepted": True, "duplicate": existing is not None, "message_id": message["message_id"]}

    def results(self, run_id=None):
        sql = "SELECT id,state,result,error,body FROM inbox"
        params = ()
        if run_id is not None:
            sql += " WHERE json_extract(body, '$.run_id') = ?"
            params = (run_id,)
        with self.lock:
            rows = self.db.execute(sql + " ORDER BY rowid", params).fetchall()
        results = []
        for message_id, state, result, error, body in rows:
            message = json.loads(body)
            results.append({"message_id": message_id, "run_id": message["run_id"],
                            "received_at": message["timestamp"], "action": message["payload"].get("action"),
                            "state": state, "payload": json.loads(result) if result else None, "error": error})
            if state == "awaiting_approval":
                # What the operator is asked to approve, and its fingerprint,
                # so an approval is bound to exactly this request.
                results[-1]["request"] = message["payload"]
                results[-1]["request_sha256"] = request_digest(body)
            if message["step"] == "retry":
                retry = message["payload"].get("retry")
                results[-1]["retry_of"] = retry.get("root_message_id") if isinstance(retry, dict) else None
        return results

    def deliveries(self, run_id):
        with self.lock:
            rows = self.db.execute(
                "SELECT message_id,target,url,alternate FROM delivery_receipts WHERE run_id=? ORDER BY rowid",
                (run_id,),
            ).fetchall()
        return [{"message_id": mid, "target": target, "url": url, "alternate": bool(alternate)}
                for mid, target, url, alternate in rows]

    def audit(self, run_id=None, approver=None):
        # SCRUM-31: this node's audit log entries, read-only, for the web app.
        with self.lock:
            return self.orchestrator.audit.entries(run_id, approver)

    def longruns(self):
        # SCRUM-46: this node's long runs and their trends, read-only, for the web app.
        with self.lock:
            return self.longrun.summary()

    def _sample_station(self):
        # SCRUM-46: one long-run sample of this station: the board temperature, which passes
        # while it is at or under the station's ceiling. Simulated until Bridge RPC replaces
        # MockHardware. A hardware error raises, which LongRun counts as a failed sample.
        temperature = self.station.hardware.get_temperature_c()
        return temperature <= self.station.validator.limits.temperature_ceiling_c, {"board_temp_c": temperature}

    def _complete(self, message_id, payload, outgoing=None, escalation=None):
        # Completion and the next message commit together.
        with self.lock, self.db:
            if escalation is not None:
                self.orchestrator.audit.record(
                    outgoing["run_id"], "agent", "retry_escalated", escalation,
                    actor_name=self.role, message_id=message_id, commit=False)
            if outgoing:
                self.db.execute("INSERT OR IGNORE INTO outbox(id,body) VALUES (?,?)",
                                (outgoing["message_id"], json.dumps(outgoing)))
            self.db.execute("UPDATE inbox SET state='done',result=? WHERE id=?",
                            (json.dumps(payload), message_id))

    def _outgoing(self, message, payload):
        if not self.forward or self.role == "reasoner_reporter":
            return None
        message_id = message["message_id"]
        target = ROLES[ROLES.index(self.role) + 1]
        outgoing_id = next_message_id(message_id, self.role)
        retry = payload.get("retry")
        if self.role == "triage" and isinstance(retry, dict) and "root_message_id" in retry:
            if eligible(payload["triage"]):
                target, outgoing_id = "executor", next_message_id(message_id, "retry")
            else:
                outgoing_id = self._report_id(retry["root_message_id"])
        return envelope(message["run_id"], target, payload, self.role, outgoing_id)

    @staticmethod
    def _report_id(root_id):
        for role in ROLES[:-1]:
            root_id = next_message_id(root_id, role)
        return root_id

    def _validate_retry_feedback(self, message):
        message_id, run_id, feedback = message["message_id"], message["run_id"], message["payload"]
        retry = feedback["retry"]
        root_id, previous_id = retry["root_message_id"], retry["executor_message_id"]
        if not isinstance(root_id, str) or not isinstance(previous_id, str) or type(retry["attempt"]) is not int:
            raise ValueError("invalid retry origin")
        root = self.db.execute("SELECT body FROM inbox WHERE id=? AND state='done'", (root_id,)).fetchone()
        previous = self.db.execute("SELECT result FROM inbox WHERE id=? AND state='done'", (previous_id,)).fetchone()
        triage_id = next_message_id(next_message_id(previous_id, "executor"), "monitor")
        if not root or not previous or message_id != next_message_id(triage_id, "retry"):
            raise ValueError("retry does not match an executed attempt")
        original = json.loads(root[0])
        previous_payload = json.loads(previous[0])
        if (original["step"] != "execute" or original["run_id"] != run_id
                or original["payload"].get("action", "simulate_dut") != "simulate_dut"
                or retry != previous_payload.get("retry") or not eligible(feedback["triage"])):
            raise ValueError("retry does not match an eligible simulated run")

    def _retry(self, message):
        message_id, run_id, feedback = message["message_id"], message["run_id"], message["payload"]
        retry = feedback["retry"]
        root_id = retry["root_message_id"]
        retry_number = retry["attempt"]
        limit = min(MAX_RETRIES, self.station.validator.limits.max_retries)
        job = self.db.execute("SELECT ready_at,started FROM retry_jobs WHERE id=?", (message_id,)).fetchone()
        started = bool(job and job[1])
        stop_reason = None
        if started:
            # A process stopped after starting this attempt. Its budget remains spent.
            stop_reason = "Retry execution was interrupted"
        elif retry_number > limit:
            stop_reason = f"Retry limit reached ({limit} automatic retries allowed)"
        elif not job:
            with self.db:
                self.db.execute("INSERT OR IGNORE INTO retry_jobs(id,ready_at) VALUES (?,?)",
                                (message_id, time.time() + backoff_seconds(retry_number)))
            return
        elif time.time() < job[0]:
            return
        else:
            try:
                temperature = self.station.hardware.get_temperature_c()
            except Exception as exc:
                stop_reason = f"Unable to verify station temperature: {exc}"
            else:
                try:
                    self.station.validator.validate({"action": "retry_test", "retry_count": retry_number},
                                                    temperature)
                except SafetyViolation as exc:
                    stop_reason = f"Station safety blocked retry: {exc}"

            if stop_reason is None:
                original = json.loads(self.db.execute("SELECT body FROM inbox WHERE id=?", (root_id,)).fetchone()[0])
                with self.db:
                    claimed = self.db.execute("UPDATE retry_jobs SET started=1 WHERE id=? AND started=0",
                                              (message_id,)).rowcount
                    if not claimed:
                        return
                    self.orchestrator.audit.record(
                        run_id, "agent", "retry", f"started attempt {retry_number + 1} (retry {retry_number})",
                        actor_name=self.role, message_id=message_id, commit=False)
                try:
                    payload = process(self.role, original | {"message_id": message_id},
                                      self.orchestrator, self.station)
                    payload["retry_history"] = feedback.get("retry_history", [])
                    payload["retry"] = {**retry, "executor_message_id": message_id,
                                        "attempt": retry_number + 1}
                    outgoing = self._outgoing(message, payload)
                except Exception as exc:
                    stop_reason = f"Retry execution failed: {exc}"
                    started = True
                else:
                    self._complete(message_id, payload, outgoing)
                    return

        attempts = retry_number + int(started)
        payload = {**feedback, "retry": {**retry, "attempt": attempts, "escalated": True, "reason": stop_reason}}
        if started:
            payload["retry_history"] = [
                *feedback.get("retry_history", []),
                {"attempt": attempts, "result": "error", "reason": stop_reason},
            ]
        outgoing = envelope(run_id, "reasoner_reporter", payload, self.role, self._report_id(root_id))
        self._complete(message_id, payload, outgoing, escalation=f"after {attempts} attempts: {stop_reason}")

    def tick(self, message_id=None):
        with self.lock:
            # Distributed workers authorize one committed job at a time. They must
            # not incidentally replay other pending hardware commands after restart.
            sql = "SELECT id,body FROM inbox WHERE state='pending'"
            pending = self.db.execute(sql + (" AND id=?" if message_id is not None else ""),
                                      (message_id,) if message_id is not None else ()).fetchall()
        for message_id, body in pending:
            message = json.loads(body)
            try:
                if message["step"] == "retry":
                    with self.lock:
                        state = self.db.execute("SELECT state FROM inbox WHERE id=?", (message_id,)).fetchone()[0]
                        if state == "pending":
                            self._retry(message)
                    continue
                if self.preflight and message["step"] == "execute" and "health" not in message["payload"]:
                    message["payload"] = {**message["payload"], "health": check_station(self.peers)}
                payload = process(self.role, message, self.orchestrator, self.station)
                if self.role == "executor":
                    payload.pop("retry", None)
                    payload.pop("retry_history", None)
                    if self.forward and payload.get("action", "simulate_dut") == "simulate_dut":
                        limits = self.station.validator.limits
                        payload["retry"] = {
                            "root_message_id": message_id,
                            "executor_message_id": message_id,
                            "attempt": 1,
                            "persistent_failure_threshold": limits.persistent_failure_threshold,
                        }
                self._complete(message_id, payload, self._outgoing(message, payload))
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
        # SCRUM-46: the station is on the executor, so only it takes long-run samples. A sample
        # only happens when its interval is due, and the schedule is saved, so it resumes after
        # a restart.
        if self.role == "executor":
            with self.lock:
                for run_id in self.longrun.running():
                    self.longrun.tick(run_id, self._sample_station, time.time())
        with self.lock:
            outgoing_rows = self.db.execute("SELECT id,body FROM outbox WHERE delivered=0").fetchall()
        for message_id, body in outgoing_rows:
            try:
                message = json.loads(body)
                target = message["target"]
                endpoints = self.peers[target]
                url, ack = station_request(endpoints, "/messages", message, timeout=1)
                if (not isinstance(ack, dict) or ack.get("accepted") is not True
                        or ack.get("message_id") != message_id):
                    continue
                with self.lock, self.db:
                    self.db.execute("UPDATE outbox SET delivered=1 WHERE id=?", (message_id,))
                    primary = endpoints if isinstance(endpoints, str) else endpoints[0]
                    self.db.execute(
                        "INSERT OR IGNORE INTO delivery_receipts VALUES (?,?,?,?,?)",
                        (message_id, message["run_id"], target, url, url != primary),
                    )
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
                self.reply(200, {"role": node.role, "status": "ready",
                                 "dashboard_approval": node.approval.enabled})
            elif url.path == "/selftest":
                # The node's part of the pre-run station health check.
                fault = urllib.parse.parse_qs(url.query).get("simulated_fault", ["none"])[0]
                try:
                    self.reply(200, self_test(node.role, node.station, fault))
                except ValueError as exc:
                    self.reply(400, {"error": str(exc)})
            elif url.path == "/results":
                self.reply(200, node.results(query.get("run_id")))
            elif url.path == "/deliveries":
                self.reply(200, node.deliveries(query.get("run_id")))
            elif url.path == "/audit":
                self.reply(200, node.audit(query.get("run"), query.get("approver")))
            elif url.path == "/longrun":
                self.reply(200, node.longruns())
            else:
                self.reply(404, {"error": "not found"})

        def do_POST(self):
            if self.path == "/approve" and node.role == "executor":
                self.approve()
                return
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

        # A human approval from the dashboard's Approve button
        # (approve.DashboardApproval).
        def approve(self):
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= 4096:
                    raise ValueError("invalid request size")
                request = json.loads(self.rfile.read(length))
                with node.lock:
                    message = node.approval.approve(node.db, request)
            except ApprovalRefused as exc:
                self.reply(exc.status, {"error": str(exc)})
            except (ValueError, TypeError) as exc:
                self.reply(400, {"error": str(exc)})
            else:
                self.reply(200, {"approved": True, "message_id": message["message_id"],
                                 "run_id": message["run_id"]})
    return Handler


def main(argv=None):
    parser = argparse.ArgumentParser(prog="teststation node")
    parser.add_argument("--role", choices=ROLES, required=True)
    parser.add_argument("--config", default="config/cluster.json")
    parser.add_argument("--data-dir", default="data/nodes")
    parser.add_argument("--limits", help="station limits file, e.g. config/stations/station_1.json "
                                         "(default: fail-closed, no physical commands allowed)")
    parser.add_argument("--no-preflight", dest="preflight", action="store_false",
                        help="executor only: let runs without a health result through unchecked "
                             "(transport demos/tests; real stations should keep the check)")
    args = parser.parse_args(argv)
    config = json.loads(Path(args.config).read_text())
    endpoint = config[args.role]
    peers = cluster_endpoints(config)
    # A limits file set for this role in cluster.json (e.g. by the cluster
    # designer) is relative to cluster.json's folder; --limits overrides it.
    limits = args.limits
    if limits is None and endpoint.get("limits"):
        limits = Path(args.config).parent / endpoint["limits"]
    node = Node(args.role, str(Path(args.data_dir) / (args.role + ".sqlite3")), peers,
                load_limits(limits) if limits else None, preflight=args.preflight)
    server = ThreadingHTTPServer((endpoint.get("bind", endpoint["host"]), endpoint["port"]), handler_for(node))
    server.daemon_threads = True
    worker = threading.Thread(target=node.work, daemon=True)
    worker.start()
    print(f"{args.role} listening on {server.server_address}; peers use {', '.join(peers[args.role])}", flush=True)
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
