"""Tests for the preset format and its validator.

Run with "python -m pytest". Pytest finds every function whose name starts
with "test_" and runs it; a test passes if none of its assert lines fail.

Most tests here follow one pattern: start from a starter preset that is
known to be good, break exactly one thing, and check that the validator
rejects it with the message we expect. That proves each rule works and that
its error is readable.
"""

import copy
from pathlib import Path

import pytest
import yaml

from teststation import CHECKS, PresetError, check_preset, load_preset, scan_presets
from teststation.__main__ import main

# The real presets folder, found from this file's location so the tests work
# from any working directory.
PRESETS = Path(__file__).resolve().parents[1] / "presets"


#####################################################
# Writes a preset into a temporary folder.
#
# In:  tmp_path - the folder to write into
#      data     - a dict, which is converted to YAML, or a string,
#                 which is written as it is (for tests that need
#                 broken YAML)
#      name     - the file name; the default matches the gpio preset's
#                 id so the id check does not get in the way of the
#                 rule being tested
# Out: the path of the file written
#
#####################################################
def _write(tmp_path, data, name="gpio_loopback.yaml"):
    path = tmp_path / name
    text = data if isinstance(data, str) else yaml.safe_dump(data, sort_keys=False)
    path.write_text(text, encoding="utf-8")
    return path


# A fixture is a value pytest builds for any test that names it as an
# argument. Each test gets a fresh copy, so one test's changes cannot leak
# into another. tmp_path, used below, is a fixture pytest provides: an empty
# folder that is created for the test and cleaned up afterwards.


#####################################################
# Fixture: the GPIO starter preset, ready to be broken.
#
# In:  nothing
# Out: the contents of presets/gpio_loopback.yaml as a plain dict
#
#####################################################
@pytest.fixture
def gpio():
    return yaml.safe_load((PRESETS / "gpio_loopback.yaml").read_text(encoding="utf-8"))


#####################################################
# Fixture: the I2C starter preset, ready to be broken.
#
# In:  nothing
# Out: the contents of presets/i2c_sensor_read.yaml as a plain dict
#
#####################################################
@pytest.fixture
def i2c():
    return yaml.safe_load((PRESETS / "i2c_sensor_read.yaml").read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# The starter presets are valid
# ---------------------------------------------------------------------------


#####################################################
# Every file shipped in presets/ passes, including the two starters.
#
# In:  nothing
# Out: nothing; fails if a starter is missing or any file is rejected
#
#####################################################
def test_starter_presets_are_valid():
    results = scan_presets(PRESETS)
    # ">=" on sets means "contains at least these", so adding more presets
    # later does not break this test.
    assert {path.stem for path, _, _, _ in results} >= {"gpio_loopback", "i2c_sensor_read"}
    for path, preset, problems, checks in results:
        assert problems == [], f"{path}: {problems}"
        assert preset.id == path.stem
        # A valid file passes every check there is.
        assert [c["id"] for c in checks] == [check_id for check_id, _ in CHECKS]
        assert all(c["status"] == "passed" for c in checks)


#####################################################
# Values come through with the right type, hex numbers included.
#
# In:  nothing
# Out: nothing; fails if a loaded value differs from the file
#
#####################################################
def test_i2c_preset_values():
    preset = load_preset(PRESETS / "i2c_sensor_read.yaml")
    assert preset.connections.i2c["sensor"].address == 0x48
    temperature = preset.steps[-1]
    assert (temperature.reg, temperature.min, temperature.max) == (0x01, 15.0, 35.0)


# ---------------------------------------------------------------------------
# Malformed presets are rejected
#
# _set and _delete each build a small function that breaks a preset in one
# way. A path such as ["steps", 0, "value"] means data["steps"][0]["value"].
# ---------------------------------------------------------------------------


#####################################################
# Builds a function that sets one field of a preset.
#
# In:  path  - where the field is, e.g. ["steps", 0, "value"]
#      value - what to set it to
# Out: a function that takes a preset dict and changes it in place
#
#####################################################
def _set(path, value):
    #####################################################
    # Sets the field chosen above.
    #
    # In:  data - the preset dict to change
    # Out: nothing; data is changed in place
    #
    #####################################################
    def mutate(data):
        target = data
        # Walk down to the dict or list that holds the last key.
        for key in path[:-1]:
            target = target[key]
        target[path[-1]] = value

    return mutate


#####################################################
# Builds a function that removes one field of a preset.
#
# In:  path - where the field is, e.g. ["steps", 0, "value"]
# Out: a function that takes a preset dict and changes it in place
#
#####################################################
def _delete(path):
    #####################################################
    # Removes the field chosen above.
    #
    # In:  data - the preset dict to change
    # Out: nothing; data is changed in place
    #
    #####################################################
    def mutate(data):
        target = data
        for key in path[:-1]:
            target = target[key]
        del target[path[-1]]

    return mutate


# Each entry is (how to break the preset, text the error must contain).
# The expected text always includes the field path, since naming the field
# is what makes an error clear.
GPIO_CASES = [
    # Required fields that are missing.
    (_delete(["limits"]), "limits: Field required"),
    (_delete(["steps", 0, "value"]), "steps[0].value: Field required"),
    # A version we do not know how to read.
    (_set(["schema_version"], 2), "schema_version:"),
    # A label that is not part of the format (catches typos).
    (_set(["surprise"], 1), "surprise: Extra inputs are not permitted"),
    # Steps must use one of the fixed actions.
    (
        _set(["steps", 0, "action"], "flash_firmware"),
        "steps[0].action: unknown action 'flash_firmware'; use one of: gpio_write",
    ),
    (_delete(["steps", 0, "action"]), "steps[0].action: Field required"),
    # Values of the wrong kind or out of range.
    (_set(["steps", 0, "value"], "medium"), "steps[0].value: Input should be 'high' or 'low'"),
    (_set(["steps", 1, "ms"], 0), "steps[1].ms:"),
    # A step may only use a pin that connections declares.
    (_set(["steps", 0, "pin"], "nowhere"), "steps[0].pin: 'nowhere' is not declared"),
    # Step ids and measurement names must be unique.
    (_set(["steps", 1, "id"], "drive_high"), "steps[1].id: duplicate step id 'drive_high'"),
    (
        _set(["steps", 5, "measure"], "sense_when_high"),
        "steps[5].measure: duplicate measurement name",
    ),
    # A pin name the board does not have.
    (_set(["connections", "pins", "drive"], "D99"), "connections.pins.drive:"),
    # A real pin, but outside the limits the engineer set.
    (
        _set(["connections", "pins", "drive"], "D7"),
        "connections.pins.drive: D7 is not in limits.allowed_pins",
    ),
    # Two names on the same pin.
    (
        _set(["connections", "pins", "sense"], "D2"),
        "connections.pins.sense: D2 is already used by 'drive'",
    ),
    # Limits that make no sense.
    (
        _set(["limits", "voltage"], {"min": 5, "max": 3.3}),
        "limits.voltage: min must not be greater than max",
    ),
    (_set(["limits", "max_reruns"], -1), "limits.max_reruns:"),
    # The report must name measurements that exist, and at least one.
    (_set(["report"], ["sense_when_high", "ghost"]), "report[1]: no step measures 'ghost'"),
    (_set(["report"], []), "report:"),
    # The id must match the file name (the file is gpio_loopback.yaml).
    (_set(["id"], "something_else"), "must match the file name 'gpio_loopback'"),
]


#####################################################
# Each way of breaking the GPIO preset is rejected with a clear error.
# parametrize runs the test once per entry in GPIO_CASES, as separate
# tests, so one failing case does not hide the others.
#
# In:  tmp_path - empty temporary folder (pytest fixture)
#      gpio     - the GPIO starter preset as a dict (fixture)
#      mutate   - function that breaks the preset in one way
#      expected - text the error message must contain
# Out: nothing; fails if the file is accepted, or if the error lacks
#      the expected text or the file path
#
#####################################################
@pytest.mark.parametrize("mutate, expected", GPIO_CASES)
def test_malformed_gpio_preset_is_rejected(tmp_path, gpio, mutate, expected):
    data = copy.deepcopy(gpio)
    mutate(data)
    path = _write(tmp_path, data)
    # The block must raise PresetError, or the test fails.
    with pytest.raises(PresetError) as excinfo:
        load_preset(path)
    message = str(excinfo.value)
    assert expected in message
    # A clear error also says which file it is about.
    assert str(path) in message


# The same idea for the rules that only apply to I2C.
I2C_CASES = [
    # 0x03 is in the range the I2C standard reserves.
    (_set(["connections", "i2c", "sensor", "address"], 0x03), "connections.i2c.sensor.address:"),
    # A valid address, but not one the limits allow.
    (
        _set(["limits", "allowed_i2c_addresses"], [0x50]),
        "connections.i2c.sensor.address: 0x48 is not in limits.allowed_i2c_addresses",
    ),
    # A step may only use a device that connections declares.
    (_set(["steps", 0, "device"], "ghost"), "steps[0].device: 'ghost' is not declared"),
    # Registers are one byte, so 0x1FF is too large.
    (_set(["steps", 1, "register"], 0x1FF), "steps[1].register:"),
    # Step 2 already has min and max; adding expect makes it ambiguous.
    (_set(["steps", 2, "expect"], 20), "steps[2]: use either expect or min/max, not both"),
    # Step 2's max is 35, so a min of 40 is upside down.
    (_set(["steps", 2, "min"], 40.0), "steps[2]: min must not be greater than max"),
]


#####################################################
# Each way of breaking the I2C preset is rejected with a clear error.
#
# In:  tmp_path - empty temporary folder (pytest fixture)
#      i2c      - the I2C starter preset as a dict (fixture)
#      mutate   - function that breaks the preset in one way
#      expected - text the error message must contain
# Out: nothing; fails if the file is accepted or the error lacks the
#      expected text
#
#####################################################
@pytest.mark.parametrize("mutate, expected", I2C_CASES)
def test_malformed_i2c_preset_is_rejected(tmp_path, i2c, mutate, expected):
    data = copy.deepcopy(i2c)
    mutate(data)
    path = _write(tmp_path, data, "i2c_sensor_read.yaml")
    with pytest.raises(PresetError) as excinfo:
        load_preset(path)
    assert expected in str(excinfo.value)


#####################################################
# The validator reports in two passes, and each pass lists everything.
# The preset used here has one field problem (no name) and two
# cross-reference problems (an undeclared pin and an unknown report
# entry).
#
# In:  tmp_path - empty temporary folder (pytest fixture)
#      gpio     - the GPIO starter preset as a dict (fixture)
# Out: nothing; fails if either pass reports the wrong problems
#
#####################################################
def test_all_problems_are_reported_together(tmp_path, gpio):
    gpio["steps"][0]["pin"] = "nowhere"
    gpio["report"] = ["ghost"]
    del gpio["name"]
    # First pass: only the field problem, because cross-references are not
    # checked until every field is valid on its own.
    with pytest.raises(PresetError) as excinfo:
        load_preset(_write(tmp_path, gpio))
    assert excinfo.value.problems == ["name: Field required"]

    # Second pass: with the field fixed, both remaining problems come out at
    # once rather than one per run.
    gpio["name"] = "GPIO loopback"
    with pytest.raises(PresetError) as excinfo:
        load_preset(_write(tmp_path, gpio))
    assert len(excinfo.value.problems) == 2


# ---------------------------------------------------------------------------
# Files that are not usable YAML at all
# ---------------------------------------------------------------------------


#####################################################
# A file that is not usable YAML is rejected with a clear error.
#
# In:  tmp_path - empty temporary folder (pytest fixture)
#      text     - the raw file contents to try
#      expected - text the error message must contain
# Out: nothing; fails if the file is accepted or the error lacks the
#      expected text
#
#####################################################
@pytest.mark.parametrize(
    "text, expected",
    [
        # Broken punctuation: the message gives the position.
        ("id: [unclosed", "invalid YAML: line"),
        # The same label twice in one mapping.
        ("id: a\nid: b\n", "invalid YAML: line 2, column 1: duplicate key 'id'"),
        # Valid YAML that is not a set of labelled fields.
        ("", "top level must be a mapping"),
        ("- just\n- a list\n", "top level must be a mapping"),
    ],
)
def test_unparseable_file_is_rejected(tmp_path, text, expected):
    with pytest.raises(PresetError) as excinfo:
        load_preset(_write(tmp_path, text))
    assert expected in str(excinfo.value)


#####################################################
# A path that does not exist gives PresetError, not a raw OS error.
#
# In:  tmp_path - empty temporary folder (pytest fixture)
# Out: nothing; fails if any other error, or none, is raised
#
#####################################################
def test_missing_file_is_rejected(tmp_path):
    with pytest.raises(PresetError, match="cannot read file"):
        load_preset(tmp_path / "missing.yaml")


# ---------------------------------------------------------------------------
# Per-check results (what the web page displays)
# ---------------------------------------------------------------------------


#####################################################
# Reduces check_preset's result to something easy to compare.
#
# In:  path - the preset file to check
# Out: a dict of check id -> "passed", "failed" or "not_checked"
#
#####################################################
def _statuses(path):
    return {check["id"]: check["status"] for check in check_preset(path)}


#####################################################
# A problem between sections fails only the checks it breaks; every
# other check still counts as passed.
#
# In:  tmp_path - empty temporary folder (pytest fixture)
#      gpio     - the GPIO starter preset as a dict (fixture)
# Out: nothing; fails if any check has the wrong status
#
#####################################################
def test_checks_fail_individually(tmp_path, gpio):
    gpio["steps"][0]["pin"] = "nowhere"
    gpio["report"] = ["ghost"]
    gpio["id"] = "something_else"
    statuses = _statuses(_write(tmp_path, gpio))

    failed = {check for check, status in statuses.items() if status == "failed"}
    assert failed == {"references", "report", "id"}
    assert "not_checked" not in statuses.values()


#####################################################
# The messages for a failed check are filed under that check.
#
# In:  tmp_path - empty temporary folder (pytest fixture)
#      gpio     - the GPIO starter preset as a dict (fixture)
# Out: nothing; fails if the message is missing or under another check
#
#####################################################
def test_check_carries_its_problems(tmp_path, gpio):
    gpio["connections"]["pins"]["drive"] = "D7"
    checks = {check["id"]: check for check in check_preset(_write(tmp_path, gpio))}
    assert checks["limits"]["problems"] == [
        "connections.pins.drive: D7 is not in limits.allowed_pins"
    ]
    assert checks["pins"]["problems"] == []


#####################################################
# When a field is wrong, the checks that compare sections are reported
# as not checked rather than passed, because they never ran.
#
# In:  tmp_path - empty temporary folder (pytest fixture)
#      gpio     - the GPIO starter preset as a dict (fixture)
# Out: nothing; fails if any check has the wrong status
#
#####################################################
def test_later_checks_are_not_checked_after_a_field_error(tmp_path, gpio):
    del gpio["limits"]
    statuses = _statuses(_write(tmp_path, gpio))
    assert statuses["required"] == "failed"
    assert statuses["known"] == statuses["values"] == "passed"
    for later in ("limits", "pins", "references", "unique", "report", "id"):
        assert statuses[later] == "not_checked"


#####################################################
# A step with an unknown action is not looked at any further, so the
# other field checks cannot be called passed.
#
# In:  tmp_path - empty temporary folder (pytest fixture)
#      gpio     - the GPIO starter preset as a dict (fixture)
# Out: nothing; fails if any check has the wrong status
#
#####################################################
def test_unknown_action_leaves_field_checks_unchecked(tmp_path, gpio):
    gpio["steps"][0]["action"] = "flash_firmware"
    statuses = _statuses(_write(tmp_path, gpio))
    assert statuses["known"] == "failed"
    assert statuses["required"] == statuses["values"] == "not_checked"


#####################################################
# A file that cannot be read or parsed fails that one check, and
# nothing after it is run.
#
# In:  tmp_path - empty temporary folder (pytest fixture)
# Out: nothing; fails if any check has the wrong status
#
#####################################################
def test_unusable_file_stops_the_checks(tmp_path):
    statuses = _statuses(tmp_path / "missing.yaml")
    assert statuses["readable"] == "failed"
    assert set(list(statuses.values())[1:]) == {"not_checked"}

    statuses = _statuses(_write(tmp_path, "id: [unclosed"))
    assert statuses["readable"] == "passed"
    assert statuses["yaml"] == "failed"
    assert set(list(statuses.values())[2:]) == {"not_checked"}


# ---------------------------------------------------------------------------
# The command line
# ---------------------------------------------------------------------------


#####################################################
# "validate" exits 0 when every file passes and 1 when one is rejected.
#
# In:  tmp_path - empty temporary folder (pytest fixture)
#      gpio     - the GPIO starter preset as a dict (fixture)
#      capsys   - pytest fixture that captures what the code prints,
#                 split into normal output (out) and error output (err)
# Out: nothing; fails on a wrong exit code or missing output
#
#####################################################
def test_cli_exit_codes(tmp_path, gpio, capsys):
    assert main(["validate", str(PRESETS)]) == 0
    assert "gpio_loopback.yaml: OK" in capsys.readouterr().out

    del gpio["limits"]
    bad = _write(tmp_path, gpio)
    assert main(["validate", str(bad)]) == 1
    assert "limits: Field required" in capsys.readouterr().err
