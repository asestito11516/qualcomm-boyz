"""Tests for the station status dashboard (story 7.1): following runs
through the nodes, the latest verdicts, what needs the operator, and the
/api/dashboard address on a real four-node cluster."""
import json
import shutil
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from teststation.cluster.contract import ROLES, envelope
from teststation.cluster.protocol import cluster_endpoints
from teststation.cluster.node import Node, handler_for
from teststation.dashboard import build_dashboard, follow_runs, message_chain, recent_verdicts
from teststation.safety import load_limits
from teststation.server import _runs_payload, create_app

ROOT = Path(__file__).resolve().parent.parent
LIMITS = ROOT / "config" / "stations" / "station_1.json"

HEALTHY = {"healthy": True, "checked_at": "2026-11-03T10:00:00Z", "checks": []}
UNHEALTHY = {"healthy": False, "checked_at": "2026-11-03T10:00:00Z", "checks": [
    {"check": "node_up", "target": "monitor", "status": "failed", "detail": "not reachable"}]}
NODES = [{"role": role, "url": "", "online": True} for role in ROLES]


def row(message_id, state, run_id="r1", payload=None, error=None, received_at="2026-11-03T10:00:00Z"):
    return {"message_id": message_id, "run_id": run_id, "received_at": received_at, "action": "simulate_dut",
            "state": state, "payload": payload, "error": error}


def reached(role_states, run_id="r1", first="m1", report=None, received_at="2026-11-03T10:00:00Z"):
    """Node results for one run that got as far as role_states says."""
    chain = message_chain(first)
    results = {role: [] for role in ROLES}
    for role, state in role_states.items():
        payload = report if role == "reasoner_reporter" and state == "done" else {}
        results[role].append(row(chain[role], state, run_id, payload, received_at=received_at))
    return results


def test_message_chain_matches_the_nodes(tmp_path):
    executor = Node("executor", str(tmp_path / "e.sqlite3"), {})
    message = envelope("r1", "executor", {})
    executor.receive(message)
    executor.tick()
    [(outgoing,)] = executor.db.execute("SELECT body FROM outbox").fetchall()
    assert json.loads(outgoing)["message_id"] == message_chain(message["message_id"])["monitor"]
    executor.db.close()


@pytest.mark.parametrize("states, state, role", [
    ({"executor": "pending"}, "run", "executor"),
    ({"executor": "done"}, "evaluate", "monitor"),
    ({"executor": "done", "monitor": "pending"}, "evaluate", "monitor"),
    ({"executor": "done", "monitor": "done", "triage": "pending"}, "triage", "triage"),
    ({"executor": "done", "monitor": "done", "triage": "done"}, "report", "reasoner_reporter"),
    ({"executor": "awaiting_approval"}, "await_approval", "executor"),
    ({"executor": "blocked"}, "blocked", "executor"),
    ({"executor": "done", "monitor": "error"}, "error", "monitor"),
])
def test_follow_runs_finds_where_each_run_is(states, state, role):
    [run] = follow_runs(reached(states))
    assert (run["state"], run["role"]) == (state, role)


def test_offline_node_is_named_in_the_detail():
    results = reached({"executor": "done"})
    results["monitor"] = None
    [run] = follow_runs(results)
    assert run["state"] == "evaluate" and "monitor is offline" in run["detail"]


def test_offline_node_does_not_hide_runs_that_got_past_it():
    results = reached({"executor": "done", "monitor": "done", "triage": "pending"})
    results["monitor"] = None
    [run] = follow_runs(results)
    assert (run["state"], run["role"]) == ("triage", "triage")


def test_finished_run_has_its_verdict():
    report = {"triage": {"result": "fail", "classification": "dut_defect", "tag": "DUT"},
              "report": {"summary": "Simulated run failed: dut defect (80% confidence). Tagged DUT."}}
    [run] = follow_runs(reached(dict.fromkeys(ROLES, "done"), report=report))
    assert (run["state"], run["label"], run["role"]) == ("failed", "Failed", None)
    assert run["verdict"] == {"result": "failed", "classification": "dut_defect", "tag": "DUT",
                              "summary": report["report"]["summary"]}


def test_verdicts_mix_cluster_runs_and_run_files_newest_first(tmp_path):
    shutil.copytree(ROOT / "runs", tmp_path / "runs")
    files = _runs_payload(tmp_path / "runs", ROOT / "presets")
    report = {"triage": {"result": "pass", "classification": "pass"}, "report": {"summary": "Simulated run passed."}}
    runs = follow_runs(reached(dict.fromkeys(ROLES, "done"), report=report, received_at="2026-11-03T10:00:00Z"))
    blocked = follow_runs(reached({"executor": "blocked"}, run_id="r2", first="m2",
                                  received_at="2026-11-03T11:00:00Z"))
    verdicts = recent_verdicts(blocked + runs, files, n=3)
    assert [v["name"] for v in verdicts][:2] == ["r2", "r1"]
    assert (verdicts[0]["result"], verdicts[0]["tag"]) == ("blocked", "station/setup")
    assert verdicts[2]["source"] == "run file"
    assert len(recent_verdicts(runs, files, n=50)) == 1 + len(files)


def test_attention_lists_approvals_station_and_errors():
    results = reached({"executor": "awaiting_approval"})
    results["executor"][0]["action"] = "start_hardware"
    errored = reached({"executor": "done", "monitor": "error"}, run_id="r2", first="m2")
    for role in ROLES:
        results[role] += errored[role]
    dashboard = build_dashboard(NODES, results, UNHEALTHY, [])
    kinds = [a["kind"] for a in dashboard["attention"]]
    assert kinds == ["approval", "station", "error"]
    assert dashboard["attention"][0]["command"] == "teststation approve data/nodes/executor.sqlite3 m1"
    assert "node_up (monitor): not reachable" in dashboard["attention"][1]["action"]
    assert dashboard["summary"] == {
        "nodes_online": 4, "nodes_total": 4, "healthy": False, "running": 1,
        "pending_approvals": 1, "failed_recent": 0, "needs_you": 3}


def test_all_clear():
    dashboard = build_dashboard(NODES, dict.fromkeys(ROLES, []), HEALTHY, [])
    assert dashboard["attention"] == [] and dashboard["current"] == [] and dashboard["latest"] is None


# The address, on a real cluster


@pytest.fixture
def client(tmp_path):
    for name in ("runs", "config"):
        shutil.copytree(ROOT / name, tmp_path / name)
    nodes, servers = {}, []
    for role in ROLES:
        nodes[role] = Node(role, str(tmp_path / f"{role}.sqlite3"), {}, load_limits(LIMITS))
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler_for(nodes[role]))
        threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()
        servers.append(server)
    config = {role: {"host": "127.0.0.2", "alternate_hosts": ["127.0.0.1"], "port": s.server_port}
              for role, s in zip(ROLES, servers)}
    (tmp_path / "config" / "cluster.json").write_text(json.dumps(config))
    peers = cluster_endpoints(config)
    for node in nodes.values():
        node.peers = peers
    yield create_app(ROOT / "presets", tmp_path / "runs", tmp_path / "config").test_client(), nodes
    for server in servers:
        server.shutdown()
        server.server_close()
    for node in nodes.values():
        node.db.close()


def test_dashboard_address_follows_a_run_to_its_verdict(client):
    client, nodes = client
    assert client.post("/api/cluster/submit", json={
        "run_id": "dash", "action": "simulate_dut", "simulated_fault": "out_of_range"}).status_code == 202
    body = client.get("/api/dashboard").get_json()
    assert body["summary"]["running"] == 1 and body["current"][0]["state"] == "run"

    for role in ROLES:
        nodes[role].tick()
    body = client.get("/api/dashboard?n=2").get_json()
    assert body["summary"]["running"] == 0 and body["latest"]["state"] == "failed"
    assert len(body["verdicts"]) == 2
    assert (body["verdicts"][0]["name"], body["verdicts"][0]["tag"]) == ("dash", "DUT")
    assert body["summary"]["nodes_online"] == 4 and body["health"]["healthy"] is True


def test_dashboard_rejects_bad_n(client):
    client, _ = client
    assert client.get("/api/dashboard?n=lots").status_code == 400
