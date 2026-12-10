"""Failover runtime shared by the role pipeline and parallel batch workflow."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import copy
import hashlib
import json
from pathlib import Path
import re
import threading
import time
from urllib.parse import parse_qs, unquote, urlsplit

from .consensus import Journal, MAX_RPC_BYTES, Unavailable, rpc
from .contract import MAX_MESSAGE_BYTES, ROLES, envelope, next_message_id, validate
from .node import Node
from .protocol import Audit, Handler, Server, check, event, station_endpoints
from .retry import MAX_RETRIES, backoff_seconds, eligible
from .roles import self_test
from .station import validate_commands
from ..safety import load_limits

SIMULATION_ACTIONS = {"simulate_dut", "set_simulated_voltage"}
ID = re.compile(r"[A-Za-z0-9_-]{1,64}\Z")
_CLIENT_HINTS = {}
_CLIENT_HINTS_LOCK = threading.Lock()


def replay_safe(message):
    return (message["target"] != "executor"
            or message["payload"].get("action", "simulate_dut") in SIMULATION_ACTIONS)


def reserved_ids(message, workflow, stations):
    """Reserve deterministic descendants before accepting unrelated client IDs."""
    mid = message["message_id"]
    ids = {mid}
    if workflow == "batch":
        ids.update(next_message_id(next_message_id(mid, sid), str(i))
                   for sid in stations for i in range(len(message["payload"]["commands"])))
    else:
        for _ in range(MAX_RETRIES + 1):
            for role in ROLES[:-1]:
                mid = next_message_id(mid, role)
                ids.add(mid)
    return ids


def mesh_request(members, path, message=None, timeout=5):
    """Client entry point: retry live peers, retaining the caller's message ID."""
    endpoints = station_endpoints(members)
    addresses = [url for urls in endpoints.values() for url in urls]
    cache_key = tuple(sorted(addresses))
    with _CLIENT_HINTS_LOCK:
        preferred = _CLIENT_HINTS.get(cache_key)
    if preferred in addresses:
        addresses.remove(preferred)
        addresses.insert(0, preferred)
    deadline, error = time.monotonic() + timeout, None
    while time.monotonic() < deadline:
        for index, url in enumerate(addresses):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                # An offline first address must leave time to contact survivors,
                # including the web app's short role-health requests.
                share = remaining * 0.65 if index == 0 and url == preferred else remaining / (len(addresses) - index)
                result = rpc(url + path, message, min(4.0, share))
                with _CLIENT_HINTS_LOCK:
                    if len(_CLIENT_HINTS) >= 128:
                        _CLIENT_HINTS.pop(next(iter(_CLIENT_HINTS)))
                    leader = result.get("leader") if isinstance(result, dict) else None
                    _CLIENT_HINTS[cache_key] = endpoints[leader][0] if isinstance(leader, str) and leader in endpoints else url
                return result
            except OSError as exc:
                # Validation errors must not be mistaken for a failover opportunity.
                if getattr(exc, "code", None) not in (None, 502, 503, 504):
                    raise
                error = exc
        time.sleep(min(0.08, max(0, deadline - time.monotonic())))
    raise Unavailable(f"no peer could serve request: {error}")


class Mesh:
    def __init__(self, node_id, config, directory, election_timeout=(3.0, 5.0)):
        self.node_id, self.config = node_id, config
        delay = config.get("simulation_delay_s", 0)
        if type(delay) not in (int, float) or not 0 <= delay <= 2:
            raise ValueError("simulation_delay_s must be between 0 and 2")
        members = config["members"]
        if any(not ID.fullmatch(p) for p in members):
            raise ValueError("peer IDs must use letters, digits, underscores or hyphens")
        self.capabilities = config.get("capabilities", {p: list(ROLES) for p in members})
        if set(self.capabilities) != set(members) or any(
                not isinstance(roles, list) or not roles or set(roles) - set(ROLES)
                for roles in self.capabilities.values()):
            raise ValueError("capabilities must list supported roles for every peer")
        ordered = sorted(members)
        self.assignments = config.get("roles", {r: ordered[i % len(ordered)] for i, r in enumerate(ROLES)}).copy()
        if set(self.assignments) != set(ROLES) or any(
                p not in members or r not in self.capabilities[p] for r, p in self.assignments.items()):
            raise ValueError("assign every role to a capable peer")
        self.stations = config.get("stations", {"station_" + str(i + 1): p for i, p in enumerate(ordered)}).copy()
        if not self.stations or any(not ID.fullmatch(s) or p not in members for s, p in self.stations.items()):
            raise ValueError("stations must map safe station IDs to configured peers")
        self.jobs, self.runs, self.inputs = {}, {}, {}
        self.reserved = set()
        self.events = []
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.audit = Audit(self.directory / "mesh.jsonl")
        self.admission_lock = threading.Lock()
        self.worker_locks = {role: threading.Lock() for role in ROLES}
        self.workers = {}
        limits_file = config.get("limits", {}).get(node_id)
        limits = load_limits(limits_file) if limits_file else None
        for role in self.capabilities[node_id]:
            node = Node(role, str(self.directory / (role + ".sqlite3")), {}, limits=limits, forward=False)
            node.db.execute("CREATE TABLE IF NOT EXISTS mesh_claims (id TEXT PRIMARY KEY)")
            node.db.commit()
            self.workers[role] = node
        identity_config = copy.deepcopy(config)
        if config.get("stable_peer_identity") is True:
            # DHCP may change transport addresses; durable voter IDs and deployment
            # identity must not change or require throwing away votes/run history.
            identity_config["members"] = sorted(members)
        config_id = hashlib.sha256(json.dumps(identity_config, sort_keys=True).encode()).hexdigest()
        self.journal = Journal(node_id, members, self.directory / "journal.sqlite3", self._apply,
                               config_id, election_timeout=election_timeout,
                               stable_peer_identity=config.get("stable_peer_identity") is True)
        self.stop = threading.Event()
        self.threads = []

    def _job(self, message, workflow, station_id=None, root=None, attempt=1, ready_at=0, retry_limit=None):
        mid = message["message_id"]
        if mid not in self.jobs:
            owner = None if replay_safe(message) else self.stations.get(station_id, self.assignments[message["target"]])
            self.jobs[mid] = {"message": message, "workflow": workflow, "station_id": station_id,
                              "root": root or mid, "attempt": attempt, "ready_at": ready_at,
                              "retry_limit": retry_limit, "owner": owner, "state": "pending",
                              "result": None}

    def _apply(self, command):
        op = command["op"]
        if op == "noop":
            return
        if op == "assign":
            self.assignments.update(command["roles"])
        elif op == "submit":
            message = command["message"]
            key = command["key"]
            if key in self.inputs:
                return
            self.inputs[key] = message
            self.reserved.update(reserved_ids(message, command["workflow"], self.stations))
            if command["workflow"] == "pipeline":
                self._job(message, "pipeline")
            else:
                stations = {}
                for sid in sorted(self.stations):
                    batch_id = next_message_id(message["message_id"], sid)
                    children = []
                    for i, payload in enumerate(message["payload"]["commands"]):
                        mid = next_message_id(batch_id, str(i))
                        child = envelope(message["run_id"], "executor", payload, message_id=mid)
                        child["timestamp"] = message["timestamp"]
                        self._job(child, "batch", sid)
                        children.append(mid)
                    ack = event(message["run_id"], sid, "ack", batch_id)
                    ack["message_id"] = next_message_id(batch_id, "ack")
                    ack["timestamp"] = message["timestamp"]
                    stations[sid] = {"batch_id": batch_id, "children": children, "ack": ack}
                self.runs[message["run_id"]] = {"message": message, "stations": stations}
        elif op == "claim":
            job = self.jobs[command["id"]]
            if job["state"] == "pending":
                job["owner"] = command["owner"]
        elif op == "waiting":
            job = self.jobs[command["id"]]
            if job["state"] == "pending":
                job["result"] = command["result"]
        elif op == "complete":
            job = self.jobs[command["id"]]
            if job["state"] != "pending":
                return
            result = command["result"]
            job.update(state=result["state"], result=result, retry_limit=result.get("retry_limit", job["retry_limit"]))
            message = job["message"]
            if (result["state"] == "error" and job["workflow"] == "pipeline"
                    and message["target"] == "executor" and job["attempt"] > 1):
                previous = next(j for j in self.jobs.values()
                                if j["root"] == job["root"] and j["attempt"] == job["attempt"] - 1
                                and j["message"]["target"] == "triage" and j["state"] == "done")
                payload = copy.deepcopy(previous["result"]["payload"])
                payload["retry"] = {"attempt": job["attempt"] - 1, "escalated": True,
                                    "reason": result["error"]}
                try:
                    outgoing = envelope(message["run_id"], "reasoner_reporter", payload, "executor",
                                        next_message_id(message["message_id"], "executor"))
                except ValueError:
                    return  # The explicit error remains available when evidence exceeds the wire limit.
                outgoing["timestamp"] = message["timestamp"]
                self._job(outgoing, "pipeline", root=job["root"], attempt=job["attempt"] - 1,
                          retry_limit=job["retry_limit"])
            if result["state"] == "done" and job["workflow"] == "pipeline":
                role, payload = message["target"], copy.deepcopy(result["payload"])
                if role == "reasoner_reporter":
                    return
                target = ROLES[ROLES.index(role) + 1]
                attempt, ready_at = job["attempt"], 0
                if role == "executor":
                    payload["retry"] = {"root_message_id": job["root"], "attempt": attempt}
                if role == "triage" and eligible(payload["triage"]):
                    root_message = self.jobs[job["root"]]["message"]
                    if root_message["payload"].get("action", "simulate_dut") == "simulate_dut":
                        limit = min(MAX_RETRIES, job["retry_limit"] or 0)
                        if attempt <= limit:
                            target = "executor"
                            payload = copy.deepcopy(root_message["payload"])
                            ready_at = command["completed_at"] + backoff_seconds(attempt)
                            attempt += 1
                        else:
                            payload["retry"] = {"attempt": attempt, "escalated": True,
                                                "reason": f"Retry limit reached ({limit} automatic retries allowed)"}
                mid = next_message_id(message["message_id"], role)
                # Re-execution is a fresh client command, bounded by replicated attempt metadata.
                try:
                    outgoing = envelope(message["run_id"], target, payload,
                                        "client" if target == "executor" else role, mid)
                except ValueError as exc:
                    job.update(state="error", result={"state": "error", "payload": None,
                               "error": f"Cannot forward result: {exc}"})
                    return
                outgoing["timestamp"] = message["timestamp"]
                self._job(outgoing, "pipeline", root=job["root"], attempt=attempt,
                          ready_at=ready_at, retry_limit=job["retry_limit"])
        self.events.append({"op": op, "id": command.get("id"), "roles": command.get("roles")})

    def state(self, summary=False):
        with self.journal.lock:
            state = {"node_id": self.node_id, "leader": self.journal.leader, "mode": self.journal.mode,
                    "term": self.journal.term, "commit_index": self.journal.commit,
                    "quorum": self.journal.majority, "reachable": sorted(self.journal.live),
                    "roles": self.assignments.copy(), "capabilities": self.capabilities,
                    "events": self.events[-30:]}
            if summary:
                state.update(completed=sum(j["state"] == "done" for j in self.jobs.values()),
                             pending=sum(j["state"] == "pending" for j in self.jobs.values()),
                             pending_non_replayable=any(j["state"] == "pending" and not replay_safe(j["message"])
                                                       for j in self.jobs.values()))
            else:
                state["jobs"] = copy.deepcopy(list(self.jobs.values()))
            return state

    def submit(self, message, workflow):
        validate(message)
        if workflow == "batch":
            payload = check(message, "batch", "executor")
            if set(payload) != {"kind", "station_id", "commands"} or payload["station_id"] != "*":
                raise ValueError("host batch must address station_id '*'")
            validate_commands(payload["commands"])
            key = "batch:" + message["run_id"]
        else:
            if message["source"] != "client" or message["target"] != "executor":
                raise ValueError("submit pipeline work to executor; internal stages belong to the journal")
            key = "message:" + message["message_id"]
        with self.admission_lock:
            self.journal.barrier()
            with self.journal.lock:
                existing = self.inputs.get(key)
                if existing is not None and existing != message:
                    raise ValueError("run/message ID reused with different content")
                if existing is None:
                    mids = reserved_ids(message, workflow, self.stations)
                    if mids & self.reserved:
                        raise ValueError("message_id already belongs to an existing job")
            if existing is None:
                self.journal.propose({"op": "submit", "workflow": workflow, "message": message, "key": key})
        return (self.snapshot(message["run_id"]) if workflow == "batch" else
                {"accepted": True, "duplicate": existing is not None, "message_id": message["message_id"]})

    def assign(self, values):
        role, peer = values.get("role"), values.get("node_id")
        if role not in ROLES or peer not in self.capabilities or role not in self.capabilities[peer]:
            raise ValueError("choose a configured peer capable of that role")
        self.journal.propose({"op": "assign", "roles": {role: peer}})
        return {"role": role, "node_id": peer, "committed": True}

    def results(self, run_id=None, role=None):
        with self.journal.lock:
            return [{**copy.deepcopy(job["result"] or {"state": "pending", "payload": None, "error": None}),
                     "message_id": mid, "run_id": job["message"]["run_id"],
                     "role": job["message"]["target"], "node_id": job["owner"],
                     "received_at": job["message"]["timestamp"],
                     "action": job["message"]["payload"].get("action")}
                    for mid, job in self.jobs.items()
                    if (run_id is None or job["message"]["run_id"] == run_id)
                    and (role is None or job["message"]["target"] == role)]

    def snapshot(self, run_id):
        with self.journal.lock:
            run = self.runs.get(run_id)
            if run is None:
                raise ValueError("unknown run_id")
            rows = []
            for sid, entry in run["stations"].items():
                jobs = [self.jobs[mid] for mid in entry["children"]]
                finished = all(job["state"] != "pending" for job in jobs)
                state = "acknowledged"
                result = None
                if finished:
                    state = "passed" if all(j["state"] == "done" for j in jobs) else "failed"
                    results = [{"message_id": mid, "state": "done" if j["state"] == "done" else "error",
                                "payload": j["result"]["payload"], "error": j["result"]["error"]}
                               for mid, j in zip(entry["children"], jobs)]
                    try:
                        result = event(run_id, sid, "result", entry["batch_id"], status=state, results=results)
                    except ValueError:
                        state = "failed"
                        results = [{"message_id": mid, "state": "error", "payload": None,
                                    "error": "batch results exceed wire size limit"} for mid in entry["children"]]
                        result = event(run_id, sid, "result", entry["batch_id"], status=state, results=results)
                    result["message_id"] = next_message_id(entry["batch_id"], "result")
                    result["timestamp"] = run["message"]["timestamp"]
                rows.append({"station_id": sid, "state": state, "ack": entry["ack"], "result": result})
            finished = all(row["state"] in ("passed", "failed") for row in rows)
            return {"run_id": run_id, "finished": finished,
                    "status": "running" if not finished else "passed" if all(r["state"] == "passed" for r in rows) else "failed",
                    "stations": rows}

    def verify(self, values):
        self.journal.barrier()
        with self.journal.lock:
            job = self.jobs.get(values["id"])
            if job is None or job["state"] != "pending" or job["owner"] != values["owner"]:
                raise ValueError("job is no longer assigned to this worker")
            return copy.deepcopy(job)

    def execute(self, values):
        # Ask the current majority leader, not the worker's potentially stale local replica.
        job = self.public("POST", "/verify", {"id": values["id"], "owner": self.node_id})
        message, role = job["message"], job["message"]["target"]
        if role not in self.workers:
            raise ValueError("worker lacks role capability")
        with self.worker_locks[role]:
            node = self.workers[role]
            if replay_safe(message):
                time.sleep(self.config.get("simulation_delay_s", 0))
            node.receive(message)
            old = node.results(message["run_id"])
            row = next(r for r in old if r["message_id"] == message["message_id"])
            if row["state"] == "pending" and not replay_safe(message):
                with node.db:
                    fresh = node.db.execute("INSERT OR IGNORE INTO mesh_claims VALUES (?)",
                                            (message["message_id"],)).rowcount
                    if not fresh:
                        node.db.execute("UPDATE inbox SET state='error',error=? WHERE id=?",
                                        ("Execution interrupted; operator reconciliation required", message["message_id"]))
            if job["attempt"] > 1 and role == "executor":
                try:
                    node.station.validator.validate({"action": "retry_test", "retry_count": job["attempt"] - 1},
                                                    node.station.hardware.get_temperature_c())
                    if row["state"] == "pending":
                        node.orchestrator.audit.record(message["run_id"], "agent", "retry",
                                                       f"started attempt {job['attempt']}",
                                                       actor_name=role, message_id=message["message_id"])
                except Exception as exc:
                    with node.db:
                        node.db.execute("UPDATE inbox SET state='error',error=? WHERE id=? AND state='pending'",
                                        (f"Station safety blocked retry: {exc}", message["message_id"]))
            node.tick(message["message_id"])
            row = next(r for r in node.results(message["run_id"]) if r["message_id"] == message["message_id"])
            if row["state"] == "awaiting_approval":
                # No adapter ran; a subsequent local approval may authorize the first attempt.
                with node.db:
                    node.db.execute("DELETE FROM mesh_claims WHERE id=?", (message["message_id"],))
            return {"state": row["state"], "payload": row["payload"], "error": row["error"],
                    "retry_limit": min(MAX_RETRIES, node.station.validator.limits.max_retries,
                                       MAX_RETRIES if job["retry_limit"] is None else job["retry_limit"])
                    if role == "executor" else job["retry_limit"],
                    "audit": [entry for entry in node.audit(message["run_id"])
                              if entry["message_id"] == message["message_id"]]}

    def _dispatch(self, item):
        mid, job = item
        role = job["message"]["target"]
        with self.journal.lock:
            live = self.journal.live.copy()
            assigned = self.assignments[role]
        owner = job["owner"]
        if owner is None:
            preferred = self.stations.get(job["station_id"], assigned)
            candidates = [p for p in sorted(live) if role in self.capabilities[p]]
            owner = preferred if preferred in candidates else assigned if assigned in candidates else next(iter(candidates), None)
        elif replay_safe(job["message"]) and owner not in live:
            owner = assigned
        if owner is None or owner not in live:
            if job["owner"] is not None and not replay_safe(job["message"]):
                result = {"state": "error", "payload": None,
                          "error": "Worker lost during a non-replayable action; operator reconciliation required"}
                self.journal.propose({"op": "complete", "id": mid, "result": result, "completed_at": time.time()})
            return
        if owner != job["owner"]:
            self.journal.propose({"op": "claim", "id": mid, "owner": owner})
        try:
            result = self.journal.call(owner, "/work", {"id": mid}, timeout=3) if owner != self.node_id else self.execute({"id": mid})
        except (OSError, ValueError):
            return
        if result["state"] in ("pending", "awaiting_approval"):
            if result != job["result"]:
                self.journal.propose({"op": "waiting", "id": mid, "result": result})
            return
        self.journal.propose({"op": "complete", "id": mid, "result": result, "completed_at": time.time()})

    def schedule(self):
        while not self.stop.is_set():
            try:
                with self.journal.lock:
                    leader = self.journal.mode == "leader"
                if leader:
                    self.journal.barrier()
                    with self.journal.lock:
                        live = self.journal.live.copy()
                        changes = {}
                        for role, peer in self.assignments.items():
                            candidates = [p for p in sorted(live) if role in self.capabilities[p]]
                            if peer not in live and candidates:
                                changes[role] = candidates[0]
                    if changes:
                        self.journal.propose({"op": "assign", "roles": changes})
                    with self.journal.lock:
                        pending = [(mid, copy.deepcopy(j)) for mid, j in self.jobs.items()
                                   if j["state"] == "pending" and j["ready_at"] <= time.time()]
                    with ThreadPoolExecutor(max_workers=8) as pool:
                        list(pool.map(self._dispatch, pending))
            except (OSError, ValueError):
                pass
            self.stop.wait(0.08)

    def public(self, method, path, body=None):
        with self.journal.lock:
            leader, mode = self.journal.leader, self.journal.mode
        if mode != "leader":
            if not leader or leader == self.node_id:
                raise Unavailable("election in progress; retry any live peer")
            return self.journal.call(leader, path, body if method == "POST" else None, timeout=3)
        # Mutations perform their own admission/verification barrier or commit
        # a proposal. Do not queue a second identical quorum round for them.
        if method == "GET":
            self.journal.barrier()
        url, query = urlsplit(path), parse_qs(urlsplit(path).query)
        run_id, role = query.get("run_id", [None])[0], query.get("role", [None])[0]
        if url.path.startswith("/role/"):
            parts = url.path.split("/", 3)
            role = parts[2]
            if role not in ROLES or len(parts) != 4:
                raise ValueError("unknown role endpoint")
            endpoint = "/" + parts[3]
            if method == "POST" and endpoint == "/messages" and role == "executor":
                return self.submit(body, "pipeline")
            if method == "GET":
                if endpoint == "/health":
                    owner = self.assignments[role]
                    if owner not in self.journal.live:
                        raise Unavailable("role owner is recovering")
                    return {"role": role, "status": "ready", "node_id": owner}
                if endpoint == "/selftest":
                    owner = self.assignments[role]
                    fault = query.get("simulated_fault", ["none"])[0]
                    if owner == self.node_id:
                        return self_test(role, self.workers[role].station, fault)
                    from urllib.parse import urlencode
                    return self.journal.call(owner, "/selftest?" + urlencode({"role": role, "simulated_fault": fault}), timeout=2)
                if endpoint == "/results":
                    return self.results(run_id, role)
                if endpoint == "/deliveries":
                    return []  # Mesh stages use replicated jobs, not legacy HTTP outbox receipts.
                if endpoint == "/longrun":
                    owner = self.assignments[role]
                    if owner == self.node_id:
                        return self.workers[role].longruns()
                    return self.journal.call(owner, "/longrun?role=" + role, timeout=3)
                if endpoint == "/audit":
                    run = query.get("run", [None])[0]
                    approver = query.get("approver", [None])[0]
                    return [entry for job in self.state()["jobs"] if job["message"]["target"] == role
                            for entry in (job["result"] or {}).get("audit", [])
                            if (not run or entry["run_id"] == run) and (not approver or entry["approver"] == approver)]
            raise ValueError("unknown role endpoint")
        if method == "POST":
            if url.path == "/messages":
                return self.submit(body, "pipeline")
            if url.path == "/batches":
                return self.submit(body, "batch")
            if url.path == "/roles":
                return self.assign(body)
            if url.path == "/verify":
                return self.verify(body)
        else:
            if url.path == "/cluster":
                return self.state(summary=query.get("summary") == ["1"])
            if url.path == "/results":
                return self.results(run_id, role)
            if url.path.startswith("/runs/"):
                return self.snapshot(unquote(url.path[6:]))
            if url.path == "/stations":
                with self.journal.lock:
                    live = self.journal.live.copy()
                return [{"station_id": sid, "url": self.journal.members[peer][0],
                         "status": "ready" if peer in live else "unreachable"}
                        for sid, peer in self.stations.items()]
            if url.path == "/audit":
                return [entry for job in self.state()["jobs"] for entry in (job["result"] or {}).get("audit", [])
                        if run_id is None or entry["run_id"] == run_id]
        raise ValueError("unknown mesh endpoint")

    def start(self):
        self.threads = [threading.Thread(target=target, daemon=True)
                        for target in (self.journal.work, self.schedule)]
        for thread in self.threads:
            thread.start()

    def close(self):
        self.stop.set()
        self.journal.stop.set()
        for thread in self.threads:
            thread.join()
        for node in self.workers.values():
            node.db.close()
        self.journal.close()


def handler_for(mesh):
    class MeshHandler(Handler):
        audit = mesh.audit

        def reply(self, status, value):
            try:
                super().reply(status, value)
            except OSError:
                pass  # The caller may have timed out or been killed during failover.

        def handle_request(self, post):
            try:
                if post:
                    limit = MAX_RPC_BYTES if self.path.startswith("/raft/") else MAX_MESSAGE_BYTES
                    length = int(self.headers.get("Content-Length", "0"))
                    if self.headers.get("Transfer-Encoding") or not 0 < length <= limit:
                        raise ValueError("invalid message size or framing")
                    raw = self.rfile.read(length)
                    if len(raw) != length:
                        raise ValueError("incomplete body")
                    body = json.loads(raw, parse_constant=lambda _: (_ for _ in ()).throw(ValueError("non-finite JSON")))
                    if not isinstance(body, dict):
                        raise ValueError("expected JSON object")
                    if self.path == "/raft/vote":
                        result = mesh.journal.vote_for(body)
                    elif self.path == "/raft/append":
                        result = mesh.journal.append(body)
                    elif self.path == "/work":
                        result = mesh.execute(body)
                    else:
                        result = mesh.public("POST", self.path, body)
                elif self.path == "/health":
                    result = {"status": "ready", "version": 1, "node_id": mesh.node_id,
                              "leader": mesh.journal.leader, "roles": mesh.assignments}
                elif self.path.startswith("/selftest"):
                    query = parse_qs(urlsplit(self.path).query)
                    role = query.get("role", ["executor"])[0]
                    if role not in mesh.workers:
                        raise ValueError("unsupported role")
                    result = self_test(role, mesh.workers[role].station, query.get("simulated_fault", ["none"])[0])
                elif urlsplit(self.path).path == "/longrun":
                    role = parse_qs(urlsplit(self.path).query).get("role", ["executor"])[0]
                    if role not in mesh.workers:
                        raise ValueError("unsupported role")
                    result = mesh.workers[role].longruns()
                else:
                    result = mesh.public("GET", self.path)
                self.reply(200, result)
            except (Unavailable, OSError) as exc:
                self.reply(503, {"error": str(exc), "retry": "use any live configured peer"})
            except (ValueError, TypeError, KeyError, UnicodeError, RecursionError) as exc:
                self.reply(400, {"error": str(exc)})
    return MeshHandler


def main(argv=None):
    parser = argparse.ArgumentParser(prog="teststation peer", description=__doc__)
    parser.add_argument("--node-id", required=True)
    parser.add_argument("--config", default="config/mesh.json")
    parser.add_argument("--data-dir", default="data/mesh")
    parser.add_argument("--host", help="listener bind address (default: this peer's configured host)")
    args = parser.parse_args(argv)
    config = json.loads(Path(args.config).read_text(encoding="utf-8"))
    mesh = Mesh(args.node_id, config, Path(args.data_dir) / args.node_id)
    address = urlsplit(mesh.journal.members[args.node_id][0])
    server = Server((args.host or address.hostname, address.port or 80), handler_for(mesh))
    mesh.start()
    print(f"peer {args.node_id} listening on {server.server_address}; majority={mesh.journal.majority}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        mesh.close()


if __name__ == "__main__":
    main()
