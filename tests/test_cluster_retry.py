"""Exercise the retry policy through the same inbox/outbox path as the cluster."""
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from teststation.cluster import node as node_module, roles
from teststation.cluster.contract import ROLES, envelope
from teststation.cluster.node import Node
from teststation.dashboard import build_dashboard
from teststation.safety import load_limits


@pytest.fixture
def cluster(tmp_path, monkeypatch):
    clock = SimpleNamespace(now=100)
    monkeypatch.setattr(node_module, "time", SimpleNamespace(time=lambda: clock.now))
    peers = {role: f"http://{role}" for role in ROLES}
    limits = load_limits(Path(__file__).parents[1] / "config/stations/station_1.json")

    def open_node(role, station_limits=limits):
        return Node(role, str(tmp_path / f"{role}.sqlite3"), peers, limits=station_limits)

    nodes = {role: open_node(role) for role in ROLES}

    def deliver(endpoints, path, message, timeout):
        assert path == "/messages"
        ack = nodes[message["target"]].receive(message)
        assert nodes[message["target"]].receive(message)["duplicate"]
        return endpoints, ack

    monkeypatch.setattr(node_module, "station_request", deliver)

    def cycle():
        for role in ROLES:
            nodes[role].tick()

    def restart_executor(station_limits=limits):
        nodes["executor"].db.close()
        nodes["executor"] = open_node("executor", station_limits)

    yield nodes, clock, cycle, restart_executor
    for node in nodes.values():
        node.db.close()


def test_retry_backoff_survives_restart_and_station_cap_escalates(cluster):
    nodes, clock, cycle, restart = cluster
    nodes["executor"].receive(envelope("glitch", "executor", {"simulated_fault": "intermittent"}))
    cycle()
    cycle()  # Queue retry 1 for t=101.
    restart()
    cycle()
    assert not nodes["reasoner_reporter"].results()
    assert [row["state"] for row in nodes["executor"].results()] == ["done", "pending"]
    dashboard = build_dashboard([], {role: node.results() for role, node in nodes.items()}, {"healthy": True}, [])
    assert dashboard["current"][0]["label"] == "Retrying"
    assert dashboard["verdicts"] == []

    clock.now = 101
    cycle()  # Retry 1 reaches triage and fails.
    cycle()  # Queue retry 2 for t=103.
    clock.now = 102
    cycle()
    assert [row["state"] for row in nodes["executor"].results()] == ["done", "done", "pending"]
    clock.now = 103
    cycle()
    cycle()  # The station cap is two retries, despite the policy allowing ten.
    cycle()

    reports = nodes["reasoner_reporter"].results()
    assert len(reports) == 1
    report = reports[0]["payload"]
    assert report["triage"]["classification"] == "intermittent"
    assert report["retry"]["attempt"] == 3
    assert report["report"]["retry_escalated"]
    assert report["report"]["retry_classification"] == "persistent"
    assert [(item["attempt"], item["result"]) for item in report["report"]["retry_history"]] == [
        (1, "fail"), (2, "fail"), (3, "fail"),
    ]
    assert "Operator review needed after 3 attempts" in report["report"]["summary"]
    audit = nodes["executor"].audit("glitch")
    assert [row["outcome"] for row in audit if row["action"] == "retry"] == [
        "started attempt 2 (retry 1)", "started attempt 3 (retry 2)",
    ]
    assert sum(row["action"] == "retry_escalated" for row in audit) == 1
    dashboard = build_dashboard([], {role: node.results() for role, node in nodes.items()}, {"healthy": True}, [])
    assert len(dashboard["verdicts"]) == 1
    assert dashboard["latest"]["label"] == "Failed"
    assert dashboard["current"] == []
    assert [item["kind"] for item in dashboard["attention"]] == ["retry_escalated"]


def test_recovered_run_reports_pass_once(cluster, monkeypatch):
    nodes, clock, cycle, _ = cluster
    original_measure = roles.simulated_reference_measurement
    monkeypatch.setattr(roles, "simulated_reference_measurement", lambda payload: original_measure(
        payload if payload["retry"]["attempt"] == 1 else {"simulated_fault": "none"}))
    nodes["executor"].receive(envelope("recovered", "executor", {"simulated_fault": "intermittent"}))
    cycle()
    cycle()
    clock.now = 101
    cycle()
    report, = nodes["reasoner_reporter"].results()
    assert report["payload"]["triage"]["result"] == "pass"
    assert report["payload"]["retry"]["attempt"] == 2
    retry_report = report["payload"]["report"]
    assert retry_report["retry_classification"] == "intermittent"
    assert [(item["attempt"], item["result"]) for item in retry_report["retry_history"]] == [
        (1, "fail"), (2, "pass"),
    ]
    dashboard = build_dashboard([], {role: node.results() for role, node in nodes.items()}, {"healthy": True}, [])
    assert dashboard["latest"]["verdict"]["result"] == "passed"
    assert dashboard["latest"]["label"] == "Done"
    assert dashboard["attention"] == []


@pytest.mark.parametrize(("faults", "threshold", "expected"), [
    (["intermittent", "intermittent", "intermittent"], 3, "persistent"),
    (["intermittent", "intermittent", "intermittent"], 4, "undetermined"),
    (["intermittent", "changed_glitch", "intermittent"], 2, "undetermined"),
    (["intermittent", "out_of_range"], 2, "undetermined"),
])
def test_fault_injection_classifies_consecutive_matching_failures(cluster, monkeypatch, faults, threshold, expected):
    nodes, clock, cycle, restart = cluster
    limits = nodes["executor"].station.validator.limits
    restart(replace(limits, persistent_failure_threshold=threshold))
    monkeypatch.setitem(roles.SIMULATED_SAMPLES, "changed_glitch", [4.4, 4.4, 3.3, 3.3, 4.4])
    measure = roles.simulated_reference_measurement
    monkeypatch.setattr(roles, "simulated_reference_measurement", lambda payload: measure(
        {"simulated_fault": faults[payload["retry"]["attempt"] - 1]}))
    nodes["executor"].receive(envelope("injected", "executor", {}))
    cycle()
    for delay in (1, 2):
        cycle()
        clock.now += delay
        cycle()
    cycle()

    report, = nodes["reasoner_reporter"].results()
    evidence = report["payload"]["report"]
    assert evidence["retry_classification"] == expected
    assert evidence["persistent_failure_threshold"] == threshold
    assert [item["result"] for item in evidence["retry_history"]] == ["fail"] * len(faults)


@pytest.mark.parametrize("fault", ["none", "out_of_range", "bad_probe", "no_signal"])
def test_other_classifications_finish_without_retry(cluster, fault):
    nodes, _, cycle, _ = cluster
    nodes["executor"].receive(envelope("control", "executor", {"simulated_fault": fault}))
    cycle()
    assert len(nodes["executor"].results()) == 1
    assert len(nodes["reasoner_reporter"].results()) == 1


def test_pin_actions_stay_outside_automatic_retry(cluster):
    nodes, _, cycle, _ = cluster
    nodes["executor"].receive(envelope("pin", "executor", {
        "action": "read_pin", "arguments": {"pin": 3}, "simulated_fault": "intermittent",
    }))
    cycle()
    assert len(nodes["executor"].station.hardware.executed_commands) == 1
    report, = nodes["reasoner_reporter"].results()
    assert report["payload"]["triage"]["classification"] == "intermittent"
    assert "retry" not in report["payload"]


def test_policy_cap_and_maximum_backoff(cluster):
    nodes, clock, cycle, restart = cluster
    restart(replace(nodes["executor"].station.validator.limits, max_retries=20))
    nodes["executor"].receive(envelope("bounded", "executor", {"simulated_fault": "intermittent"}))
    cycle()
    for delay in (1, 2, 4, 8, 16, 30, 30, 30, 30, 30):
        cycle()
        clock.now += delay
        cycle()
    cycle()
    report, = nodes["reasoner_reporter"].results()
    assert report["payload"]["retry"]["attempt"] == 11
    assert report["payload"]["retry"]["reason"] == "Retry limit reached (10 automatic retries allowed)"


@pytest.mark.parametrize("stop", ["temperature", "zero_limit", "interrupted"])
def test_retry_safety_and_interruption_escalate(cluster, monkeypatch, stop):
    nodes, clock, cycle, restart = cluster
    if stop == "zero_limit":
        restart(None)
    nodes["executor"].receive(envelope("blocked", "executor", {"simulated_fault": "intermittent"}))
    cycle()
    cycle()
    clock.now = 101
    if stop == "temperature":
        monkeypatch.setattr(nodes["executor"].station.hardware, "get_temperature_c", lambda: 75.0)
    elif stop == "interrupted":
        with monkeypatch.context() as patch:
            def interrupt(*args):
                raise SystemExit()

            patch.setattr(node_module, "process", interrupt)
            with pytest.raises(SystemExit):
                nodes["executor"].tick()
        restart()
    cycle()
    report, = nodes["reasoner_reporter"].results()
    assert report["payload"]["report"]["retry_escalated"]
    reason = report["payload"]["retry"]["reason"]
    assert {"temperature": "temperature", "zero_limit": "0 automatic", "interrupted": "interrupted"}[stop] in reason
    audit = nodes["executor"].audit("blocked")
    assert sum(row["action"] == "retry" for row in audit) == (stop == "interrupted")
    assert nodes["executor"].station.hardware.executed_commands == []
    history = report["payload"]["report"]["retry_history"]
    assert [item["result"] for item in history] == (
        ["fail", "error"] if stop == "interrupted" else ["fail"]
    )
    assert report["payload"]["report"]["retry_classification"] == "undetermined"
