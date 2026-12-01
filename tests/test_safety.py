import json
import logging

import pytest

from teststation.safety.executor import SafeCommandExecutor
from teststation.safety.limits import (
    LimitsConfigError,
    StationLimits,
    load_limits,
)
from teststation.safety.mock_hardware import MockHardware
from teststation.safety.validator import SafetyValidator


@pytest.fixture
def limits():
    return StationLimits(
        station_id="test-station",
        max_voltage_v=3.3,
        max_current_a=0.02,
        allowed_pins=(2, 3, 4, 5),
        temperature_ceiling_c=60.0,
        max_retries=2,
    )


@pytest.fixture
def hardware():
    return MockHardware(temperature_c=25.0)


@pytest.fixture
def executor(limits, hardware):
    validator = SafetyValidator(limits)
    return SafeCommandExecutor(validator, hardware)


@pytest.mark.parametrize("threshold", [None, 3, 1, True])
def test_load_limits_file(tmp_path, threshold):
    config = {
        "station_id": "station-1",
        "max_voltage_v": 3.3,
        "max_current_a": 0.02,
        "allowed_pins": [2, 3, 4],
        "temperature_ceiling_c": 60.0,
        "max_retries": 2,
    }
    if threshold is not None:
        config["persistent_failure_threshold"] = threshold

    path = tmp_path / "station.json"
    path.write_text(json.dumps(config), encoding="utf-8")

    if threshold in (1, True):
        with pytest.raises(LimitsConfigError, match="persistent_failure_threshold"):
            load_limits(path)
        return

    limits = load_limits(path)

    assert limits.station_id == "station-1"
    assert limits.max_voltage_v == 3.3
    assert limits.max_current_a == 0.02
    assert limits.allowed_pins == (2, 3, 4)
    assert limits.temperature_ceiling_c == 60.0
    assert limits.max_retries == 2
    assert limits.persistent_failure_threshold == (threshold or 2)


def test_no_file_uses_conservative_defaults():
    limits = load_limits()

    assert limits.max_voltage_v == 0.0
    assert limits.max_current_a == 0.0
    assert limits.allowed_pins == ()
    assert limits.temperature_ceiling_c == 0.0
    assert limits.max_retries == 0


def test_explicit_missing_file_fails_closed():
    with pytest.raises(LimitsConfigError):
        load_limits("file_that_does_not_exist.json")


def test_missing_config_field_is_rejected():
    config = {
        "station_id": "station-1",
        "max_voltage_v": 3.3,
    }

    with pytest.raises(LimitsConfigError):
        StationLimits.from_dict(config)


def test_valid_output_executes(executor, hardware):
    command = {
        "action": "set_output",
        "pin": 3,
        "voltage_v": 3.0,
        "current_a": 0.01,
    }

    result = executor.execute(command)

    assert result.status == "executed"
    assert len(hardware.executed_commands) == 1
    assert hardware.executed_commands[0] == command


def test_voltage_equal_to_maximum_is_allowed(executor, hardware):
    command = {
        "action": "set_output",
        "pin": 3,
        "voltage_v": 3.3,
        "current_a": 0.01,
    }

    result = executor.execute(command)

    assert result.status == "executed"
    assert len(hardware.executed_commands) == 1


def test_voltage_over_maximum_is_rejected(executor, hardware):
    command = {
        "action": "set_output",
        "pin": 3,
        "voltage_v": 3.31,
        "current_a": 0.01,
    }

    result = executor.execute(command)

    assert result.status == "rejected"
    assert "voltage" in result.reason.lower()
    assert len(hardware.executed_commands) == 0


def test_negative_voltage_is_rejected(executor, hardware):
    command = {
        "action": "set_output",
        "pin": 3,
        "voltage_v": -1.0,
        "current_a": 0.01,
    }

    result = executor.execute(command)

    assert result.status == "rejected"
    assert len(hardware.executed_commands) == 0


def test_current_equal_to_maximum_is_allowed(executor, hardware):
    command = {
        "action": "set_output",
        "pin": 3,
        "voltage_v": 3.0,
        "current_a": 0.02,
    }

    result = executor.execute(command)

    assert result.status == "executed"
    assert len(hardware.executed_commands) == 1


def test_current_over_maximum_is_rejected(executor, hardware):
    command = {
        "action": "set_output",
        "pin": 3,
        "voltage_v": 3.0,
        "current_a": 0.03,
    }

    result = executor.execute(command)

    assert result.status == "rejected"
    assert "current" in result.reason.lower()
    assert len(hardware.executed_commands) == 0


def test_allowed_pin_executes(executor, hardware):
    command = {
        "action": "read_pin",
        "pin": 4,
    }

    result = executor.execute(command)

    assert result.status == "executed"
    assert len(hardware.executed_commands) == 1


def test_disallowed_pin_is_rejected(executor, hardware):
    command = {
        "action": "read_pin",
        "pin": 10,
    }

    result = executor.execute(command)

    assert result.status == "rejected"
    assert "pin 10" in result.reason.lower()
    assert len(hardware.executed_commands) == 0


def test_temperature_equal_to_ceiling_is_allowed(executor, hardware):
    hardware.set_temperature_c(60.0)

    command = {
        "action": "read_pin",
        "pin": 3,
    }

    result = executor.execute(command)

    assert result.status == "executed"


def test_temperature_over_ceiling_rejects_command(executor, hardware):
    hardware.set_temperature_c(61.0)

    command = {
        "action": "read_pin",
        "pin": 3,
    }

    result = executor.execute(command)

    assert result.status == "rejected"
    assert "temperature" in result.reason.lower()
    assert len(hardware.executed_commands) == 0


def test_retry_equal_to_maximum_is_allowed(executor, hardware):
    command = {
        "action": "retry_test",
        "retry_count": 2,
    }

    result = executor.execute(command)

    assert result.status == "executed"
    assert len(hardware.executed_commands) == 1


def test_retry_over_maximum_is_rejected(executor, hardware):
    command = {
        "action": "retry_test",
        "retry_count": 3,
    }

    result = executor.execute(command)

    assert result.status == "rejected"
    assert "retry" in result.reason.lower()
    assert len(hardware.executed_commands) == 0


def test_unknown_action_is_rejected(executor, hardware):
    command = {
        "action": "destroy_board"
    }

    result = executor.execute(command)

    assert result.status == "rejected"
    assert "unsupported" in result.reason.lower()
    assert len(hardware.executed_commands) == 0


def test_missing_required_field_is_rejected(executor, hardware):
    command = {
        "action": "set_output",
        "pin": 3,
    }

    result = executor.execute(command)

    assert result.status == "rejected"
    assert len(hardware.executed_commands) == 0


def test_rejected_command_is_logged(executor, hardware, caplog):
    command = {
        "action": "set_output",
        "pin": 10,
        "voltage_v": 3.0,
        "current_a": 0.01,
    }

    with caplog.at_level(
        logging.WARNING,
        logger="teststation.safety",
    ):
        result = executor.execute(command)

    assert result.status == "rejected"

    assert any(
        "REJECTED" in record.message
        and "Pin 10" in record.message
        for record in caplog.records
    )

    assert len(hardware.executed_commands) == 0


def test_default_limits_reject_normal_hardware_command():
    limits = load_limits()
    hardware = MockHardware(temperature_c=25.0)
    validator = SafetyValidator(limits)
    executor = SafeCommandExecutor(validator, hardware)

    command = {
        "action": "set_output",
        "pin": 3,
        "voltage_v": 3.0,
        "current_a": 0.01,
    }

    result = executor.execute(command)

    assert result.status == "rejected"
    assert len(hardware.executed_commands) == 0


class TemperatureFailureHardware(MockHardware):
    def get_temperature_c(self):
        raise RuntimeError("temperature sensor unavailable")


def test_temperature_read_failure_fails_closed(limits):
    hardware = TemperatureFailureHardware()
    validator = SafetyValidator(limits)
    executor = SafeCommandExecutor(validator, hardware)

    command = {
        "action": "read_pin",
        "pin": 3,
    }

    result = executor.execute(command)

    assert result.status == "rejected"
    assert "temperature" in result.reason.lower()
    assert len(hardware.executed_commands) == 0
