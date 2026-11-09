"""Batch payloads inside the unchanged v1 envelope; bounded HTTP and JSONL audit."""
import json
import math
import os
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import urllib.request

from .contract import MAX_MESSAGE_BYTES, envelope, validate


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


class Handler(BaseHTTPRequestHandler):
    """Subclasses implement get/post. Every rejected request gets an audit row."""
    def setup(self):
        super().setup()
        self.connection.settimeout(3)

    def log_message(self, *args):
        pass

    def reply(self, status, value):
        raw = json.dumps(value, allow_nan=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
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
