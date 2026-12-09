"""Reproducible simulated device readings and the testing-plan fault catalog."""

import argparse
import json
import random
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4


def catalog():
    return json.loads(Path(__file__).with_name("fault_catalog.json").read_text(encoding="utf-8"))


def generate_run(scenario_id="C1", *, station_id="station_1", run_id=None,
                 seed=0, attempt=1, affected_station="station_1"):
    """Generate ten 100-ms samples; attempt is 1-based and supplied by the caller.

    Missing readings are JSON null, never zero. This generates evidence, not
    agent verdicts or coordinator/approval events. No hardware is accessed.
    """
    definition = catalog()
    scenario = next((s for s in definition["scenarios"] if s["id"] == scenario_id), None)
    if scenario is None:
        raise ValueError(f"unknown scenario {scenario_id!r}")
    if scenario["generator"] is None:
        raise ValueError(f"{scenario_id} requires a test harness: {scenario['harness']}")
    if type(attempt) is not int or attempt < 1:
        raise ValueError("attempt must be a positive integer")
    if type(seed) is not int:
        raise ValueError("seed must be an integer")
    if not isinstance(station_id, str) or not station_id.strip():
        raise ValueError("station_id must be non-empty")
    if run_id is not None and (not isinstance(run_id, str) or not run_id.strip()):
        raise ValueError("run_id must be non-empty")
    rng = random.Random(seed)
    kind = scenario["generator"]
    if kind == "station_drift" and station_id != affected_station:
        kind = "nominal"
    if kind == "flaky_once":
        kind = "high" if attempt == 1 else "nominal"
    if kind == "flaky_mixed":
        kind = "nominal" if attempt % 3 == 2 else "high"
    rows = []
    for index in range(10):
        voltage = round(3.3 + rng.uniform(-0.01, 0.01), 4)
        temperature = round(25 + rng.uniform(-0.1, 0.1), 3)
        if kind == "noise":
            voltage = round(rng.uniform(3.1, 3.5), 4)
        elif kind == "edge":
            voltage = 3.599
        elif kind in ("high", "multiple"):
            voltage = 4.2
        elif kind == "low":
            voltage = 2.5
        elif kind == "stuck":
            voltage = 3.3
        elif kind == "dropout" and index >= 5:
            voltage = None
        elif kind == "intermittent_dropout" and index in (3, 4, 7):
            voltage = None
        elif kind in ("drift", "station_drift"):
            voltage = round(3.3 + 0.06 * index, 4)
        elif kind == "drift_inside":
            voltage = round(3.1 + 0.04 * index, 4)
        if kind == "multiple":
            temperature = 60.0
        if kind == "no_response":
            voltage = temperature = None
        rows.append({"elapsed_ms": index * 100, "voltage_v": voltage,
                     "temperature_c": temperature})
    injected = kind not in ("nominal", "noise", "edge", "drift_inside")
    return {"run_id": run_id or str(uuid4()), "station_id": station_id,
            "started_at": datetime.now(timezone.utc).isoformat(),
            "device": definition["device"], "scenario_id": scenario_id,
            "seed": seed, "attempt": attempt, "affected_station": affected_station,
            "injected_fault": kind if injected else "none",
            "stimulus": kind, "spec_limits": definition["spec_limits"], "readings": rows}


def main(argv=None):
    parser = argparse.ArgumentParser(prog="teststation faults", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("catalog", help="print the catalog as JSON")
    run = sub.add_parser("generate", help="append one simulated run to a JSONL log")
    run.add_argument("scenario", choices=[s["id"] for s in catalog()["scenarios"]])
    run.add_argument("--station", default="station_1")
    run.add_argument("--affected-station", default="station_1")
    run.add_argument("--run-id")
    run.add_argument("--seed", type=int, default=0)
    run.add_argument("--attempt", type=int, default=1)
    run.add_argument("--log", type=Path, default=Path("data/fault-runs.jsonl"))
    args = parser.parse_args(argv)
    if args.command == "catalog":
        print(json.dumps(catalog(), indent=2))
        return 0
    try:
        record = generate_run(args.scenario, station_id=args.station, run_id=args.run_id,
                              seed=args.seed, attempt=args.attempt,
                              affected_station=args.affected_station)
        line = json.dumps(record, allow_nan=False)
        args.log.parent.mkdir(parents=True, exist_ok=True)
        with args.log.open("a", encoding="utf-8") as stream:
            stream.write(line + "\n")
    except (OSError, ValueError) as exc:
        parser.exit(1, f"faults: {exc}\n")
    print(line)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
