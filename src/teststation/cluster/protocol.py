"""Batch payloads inside the unchanged v1 envelope; bounded HTTP and JSONL audit."""
import json
import gzip
import math
import os
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import urllib.request
from urllib.error import HTTPError
from urllib.parse import quote, urlsplit

from .contract import MAX_MESSAGE_BYTES, ROLES, envelope, next_message_id, validate


def positive(value):
    value = float(value)
    if not math.isfinite(value) or value <= 0:
        raise ValueError("timeout must be finite and positive")
    return value


def identifier(value):
    if not isinstance(value, str) or not 1 <= len(value) <= 128:
        raise ValueError("invalid station ID")
    return value


def decode(raw):
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError("duplicate JSON key")
            result[key] = value
        return result
    def constant(value):
        raise ValueError("non-finite JSON number")
    return json.loads(raw, object_pairs_hook=pairs, parse_constant=constant)


MAX_RESPONSE_BYTES = 8 * 1024 * 1024  # Run snapshots contain several bounded envelopes.


def request(url, message=None, timeout=2):
    data = None if message is None else json.dumps(message, allow_nan=False).encode()
    if data is not None and len(data) > MAX_MESSAGE_BYTES:
        raise ValueError("message exceeds size limit")
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
    # Lab node addresses must not be routed through a workstation's HTTP proxy.
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=timeout) as response:
        raw = response.read(MAX_RESPONSE_BYTES + 1)
        if len(raw) > MAX_RESPONSE_BYTES:
            raise ValueError("response exceeds size limit")
        try:
            return decode(raw)
        except (RecursionError, UnicodeError) as exc:
            raise ValueError("invalid JSON response") from exc


def station_endpoints(stations):
    """Normalize one or more ordered HTTP addresses per station ID."""
    if not isinstance(stations, dict):
        raise ValueError("stations must map station IDs to HTTP addresses")
    endpoints = {}
    for sid, addresses in stations.items():
        identifier(sid)
        if isinstance(addresses, str):
            addresses = [addresses]
        if not isinstance(addresses, list) or not addresses:
            raise ValueError("each station must have at least one address")
        for address in addresses:
            if not isinstance(address, str):
                raise ValueError("station endpoints must be http://host:port")
            url = urlsplit(address)
            if (url.scheme != "http" or not url.hostname or url.username is not None
                    or url.query or url.fragment or url.path not in ("", "/") or url.port == 0):
                raise ValueError("station endpoints must be http://host:port")
        endpoints[sid] = tuple(dict.fromkeys(address.rstrip("/") for address in addresses))
    return endpoints


class MeshRoleEndpoints(tuple):
    """Role view over a complete peer list; addresses survive role movement."""
    def __new__(cls, members, role):
        normalized = station_endpoints(members)
        value = super().__new__(cls, [url + "/role/" + role for urls in normalized.values() for url in urls])
        value.members, value.role = members, role
        return value


def cluster_endpoints(config):
    if "mesh" in config:
        return {role: MeshRoleEndpoints(config["mesh"], role) for role in ROLES}
    addresses = {}
    for role in ROLES:
        if role not in config:
            continue
        settings = config[role]
        alternates = settings.get("alternate_hosts", [])
        if not isinstance(alternates, list):
            raise ValueError(f"{role} alternate_hosts must be a list of hostnames or IPv4 addresses")
        hosts = [settings["host"], *alternates]
        if any(not isinstance(host, str) or not host or any(c in host for c in "/:@?#")
               or any(c.isspace() for c in host) for host in hosts):
            raise ValueError(f"{role} requires hostnames or IPv4 addresses")
        addresses[role] = [f"http://{host}:{settings['port']}" for host in hosts]
    return station_endpoints(addresses)


def station_request(endpoints, path, message=None, timeout=2):
    """Try alternate interfaces on transport failure within a shared time budget."""
    if isinstance(endpoints, MeshRoleEndpoints):
        from .mesh import mesh_request
        # A role view performs a quorum read and may proxy through another peer;
        # the legacy one-hop health timeout is too short during active batches.
        answer = mesh_request(endpoints.members, "/role/" + endpoints.role + path, message, max(3, timeout))
        return endpoints[0], answer
    if isinstance(endpoints, str):
        endpoints = (endpoints,)
    deadline = time.monotonic() + timeout
    for index, endpoint in enumerate(endpoints):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("station request timed out")
        try:
            reply = request(endpoint + path, message, remaining / (len(endpoints) - index))
            return endpoint, reply
        except HTTPError:
            raise  # An HTTP rejection is a protocol outcome, not a link failure.
        except OSError:
            if index == len(endpoints) - 1:
                raise


def result_path(run_id):
    return "/result?run_id=" + quote(run_id, safe="")


def check_pending(message, run_id, station_id):
    if message.get("pending") is not True or message != {
            "pending": True, "run_id": run_id, "station_id": station_id}:
        raise ValueError("invalid pending response identity")


def check_result(payload):
    results = payload.get("results")
    if (set(payload) != {"kind", "station_id", "batch_message_id", "status", "results"}
            or not isinstance(results, list) or not 1 <= len(results) <= 16):
        raise ValueError("invalid result fields")
    batch_id = identifier(payload["batch_message_id"])
    for index, row in enumerate(results):
        if (not isinstance(row, dict) or row.get("state") not in ("done", "error")
                or row.get("message_id") != next_message_id(batch_id, str(index))
                or (row["state"] == "done" and not isinstance(row.get("payload"), dict))
                or (row["state"] == "error" and not isinstance(row.get("error"), str))):
            raise ValueError("invalid command result")
    status = "failed" if any(row["state"] == "error" for row in results) else "passed"
    if status != payload["status"]:
        raise ValueError("result status disagrees with command results")


def batch(run_id, station_id, commands, message_id=None):
    return envelope(run_id, "executor", {"kind": "batch", "station_id": station_id,
                    "commands": commands}, message_id=message_id)


def event(run_id, station_id, kind, batch_id, **values):
    return envelope(run_id, "monitor", {"kind": kind, "station_id": station_id,
                    "batch_message_id": batch_id, **values}, source="executor")


def check(message, kind, target):
    validate(message)
    payload = message["payload"]
    if message["target"] != target or payload.get("kind") != kind:
        raise ValueError("unexpected message type or direction")
    identifier(payload.get("station_id"))
    return payload


class Audit:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.Lock()

    def write(self, event, **values):
        row = {"timestamp": datetime.now(timezone.utc).isoformat(), "event": event, **values}
        with self.lock, self.path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(row, allow_nan=False) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
            # Mirror useful audit events to the shell; keep polling chatter quiet.
            label = {
                "batch_started": "BATCH", "batch_accepted": "RECEIVED", "ack": "ACK",
                "result": "RESULT", "batch_result": "RESULT_READY",
                "batch_finished": "BATCH_FINISHED", "rejected": "REJECTED",
                "unreachable": "UNREACHABLE", "run_timeout": "TIMEOUT",
                "coordinator_error": "ERROR",
            }.get(event)
            if label:
                fields = [f"[{row['timestamp']}]", label]
                for key in ("station_id", "run_id", "status", "reason"):
                    if key in values:
                        fields.append(f"{key}={values[key]}")
                payload = values.get("message", {}).get("payload", {})
                if "status" in payload:
                    fields.append(f"status={payload['status']}")
                try:
                    print(" ".join(fields).replace("\r", "\\r").replace("\n", "\\n"), flush=True)
                except (OSError, ValueError):
                    pass  # A closed/unavailable console must not disrupt networking.


class Server(ThreadingHTTPServer):
    daemon_threads = True
    # UI refreshes, workers and Raft peers connect in bursts. The default queue
    # of five drops connections before a handler can accept them.
    request_queue_size = 128


class Handler(BaseHTTPRequestHandler):
    """Subclasses implement get/post. Every rejected request gets an audit row."""
    def setup(self):
        super().setup()
        self.connection.settimeout(3)

    def log_message(self, *args):
        pass

    def reply(self, status, value):
        raw = json.dumps(value, allow_nan=False).encode()
        compressed = len(raw) > 4096 and "gzip" in self.headers.get("Accept-Encoding", "").split(",")
        if compressed:
            raw = gzip.compress(raw, compresslevel=1)
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        if compressed:
            self.send_header("Content-Encoding", "gzip")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        self.handle_request(False)

    def do_POST(self):
        self.handle_request(True)

    def handle_request(self, post):
        try:
            if post:
                length = int(self.headers.get("Content-Length", "0"))
                if self.headers.get("Transfer-Encoding") or not 0 < length <= MAX_MESSAGE_BYTES:
                    raise ValueError("invalid message size or framing")
                raw = self.rfile.read(length)
                if len(raw) != length:
                    raise ValueError("incomplete message")
                result = self.post(decode(raw))
            else:
                result = self.get()
            self.reply(200, result)
        except (ValueError, TypeError, KeyError, UnicodeError, RecursionError, OSError) as exc:
            self.close_connection = True
            self.audit.write("rejected", path=self.path, reason=str(exc))
            try:
                self.reply(400, {"error": str(exc)})
            except OSError:
                pass
