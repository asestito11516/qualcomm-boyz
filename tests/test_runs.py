"""Tests for runs: comparing readings with preset limits, and the verdict.

Run with "python -m pytest". Most tests here follow one pattern: write a run
of a starter preset whose readings all pass, change exactly one reading, and
check that the verdict flags that step and only that step.
"""

from pathlib import Path

import pytest
import yaml

from teststation import RunError, judge_run, load_run, record_verdict, scan_runs
from teststation.__main__ import main
from teststation.server import _runs_payload

# The real presets and example runs, found from this file's location so the
# tests work from any working directory.
ROOT = Path(__file__).resolve().parents[1]
PRESETS = ROOT / "presets"
RUNS = ROOT / "runs"

# Readings that pass every step of each starter preset.
GOOD = {
    "gpio_loopback": {"read_high": "high", "read_low": "low"},
    "i2c_sensor_read": {"find_sensor": True, "read_id": 0xA5, "read_temperature": 2350},
}


#####################################################
# Writes a run file into a temporary folder.
#
# In:  tmp_path - the folder to write into
#      preset   - the id of the preset that was run
#      readings - dict of step id -> value; each reading is given a
#                 time one millisecond after the one before
#      name     - the file name
# Out: the path of the file written
#
#####################################################
def _write_run(tmp_path, preset, readings, name="run.yaml"):
    data = {
        "preset": preset,
        "station": "uno-q-01",
        "started_at": "2026-10-19T09:00:00Z",
        "readings": [
            {"step": step, "value": value, "time": f"2026-10-19T09:00:00.{i + 1:03d}Z"}
            for i, (step, value) in enumerate(readings.items())
        ],
    }
    path = tmp_path / name
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return path


#####################################################
# Loads and judges a run without storing anything.
#
# In:  path - the run file
# Out: the verdict dict, with an extra "by_step" dict of step id -> its
#      entry, to make the tests short
#
#####################################################
def _verdict(path):
    verdict = judge_run(*load_run(path, PRESETS))
    verdict["by_step"] = {s["step"]: s for s in verdict["steps"]}
    return verdict


# ---------------------------------------------------------------------------
# Both starter presets pass with good readings
# ---------------------------------------------------------------------------


#####################################################
# Good readings pass every step that checks something, for both
# starter presets, and the run passes.
#
# In:  tmp_path - empty temporary folder (pytest fixture)
#      preset   - the starter preset to run
# Out: nothing; fails if any step or the run is not passed
#
#####################################################
@pytest.mark.parametrize("preset", GOOD)
def test_good_readings_pass(tmp_path, preset):
    verdict = _verdict(_write_run(tmp_path, preset, GOOD[preset]))
    assert verdict["result"] == "passed"
    statuses = {s["status"] for s in verdict["steps"]}
    # gpio_write and delay steps take no reading; everything else passed.
    assert statuses <= {"passed", "no_reading"}


#####################################################
# There is one verdict per step of the preset, in preset order, even
# for the steps that take no reading.
#
# In:  tmp_path - empty temporary folder (pytest fixture)
# Out: nothing; fails if a step is missing or out of order
#
#####################################################
def test_verdict_has_every_step_in_order(tmp_path):
    verdict = _verdict(_write_run(tmp_path, "gpio_loopback", GOOD["gpio_loopback"]))
    assert [s["step"] for s in verdict["steps"]] == [
        "drive_high", "settle_high", "read_high", "drive_low", "settle_low", "read_low",
    ]
    assert verdict["by_step"]["drive_high"]["status"] == "no_reading"


# ---------------------------------------------------------------------------
# Out-of-range values are flagged with expected, actual and time
# ---------------------------------------------------------------------------

# Each entry is (preset, step to change, bad value, expected text, actual
# text, note text or None).
FAILURES = [
    # A pin stuck high: the second half of the loopback catches it.
    ("gpio_loopback", "read_low", "high", "low", "high", None),
    ("gpio_loopback", "read_high", "low", "high", "low", None),
    # No device on the bus.
    ("i2c_sensor_read", "find_sensor", False, "device answers", "no device answers", None),
    # The wrong device: its ID register holds something else.
    ("i2c_sensor_read", "read_id", 0x3C, "165", "60", None),
    # Too hot and too cold. 4127 x 0.01 = 41.27 degC.
    (
        "i2c_sensor_read", "read_temperature", 4127,
        "15 to 35 degC", "41.27 degC (raw 4127)", "above the maximum of 35 degC",
    ),
    (
        "i2c_sensor_read", "read_temperature", 1499,
        "15 to 35 degC", "14.99 degC (raw 1499)", "below the minimum of 15 degC",
    ),
]


#####################################################
# A reading outside its step's limits fails that step and the run, and
# the step's entry says what was expected, what was read and when.
#
# In:  tmp_path - empty temporary folder (pytest fixture)
#      the rest - one entry of FAILURES
# Out: nothing; fails if the wrong step is flagged or a field is wrong
#
#####################################################
@pytest.mark.parametrize("preset, step, value, expected, actual, note", FAILURES)
def test_out_of_range_value_is_flagged(tmp_path, preset, step, value, expected, actual, note):
    readings = dict(GOOD[preset], **{step: value})
    verdict = _verdict(_write_run(tmp_path, preset, readings))
    assert verdict["result"] == "failed"

    failed = [s for s in verdict["steps"] if s["status"] == "failed"]
    assert [s["step"] for s in failed] == [step]
    entry = failed[0]
    assert entry["expected"] == expected
    assert entry["actual"] == actual
    # The time is the one the station recorded for that reading.
    assert entry["time"].startswith("2026-10-19T09:00:00.")
    assert entry.get("note") == note


#####################################################
# A limit is inclusive: a reading exactly on min or max passes.
#
# In:  tmp_path - empty temporary folder (pytest fixture)
#      raw      - a raw reading that scales to exactly 15 or 35 degC
# Out: nothing; fails if the edge value is not passed
#
#####################################################
@pytest.mark.parametrize("raw", [1500, 3500])
def test_value_on_the_limit_passes(tmp_path, raw):
    readings = dict(GOOD["i2c_sensor_read"], read_temperature=raw)
    verdict = _verdict(_write_run(tmp_path, "i2c_sensor_read", readings))
    assert verdict["by_step"]["read_temperature"]["status"] == "passed"


#####################################################
# A step with no reading in the run is missing, which fails the run.
#
# In:  tmp_path - empty temporary folder (pytest fixture)
# Out: nothing; fails if the step is not marked missing
#
#####################################################
def test_missing_reading_fails_the_run(tmp_path):
    readings = dict(GOOD["i2c_sensor_read"])
    del readings["read_temperature"]
    verdict = _verdict(_write_run(tmp_path, "i2c_sensor_read", readings))
    assert verdict["result"] == "failed"
    entry = verdict["by_step"]["read_temperature"]
    assert entry["status"] == "missing"
    assert entry["expected"] == "15 to 35 degC"
    assert "time" not in entry


#####################################################
# A reading the step could never produce fails the step rather than
# being compared as if it made sense.
#
# In:  tmp_path - empty temporary folder (pytest fixture)
#      preset   - the preset to run
#      step     - the step whose reading is replaced
#      value    - a value of the wrong kind or size
# Out: nothing; fails if the step is not failed as an invalid reading
#
#####################################################
@pytest.mark.parametrize(
    "preset, step, value",
    [
        ("gpio_loopback", "read_high", "maybe"),
        ("i2c_sensor_read", "find_sensor", "yes"),
        # One byte cannot hold 256.
        ("i2c_sensor_read", "read_id", 256),
        ("i2c_sensor_read", "read_temperature", -1),
        ("i2c_sensor_read", "read_temperature", 23.5),
    ],
)
def test_invalid_reading_fails_the_step(tmp_path, preset, step, value):
    readings = dict(GOOD[preset], **{step: value})
    entry = _verdict(_write_run(tmp_path, preset, readings))["by_step"][step]
    assert entry["status"] == "failed"
    assert entry["note"].startswith("not a valid reading")


# ---------------------------------------------------------------------------
# Run files that cannot be evaluated
# ---------------------------------------------------------------------------


#####################################################
# A run file that does not fit its preset is rejected with a clear
# error, rather than given a verdict.
#
# In:  tmp_path - empty temporary folder (pytest fixture)
#      preset   - the preset id the run names
#      readings - the readings to write
#      expected - text the error message must contain
# Out: nothing; fails if the file is accepted or the error is wrong
#
#####################################################
@pytest.mark.parametrize(
    "preset, readings, expected",
    [
        ("no_such_preset", {}, "preset: no preset 'no_such_preset'"),
        ("gpio_loopback", {"ghost": "high"}, "readings[0].step: 'ghost' is not a step"),
        (
            "gpio_loopback", {"drive_high": "high"},
            "readings[0].step: 'drive_high' is a gpio_write step, which takes no reading",
        ),
    ],
)
def test_run_that_does_not_fit_its_preset_is_rejected(tmp_path, preset, readings, expected):
    with pytest.raises(RunError) as excinfo:
        load_run(_write_run(tmp_path, preset, readings), PRESETS)
    assert expected in str(excinfo.value)


#####################################################
# Two readings for one step, a time without a timezone, and an unknown
# field are all rejected.
#
# In:  tmp_path - empty temporary folder (pytest fixture)
#      text     - the raw file contents to try
#      expected - text the error message must contain
# Out: nothing; fails if the file is accepted or the error is wrong
#
#####################################################
@pytest.mark.parametrize(
    "text, expected",
    [
        (
            "preset: gpio_loopback\nreadings:\n"
            "  - {step: read_high, value: high, time: 2026-10-19T09:00:00Z}\n"
            "  - {step: read_high, value: low, time: 2026-10-19T09:00:01Z}\n",
            "readings[1].step: 'read_high' already has a reading",
        ),
        (
            "preset: gpio_loopback\nreadings:\n"
            "  - {step: read_high, value: high, time: 2026-10-19T09:00:00}\n",
            "readings[0].time:",
        ),
        ("preset: gpio_loopback\nreadings: []\nsurprise: 1\n", "surprise: Extra inputs"),
        ("- just\n- a list\n", "top level must be a mapping"),
    ],
)
def test_malformed_run_file_is_rejected(tmp_path, text, expected):
    path = tmp_path / "run.yaml"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(RunError) as excinfo:
        load_run(path, PRESETS)
    assert expected in str(excinfo.value)


#####################################################
# A run of a preset that is itself invalid cannot be judged.
#
# In:  tmp_path - empty temporary folder (pytest fixture)
# Out: nothing; fails if the run is accepted
#
#####################################################
def test_run_of_an_invalid_preset_is_rejected(tmp_path):
    presets = tmp_path / "presets"
    presets.mkdir()
    (presets / "gpio_loopback.yaml").write_text("id: [unclosed", encoding="utf-8")
    path = _write_run(tmp_path, "gpio_loopback", GOOD["gpio_loopback"])
    with pytest.raises(RunError, match="is not a valid preset"):
        load_run(path, presets)


# ---------------------------------------------------------------------------
# The verdict is stored with the run
# ---------------------------------------------------------------------------


#####################################################
# record_verdict writes the verdict into the run file, keeps the
# readings, and the file still loads afterwards.
#
# In:  tmp_path - empty temporary folder (pytest fixture)
# Out: nothing; fails if the stored file is wrong
#
#####################################################
def test_verdict_is_stored_with_the_run(tmp_path):
    readings = dict(GOOD["gpio_loopback"], read_low="high")
    path = _write_run(tmp_path, "gpio_loopback", readings)
    verdict = record_verdict(path, PRESETS)

    stored = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert stored["verdict"] == verdict
    assert stored["verdict"]["result"] == "failed"
    assert [r["value"] for r in stored["readings"]] == ["high", "high"]
    # The stored file is still a valid run, and evaluating it again gives
    # the same outcome.
    run, _ = load_run(path, PRESETS)
    assert run.verdict["result"] == "failed"
    assert record_verdict(path, PRESETS)["steps"] == verdict["steps"]
    # No temporary file is left behind.
    assert sorted(p.name for p in tmp_path.iterdir()) == ["run.yaml"]


#####################################################
# Every example run in runs/ loads, and the verdict stored in it is the
# one the current presets give. Fails if a preset is edited without
# running "teststation evaluate" again.
#
# In:  nothing
# Out: nothing; fails if an example run is broken or out of date
#
#####################################################
def test_example_runs_are_current():
    results = scan_runs(RUNS, PRESETS)
    assert {path.stem.rsplit("_", 1)[0] for path, *_ in results} == set(GOOD)
    for path, run, preset, problems in results:
        assert problems == [], f"{path}: {problems}"
        assert run.verdict is not None, f"{path}: no stored verdict"
        current = judge_run(run, preset)
        assert run.verdict["result"] == current["result"], path
        assert run.verdict["steps"] == current["steps"], path


#####################################################
# The web page's data marks a run with no stored verdict as not
# stored, and one whose stored verdict no longer matches as stale.
#
# In:  tmp_path - empty temporary folder (pytest fixture)
# Out: nothing; fails if a flag is wrong
#
#####################################################
def test_runs_payload_flags(tmp_path):
    path = _write_run(tmp_path, "gpio_loopback", GOOD["gpio_loopback"])
    [entry] = _runs_payload(tmp_path, PRESETS)
    assert (entry["stored"], entry["stale"], entry["verdict"]["result"]) == (False, False, "passed")

    record_verdict(path, PRESETS)
    [entry] = _runs_payload(tmp_path, PRESETS)
    assert (entry["stored"], entry["stale"]) == (True, False)

    # Change the stored verdict by hand, as if the preset had changed since.
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    data["verdict"]["result"] = "failed"
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    [entry] = _runs_payload(tmp_path, PRESETS)
    assert entry["stale"] is True


# ---------------------------------------------------------------------------
# The command line
# ---------------------------------------------------------------------------


#####################################################
# "evaluate" exits 0 when every run passes and 1 when one fails, and
# prints the failed step with what was expected and what was read.
#
# In:  tmp_path - empty temporary folder (pytest fixture)
#      capsys   - pytest fixture that captures what the code prints
# Out: nothing; fails on a wrong exit code or missing output
#
#####################################################
def test_cli_evaluate(tmp_path, capsys):
    good = _write_run(tmp_path, "gpio_loopback", GOOD["gpio_loopback"], "good.yaml")
    assert main(["evaluate", str(good), "--presets", str(PRESETS)]) == 0
    assert "good.yaml: PASSED" in capsys.readouterr().out

    readings = dict(GOOD["i2c_sensor_read"], read_temperature=4127)
    bad = _write_run(tmp_path, "i2c_sensor_read", readings, "bad.yaml")
    assert main(["evaluate", str(bad), "--presets", str(PRESETS)]) == 1
    out = capsys.readouterr().out
    assert "bad.yaml: FAILED" in out
    assert "read_temperature (temperature): expected 15 to 35 degC, got 41.27 degC" in out
