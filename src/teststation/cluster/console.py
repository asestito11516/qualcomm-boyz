"""Live cluster observations and a bounded, recoverable operator failover test."""
from concurrent.futures import ThreadPoolExecutor
import copy
from datetime import datetime, timezone
import threading
import time
import uuid

from .contract import ROLES, envelope
from .mesh import mesh_request, replay_safe
from .protocol import batch, station_endpoints, station_request


class ConsoleError(ValueError):
    def __init__(self, message, status=409):
        super().__init__(message)
        self.status = status


class ClusterConsole:
    def __init__(self, members, controller=None, labels=None):
        self.members = members
        self.endpoints = station_endpoints(members)
        self.controller = controller
        self.labels = labels or {}
        self.lock, self.refresh_lock = threading.RLock(), threading.Lock()
        self.stop = threading.Event()
        self.cached, self.last_state, self.events = None, None, []
        self.refreshed, self.sequence = 0, 0
        self.demo, self.thread = None, None

    def label(self, node):
        return self.labels.get(node, node)

    def event(self, kind, message, **details):
        with self.lock:
            self.sequence += 1
            self.events.append({"id": self.sequence, "kind": kind, "message": message,
                                "timestamp": datetime.now(timezone.utc).isoformat(), **details})
            self.events = self.events[-60:]

    def _probe(self, item):
        node, urls = item
        row = {"id": node, "label": self.label(node), "url": urls[0], "online": False}
        try:
            url, health = station_request(urls, "/health", timeout=0.7)
            if not isinstance(health, dict) or health.get("node_id") != node or health.get("status") != "ready":
                raise ValueError("peer identity/readiness mismatch")
            row.update(online=True, url=url)
        except (OSError, ValueError) as exc:
            row["error"] = str(exc)
        return row

    def snapshot(self, force=False):
        with self.refresh_lock:
            if not force and self.cached and time.monotonic() - self.refreshed < 0.8:
                with self.lock:
                    return self._response()
            with ThreadPoolExecutor(max_workers=len(self.members) + 1) as pool:
                future = pool.submit(mesh_request, self.members, "/cluster?summary=1", timeout=5)
                nodes = list(pool.map(self._probe, self.endpoints.items()))
                try:
                    state, error = future.result(), None
                except (OSError, ValueError) as exc:
                    state, error = None, str(exc)
            with self.lock:
                previous = self.cached
                online = sum(node["online"] for node in nodes)
                required = len(self.members) // 2 + 1
                if previous:
                    old_nodes = {node["id"]: node for node in previous["nodes"]}
                    for node in nodes:
                        old = old_nodes.get(node["id"])
                        if old and old["online"] != node["online"]:
                            self.event("node_online" if node["online"] else "node_offline",
                                       f"{node['label']} {'rejoined the cluster' if node['online'] else 'is offline'}",
                                       node_id=node["id"])
                    if previous["has_quorum"] != bool(state):
                        self.event("quorum_restored" if state else "quorum_lost",
                                   "A majority is available; work can continue" if state else
                                   f"Waiting for a confirmed majority ({online}/{required} peers reachable)")
                if state:
                    if self.last_state:
                        if state["leader"] != self.last_state["leader"]:
                            self.event("leader_elected", f"{self.label(state['leader'])} elected coordinator "
                                       f"after {self.label(self.last_state['leader'])}", node_id=state["leader"], term=state["term"])
                        for role, owner in state["roles"].items():
                            old = self.last_state["roles"].get(role)
                            if old != owner:
                                self.event("role_changed", f"{role.replace('_', ' ')} moved from "
                                           f"{self.label(old)} to {self.label(owner)}", role=role, node_id=owner)
                    else:
                        self.event("connected", f"Connected to {online} peers; {self.label(state['leader'])} is coordinator")
                    self.last_state = state
                known = state or self.last_state or {}
                roles = known.get("roles", {})
                for node in nodes:
                    node["roles"] = [role for role, owner in roles.items() if owner == node["id"]]
                    node["coordinator"] = bool(state and state["leader"] == node["id"])
                    node["capabilities"] = known.get("capabilities", {}).get(node["id"], [])
                jobs = known.get("jobs", [])
                self.cached = {"enabled": True, "checked_at": datetime.now(timezone.utc).isoformat(),
                               "has_quorum": bool(state), "required": required, "online": online,
                               "total": len(nodes), "nodes": nodes, "roles": roles, "roles_stale": not bool(state),
                               "leader": state["leader"] if state else None,
                               "term": state["term"] if state else None,
                               "commit_index": state["commit_index"] if state else None,
                               "completed": known.get("completed", sum(j["state"] == "done" for j in jobs)),
                               "pending": known.get("pending", sum(j["state"] == "pending" for j in jobs)),
                               "can_test_failover": self.controller is not None,
                               "status": ("healthy" if online == len(nodes) else "degraded") if state else
                                         "electing" if online >= required else "paused", "error": error}
                self.refreshed = time.monotonic()
                return self._response()

    def _response(self):
        return copy.deepcopy({**self.cached, "events": self.events, "demo": self.demo})

    def assign(self, values):
        role, node = values.get("role"), values.get("node_id")
        if not isinstance(role, str) or not isinstance(node, str) or role not in ROLES or node not in self.members:
            raise ConsoleError("Choose a known role and peer", 400)
        state = self.snapshot(force=True)
        with self.lock:
            if self.demo and self.demo["status"] == "running":
                raise ConsoleError("Wait for the failover test to finish before assigning roles")
        peer = next(n for n in state["nodes"] if n["id"] == node)
        if not state["has_quorum"] or not peer["online"]:
            raise ConsoleError("A connected majority and an online target peer are required")
        if role not in peer["capabilities"]:
            raise ConsoleError("This peer cannot perform that role", 400)
        ack = mesh_request(self.members, "/roles", {"role": role, "node_id": node}, timeout=5)
        return {**ack, "cluster": self.snapshot(force=True)}

    def start_failover(self, node):
        if self.controller is None:
            raise ConsoleError("Start with python start.py to enable managed failover tests", 400)
        state = self.snapshot(force=True)
        if node not in self.members:
            raise ConsoleError("Unknown peer", 400)
        if not state["has_quorum"] or state["online"] - 1 < state["required"]:
            raise ConsoleError("This test would lose the majority. Restore the other peers first.")
        if not next(n["online"] for n in state["nodes"] if n["id"] == node):
            raise ConsoleError("That peer is already offline")
        with self.lock:
            if self.demo and self.demo["status"] == "running":
                raise ConsoleError("A failover test is already running")
            if (self.last_state.get("pending_non_replayable") or
                    any(j["state"] == "pending" and not replay_safe(j["message"])
                        for j in self.last_state.get("jobs", []))):
                raise ConsoleError("Finish pending pin/approval work before running a failover test")
            token = uuid.uuid4().hex[:10]
            self.demo = {"id": token, "status": "running", "phase": "starting", "node_id": node,
                         "previous_leader": state["leader"], "run_id": "failover-" + token,
                         "batch_id": "failover-batch-" + token, "error": None}
            self.thread = threading.Thread(target=self._failover, args=(node, token), daemon=True)
            self.thread.start()
            return copy.deepcopy(self.demo)

    def _demo_update(self, **values):
        with self.lock:
            self.demo.update(values)

    def _until(self, function, timeout):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline and not self.stop.is_set():
            try:
                value = function()
            except OSError:
                # A dropped observation during an election is not proof that
                # the workload failed. Keep checking within the same deadline.
                value = None
            if value:
                return value
            self.stop.wait(0.4)
        raise RuntimeError("Test cancelled" if self.stop.is_set() else "Timed out waiting for cluster recovery")

    def _failover(self, node, token):
        restore_needed, succeeded, error = False, False, None
        try:
            run_id, batch_id = "failover-" + token, "failover-batch-" + token
            mesh_request(self.members, "/messages", envelope("before-" + run_id, "executor", {"trace": []}), timeout=10)
            # The controller arms independent automatic recovery BEFORE stopping
            # a peer, so closing this web app cannot strand the board offline.
            restore_needed = True
            self.controller.control(node, "failover")
            paused_at = time.monotonic()
            self.event("test_started", f"Temporarily stopped {self.label(node)}; automatic recovery is armed", node_id=node)
            self._demo_update(phase="electing")
            def recovered():
                state = self.snapshot(force=True)
                offline = not next(n["online"] for n in state["nodes"] if n["id"] == node)
                return state if offline and state["has_quorum"] and state["leader"] != node else None
            state = self._until(recovered, 20)
            self._demo_update(phase="running_without_peer", new_leader=state["leader"])
            survivors = {p: urls for p, urls in self.members.items() if p != node}
            mesh_request(survivors, "/messages", envelope(run_id, "executor", {"trace": []}), timeout=10)
            mesh_request(survivors, "/batches", batch(batch_id, "*", [{"action": "simulate_dut"}]), timeout=10)
            self.event("test_work_submitted", "Submitted a new pipeline and parallel batch while the peer is offline")
            def complete():
                rows = mesh_request(survivors, "/results?run_id=" + run_id, timeout=3)
                report = next((r for r in rows if r["role"] == "reasoner_reporter" and r["state"] == "done"), None)
                result = mesh_request(survivors, "/runs/" + batch_id, timeout=3)
                return (report, result) if report and result["finished"] else None
            report, result = self._until(complete, 30)
            observed = self.snapshot(force=True)
            if (report["payload"].get("trace") != list(ROLES) or result["status"] != "passed"
                    or next(n["online"] for n in observed["nodes"] if n["id"] == node)):
                raise RuntimeError("Work completed, but completion with the peer offline was not verified")
            self._demo_update(phase="verified", pipeline_passed=True, batch_passed=True,
                              trace=report["payload"]["trace"], worker=report["node_id"])
            self.event("test_verified", f"Both workflows finished with {self.label(node)} offline; "
                       f"{self.label(observed['leader'])} coordinated the surviving peers", node_id=node)
            self.stop.wait(max(0, 8 - (time.monotonic() - paused_at)))
            succeeded = True
        except Exception as exc:
            error = str(exc)
            self.event("test_error", error)
        finally:
            if restore_needed:
                self._demo_update(phase="restoring")
                try:
                    self.controller.control(node, "start")
                    # Confirm liveness independently even if the web app is closing.
                    deadline = time.monotonic() + 10
                    while time.monotonic() < deadline:
                        if self._probe((node, self.endpoints[node]))["online"]:
                            break
                        time.sleep(0.3)
                    else:
                        raise RuntimeError("Peer has not rejoined yet; its automatic recovery timer remains armed")
                    self.event("test_restored", f"Restored {self.label(node)}; peer is online", node_id=node)
                except Exception as exc:
                    error, succeeded = str(exc), False
                    self.event("test_error", error)
            self._demo_update(status="passed" if succeeded else "error", phase="complete", error=error)
            with self.lock:
                self.refreshed = 0

    def close(self):
        self.stop.set()
        if self.thread and self.thread.is_alive():
            self.thread.join(timeout=15)
