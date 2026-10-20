from pathlib import Path

from station_safety.fault_injection import FaultConfig
from station_safety.fault_records import FaultRunRecord, append_fault_record
from station_safety.fault_suite import run_fault_suite
from station_safety.simulated_device import SimulatedDevice


RECORD_FILE = Path("logs/fault_demo_runs.jsonl")
STATION_ID = "station-1"


FAULTS = {
    "1": ("Normal device - no fault", None),
    "2": (
        "Stuck pin",
        {
            "enabled": True,
            "fault_type": "stuck_pin",
            "label": "GPIO pin 2 stuck high",
            "parameters": {"pin": 2, "stuck_value": 1},
        },
    ),
    "3": (
        "Disconnected sensor",
        {
            "enabled": True,
            "fault_type": "disconnected_sensor",
            "label": "Temperature sensor disconnected",
            "parameters": {"sensor": "temperature"},
        },
    ),
    "4": (
        "Out-of-range voltage",
        {
            "enabled": True,
            "fault_type": "out_of_range_voltage",
            "label": "Voltage above expected range",
            "parameters": {"voltage_v": 5.0},
        },
    ),
    "5": (
        "Signal noise",
        {
            "enabled": True,
            "fault_type": "signal_noise",
            "label": "Deterministic signal noise",
            "parameters": {"amplitude": 0.25, "seed": 620},
        },
    ),
}


def print_observations(observations):
    print("\nObserved device state:")
    print(f"  GPIO pins: {observations['pins']}")
    sensor = observations["temperature_sensor"]
    if sensor["connected"]:
        print(f"  Temperature sensor: connected, value={sensor['value']}")
    else:
        print("  Temperature sensor: DISCONNECTED")
    print(f"  Voltage: {observations['voltage_v']} V")
    print(f"  Signal samples: {observations['signal_samples']}")


def run_single_fault(name, config_data):
    config = FaultConfig.from_dict(config_data) if config_data is not None else None
    device = SimulatedDevice(STATION_ID, config)
    observations = device.collect_observations(sample_count=5)

    slug = name.lower().replace(" ", "-").replace("-/-", "-")
    record = FaultRunRecord.create(
        run_id=f"demo-{slug}",
        station_id=STATION_ID,
        injected=device.injector.injected,
        ground_truth=device.injector.ground_truth,
        observations=observations,
    )
    append_fault_record(record, RECORD_FILE)

    print("\n" + "=" * 60)
    print(f"RUNNING: {name.upper()}")
    print("=" * 60)
    print_observations(observations)
    print("\nRun record:")
    print(f"  Injected run: {'YES' if record.injected else 'NO'}")
    if record.ground_truth is None:
        print("  Ground truth: none")
    else:
        print(f"  Ground truth: {record.ground_truth['fault_type']}")
        print(f"  Label: {record.ground_truth['label']}")
        print(f"  Parameters: {record.ground_truth['parameters']}")
    print(f"  Saved to: {RECORD_FILE}")


def run_full_suite():
    print("\nRunning baseline plus all four required faults...")
    records = run_fault_suite("config/fault_suite.json", RECORD_FILE)
    print(f"\nCompleted {len(records)} runs:")
    for record in records:
        fault = record.ground_truth["fault_type"] if record.ground_truth else "none"
        print(
            f"  {record.run_id}: injected={record.injected}, "
            f"ground_truth={fault}"
        )
    print(f"\nRecords saved to: {RECORD_FILE}")


def main():
    while True:
        print("\n" + "=" * 60)
        print("FAULT INJECTION DEMO")
        print("=" * 60)
        print("1. Normal device - no fault")
        print("2. Inject stuck pin")
        print("3. Inject disconnected sensor")
        print("4. Inject out-of-range voltage")
        print("5. Inject signal noise")
        print("6. Run full fault suite")
        print("7. Exit")

        choice = input("\nChoose an option: ").strip()

        if choice in FAULTS:
            name, config_data = FAULTS[choice]
            run_single_fault(name, config_data)
        elif choice == "6":
            run_full_suite()
        elif choice == "7":
            print("Exiting fault injection demo.")
            break
        else:
            print("Invalid choice. Enter a number from 1 to 7.")


if __name__ == "__main__":
    main()
