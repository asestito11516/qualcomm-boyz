"""Bounded, shared reads for UI polling; never used to authorize an action."""
import copy
import threading
import time
from urllib.parse import parse_qs, urlsplit

from .consensus import Unavailable, rpc
from .mesh import mesh_request
from .protocol import station_request


class MeshObservations:
    def __init__(self, members, console, ttl=1.0):
        self.members, self.console, self.ttl = members, console, ttl
        self.lock = threading.Lock()
        self.entries = {}

    def _cached(self, key, load):
        with self.lock:
            entry = self.entries.setdefault(key, {"lock": threading.Lock(), "expires": 0})
        # Waiting readers share the result instead of starting another quorum round.
        with entry["lock"]:
            if time.monotonic() >= entry["expires"]:
                try:
                    entry["value"], entry["error"] = load(), None
                except (OSError, ValueError) as exc:
                    entry["value"], entry["error"] = None, exc
                entry["expires"] = time.monotonic() + self.ttl
            if entry["error"] is not None:
                raise entry["error"]
            return copy.deepcopy(entry["value"])

    def request(self, endpoints, path, timeout=5):
        role = endpoints.role
        if path == "/results":
            rows = self._cached("results", lambda: mesh_request(self.members, "/results", timeout=5))
            return endpoints[0], [row for row in rows if row["role"] == role]
        parsed = urlsplit(path)
        if parsed.path not in ("/health", "/selftest", "/longrun"):
            return station_request(endpoints, path, timeout=timeout)
        state = self.console.snapshot()
        owner = state["roles"].get(role)
        peer = next((p for p in state["nodes"] if p["id"] == owner), None)
        if not state["has_quorum"] or not peer or not peer["online"]:
            raise Unavailable("role owner or confirmed majority unavailable")
        if parsed.path == "/health":
            return peer["url"], {"role": role, "status": "ready", "node_id": owner}
        if parsed.path == "/longrun":
            from urllib.parse import urlencode
            url = peer["url"] + "/longrun?" + urlencode({"role": role})
            return peer["url"], self._cached((owner, role, "longrun"), lambda: rpc(url, timeout=3))
        fault = parse_qs(parsed.query).get("simulated_fault", ["none"])[0]
        # Self-tests read the actual owner's sensors, without another quorum RPC.
        # Fault previews are not cached: arbitrary input must not grow the cache.
        from urllib.parse import urlencode
        url = peer["url"] + "/selftest?" + urlencode({"role": role, "simulated_fault": fault})
        load = lambda: rpc(url, timeout=3)
        answer = self._cached((owner, role), load) if fault == "none" else load()
        return peer["url"], answer

    def audit(self, run_id=None, approver=None):
        entries = self._cached("audit", lambda: mesh_request(self.members, "/audit", timeout=5))
        return [entry for entry in entries if (not run_id or entry["run_id"] == run_id)
                and (not approver or entry["approver"] == approver)]
