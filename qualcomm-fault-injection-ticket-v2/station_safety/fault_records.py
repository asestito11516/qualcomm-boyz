import json
import logging
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


logger = logging.getLogger("station_safety")


@dataclass(frozen=True)
class FaultRunRecord:
    run_id: str
    station_id: str
    injected: bool
    ground_truth: dict[str, Any] | None
    observations: dict[str, Any]
    timestamp_utc: str

    @classmethod
    def create(
        cls,
        run_id: str,
        station_id: str,
        injected: bool,
        ground_truth: dict[str, Any] | None,
        observations: dict[str, Any],
    ) -> "FaultRunRecord":
        return cls(
            run_id=run_id,
            station_id=station_id,
            injected=injected,
            ground_truth=ground_truth,
            observations=observations,
            timestamp_utc=datetime.now(timezone.utc).isoformat(),
        )


def append_fault_record(
    record: FaultRunRecord,
    record_file: str | Path = "logs/fault_runs.jsonl",
) -> None:
    path = Path(record_file)
    path.parent.mkdir(parents=True, exist_ok=True)

    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(asdict(record), sort_keys=True) + "\n")

    logger.info(
        "FAULT_RUN run_id=%s station=%s injected=%s ground_truth=%r",
        record.run_id,
        record.station_id,
        record.injected,
        record.ground_truth,
    )
