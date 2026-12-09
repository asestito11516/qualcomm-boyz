"""Tests for the web server's JSON API (server.py).

Each test works on copies of the real presets, runs and config, so saving
or evaluating never touches the files in the repository.
"""

import json
import shutil
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest
import yaml

from teststation.cluster.contract import ROLES
from teststation.cluster.node import Node, handler_for
from teststation.safety import load_limits
from teststation.server import create_app

ROOT = Path(__file__).resolve().parent.parent


# The starter presets the example runs belong to. Copied by name so a preset
# someone saved from the web app does not change what the tests see.
STARTER_PRESETS = ("gpio_loopback.yaml", "i2c_sensor_read.yaml")


@pytest.fixture
def folders(tmp_path):
    (tmp_path / "presets").mkdir()
    for name in STARTER_PRESETS:
        shutil.copy(ROOT / "presets" / name, tmp_path / "presets" / name)
    for name in ("runs", "config"):
        shutil.copytree(ROOT / name, tmp_path / name)
    return tmp_path


@pytest.fixture
def client(folders):
    app = create_app(folders / "presets", folders / "runs", folders / "config")
    return app.test_client()


@pytest.fixture
def executor(folders):
    """A real executor node on a free port, written into the copied cluster.json."""
    node = Node("executor", str(folders / "executor.sqlite3"), {},
                load_limits(folders / "config" / "stations" / "station_1.json"))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler_for(node))
    thread = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
    thread.start()
    port = server.server_address[1]
    config = {"executor": {"host": "127.0.0.1", "port": port},
              # Nothing listens here, so the monitor shows as offline.
              "monitor": {"host": "127.0.0.1", "port": 1}}
    (folders / "config" / "cluster.json").write_text(json.dumps(config))
    yield node
    server.shutdown()
    server.server_close()
    node.db.close()


@pytest.fixture
def cluster(folders):
    """All four roles as real nodes, written into the copied cluster.json;
    yields the nodes by role."""
    nodes, servers = {}, []
    for role in ROLES:
        nodes[role] = Node(role, str(folders / f"{role}.sqlite3"), {},
                           load_limits(folders / "config" / "stations" / "station_1.json"))
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler_for(nodes[role]))
        threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()
        servers.append(server)
    config = {role: {"host": "127.0.0.1", "port": server.server_address[1]} for role, server in zip(ROLES, servers)}
    (folders / "config" / "cluster.json").write_text(json.dumps(config))
    yield nodes
    for server in servers:
        server.shutdown()
        server.server_close()
    for node in nodes.values():
        node.db.close()


# Presets


def test_lists_presets_with_checks(client):
    presets = client.get("/api/presets").get_json()
    assert [p["id"] for p in presets] == ["gpio_loopback", "i2c_sensor_read"]
    assert all(p["valid"] for p in presets)
    assert all(c["status"] == "passed" for c in presets[0]["checks"])


def test_one_preset_includes_yaml(client):
    body = client.get("/api/presets/gpio_loopback").get_json()
    assert body["preset"]["name"] == "GPIO loopback"
    assert body["yaml"] == (ROOT / "presets" / "gpio_loopback.yaml").read_text()


def test_unknown_or_unsafe_preset_id_is_404(client):
    assert client.get("/api/presets/nope").status_code == 404
    assert client.get("/api/presets/..%2Fpyproject").status_code == 404


def test_check_reports_problems_without_saving(client, folders):
    text = (folders / "presets" / "gpio_loopback.yaml").read_text().replace("pin: sense", "pin: led")
    body = client.post("/api/presets/check", json={"yaml": text}).get_json()
    assert body["valid"] is False
    assert any("'led' is not declared" in e for e in body["errors"])
    failed = [c["id"] for c in body["checks"] if c["status"] == "failed"]
    assert failed == ["references"]
    assert sorted(p.name for p in (folders / "presets").iterdir()) == ["gpio_loopback.yaml", "i2c_sensor_read.yaml"]


def test_check_rejects_bad_yaml(client):
    body = client.post("/api/presets/check", json={"yaml": "id: [unclosed"}).get_json()
    assert body["valid"] is False and body["errors"]


def test_save_creates_a_new_preset(client, folders):
    text = (folders / "presets" / "gpio_loopback.yaml").read_text().replace(
        "id: gpio_loopback", "id: gpio_copy")
    response = client.put("/api/presets/gpio_copy", json={"yaml": text})
    assert response.status_code == 201
    assert response.get_json()["created"] is True
    assert (folders / "presets" / "gpio_copy.yaml").read_text() == text


def test_save_refuses_invalid_preset(client, folders):
    original = (folders / "presets" / "gpio_loopback.yaml").read_text()
    response = client.put("/api/presets/gpio_loopback", json={"yaml": original.replace("max_reruns: 2", "max_reruns: 99")})
    assert response.status_code == 422
    assert response.get_json()["valid"] is False
    assert (folders / "presets" / "gpio_loopback.yaml").read_text() == original


def test_save_refuses_id_that_does_not_match(client, folders):
    text = (folders / "presets" / "gpio_loopback.yaml").read_text()
    assert client.put("/api/presets/other_name", json={"yaml": text}).status_code == 422
    assert not (folders / "presets" / "other_name.yaml").exists()


def test_save_refuses_unsafe_id(client):
    assert client.put("/api/presets/Bad-Id", json={"yaml": "x"}).status_code == 400


# Runs


def test_lists_runs_with_verdicts(client):
    runs = {r["file"]: r for r in client.get("/api/runs").get_json()}
    assert runs["gpio_loopback_001.yaml"]["verdict"]["result"] == "passed"
    assert runs["gpio_loopback_002.yaml"]["verdict"]["result"] == "failed"


def test_evaluate_one_run_stores_verdict(client, folders):
    path = folders / "runs" / "gpio_loopback_001.yaml"
    data = yaml.safe_load(path.read_text())
    data.pop("verdict", None)
    path.write_text(yaml.safe_dump(data))
    before = next(r for r in client.get("/api/runs").get_json() if r["file"] == path.name)
    assert before["stored"] is False

    entry = client.post(f"/api/runs/{path.name}/evaluate").get_json()
    assert entry["stored"] is True
    assert yaml.safe_load(path.read_text())["verdict"]["result"] == "passed"


def test_evaluate_unknown_run_is_404(client):
    assert client.post("/api/runs/nope.yaml/evaluate").status_code == 404
    # The encoded slash becomes a real one, so no API route matches at all.
    assert client.post("/api/runs/..%2Fpyproject.toml/evaluate").status_code in (404, 405)


def test_report_downloads_as_markdown(client):
    response = client.get("/api/runs/i2c_sensor_read_002.yaml/report")
    assert response.status_code == 200
    assert response.mimetype == "text/markdown"
    assert 'filename="i2c_sensor_read_002_report.md"' in response.headers["Content-Disposition"]
    assert response.get_data(as_text=True).startswith("# Failure report: I2C sensor read")
    assert client.get("/api/runs/nope.yaml/report").status_code == 404


def test_detail_address(client):
    body = client.get("/api/runs/i2c_sensor_read_002.yaml/detail").get_json()
    assert body["file"] == "i2c_sensor_read_002.yaml"
    assert {"timeline", "chart", "logs", "triage"} <= body.keys()
    assert client.get("/api/runs/nope.yaml/detail").status_code == 404


def test_evaluate_all(client):
    results = client.post("/api/runs/evaluate").get_json()
    assert len(results) == 5
    assert {r["result"] for r in results} == {"passed", "failed"}


# Stations


def test_lists_station_limits(client, folders):
    (folders / "config" / "stations" / "broken.json").write_text("{")
    stations = {s["file"]: s for s in client.get("/api/stations").get_json()}
    assert stations["station_1.json"]["limits"]["max_voltage_v"] == 3.3
    assert stations["broken.json"]["valid"] is False


# Cluster


def test_cluster_health(client, executor):
    nodes = {n["role"]: n for n in client.get("/api/cluster").get_json()["nodes"]}
    assert nodes["executor"]["online"] is True
    assert nodes["monitor"]["online"] is False


def test_action_policy(client):
    body = client.get("/api/cluster/actions").get_json()
    assert body["policy"]["start_hardware"]["tier"] == 3
    assert "intermittent" in body["simulated_faults"]
    assert "reference_drift" in body["simulated_station_faults"]


def test_submit_reaches_executor(client, cluster):
    executor = cluster["executor"]
    response = client.post("/api/cluster/submit", json={
        "run_id": "web-test", "action": "set_output",
        "arguments": {"pin": 3, "voltage_v": 3.0, "current_a": 0.01}})
    assert response.status_code == 202
    body = response.get_json()
    assert body["accepted"] is True and body["run_id"] == "web-test"
    executor.tick()
    [row] = client.get("/api/cluster/executor/results").get_json()
    assert row["message_id"] == body["message_id"]
    assert row["state"] == "done"
    # The health check taken before the run travels with it.
    assert body["health"]["healthy"] is True
    assert row["payload"]["health"] == body["health"]


def test_submit_passes_simulated_fault(client, cluster):
    executor = cluster["executor"]
    response = client.post("/api/cluster/submit", json={
        "action": "simulate_dut", "arguments": {}, "simulated_fault": "intermittent"})
    assert response.status_code == 202
    executor.tick()
    [row] = client.get("/api/cluster/executor/results").get_json()
    assert row["payload"]["simulated_fault"] == "intermittent"


def test_submit_rejects_unknown_fault(client, executor):
    response = client.post("/api/cluster/submit", json={
        "action": "simulate_dut", "arguments": {}, "simulated_fault": "meltdown"})
    assert response.status_code == 400


def test_submit_is_blocked_when_a_node_is_down(client, executor):
    # The monitor is offline in this fixture.
    response = client.post("/api/cluster/submit", json={"run_id": "web-down", "action": "simulate_dut"})
    assert response.status_code == 409
    body = response.get_json()
    assert body["tag"] == "station/setup" and body["health"]["healthy"] is False
    assert any(p.startswith("node_up (monitor)") for p in body["problems"])
    assert "Run blocked" in body["error"]
    # The executor still keeps a record, and runs nothing.
    assert body["recorded"] is True
    executor.tick()
    [row] = client.get("/api/cluster/executor/results").get_json()
    assert row["state"] == "blocked" and row["payload"]["health"] == body["health"]
    assert "execution" not in row["payload"]


def test_submit_is_blocked_by_simulated_station_fault(client, cluster):
    response = client.post("/api/cluster/submit", json={
        "action": "simulate_dut", "simulated_station_fault": "reference_drift"})
    assert response.status_code == 409
    assert any("out of calibration" in p for p in response.get_json()["problems"])
    cluster["executor"].tick()
    [row] = client.get("/api/cluster/executor/results").get_json()
    assert row["state"] == "blocked"


def test_submit_rejects_unknown_station_fault(client, cluster):
    response = client.post("/api/cluster/submit", json={
        "action": "simulate_dut", "simulated_station_fault": "meltdown"})
    assert response.status_code == 400


def test_health_address(client, cluster):
    body = client.get("/api/health").get_json()
    assert body["healthy"] is True and body["problems"] == []
    body = client.get("/api/health?simulated_fault=overheated").get_json()
    assert body["healthy"] is False and body["problems"][0].startswith("station_sensors (executor)")
    assert client.get("/api/health?simulated_fault=meltdown").status_code == 400


def test_offline_node_results_is_502(client, executor):
    response = client.get("/api/cluster/monitor/results")
    assert response.status_code == 502
    assert "not reachable" in response.get_json()["error"]


# Audit log (SCRUM-31)


# Runs are submitted to the full cluster: the pre-run health check
# (SCRUM-19) blocks a run unless every node is up.
def test_audit_lists_and_filters_entries(client, cluster):
    executor = cluster["executor"]
    for run_id in ("web-a", "web-b"):
        client.post("/api/cluster/submit", json={"run_id": run_id, "action": "simulate_dut", "arguments": {}})
    executor.tick()
    executor.orchestrator.audit.record("web-a", "human", "start_hardware", "approved", approver="alice")

    body = client.get("/api/audit").get_json()
    assert [(e["run_id"], e["outcome"]) for e in body["entries"]] == [
        ("web-a", "authorized"), ("web-a", "completed"),
        ("web-b", "authorized"), ("web-b", "completed"),
        ("web-a", "approved"),
    ]
    assert body["unreachable"] == []
    assert {e["run_id"] for e in client.get("/api/audit?run=web-b").get_json()["entries"]} == {"web-b"}
    [entry] = client.get("/api/audit?run=web-a&approver=alice").get_json()["entries"]
    assert (entry["actor"], entry["approver"]) == ("human", "alice")
    # Empty filters (as the page sends before anything is typed) mean "all".
    assert len(client.get("/api/audit?run=&approver=").get_json()["entries"]) == 5


def test_audit_exports_filtered_csv(client, cluster):
    executor = cluster["executor"]
    client.post("/api/cluster/submit", json={"run_id": "web-a", "action": "simulate_dut", "arguments": {}})
    client.post("/api/cluster/submit", json={"run_id": "web-b", "action": "simulate_dut", "arguments": {}})
    executor.tick()
    response = client.get("/api/audit/export?run=web-a")
    assert response.status_code == 200
    assert response.mimetype == "text/csv"
    assert 'filename="audit_log.csv"' in response.headers["Content-Disposition"]
    lines = response.get_data(as_text=True).splitlines()
    assert lines[0].startswith("ts,run_id,actor,")
    assert len(lines) == 3 and all(",web-a," in line for line in lines[1:])


def test_audit_names_offline_nodes(client, executor):
    # The monitor in the executor fixture's cluster.json is not running, so
    # the page can warn that the log may be incomplete.
    body = client.get("/api/audit").get_json()
    assert body == {"entries": [], "unreachable": ["monitor"]}


# Long-duration runs (SCRUM-46)

def test_longrun_lists_runs_with_their_node(client, executor):
    executor.longrun.start("soak-1", interval_s=60, max_drift=1, now=0)
    executor.longrun.tick("soak-1", lambda: (True, {"temp": 20}), now=0)
    body = client.get("/api/longrun").get_json()
    [run] = body["runs"]
    assert (run["node"], run["run_id"], run["samples"]) == ("executor", "soak-1", 1)
    assert run["measures"] == {"temp": [[0, 20.0]]}
    # The monitor in the executor fixture's cluster.json is not running.
    assert body["unreachable"] == ["monitor"]


def test_longrun_cannot_be_written_from_the_browser(client, executor):
    for method in ("post", "put", "delete"):
        response = getattr(client, method)("/api/longrun", json={"run_id": "x"})
        assert response.status_code in (404, 405)


def test_audit_cannot_be_written_from_the_browser(client, executor):
    for method in ("post", "put", "delete"):
        response = getattr(client, method)("/api/audit", json={"outcome": "approved"})
        assert response.status_code in (404, 405)


def test_dashboard_approval_of_unknown_message_is_refused(client, executor):
    # The Approve button itself is tested in test_dashboard_approval.py.
    response = client.post("/api/cluster/approvals/x", json={"request_sha256": "0" * 64})
    assert response.status_code == 409
    assert response.get_json()["error"] == "message is not awaiting approval"


# The React app


def test_classifier_suite_runs_without_nodes_and_persists_baseline(client, folders):
    url = "/api/cluster/classifier-suite"
    assert client.get(url).get_json() == {"latest": None, "baseline": None}
    cases = [
        {"run_id": "healthy", "payload": {"simulated_fault": "none"},
         "ground_truth": {"classification": "pass", "source": "control"}},
        {"run_id": "planted", "payload": {"simulated_fault": "out_of_range"},
         "ground_truth": {"classification": "dut_defect", "source": "injected"}},
    ]
    response = client.post(url, json={"cases": cases})
    assert response.status_code == 200
    first = response.get_json()["latest"]
    assert first["metrics"]["accuracy"] == 1
    assert first["by_source"]["injected"]["total"] == 1
    assert first["by_source"]["genuine"]["total"] == 0
    assert client.post(url + "/baseline").get_json()["baseline"] == first
    cases[1]["payload"]["simulated_fault"] = "no_signal"
    second = client.post(url, json={"cases": cases}).get_json()
    assert second["latest"]["metrics"]["accuracy"] == 0.5
    assert second["baseline"] == first
    restarted = create_app(folders / "presets", folders / "runs", folders / "config").test_client()
    assert restarted.get(url).get_json() == second
    assert json.loads((folders / "data" / "classifier-suite.json").read_text()) == second
    assert client.post(url + "/baseline").get_json()["baseline"] == second["latest"]


def test_classifier_suite_refuses_invalid_cases_and_baseline_without_labels(client, folders):
    url = "/api/cluster/classifier-suite"
    assert client.post(url + "/baseline").status_code == 400
    for body in (None, [], {}, {"cases": []}, {"cases": [{}]},
                 {"cases": [{"run_id": "large", "payload": {}}] * 201}):
        response = client.post(url, json=body)
        assert response.status_code == 400
        assert response.get_json()["error"]
    unlabeled = [{"run_id": "unlabeled", "payload": {}}]
    state = client.post(url, json={"cases": unlabeled}).get_json()
    assert state["latest"]["metrics"]["accuracy"] is None
    assert client.post(url + "/baseline").status_code == 400
    invalid = [{"run_id": "forged", "payload": {"simulated_fault": "bad_probe"},
                "ground_truth": {"classification": "station_setup", "source": "genuine"}}]
    assert client.post(url, json={"cases": invalid}).status_code == 400
    assert client.get(url).get_json() == state


def test_classifier_suite_preserves_reports_when_save_fails(client, monkeypatch):
    url = "/api/cluster/classifier-suite"
    cases = [{"run_id": "healthy", "payload": {"simulated_fault": "none"},
              "ground_truth": {"classification": "pass", "source": "control"}}]
    state = client.post(url, json={"cases": cases}).get_json()

    def fail_replace(*args):
        raise OSError("disk unavailable")

    monkeypatch.setattr("teststation.server.os.replace", fail_replace)
    assert client.post(url, json={"cases": cases}).status_code == 500
    assert client.post(url + "/baseline").status_code == 500
    assert client.get(url).get_json() == state


def test_unbuilt_app_explains_how_to_build(client, monkeypatch, tmp_path):
    monkeypatch.setattr("teststation.server._WEB", tmp_path / "empty")
    response = client.get("/presets")
    assert response.status_code == 503
    assert b"npm run build" in response.data
