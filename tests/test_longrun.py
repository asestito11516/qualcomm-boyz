"""Tests for long-duration run mode (SCRUM-46), one group per acceptance
criterion: configurable sample interval, trend storage and drift alerts,
survives node restarts, stop-on-failure."""

import sqlite3

import pytest

from teststation.cluster.longrun import LongRun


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
