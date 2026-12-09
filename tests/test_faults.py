import json
import sqlite3

import pytest

from teststation.__main__ import main
from teststation.cluster.contract import envelope
from teststation.cluster.orchestrator import Orchestrator
from teststation.cluster.roles import process, simulated_reference_measurement
from teststation.faults import catalog, generate_run


def values(scenario, channel="voltage_v", **kwargs):
    return [row[channel] for row in generate_run(scenario, **kwargs)["readings"]]


def test_catalog_covers_tracker():
    assert [s["id"] for s in catalog()["scenarios"]] == (
        "C1 C2 C3 C4 H1 H2 H3 H4 S1 S2 S3 F1 F2 D1 D2 D3 G1 G2 G3 G4 G5 G6 I1 I2 I3 R1 R2".split())


@pytest.mark.parametrize("scenario", [s for s in catalog()["scenarios"] if s["generator"]])
def test_repeatable_readings_and_serializable_log(scenario):
    one = generate_run(scenario["id"], seed=19)
    two = generate_run(scenario["id"], seed=19)
    assert one["readings"] == two["readings"]
    assert one["run_id"] != two["run_id"]
    assert one["scenario_id"] == scenario["id"]
    json.dumps(one, allow_nan=False)


@pytest.mark.parametrize("scenario", "C1 C2 C3 C4 D2".split())
def test_controls_stay_inside_all_limits(scenario):
    record = generate_run(scenario)
    assert record["injected_fault"] == "none"
    for row in record["readings"]:
        for channel, limits in record["spec_limits"].items():
            assert limits["min"] <= row[channel] <= limits["max"]


def test_fault_shapes():
    assert all(v > 3.6 for v in values("H1"))
    assert all(v < 3.0 for v in values("H2"))
    assert all(v > 3.6 for v in values("H3"))
    assert all(v > 40 for v in values("H3", "temperature_c"))
    assert values("H4") == [None] * 10
    assert values("H4", "temperature_c") == [None] * 10
    assert len(set(values("S1"))) == 1
    assert all(v is not None for v in values("S2")[:5])
    assert values("S2")[5:] == [None] * 5
    assert values("S3")[3] is None and values("S3")[5] is not None
    drift = values("D1")
    assert drift == sorted(drift) and drift[0] < 3.6 < drift[-1]
    assert values("D3", station_id="station_2")[-1] < 3.6
    assert values("D3", station_id="station_2", affected_station="station_2")[-1] > 3.6


def test_flaky_attempts_and_actual_injection_labels():
    assert [generate_run("F1", attempt=i)["injected_fault"] for i in (1, 2, 3)] == ["high", "none", "none"]
    assert [generate_run("F2", attempt=i)["injected_fault"] for i in (1, 2, 3)] == ["high", "none", "high"]


@pytest.mark.parametrize("scenario", [s["id"] for s in catalog()["scenarios"] if s["generator"] is None])
def test_harness_scenarios_fail_explicitly(scenario):
    with pytest.raises(ValueError, match="requires a test harness"):
        generate_run(scenario)


@pytest.mark.parametrize("kwargs", [{"attempt": 0}, {"attempt": True}, {"seed": "x"}, {"station_id": ""}, {"run_id": ""}])
def test_bad_arguments(kwargs):
    with pytest.raises(ValueError):
        generate_run(**kwargs)


def test_unknown_scenario():
    with pytest.raises(ValueError, match="unknown scenario"):
        generate_run("nope")


def test_cli_appends_each_run_and_rejects_without_logging(tmp_path, capsys):
    log = tmp_path / "runs.jsonl"
    for attempt in (1, 2):
        assert main(["faults", "generate", "F1", "--attempt", str(attempt), "--log", str(log)]) == 0
    records = [json.loads(line) for line in log.read_text().splitlines()]
    assert [r["injected_fault"] for r in records] == ["high", "none"]
    with pytest.raises(SystemExit) as error:
        main(["faults", "generate", "I2", "--log", str(log)])
    assert error.value.code == 1
    assert len(log.read_text().splitlines()) == 2
    assert main(["faults", "catalog"]) == 0


def test_monitor_pipeline_keeps_injection_and_run_identity():
    with sqlite3.connect(":memory:") as db:
        message = envelope("H1-run", "monitor", {"arguments": {"scenario_id": "H1"}}, "executor")
        result = process("monitor", message, Orchestrator(db))
    reference = result["reference"]
    assert reference["simulation"]["run_id"] == "H1-run"
    assert reference["simulation"]["injected_fault"] == "high"
    assert min(reference["samples"]) > reference["max_v"]


def test_monitor_preserves_dropouts_and_uses_retry_attempt():
    assert simulated_reference_measurement({"arguments": {"scenario_id": "S2"}})["voltage_v"] is None
    reference = simulated_reference_measurement({"arguments": {"scenario_id": "F1"}, "retry": {"attempt": 2}})
    assert reference["simulation"]["injected_fault"] == "none"
    with pytest.raises(ValueError, match="not both"):
        simulated_reference_measurement({"arguments": {"scenario_id": "H1"}, "simulated_fault": "noisy"})
