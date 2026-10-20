import argparse
import json
from pathlib import Path
from typing import Any

from .fault_injection import FaultConfig, FaultConfigError
from .fault_records import FaultRunRecord, append_fault_record
from .simulated_device import SimulatedDevice


class FaultSuiteError(Exception):
    """Raised when the fault-suite configuration is invalid."""


def load_fault_suite(path: str | Path) -> dict[str, Any]:
    suite_path = Path(path)
    try:
        data = json.loads(suite_path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise FaultSuiteError(f"Fault suite does not exist: {suite_path}") from exc
    except json.JSONDecodeError as exc:
        raise FaultSuiteError(f"Invalid JSON in fault suite: {exc}") from exc
    except OSError as exc:
        raise FaultSuiteError(f"Could not read fault suite: {exc}") from exc

    if not isinstance(data, dict):
        raise FaultSuiteError("Fault suite must be a JSON object")

    station_id = data.get("station_id")
    cases = data.get("cases")

    if not isinstance(station_id, str) or not station_id.strip():
        raise FaultSuiteError("station_id must be a non-empty string")

    if not isinstance(cases, list) or not cases:
        raise FaultSuiteError("cases must be a non-empty JSON list")

    return data


def run_fault_suite(
    suite_path: str | Path = "config/fault_suite.json",
    record_file: str | Path = "logs/fault_runs.jsonl",
) -> list[FaultRunRecord]:
    suite = load_fault_suite(suite_path)
    station_id = suite["station_id"].strip()
    device = SimulatedDevice(station_id)
    records: list[FaultRunRecord] = []

    for index, case in enumerate(suite["cases"], start=1):
        if not isinstance(case, dict):
            raise FaultSuiteError(f"case {index} must be a JSON object")

        name = case.get("name")
        config_data = case.get("fault")
        sample_count = case.get("sample_count", 5)

        if not isinstance(name, str) or not name.strip():
            raise FaultSuiteError(f"case {index} requires a non-empty name")

        if not isinstance(sample_count, int) or isinstance(sample_count, bool) or sample_count <= 0:
            raise FaultSuiteError(f"case {index} sample_count must be a positive integer")

        if config_data is None:
            fault_config = None
        else:
            try:
                fault_config = FaultConfig.from_dict(config_data)
            except FaultConfigError as exc:
                raise FaultSuiteError(f"case {index} has invalid fault config: {exc}") from exc

        device.set_fault(fault_config)
        device.reset()
        observations = device.collect_observations(sample_count=sample_count)

        record = FaultRunRecord.create(
            run_id=f"{station_id}-{index:02d}-{name.strip().replace(' ', '-').lower()}",
            station_id=station_id,
            injected=device.injector.injected,
            ground_truth=device.injector.ground_truth,
            observations=observations,
        )
        append_fault_record(record, record_file)
        records.append(record)

    return records


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the repeatable simulated fault suite")
    parser.add_argument(
        "--suite",
        default="config/fault_suite.json",
        help="Path to the fault suite JSON file",
    )
    parser.add_argument(
        "--records",
        default="logs/fault_runs.jsonl",
        help="JSONL output file for flagged run records",
    )
    args = parser.parse_args()

    records = run_fault_suite(args.suite, args.records)

    print(f"Completed {len(records)} fault-suite runs")
    for record in records:
        fault_name = (
            record.ground_truth["fault_type"]
            if record.ground_truth is not None
            else "none"
        )
        print(
            f"{record.run_id}: injected={record.injected} "
            f"ground_truth={fault_name}"
        )
    print(f"Run records written to {args.records}")


if __name__ == "__main__":
    main()
