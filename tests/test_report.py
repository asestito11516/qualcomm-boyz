"""Tests for failure reports: what they contain, draft and reviewed status,
and the "report" and "review" commands.

Run with "python -m pytest". Each test writes a failed run of the I2C
starter preset, with the extra fields a station records for the report, into
a temporary folder next to a copy of the preset that declares two domain
metrics.
"""

from pathlib import Path

import pytest
import yaml

from teststation import RunError, build_report, load_run, mark_reviewed, record_verdict
from teststation.__main__ import main

ROOT = Path(__file__).resolve().parents[1]
PRESETS = ROOT / "presets"

# A run of i2c_sensor_read whose temperature is above the maximum.
RUN = {
    "preset": "i2c_sensor_read",
    "station": "uno-q-03",
    "firmware": "sensor-fw 1.4.2 (build 8812)",
    "started_at": "2026-10-19T10:31:56Z",
    "health": {"supply_voltage_v": 3.29, "board_temp_c": 41.2},
    "metrics": {"cycle_number": 412},
    "readings": [
        {"step": "find_sensor", "value": True, "time": "2026-10-19T10:31:56.004Z"},
        {"step": "read_id", "value": 0xA5, "time": "2026-10-19T10:31:56.010Z"},
        {"step": "read_temperature", "value": 4127, "time": "2026-10-19T10:31:56.016Z"},
    ],
    "logs": ["10:31:56.016 WARN temperature 41.27 degC above 35 degC"],
}


#####################################################
# Copies the I2C starter preset into a temporary folder and adds two
# domain metrics to it.
#
# In:  tmp_path - the folder to write into
# Out: the presets folder written
#
#####################################################
def _presets(tmp_path):
    folder = tmp_path / "presets"
    folder.mkdir()
    preset = yaml.safe_load((PRESETS / "i2c_sensor_read.yaml").read_text(encoding="utf-8"))
    preset["metrics"] = {
        "cycle_number": {"description": "Charge cycles so far"},
        "capacity": {"unit": "mAh"},
    }
    (folder / "i2c_sensor_read.yaml").write_text(yaml.safe_dump(preset), encoding="utf-8")
    return folder


#####################################################
# Writes a run file into a temporary folder.
#
# In:  tmp_path - the folder to write into
#      changes  - fields to add to or replace in RUN
# Out: the path of the file written
#
#####################################################
def _write_run(tmp_path, **changes):
    path = tmp_path / "run.yaml"
    path.write_text(yaml.safe_dump({**RUN, **changes}, sort_keys=False), encoding="utf-8")
    return path


#####################################################
# Loads a run and builds its report.
#
# In:  path    - the run file
#      presets - the presets folder
# Out: the report as Markdown text
#
#####################################################
def _report(path, presets):
    return build_report("run.yaml", *load_run(path, presets))


#####################################################
# The report has every section the ticket asks for, each holding what
# the run file and preset say.
#
# In:  tmp_path - empty temporary folder (pytest fixture)
# Out: nothing; fails if a section or a value is missing
#
#####################################################
def test_report_has_everything_needed_to_reproduce(tmp_path):
    text = _report(_write_run(tmp_path), _presets(tmp_path))
    assert text.startswith("# Failure report: I2C sensor read\n")
    for heading in (
        "## Summary", "## Measurements vs limits", "## Domain metrics", "## Steps to reproduce",
        "## Preset parameters", "## Station health", "## Log excerpts",
    ):
        assert f"\n{heading}\n" in text
    # Firmware/build version, in the summary and as the first step.
    assert "| Firmware/build | sensor-fw 1.4.2 (build 8812) |" in text
    assert "1. Load firmware/build `sensor-fw 1.4.2 (build 8812)`" in text
    # Measurements vs limits.
    assert (
        "| read_temperature | temperature | 15 to 35 degC | 41.27 degC (raw 4127) | failed | "
        "2026-10-19T10:31:56.016000+00:00 | above the maximum of 35 degC |"
    ) in text
    # Steps to reproduce, with their parameters.
    assert "2. Wire the device under test: `sensor` at I2C address 0x48." in text
    assert "3. Run preset `i2c_sensor_read` on station uno-q-03." in text
    assert (
        "`read_temperature`: Read 2 byte(s) from register 0x01 of `sensor` (0x48 at 100000 Hz), "
        "times 0.01, stored as `temperature`; expect 15 to 35 degC"
    ) in text
    # Preset parameters.
    assert "| Allowed I2C addresses | 0x48 |" in text
    assert "| Voltage | 0 to 3.3 V |" in text
    # Station health and log excerpts.
    assert "| board_temp_c | 41.2 |" in text
    assert "```text\n10:31:56.016 WARN temperature 41.27 degC above 35 degC\n```" in text


#####################################################
# Every domain metric the preset declares is in the report, with its
# unit, including one the run did not record.
#
# In:  tmp_path - empty temporary folder (pytest fixture)
# Out: nothing; fails if a metric is missing
#
#####################################################
def test_report_lists_every_declared_metric(tmp_path):
    presets = _presets(tmp_path)
    text = _report(_write_run(tmp_path), presets)
    assert "| cycle_number | 412 | Charge cycles so far |" in text
    assert "| capacity | not recorded |  |" in text

    text = _report(_write_run(tmp_path, metrics={"capacity": 1830}), presets)
    assert "| capacity | 1830 mAh |  |" in text


#####################################################
# A run that records a metric its preset does not declare is rejected,
# since the report would leave it out.
#
# In:  tmp_path - empty temporary folder (pytest fixture)
# Out: nothing; fails if the run is accepted
#
#####################################################
def test_undeclared_metric_is_rejected(tmp_path):
    path = _write_run(tmp_path, metrics={"torque": 3})
    with pytest.raises(RunError) as error:
        load_run(path, _presets(tmp_path))
    assert error.value.problems == ["metrics.torque: preset 'i2c_sensor_read' declares no metric 'torque'"]


#####################################################
# A run without the optional fields still gets a full report, saying
# what was not recorded.
#
# In:  tmp_path - empty temporary folder (pytest fixture)
# Out: nothing; fails if the report is wrong
#
#####################################################
def test_report_of_a_bare_run(tmp_path):
    path = _write_run(tmp_path, firmware="", health={}, metrics={}, logs=[])
    text = _report(path, PRESETS)
    assert "| Firmware/build | not recorded |" in text
    assert "The preset declares no domain metrics." in text
    assert "No station health was recorded with this run." in text
    assert "No log lines were recorded with this run." in text
    assert "1. Wire the device under test" in text


#####################################################
# The report is a draft until a person marks it reviewed, and storing
# the verdict again keeps the review and every recorded field.
#
# In:  tmp_path - empty temporary folder (pytest fixture)
# Out: nothing; fails if the status is wrong or a field is lost
#
#####################################################
def test_report_is_draft_until_reviewed(tmp_path):
    presets = _presets(tmp_path)
    path = _write_run(tmp_path)
    assert "**Status: DRAFT.**" in _report(path, presets)

    review = mark_reviewed(path, " Wilson Noll ", presets)
    assert review.by == "Wilson Noll"
    text = _report(path, presets)
    assert f"**Status: reviewed** by Wilson Noll at {review.at.isoformat()}." in text
    assert "DRAFT" not in text

    record_verdict(path, presets)
    run, _ = load_run(path, presets)
    assert run.review == review
    assert (run.firmware, run.health, run.metrics, run.logs) == (
        RUN["firmware"], RUN["health"], RUN["metrics"], RUN["logs"]
    )

    with pytest.raises(RunError):
        mark_reviewed(path, "  ", presets)


# ---------------------------------------------------------------------------
# The command line
# ---------------------------------------------------------------------------


#####################################################
# "report" prints the Markdown or writes it to a file, "review" marks
# it reviewed, and both exit 1 for a run that cannot be loaded.
#
# In:  tmp_path - empty temporary folder (pytest fixture)
#      capsys   - pytest fixture that captures what the code prints
# Out: nothing; fails on a wrong exit code or output
#
#####################################################
def test_cli_report_and_review(tmp_path, capsys):
    presets = str(_presets(tmp_path))
    path = _write_run(tmp_path)

    assert main(["report", str(path), "--presets", presets]) == 0
    assert "**Status: DRAFT.**" in capsys.readouterr().out

    output = tmp_path / "report.md"
    assert main(["report", str(path), "--presets", presets, "--output", str(output)]) == 0
    assert "report written to" in capsys.readouterr().out
    assert output.read_text(encoding="utf-8").startswith("# Failure report:")

    assert main(["review", str(path), "--by", "Chris Vitale", "--presets", presets]) == 0
    assert "reviewed by Chris Vitale" in capsys.readouterr().out
    assert main(["report", str(path), "--presets", presets]) == 0
    assert "**Status: reviewed** by Chris Vitale" in capsys.readouterr().out

    missing = str(tmp_path / "missing.yaml")
    assert main(["report", missing, "--presets", presets]) == 1
    assert main(["review", missing, "--by", "x", "--presets", presets]) == 1
