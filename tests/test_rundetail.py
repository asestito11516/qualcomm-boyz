"""Tests for the run detail view (story 7.2): timeline, chart, logs and
triage with citations, and the dashboard link to it.

Run with "python -m pytest". Each test builds a failed run of the I2C
starter preset in memory, so nothing is read from or written to runs/.
"""

from pathlib import Path

import yaml

from teststation import load_run
from teststation.dashboard import recent_verdicts
from teststation.rundetail import build_detail

ROOT = Path(__file__).resolve().parents[1]

# A run of i2c_sensor_read whose temperature is above the maximum, with
# one log line about the temperature step and one about nothing in
# particular.
RUN = {
    "preset": "i2c_sensor_read",
    "station": "uno-q-03",
    "started_at": "2026-10-19T10:31:56Z",
    "health": {"healthy": True, "checked_at": "2026-10-19T10:31:55Z", "checks": []},
    "readings": [
        {"step": "find_sensor", "value": True, "time": "2026-10-19T10:31:56.004Z"},
        {"step": "read_id", "value": 0xA5, "time": "2026-10-19T10:31:56.010Z"},
        {"step": "read_temperature", "value": 4127, "time": "2026-10-19T10:31:56.016Z"},
    ],
    "logs": ["10:31:56.000 INFO bus opened", "10:31:56.016 WARN read_temperature above max"],
}


def detail(tmp_path, run=RUN):
    path = tmp_path / "run.yaml"
    path.write_text(yaml.safe_dump(run), encoding="utf-8")
    return build_detail("run.yaml", *load_run(path, ROOT / "presets"))


def test_timeline_is_in_time_order_and_names_states(tmp_path):
    timeline = detail(tmp_path)["timeline"]
    times = [e["time"] for e in timeline]
    assert [e["state"] for e in timeline] == ["setup", "run", "run", "run", "run", "evaluate", "triage"]
    # The health check ("Z") sorts before the start even though the text differs.
    assert timeline[0]["label"] == "Station health checked"
    assert times[1] == "2026-10-19T10:31:56+00:00"


def test_chart_has_limits_for_numeric_steps(tmp_path):
    chart = {c["step"]: c for c in detail(tmp_path)["chart"]}
    assert list(chart) == ["find_sensor", "read_id", "read_temperature"]
    temperature = chart["read_temperature"]
    assert temperature["status"] == "failed"
    assert temperature["value"] == 41.27
    assert temperature["max"] is not None
    assert chart["find_sensor"]["min"] is None


def test_logs_are_returned_raw(tmp_path):
    assert detail(tmp_path)["logs"] == RUN["logs"]


def test_triage_cites_the_step_and_the_matching_log_line(tmp_path):
    triage = detail(tmp_path)["triage"]
    assert triage["result"] == "failed"
    [finding] = triage["findings"]
    assert finding["step"] == "read_temperature"
    # Line 2 names the step; line 1 does not.
    assert finding["citations"] == [{"kind": "step", "id": "read_temperature"}, {"kind": "log", "line": 2}]


def test_passing_run_has_no_findings(tmp_path):
    run = {**RUN, "readings": [*RUN["readings"][:2],
                               {"step": "read_temperature", "value": 2350, "time": "2026-10-19T10:31:56.016Z"}]}
    triage = detail(tmp_path, run)["triage"]
    assert triage["result"] == "passed"
    assert triage["findings"] == []


def test_run_without_logs_or_health_still_builds(tmp_path):
    run = {k: v for k, v in RUN.items() if k not in ("logs", "health")}
    result = detail(tmp_path, run)
    assert result["logs"] == []
    assert "setup" not in [e["state"] for e in result["timeline"]]


def test_dashboard_links_run_files_to_their_detail_page():
    entry = {"file": "a.yaml", "valid": True, "preset_name": "P",
             "run": {"started_at": "2026-10-19T10:00:00Z"},
             "verdict": {"result": "passed", "steps": []}}
    assert recent_verdicts([], [entry])[0]["link"] == "/runs/a.yaml/detail"
