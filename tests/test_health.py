"""Tests for the station self-health check (SCRUM-19): the check itself,
run blocking on the executor, station/setup vs DUT tags, and the health
result kept with every run record."""
import json
import sqlite3
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest
import yaml

from teststation import RunError, judge_run, load_run, record_verdict
from teststation.__main__ import main
from teststation.cluster.classifier import classify
from teststation.cluster.contract import ROLES, envelope
from teststation.cluster.health import DUT_TAG, STATION_TAG, check_station, judge_reference
from teststation.cluster.node import Node, handler_for
from teststation.cluster.orchestrator import Orchestrator
from teststation.cluster.roles import REFERENCE_SOURCE, process, self_test
from teststation.safety import SafeCommandExecutor, SafetyValidator, load_limits
from teststation.safety.mock_hardware import MockHardware

ROOT = Path(__file__).resolve().parent.parent
LIMITS = ROOT / "config" / "stations" / "station_1.json"
PRESETS = ROOT / "presets"

HEALTHY = {"healthy": True, "checked_at": "2026-11-03T10:00:00Z", "checks": [
    {"check": "node_up", "target": "executor", "status": "passed", "detail": "ready"}]}
UNHEALTHY = {"healthy": False, "checked_at": "2026-11-03T10:00:00Z", "checks": [
    {"check": "node_up", "target": "monitor", "status": "failed", "detail": "not reachable"}]}


def station(limits=LIMITS):
    return SafeCommandExecutor(SafetyValidator(load_limits(limits)), MockHardware())


@pytest.fixture
def nodes(tmp_path):
    """All four roles as real HTTP nodes; yields (peers, nodes, servers)."""
    nodes, servers, peers = {}, {}, {}
    for role in ROLES:
        nodes[role] = Node(role, str(tmp_path / f"{role}.sqlite3"), {}, load_limits(LIMITS))
        servers[role] = ThreadingHTTPServer(("127.0.0.1", 0), handler_for(nodes[role]))
        threading.Thread(target=servers[role].serve_forever, args=(0.05,), daemon=True).start()
        peers[role] = f"http://127.0.0.1:{servers[role].server_address[1]}"
    yield peers, nodes, servers
    for role in ROLES:
        servers[role].shutdown()
        servers[role].server_close()
        nodes[role].db.close()


def statuses(health):
    return {(c["check"], c["target"]): c["status"] for c in health["checks"]}


# Reference readings


@pytest.mark.parametrize("samples, sensor, sane, words", [
    ([3.30, 3.29, 3.31], "passed", "passed", "median 3.30 V"),
    ([], "failed", "not_checked", "no readings"),
    ([0.0, 0.01, 0.0], "passed", "failed", "probe disconnected"),
    ([12.0, 12.0], "passed", "failed", "bad probe"),
    ([2.71, 2.70, 2.72], "passed", "failed", "out of calibration"),
])
def test_judge_reference(samples, sensor, sane, words):
    responding, judged = judge_reference({**REFERENCE_SOURCE, "samples": samples})
    assert (responding[0], judged[0]) == (sensor, sane)
    assert words in responding[1] + judged[1]


def test_self_test_reports_station_sensors():
    report = self_test("executor", station(), "overheated")
    assert report["station"]["temperature_c"] > report["station"]["temperature_ceiling_c"]
    bare = self_test("executor", station(None))["station"]
    assert bare["allowed_pins"] == [] and bare["temperature_ceiling_c"] is None
    with pytest.raises(ValueError):
        self_test("monitor", station(), "meltdown")


# The pre-run check against real nodes


def test_healthy_station(nodes):
    peers, _, _ = nodes
    health = check_station(peers)
    assert health["healthy"] is True
    assert all(status == "passed" for status in statuses(health).values())
    assert {c["target"] for c in health["checks"] if c["check"] == "node_up"} == set(ROLES)


@pytest.mark.parametrize("fault, check", [
    ("sensor_silent", ("reference_sensor", "monitor")),
    ("reference_drift", ("reference_sane", "monitor")),
    ("bad_probe", ("reference_sane", "monitor")),
    ("overheated", ("station_sensors", "executor")),
])
def test_simulated_station_fault_makes_station_unhealthy(nodes, fault, check):
    peers, _, _ = nodes
    health = check_station(peers, fault)
    assert health["healthy"] is False
    assert [key for key, status in statuses(health).items() if status == "failed"] == [check]


def test_node_down_fails_and_skips_its_sensors(nodes):
    peers, _, servers = nodes
    servers["monitor"].shutdown()
    servers["monitor"].server_close()
    health = check_station(peers, timeout=0.5)
    found = statuses(health)
    assert health["healthy"] is False
    assert found[("node_up", "monitor")] == "failed"
    assert found[("reference_sensor", "monitor")] == "not_checked"
    assert found[("station_sensors", "executor")] == "passed"


def test_node_missing_from_config_fails():
    health = check_station({})
    assert health["healthy"] is False
    assert statuses(health)[("node_up", "executor")] == "failed"


def test_executor_without_limits_is_a_warning_only(nodes, tmp_path):
    peers, _, _ = nodes
    bare = Node("executor", str(tmp_path / "bare.sqlite3"), {})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler_for(bare))
    threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()
    try:
        health = check_station({**peers, "executor": f"http://127.0.0.1:{server.server_address[1]}"})
    finally:
        server.shutdown()
        server.server_close()
        bare.db.close()
    assert health["healthy"] is True
    assert statuses(health)[("station_limits", "executor")] == "warning"


def test_cli_health(nodes, tmp_path, capsys):
    peers, _, _ = nodes
    config = tmp_path / "cluster.json"
    config.write_text(json.dumps({role: {"host": "127.0.0.1", "port": int(url.rsplit(":", 1)[1])}
                                  for role, url in peers.items()}))
    assert main(["health", "--config", str(config)]) == 0
    assert "HEALTHY" in capsys.readouterr().out
    assert main(["health", "--config", str(config), "--simulated-fault", "bad_probe"]) == 1
    assert "Run blocked" in capsys.readouterr().err


# Blocking on the executor


def test_executor_blocks_unhealthy_run_and_keeps_its_record(tmp_path):
    node = Node("executor", str(tmp_path / "executor.sqlite3"), {}, load_limits(LIMITS))
    node.receive(envelope("bad", "executor", {"action": "read_pin", "arguments": {"pin": 3}, "health": UNHEALTHY}))
    node.receive(envelope("good", "executor", {"health": HEALTHY}))
    node.tick()
    blocked, good = node.results()
    assert blocked["state"] == "blocked"
    assert STATION_TAG in blocked["error"] and "node_up (monitor): not reachable" in blocked["error"]
    assert blocked["payload"]["health"] == UNHEALTHY
    assert good["state"] == "done" and good["payload"]["health"] == HEALTHY
    # Nothing was dispatched for the blocked run.
    assert node.station.hardware.executed_commands == []
    audited = {row[0] for row in node.db.execute("SELECT message_id FROM action_audit")}
    assert audited == {node.results()[1]["message_id"]}
    node.db.close()


def _preflight_executor(peers, nodes):
    executor = nodes["executor"]
    executor.peers = peers
    executor.preflight = True
    return executor


def test_preflight_attaches_health_to_a_run_sent_without_one(nodes):
    peers, nodes, _ = nodes
    executor = _preflight_executor(peers, nodes)
    executor.receive(envelope("direct", "executor", {"trace": []}))
    executor.tick()
    [row] = executor.results()
    assert row["state"] == "done"
    assert row["payload"]["health"]["healthy"] is True
    assert statuses(row["payload"]["health"])[("reference_sane", "monitor")] == "passed"


def test_preflight_blocks_a_run_sent_without_health_when_a_node_is_down(nodes):
    peers, nodes, servers = nodes
    executor = _preflight_executor(peers, nodes)
    servers["monitor"].shutdown()
    servers["monitor"].server_close()
    executor.receive(envelope("direct", "executor", {"action": "read_pin", "arguments": {"pin": 3}}))
    executor.tick()
    [row] = executor.results()
    assert row["state"] == "blocked"
    assert STATION_TAG in row["error"] and "node_up (monitor)" in row["error"]
    assert row["payload"]["health"]["healthy"] is False
    assert executor.station.hardware.executed_commands == []


def test_preflight_keeps_a_health_result_already_attached(nodes):
    peers, nodes, _ = nodes
    executor = _preflight_executor(peers, nodes)
    executor.receive(envelope("sent", "executor", {"health": UNHEALTHY}))
    executor.tick()
    [row] = executor.results()
    assert row["state"] == "blocked" and row["payload"]["health"] == UNHEALTHY


def test_preflight_needs_an_executor_with_every_peer(tmp_path):
    full = {role: f"http://{role}" for role in ROLES}
    assert Node("executor", str(tmp_path / "a.sqlite3"), full, preflight=True).preflight is True
    assert Node("executor", str(tmp_path / "b.sqlite3"), {}, preflight=True).preflight is False
    assert Node("monitor", str(tmp_path / "c.sqlite3"), full, preflight=True).preflight is False


def test_executor_blocks_malformed_health():
    db = sqlite3.connect(":memory:")
    with pytest.raises(Exception, match="Run blocked"):
        process("executor", envelope("x", "executor", {"health": "fine"}), Orchestrator(db), station())
    db.close()


# Tags


def evidence(samples, **extra):
    return {"execution": {"mode": "simulation"}, "reference": {"samples": samples, "min_v": 3.0, "max_v": 3.6},
            **extra}


def test_classifier_tags():
    assert classify(evidence([4.2] * 5))["tag"] == DUT_TAG
    assert classify(evidence([3.3, 4.4, 3.3, 3.3, 4.4]))["tag"] == DUT_TAG
    assert classify(evidence([12.0] * 5))["tag"] == STATION_TAG
    assert classify(evidence([3.3] * 5))["tag"] is None
    assert classify(evidence([2.1, 4.4, 2.5, 4.0, 1.9]))["classification"] == "unknown"
    assert classify(evidence([2.1, 4.4, 2.5, 4.0, 1.9]))["tag"] is None


def test_failed_health_puts_run_on_station_whatever_it_read():
    result = classify(evidence([3.3] * 5, health=UNHEALTHY))
    assert result["result"] == "fail"
    assert (result["classification"], result["tag"]) == ("station_setup", STATION_TAG)


def test_passed_health_leans_zero_volts_towards_dut():
    without = classify(evidence([0.0] * 5))
    assert without["best_guess"] is None
    with_health = classify(evidence([0.0] * 5, health=HEALTHY))
    assert with_health["best_guess"] == "dut_defect"
    assert with_health["classification"] == "unknown"  # Still below the threshold.


def test_report_states_tag_and_health():
    db = sqlite3.connect(":memory:")
    triage = classify(evidence([4.2] * 5))
    message = envelope("r", "reasoner_reporter", {"triage": triage, "health": HEALTHY}, "triage")
    report = process("reasoner_reporter", message, Orchestrator(db))["report"]
    assert "Tagged DUT." in report["summary"] and report["tag"] == DUT_TAG
    assert report["evidence"][0] == "payload.health"
    message = envelope("r", "reasoner_reporter", {"triage": triage}, "triage")
    report = process("reasoner_reporter", message, Orchestrator(db))["report"]
    assert "No pre-run station health check" in report["summary"]
    db.close()


# Run files


def write_run(tmp_path, readings, health=None, name="run.yaml"):
    data = {"preset": "gpio_loopback", "station": "uno-q-01", "started_at": "2026-11-03T10:00:02Z"}
    if health is not None:
        data["health"] = health
    data["readings"] = [{"step": step, "value": value, "time": f"2026-11-03T10:00:02.0{i}Z"}
                        for i, (step, value) in enumerate(readings.items())]
    path = tmp_path / name
    path.write_text(yaml.safe_dump(data, sort_keys=False))
    return path


GOOD = {"read_high": "high", "read_low": "low"}
BAD = {"read_high": "high", "read_low": "high"}


def test_failed_run_on_healthy_station_is_tagged_dut(tmp_path):
    verdict = judge_run(*load_run(write_run(tmp_path, BAD, HEALTHY), PRESETS))
    assert (verdict["result"], verdict["tag"]) == ("failed", DUT_TAG)


def test_run_on_unhealthy_station_fails_and_is_tagged_station(tmp_path):
    verdict = judge_run(*load_run(write_run(tmp_path, GOOD, UNHEALTHY), PRESETS))
    assert (verdict["result"], verdict["tag"]) == ("failed", STATION_TAG)
    assert "node_up (monitor): not reachable" in verdict["tag_reason"]


def test_run_without_health_is_untagged(tmp_path):
    verdict = judge_run(*load_run(write_run(tmp_path, BAD), PRESETS))
    assert verdict["result"] == "failed" and "tag" not in verdict
    assert "no station health check" in verdict["tag_reason"]
    passed = judge_run(*load_run(write_run(tmp_path, GOOD, HEALTHY), PRESETS))
    assert passed["result"] == "passed" and "tag_reason" not in passed


def test_health_flag_must_match_its_checks(tmp_path):
    with pytest.raises(RunError, match="healthy is true but a check failed"):
        load_run(write_run(tmp_path, GOOD, {**UNHEALTHY, "healthy": True}), PRESETS)


def test_failure_report_states_tag_and_lists_health_checks(tmp_path, capsys):
    path = write_run(tmp_path, GOOD, health=UNHEALTHY)
    assert main(["report", str(path), "--presets", str(PRESETS)]) == 0
    text = capsys.readouterr().out
    assert "| Failure tag | station/setup: the station failed its health check before the run" in text
    assert "**UNHEALTHY**, checked at 2026-11-03T10:00:00Z." in text
    assert "| node_up | monitor | failed | not reachable |" in text
    assert "[{" not in text  # no raw Python list dumped into the report


def test_record_verdict_keeps_health(tmp_path):
    path = write_run(tmp_path, BAD, HEALTHY)
    record_verdict(path, PRESETS)
    stored = yaml.safe_load(path.read_text())
    assert list(stored) == ["preset", "station", "started_at", "health", "readings", "verdict"]
    assert stored["health"]["checks"] == HEALTHY["checks"]
    assert stored["verdict"]["tag"] == DUT_TAG


def test_example_runs_all_record_health():
    for path in sorted((ROOT / "runs").glob("*.yaml")):
        run, _ = load_run(path, PRESETS)
        assert run.health is not None, path
