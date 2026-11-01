"""Story 4.3: the Triage node's failure classifier.

Acceptance criteria: categories station/setup, DUT defect, intermittent and
unknown; a confidence score per classification; "unknown" below a
threshold instead of guessing; runs within a latency budget.
"""

import json
import sqlite3
import time

import pytest

from teststation.cluster.classifier import (
    CATEGORIES, CONFIDENCE_THRESHOLD, LATENCY_BUDGET_MS, classify,
)
from teststation.cluster.contract import envelope
from teststation.cluster.orchestrator import Orchestrator
from teststation.cluster.roles import SIMULATED_SAMPLES, process, simulated_reference_measurement

EXECUTION = {"mode": "simulation", "dut_response": "hello from DUT"}


def payload(samples=None, low=3.0, high=3.6, **reference):
    if samples is not None:
        reference["samples"] = samples
    return {"execution": EXECUTION, "reference": {"min_v": low, "max_v": high, **reference}}


# Each injected fault gets the category it should, or "unknown" where the
# evidence cannot tell causes apart.
@pytest.mark.parametrize("fault, expected", [
    ("none", "pass"),
    ("out_of_range", "dut_defect"),
    ("intermittent", "intermittent"),
    ("bad_probe", "station_setup"),
    ("no_signal", "unknown"),
    ("noisy", "unknown"),
])
def test_simulated_faults(fault, expected):
    reference = simulated_reference_measurement({"simulated_fault": fault})
    result = classify({"execution": EXECUTION, "reference": reference})
    assert result["classification"] == expected


def test_every_fault_is_covered():
    assert set(SIMULATED_SAMPLES) == {"none", "out_of_range", "intermittent", "no_signal", "noisy", "bad_probe"}


def test_pass_has_full_confidence_and_no_category():
    result = classify(payload([3.3, 3.31, 3.29]))
    assert (result["result"], result["classification"], result["confidence"]) == ("pass", "pass", 1.0)
    assert result["best_guess"] is None


@pytest.mark.parametrize("broken", [
    {},                                                       # no evidence at all
    {"execution": EXECUTION},                                 # no reference
    {"execution": EXECUTION, "reference": {"voltage_v": 3.3}},  # no limits
    payload([3.3], low=3.6, high=3.0),                        # limits the wrong way round
    payload(None),                                            # no readings
    payload(["3.3", None]),                                   # readings that are not numbers
])
def test_missing_or_broken_evidence_is_station_setup(broken):
    result = classify(broken)
    assert result["result"] == "fail"
    assert result["classification"] == "station_setup"


def test_missing_execution_evidence_fails_even_with_good_readings():
    result = classify({"reference": {"samples": [3.3, 3.3], "min_v": 3.0, "max_v": 3.6}})
    assert result["result"] == "fail"
    assert result["classification"] == "station_setup"


def test_every_failure_has_confidence_scores_and_reasons():
    for fault in SIMULATED_SAMPLES:
        if fault == "none":
            continue
        result = classify({"execution": EXECUTION, "reference": simulated_reference_measurement({"simulated_fault": fault})})
        assert 0 <= result["confidence"] <= 1
        assert set(result["scores"]) == set(CATEGORIES)
        assert all(0 <= s <= 1 for s in result["scores"].values())
        assert sum(result["scores"].values()) < 1  # the rest is held back for "unknown"
        assert result["reasons"] and all(r["reason"] for r in result["reasons"])
        assert result["threshold"] == CONFIDENCE_THRESHOLD


# Below the threshold: "unknown", never a guess.


def test_one_bad_reading_is_unknown():
    # A single reading cannot tell a defect from a one-off glitch.
    result = classify(payload(voltage_v=5.0))
    assert result["classification"] == "unknown"
    assert result["best_guess"] == "dut_defect"
    assert result["confidence"] < CONFIDENCE_THRESHOLD


def test_more_consistent_readings_raise_confidence():
    confidences = [classify(payload([4.2] * n))["confidence"] for n in range(1, 6)]
    assert confidences == sorted(confidences)
    assert classify(payload([4.2] * 2))["classification"] == "unknown"
    assert classify(payload([4.2] * 3))["classification"] == "dut_defect"


def test_tie_is_unknown_with_no_best_guess():
    result = classify(payload([0.0, 0.0, 0.0]))
    assert result["classification"] == "unknown"
    assert result["best_guess"] is None
    assert result["scores"]["station_setup"] == result["scores"]["dut_defect"]


def test_threshold_can_be_raised_or_lowered():
    evidence = payload([4.2] * 5)
    confidence = classify(evidence)["confidence"]
    assert classify(evidence, threshold=confidence + 0.01)["classification"] == "unknown"
    assert classify(payload(voltage_v=5.0), threshold=0.4)["classification"] == "dut_defect"


def test_intermittent_needs_at_least_three_readings():
    assert classify(payload([3.3, 4.4]))["classification"] == "unknown"
    assert classify(payload([3.3, 4.4, 3.3]))["classification"] == "intermittent"


# Latency budget


def test_reports_latency_against_budget():
    result = classify(payload([4.2] * 5))
    assert result["latency_budget_ms"] == LATENCY_BUDGET_MS
    assert result["within_budget"] is True
    assert 0 <= result["latency_ms"] <= LATENCY_BUDGET_MS


def test_worst_case_stays_within_budget():
    # 1000 readings is far more than the monitor takes.
    evidence = payload([3.3, 4.4] * 500)
    started = time.perf_counter()
    for _ in range(100):
        assert classify(evidence)["within_budget"]
    assert (time.perf_counter() - started) * 1000 / 100 < LATENCY_BUDGET_MS


def test_exceeding_budget_is_reported(monkeypatch):
    ticks = iter([0.0, 1.0])  # the clock says one second passed
    monkeypatch.setattr("teststation.cluster.classifier.time.perf_counter", lambda: next(ticks))
    result = classify(payload([4.2] * 5))
    assert result["within_budget"] is False
    assert result["latency_ms"] == 1000.0


# On the Triage node


def run_role(role, body, source):
    db = sqlite3.connect(":memory:")
    try:
        orchestrator = Orchestrator(db)
        result = process(role, envelope("run", role, body, source), orchestrator)
        decisions = [row[0] for row in db.execute("SELECT decision FROM action_audit")]
    finally:
        db.close()
    return result, decisions


def test_triage_node_runs_classifier_through_orchestrator():
    body = {"execution": EXECUTION, "reference": simulated_reference_measurement({"simulated_fault": "out_of_range"})}
    result, decisions = run_role("triage", body, "monitor")
    assert result["triage"]["classification"] == "dut_defect"
    assert result["triage"]["method"] == "rule_scoring_v1"
    assert decisions == ["authorized", "completed"]
    json.dumps(result)  # the result travels in the next message


def test_monitor_rejects_unknown_fault():
    with pytest.raises(ValueError, match="simulated_fault"):
        run_role("monitor", {"execution": EXECUTION, "simulated_fault": "meltdown"}, "executor")


@pytest.mark.parametrize("fault, words", [
    ("none", "passed"),
    ("intermittent", "intermittent (78% confidence)"),
    ("noisy", "best guess intermittent at 50%, below the 70% threshold"),
    ("no_signal", "points equally at more than one cause"),
])
def test_report_states_category_and_confidence(fault, words):
    reference = simulated_reference_measurement({"simulated_fault": fault})
    triage = classify({"execution": EXECUTION, "reference": reference})
    result, _ = run_role("reasoner_reporter", {"triage": triage}, "triage")
    assert words in result["report"]["summary"]
    assert result["report"]["requires_human_review"] is True
