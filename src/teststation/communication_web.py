"""Presentation adapter for the station coordinator and four-role demo.

Protocol validation, batch admission, execution, liveness, and run logging stay
in the unchanged cluster services. The browser uses same-origin Flask routes
so a coordinator on another UNO Q does not require CORS changes.
"""
from datetime import datetime, timezone
from functools import wraps
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import json
from urllib.error import HTTPError
from urllib.parse import quote, urlsplit
import uuid

from flask import Blueprint, current_app, jsonify, request

from .cluster.contract import ROLES
from .cluster.console import ConsoleError
from .cluster.protocol import batch, cluster_endpoints, request as network_request, station_request

communication = Blueprint("communication", __name__, url_prefix="/api/communication")


def now():
    return datetime.now(timezone.utc).isoformat()


def coordinator_url(body=None):
    if current_app.config.get("MESH_MEMBERS"):
        return request.host_url.rstrip("/") + "/_mesh"
    value = request.args.get("coordinator") if body is None else body.get("coordinator")
    if not isinstance(value, str):
        raise ValueError("Enter the coordinator URL, for example http://station-1.local:9200.")
    parsed = urlsplit(value.strip())
    if (parsed.scheme != "http" or not parsed.hostname or parsed.username or parsed.password
            or parsed.query or parsed.fragment or parsed.path not in ("", "/")):
        raise ValueError("Use a coordinator address in the form http://hostname:port.")
    parsed.port  # Reject malformed port numbers before making a request.
    return value.strip().rstrip("/")


def json_body():
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        raise ValueError("Expected a JSON object.")
    return body


def coordinator_request(url, path, message=None, timeout=5):
    members = current_app.config.get("MESH_MEMBERS")
    if members:
        from .cluster.mesh import mesh_request
        if path == "/health":
            mesh_request(members, "/cluster", timeout=timeout)
            return {"status": "ready", "version": 1}
        return mesh_request(members, path, message, timeout=timeout)
    return network_request(url + path, message, timeout=timeout)


@communication.get("/connection")
def connection():
    managed = bool(current_app.config.get("MESH_MEMBERS"))
    return jsonify(managed=managed, coordinator=coordinator_url() if managed else None)


def api_errors(function):
    @wraps(function)
    def wrapped(*args, **kwargs):
        try:
            return function(*args, **kwargs)
        except ConsoleError as exc:
            return jsonify(error=str(exc)), exc.status
        except HTTPError as exc:
            with exc:
                detail = exc.read(4096).decode("utf-8", errors="replace")
            return jsonify(error=f"Coordinator returned HTTP {exc.code}: {detail}", upstream_status=exc.code), 502
        except ValueError as exc:
            return jsonify(error=str(exc)), 400
        except (OSError, TimeoutError) as exc:
            return jsonify(error="Could not reach the coordinator. Check its address and that the services are running.",
                           detail=str(exc)), 502
    return wrapped


@communication.get("/distributed")
@api_errors
def distributed_status():
    console = current_app.extensions.get("cluster_console")
    return jsonify(console.snapshot() if console else {"enabled": False})


@communication.post("/distributed/roles")
@api_errors
def distributed_assign():
    console = current_app.extensions.get("cluster_console")
    if console is None:
        raise ConsoleError("Start the distributed peer launcher to assign roles", 400)
    return jsonify(console.assign(json_body()))


@communication.post("/distributed/failover")
@api_errors
def distributed_failover():
    console = current_app.extensions.get("cluster_console")
    if console is None:
        raise ConsoleError("Start the distributed peer launcher to test failover", 400)
    node = json_body().get("node_id")
    if not isinstance(node, str):
        raise ConsoleError("Choose a peer to test", 400)
    return jsonify(console.start_failover(node)), 202


@communication.get("/stations")
@api_errors
def stations():
    url = coordinator_url()
    health = coordinator_request(url, "/health", timeout=4)
    if not isinstance(health, dict) or health.get("status") != "ready" or health.get("version") != 1:
        raise ValueError("The address did not return a ready v1 coordinator.")
    discovered = coordinator_request(url, "/stations", timeout=5)
    if not isinstance(discovered, list) or any(
        not isinstance(row, dict) or not isinstance(row.get("station_id"), str)
        or row.get("status") not in ("ready", "unreachable") or not isinstance(row.get("url"), str)
        for row in discovered
    ):
        raise ValueError("The coordinator returned an invalid station list.")
    return jsonify(coordinator=url, checked_at=now(), stations=sorted(discovered, key=lambda row: row["station_id"]))


@communication.post("/batches")
@api_errors
def submit_batch():
    body = json_body()
    url = coordinator_url(body)
    scenario = body.get("scenario", "success")
    if scenario not in ("success", "failure"):
        raise ValueError("Choose success or failure.")
    run_id = "web-demo-" + uuid.uuid4().hex
    # Both requests take the existing policy/executor path. The second is an
    # intentionally unknown action, demonstrating delivery of a real rejection.
    action = "simulate_dut" if scenario == "success" else "no_such_action"
    message = batch(run_id, "*", [{"action": action}])
    submitted_at = now()
    snapshot = coordinator_request(url, "/batches", message, timeout=5)
    return jsonify(coordinator=url, scenario=scenario, submitted_at=submitted_at, request=message, run=snapshot), 202


@communication.get("/runs/<run_id>")
@api_errors
def run_status(run_id):
    url = coordinator_url()
    return jsonify(coordinator_request(url, "/runs/" + quote(run_id, safe=""), timeout=5))


@communication.post("/rejection-check")
@api_errors
def rejection_check():
    url = coordinator_url(json_body())
    sent = {"broken": True}
    try:
        response = coordinator_request(url, "/messages", sent, timeout=5)
    except HTTPError as exc:
        with exc:
            raw = exc.read(4096).decode("utf-8", errors="replace")
        try:
            response = json.loads(raw)
        except ValueError:
            response = {"error": raw}
        if exc.code != 400:
            return jsonify(error=f"Expected HTTP 400; coordinator returned HTTP {exc.code}.", response=response), 502
        return jsonify(rejected=True, http_status=400, checked_at=now(), sent=sent, response=response)
    return jsonify(rejected=False, http_status=200, checked_at=now(), sent=sent, response=response)


@communication.get("/pipeline/<run_id>")
def pipeline(run_id):
    path = Path(current_app.config["COMMUNICATION_CLUSTER_CONFIG"])
    try:
        members = current_app.config.get("MESH_MEMBERS")
        if members:
            from .cluster.mesh import mesh_request
            rows = mesh_request(members, "/results?run_id=" + quote(run_id, safe=""), timeout=5)
            console = current_app.extensions.get("cluster_console")
            roles = []
            for role in ROLES:
                matches = [r for r in rows if r["role"] == role]
                result = matches[-1] if matches else None
                roles.append({"role": role, "online": True, "result": result, "deliveries": [],
                              "node_label": console.label(result["node_id"]) if result and console else None})
            reporter = roles[-1]["result"]
            verified = bool(reporter and reporter["state"] == "done"
                            and reporter["payload"].get("trace") == list(ROLES))
            return jsonify(run_id=run_id, mode="distributed", roles=roles, verified=verified)
        endpoints = (cluster_endpoints({"mesh": members}) if members else
                     cluster_endpoints(json.loads(path.read_text(encoding="utf-8"))) if path.is_file() else {})
    except (OSError, ValueError, KeyError) as exc:
        return jsonify(error=f"Could not read the communication cluster: {exc}"), 502 if members else 500

    def inspect(role):
        urls = endpoints.get(role)
        status = {"role": role, "online": False, "result": None, "deliveries": []}
        if not urls:
            return {**status, "error": "Role missing from cluster.json"}
        try:
            query = "?run_id=" + quote(run_id, safe="")
            _, rows = station_request(urls, "/results" + query, timeout=1)
            _, deliveries = station_request(urls, "/deliveries" + query, timeout=1)
        except HTTPError as exc:
            with exc:
                return {**status, "error": f"Node returned HTTP {exc.code}. Restart it with the current code."}
        except (OSError, ValueError) as exc:
            return {**status, "error": str(exc)}
        result = next((row for row in rows if row["run_id"] == run_id), None)
        return {**status, "online": True, "result": result, "deliveries": deliveries}

    with ThreadPoolExecutor(max_workers=len(ROLES)) as pool:
        return jsonify(run_id=run_id, roles=list(pool.map(inspect, ROLES)))
