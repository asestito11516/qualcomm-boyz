"""Tests for long-duration run mode (SCRUM-46), one group per acceptance
criterion: configurable sample interval, trend storage and drift alerts,
survives node restarts, stop-on-failure."""

import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest

from teststation.cluster import longrun as longrun_module, node as node_module
from teststation.cluster.contract import envelope
from teststation.cluster.longrun import LongRun
from teststation.cluster.node import Node
from teststation.safety import load_limits
from teststation.safety.mock_hardware import MockHardware


@pytest.fixture
def path(tmp_path):
    return tmp_path / "node.sqlite3"


@pytest.fixture
def longrun(path):
    db = sqlite3.connect(path)
    yield LongRun(db)
    db.close()


def sampler(*readings):
    """A sample_fn that returns each (passed, values) in turn."""
    readings = iter(readings)
    return lambda: next(readings)


# --- Configurable sample interval ------------------------------------------

def test_samples_only_when_interval_has_passed(longrun):
    longrun.start("r1", interval_s=60, now=0)
    fn = sampler((True, {"temp": 20}), (True, {"temp": 21}))
    longrun.tick("r1", fn, now=0)    # due straight away
    longrun.tick("r1", fn, now=30)   # too early: nothing taken
    longrun.tick("r1", fn, now=60)   # due again
    assert longrun.trend("r1", "temp") == [(0, 20), (60, 21)]


def test_interval_must_be_positive(longrun):
    with pytest.raises(ValueError):
        longrun.start("r1", interval_s=0)


# --- Trend storage and drift alerts ----------------------------------------

def test_drift_alert_when_value_moves_past_limit(longrun):
    longrun.start("r1", interval_s=10, max_drift=0.5, now=0)
    fn = sampler((True, {"temp": 20.0}), (True, {"temp": 20.4}), (True, {"temp": 21.0}))
    assert longrun.tick("r1", fn, now=0) == []     # the baseline
    assert longrun.tick("r1", fn, now=10) == []    # within 0.5 of baseline
    [alert] = longrun.tick("r1", fn, now=20)       # 1.0 away
    assert alert == {"measure": "temp", "value": 21.0, "baseline": 20.0}


def test_drift_alert_is_written_to_audit_log(longrun):
    longrun.start("r1", interval_s=10, max_drift=0.5, now=0)
    fn = sampler((True, {"temp": 20.0}), (True, {"temp": 25.0}))
    longrun.tick("r1", fn, now=0)
    longrun.tick("r1", fn, now=10)
    actions = [e["action"] for e in longrun.audit.entries("r1")]
    assert actions == ["longrun_start", "drift_alert"]


def test_no_alerts_when_drift_limit_is_off(longrun):
    longrun.start("r1", interval_s=10, now=0)
    fn = sampler((True, {"temp": 20}), (True, {"temp": 99}))
    longrun.tick("r1", fn, now=0)
    assert longrun.tick("r1", fn, now=10) == []


# --- Survives node restarts ------------------------------------------------

def test_run_resumes_after_restart_with_trend_and_baseline(path):
    db = sqlite3.connect(path)
    first = LongRun(db)
    first.start("r1", interval_s=10, max_drift=0.5, now=0)
    first.tick("r1", sampler((True, {"temp": 20.0})), now=0)
    db.close()  # the node goes down

    db = sqlite3.connect(path)  # ...and comes back
    second = LongRun(db)
    # Too early: the saved schedule is still respected.
    assert second.tick("r1", sampler(), now=5) == []
    # Due: sampled, and drift is still measured from the pre-restart baseline.
    [alert] = second.tick("r1", sampler((True, {"temp": 22.0})), now=10)
    assert alert["baseline"] == 20.0
    assert second.trend("r1", "temp") == [(0, 20.0), (10, 22.0)]
    db.close()


def test_missed_intervals_are_sampled_once(longrun):
    longrun.start("r1", interval_s=10, now=0)
    fn = sampler((True, {"temp": 20}), (True, {"temp": 21}), (True, {"temp": 22}))
    longrun.tick("r1", fn, now=0)
    longrun.tick("r1", fn, now=1000)  # node was down for 100 intervals
    longrun.tick("r1", fn, now=1000)  # no catch-up sample
    assert longrun.status("r1")["samples"] == 2


# --- Stop-on-failure -------------------------------------------------------

def test_stops_at_first_failed_sample(longrun):
    longrun.start("r1", interval_s=10, stop_on_failure=True, now=0)
    fn = sampler((True, {"temp": 20}), (False, {"temp": 90}), (True, {"temp": 20}))
    longrun.tick("r1", fn, now=0)
    longrun.tick("r1", fn, now=10)  # fails
    longrun.tick("r1", fn, now=20)  # must not sample
    status = longrun.status("r1")
    assert status["state"] == "stopped"
    assert status["stop_reason"] == "sample failed"
    assert status["samples"] == 2
    assert longrun.audit.entries("r1")[-1]["action"] == "longrun_stop"


def test_keeps_running_after_failure_when_stop_is_off(longrun):
    longrun.start("r1", interval_s=10, stop_on_failure=False, now=0)
    fn = sampler((False, {"temp": 90}), (True, {"temp": 20}))
    longrun.tick("r1", fn, now=0)
    longrun.tick("r1", fn, now=10)
    assert longrun.status("r1")["state"] == "running"
    assert longrun.status("r1")["samples"] == 2


def test_sample_that_raises_counts_as_a_failure(longrun):
    longrun.start("r1", interval_s=10, now=0)

    def broken():
        raise OSError("sensor unplugged")

    longrun.tick("r1", broken, now=0)
    status = longrun.status("r1")
    assert status["state"] == "stopped"
    assert "sensor unplugged" in status["stop_reason"]


def test_manual_stop(longrun):
    longrun.start("r1", interval_s=10, now=0)
    longrun.stop("r1", "operator stopped it")
    longrun.tick("r1", sampler((True, {"temp": 20})), now=0)
    assert longrun.status("r1")["samples"] == 0


# --- Summary for the web page ----------------------------------------------

def test_summary_describes_each_run(longrun):
    longrun.start("r1", interval_s=10, max_drift=0.5, now=0)
    fn = sampler((True, {"temp": 20.0}), (True, {"temp": 25.0}))
    longrun.tick("r1", fn, now=0)
    longrun.tick("r1", fn, now=10)
    [run] = longrun.summary()
    assert (run["run_id"], run["state"], run["samples"], run["alerts"]) == ("r1", "running", 2, 1)
    assert run["interval_s"] == 10 and run["max_drift"] == 0.5
    assert run["measures"] == {"temp": [[0, 20.0], [10, 25.0]]}


def test_summary_keeps_only_the_newest_points(longrun):
    longrun.start("r1", interval_s=1, now=0)
    fn = lambda: (True, {"temp": 1})  # noqa: E731
    for t in range(5):
        longrun.tick("r1", fn, now=t)
    assert len(longrun.summary(max_points=3)[0]["measures"]["temp"]) == 3


# --- Wired into the executor node (start_longrun action) -------------------

STATION = Path(__file__).parents[1] / "config/stations/station_1.json"


@pytest.fixture
def clock(monkeypatch):
    clock = SimpleNamespace(now=1000)
    # Both modules read the time, so both get the fake clock.
    for module in (node_module, longrun_module):
        monkeypatch.setattr(module, "time", SimpleNamespace(time=lambda: clock.now))
    return clock


def open_executor(tmp_path, hardware=None):
    return Node("executor", str(tmp_path / "executor.sqlite3"), {},
                limits=load_limits(STATION), hardware=hardware)


def start_message(run_id="soak", **arguments):
    arguments = {"interval_s": 60, "max_drift": 1, "stop_on_failure": 1, **arguments}
    return envelope(run_id, "executor", {"action": "start_longrun", "arguments": arguments})


def test_node_samples_on_the_interval_and_resumes_after_restart(tmp_path, clock):
    node = open_executor(tmp_path)
    node.receive(start_message())
    node.tick()                       # runs the action; first sample is due now
    clock.now = 1030
    node.tick()                       # too early
    node.db.close()                   # the node restarts
    node = open_executor(tmp_path)
    clock.now = 1060
    node.tick()                       # due again, from the saved schedule
    [run] = node.longruns()
    assert run["state"] == "running" and run["samples"] == 2
    assert run["measures"]["board_temp_c"] == [[1000, 25.0], [1060, 25.0]]
    node.db.close()


def test_node_raises_drift_alert_and_stops_when_station_overheats(tmp_path, clock):
    hardware = MockHardware(temperature_c=25.0)
    node = open_executor(tmp_path, hardware)
    node.receive(start_message())
    node.tick()
    hardware.set_temperature_c(27.0)  # 2 C drift, limit is 1
    clock.now = 1060
    node.tick()
    assert [e["action"] for e in node.audit("soak")][-1] == "drift_alert"
    hardware.set_temperature_c(75.0)  # above station-1's 60 C ceiling
    clock.now = 1120
    node.tick()
    [run] = node.longruns()
    assert run["state"] == "stopped" and run["alerts"] == 2
    node.db.close()


def test_policy_bounds_reject_an_interval_of_zero(tmp_path, clock):
    node = open_executor(tmp_path)
    node.receive(start_message(interval_s=0))
    node.tick()
    assert node.longruns() == []
    assert node.results()[0]["state"] == "error"
    node.db.close()


def test_stop_longrun_action_ends_sampling_and_keeps_trend(tmp_path, clock):
    node = open_executor(tmp_path)
    node.receive(start_message())
    node.tick()
    node.receive(envelope("soak", "executor", {"action": "stop_longrun", "arguments": {}}))
    node.tick()
    clock.now = 1060
    node.tick()                       # no sample: the run is stopped
    [run] = node.longruns()
    assert run["state"] == "stopped" and run["stop_reason"] == "stopped by operator"
    assert run["measures"]["board_temp_c"] == [[1000, 25.0]]
    # The stop is audited, both as the action and as the run ending.
    assert {"stop_longrun", "longrun_stop"} <= {e["action"] for e in node.audit("soak")}
    node.db.close()


def test_stop_longrun_of_unknown_run_is_an_error(tmp_path, clock):
    node = open_executor(tmp_path)
    node.receive(envelope("nope", "executor", {"action": "stop_longrun", "arguments": {}}))
    node.tick()
    assert node.results()[0]["state"] == "error"
    node.db.close()
