import json

import pytest

from station_safety.fault_injection import (
    FaultConfig,
    FaultConfigError,
    FaultInjector,
    SUPPORTED_FAULTS,
    load_fault_config,
)
from station_safety.fault_records import FaultRunRecord, append_fault_record
from station_safety.fault_suite import run_fault_suite
from station_safety.simulated_device import SimulatedDevice


def test_all_required_faults_are_supported():
    assert {
        "stuck_pin",
        "disconnected_sensor",
        "out_of_range_voltage",
        "signal_noise",
    }.issubset(SUPPORTED_FAULTS)


def test_load_fault_config_from_file(tmp_path):
    path = tmp_path / "fault.json"
    path.write_text(
        json.dumps(
            {
                "enabled": True,
                "fault_type": "stuck_pin",
                "parameters": {"pin": 2, "stuck_value": 1},
            }
        ),
        encoding="utf-8",
    )

    config = load_fault_config(path)

    assert config.fault_type == "stuck_pin"
    assert config.enabled is True
    assert config.parameters["pin"] == 2


def test_invalid_fault_type_is_rejected():
    with pytest.raises(FaultConfigError):
        FaultConfig.from_dict(
            {
                "fault_type": "made_up_fault",
                "parameters": {},
            }
        )


def test_stuck_pin_overrides_target_pin_only():
    config = FaultConfig.from_dict(
        {
            "fault_type": "stuck_pin",
            "parameters": {"pin": 2, "stuck_value": 1},
        }
    )
    device = SimulatedDevice("station-1", config)

    observations = device.collect_observations()

    assert observations["pins"]["2"] == 1
    assert observations["pins"]["3"] == 1
    assert observations["pins"]["4"] == 0


def test_disconnected_sensor_reports_no_value():
    config = FaultConfig.from_dict(
        {
            "fault_type": "disconnected_sensor",
            "parameters": {"sensor": "temperature"},
        }
    )
    device = SimulatedDevice("station-1", config)

    observations = device.collect_observations()

    assert observations["temperature_sensor"]["connected"] is False
    assert observations["temperature_sensor"]["value"] is None


def test_out_of_range_voltage_is_injected():
    config = FaultConfig.from_dict(
        {
            "fault_type": "out_of_range_voltage",
            "parameters": {"voltage_v": 5.0},
        }
    )
    device = SimulatedDevice("station-1", config)

    observations = device.collect_observations()

    assert observations["voltage_v"] == 5.0


def test_signal_noise_is_repeatable_with_seed():
    config = FaultConfig.from_dict(
        {
            "fault_type": "signal_noise",
            "parameters": {"amplitude": 0.25, "seed": 620},
        }
    )
    device = SimulatedDevice("station-1", config)

    first = device.collect_observations()["signal_samples"]
    device.reset()
    second = device.collect_observations()["signal_samples"]

    assert first == second
    assert any(sample != 1.0 for sample in first)


def test_disabled_fault_is_not_injected():
    config = FaultConfig.from_dict(
        {
            "enabled": False,
            "fault_type": "out_of_range_voltage",
            "parameters": {"voltage_v": 5.0},
        }
    )
    device = SimulatedDevice("station-1", config)

    observations = device.collect_observations()

    assert device.injector.injected is False
    assert device.injector.ground_truth is None
    assert observations["voltage_v"] == 3.0


def test_fault_record_flags_injected_run_and_ground_truth(tmp_path):
    record_file = tmp_path / "fault_runs.jsonl"
    record = FaultRunRecord.create(
        run_id="run-1",
        station_id="station-1",
        injected=True,
        ground_truth={
            "fault_type": "stuck_pin",
            "label": "GPIO pin stuck high",
            "parameters": {"pin": 2, "stuck_value": 1},
        },
        observations={"pins": {"2": 1}},
    )

    append_fault_record(record, record_file)
    saved = json.loads(record_file.read_text(encoding="utf-8").strip())

    assert saved["injected"] is True
    assert saved["ground_truth"]["fault_type"] == "stuck_pin"
    assert saved["ground_truth"]["parameters"]["pin"] == 2


def test_fault_suite_runs_baseline_and_four_faults(tmp_path):
    record_file = tmp_path / "fault_runs.jsonl"
    records = run_fault_suite("config/fault_suite.json", record_file)

    assert len(records) == 5
    assert records[0].injected is False

    injected = [record for record in records if record.injected]
    assert len(injected) == 4
    assert {record.ground_truth["fault_type"] for record in injected} == {
        "stuck_pin",
        "disconnected_sensor",
        "out_of_range_voltage",
        "signal_noise",
    }

    saved_lines = record_file.read_text(encoding="utf-8").splitlines()
    assert len(saved_lines) == 5
    assert all("injected" in json.loads(line) for line in saved_lines)
    assert all("ground_truth" in json.loads(line) for line in saved_lines)


def test_fault_suite_signal_noise_is_repeatable(tmp_path):
    first_file = tmp_path / "first.jsonl"
    second_file = tmp_path / "second.jsonl"

    first = run_fault_suite("config/fault_suite.json", first_file)
    second = run_fault_suite("config/fault_suite.json", second_file)

    first_noise = next(
        record for record in first
        if record.ground_truth and record.ground_truth["fault_type"] == "signal_noise"
    )
    second_noise = next(
        record for record in second
        if record.ground_truth and record.ground_truth["fault_type"] == "signal_noise"
    )

    assert (
        first_noise.observations["signal_samples"]
        == second_noise.observations["signal_samples"]
    )
