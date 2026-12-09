import json
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any


class LimitsConfigError(Exception):
    """Raised when a station limits configuration is invalid."""


@dataclass(frozen=True)
class StationLimits:
    station_id: str
    max_voltage_v: float
    max_current_a: float
    allowed_pins: tuple[int, ...]
    temperature_ceiling_c: float
    max_retries: int
    persistent_failure_threshold: int = 2

    @classmethod
    def conservative_defaults(cls) -> "StationLimits":
        """
        Fail-closed defaults.

        If no station configuration is supplied, no potentially dangerous
        hardware action should be allowed.
        """
        return cls(
            station_id="default-safe",
            max_voltage_v=0.0,
            max_current_a=0.0,
            allowed_pins=(),
            temperature_ceiling_c=0.0,
            max_retries=0,
        )

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "StationLimits":
        required_fields = {
            "station_id",
            "max_voltage_v",
            "max_current_a",
            "allowed_pins",
            "temperature_ceiling_c",
            "max_retries",
        }

        missing = required_fields - data.keys()

        if missing:
            raise LimitsConfigError(
                f"Missing required configuration fields: "
                f"{', '.join(sorted(missing))}"
            )

        station_id = data["station_id"]

        if not isinstance(station_id, str) or not station_id.strip():
            raise LimitsConfigError("station_id must be a non-empty string")

        max_voltage = _validate_nonnegative_number(
            data["max_voltage_v"], "max_voltage_v"
        )

        max_current = _validate_nonnegative_number(
            data["max_current_a"], "max_current_a"
        )

        temperature_ceiling = _validate_number(
            data["temperature_ceiling_c"], "temperature_ceiling_c"
        )

        max_retries = data["max_retries"]

        if (
            not isinstance(max_retries, int)
            or isinstance(max_retries, bool)
            or max_retries < 0
        ):
            raise LimitsConfigError(
                "max_retries must be a non-negative integer"
            )

        persistent_failure_threshold = data.get(
            "persistent_failure_threshold", cls.persistent_failure_threshold
        )
        if type(persistent_failure_threshold) is not int or persistent_failure_threshold < 2:
            raise LimitsConfigError("persistent_failure_threshold must be an integer of at least 2")

        allowed_pins_raw = data["allowed_pins"]

        if not isinstance(allowed_pins_raw, list):
            raise LimitsConfigError("allowed_pins must be a JSON list")

        allowed_pins: list[int] = []

        for pin in allowed_pins_raw:
            if (
                not isinstance(pin, int)
                or isinstance(pin, bool)
                or pin < 0
            ):
                raise LimitsConfigError(
                    "Every allowed pin must be a non-negative integer"
                )

            if pin in allowed_pins:
                raise LimitsConfigError(
                    f"Duplicate pin found in allowed_pins: {pin}"
                )

            allowed_pins.append(pin)

        return cls(
            station_id=station_id.strip(),
            max_voltage_v=max_voltage,
            max_current_a=max_current,
            allowed_pins=tuple(allowed_pins),
            temperature_ceiling_c=temperature_ceiling,
            max_retries=max_retries,
            persistent_failure_threshold=persistent_failure_threshold,
        )


def load_limits(
    config_path: str | Path | None = None,
) -> StationLimits:
    """
    Load limits from a JSON file.

    If config_path is None, conservative fail-closed defaults are used.

    If a file path is explicitly supplied but the file is missing or
    malformed, an exception is raised rather than silently allowing
    hardware access.
    """
    if config_path is None:
        return StationLimits.conservative_defaults()

    path = Path(config_path)

    if not path.exists():
        raise LimitsConfigError(f"Limits file does not exist: {path}")

    if not path.is_file():
        raise LimitsConfigError(f"Limits path is not a file: {path}")

    try:
        with path.open("r", encoding="utf-8") as file:
            data = json.load(file)
    except json.JSONDecodeError as exc:
        raise LimitsConfigError(
            f"Invalid JSON in limits file: {exc}"
        ) from exc
    except OSError as exc:
        raise LimitsConfigError(
            f"Could not read limits file: {exc}"
        ) from exc

    if not isinstance(data, dict):
        raise LimitsConfigError(
            "Limits file must contain a JSON object"
        )

    return StationLimits.from_dict(data)


def _validate_number(value: Any, field_name: str) -> float:
    if (
        not isinstance(value, (int, float))
        or isinstance(value, bool)
    ):
        raise LimitsConfigError(f"{field_name} must be a number")

    value = float(value)

    if not math.isfinite(value):
        raise LimitsConfigError(f"{field_name} must be finite")

    return value


def _validate_nonnegative_number(
    value: Any,
    field_name: str,
) -> float:
    value = _validate_number(value, field_name)

    if value < 0:
        raise LimitsConfigError(
            f"{field_name} must be non-negative"
        )

    return value
