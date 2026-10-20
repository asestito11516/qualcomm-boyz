import json
import math
import random
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


SUPPORTED_FAULTS = {
    "stuck_pin",
    "disconnected_sensor",
    "out_of_range_voltage",
    "signal_noise",
}


class FaultConfigError(Exception):
    """Raised when a fault injection configuration is invalid."""


@dataclass(frozen=True)
class FaultConfig:
    fault_type: str
    parameters: dict[str, Any] = field(default_factory=dict)
    enabled: bool = True
    label: str | None = None

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "FaultConfig":
        if not isinstance(data, dict):
            raise FaultConfigError("Fault config must be a JSON object")

        fault_type = data.get("fault_type")
        enabled = data.get("enabled", True)
        parameters = data.get("parameters", {})
        label = data.get("label")

        if not isinstance(enabled, bool):
            raise FaultConfigError("enabled must be a boolean")

        if not isinstance(fault_type, str) or fault_type not in SUPPORTED_FAULTS:
            raise FaultConfigError(
                "fault_type must be one of: " + ", ".join(sorted(SUPPORTED_FAULTS))
            )

        if not isinstance(parameters, dict):
            raise FaultConfigError("parameters must be a JSON object")

        if label is not None and (not isinstance(label, str) or not label.strip()):
            raise FaultConfigError("label must be a non-empty string when supplied")

        config = cls(
            fault_type=fault_type,
            parameters=dict(parameters),
            enabled=enabled,
            label=label.strip() if isinstance(label, str) else None,
        )
        config._validate_parameters()
        return config

    def _validate_parameters(self) -> None:
        if self.fault_type == "stuck_pin":
            _require_fields(self.parameters, "pin", "stuck_value")
            _validate_nonnegative_int(self.parameters["pin"], "pin")
            if self.parameters["stuck_value"] not in (0, 1):
                raise FaultConfigError("stuck_value must be 0 or 1")

        elif self.fault_type == "disconnected_sensor":
            _require_fields(self.parameters, "sensor")
            sensor = self.parameters["sensor"]
            if not isinstance(sensor, str) or not sensor.strip():
                raise FaultConfigError("sensor must be a non-empty string")

        elif self.fault_type == "out_of_range_voltage":
            _require_fields(self.parameters, "voltage_v")
            _validate_number(self.parameters["voltage_v"], "voltage_v")

        elif self.fault_type == "signal_noise":
            _require_fields(self.parameters, "amplitude", "seed")
            amplitude = _validate_number(self.parameters["amplitude"], "amplitude")
            if amplitude < 0:
                raise FaultConfigError("amplitude must be non-negative")
            _validate_nonnegative_int(self.parameters["seed"], "seed")

    def ground_truth(self) -> dict[str, Any]:
        return {
            "fault_type": self.fault_type,
            "label": self.label or self.fault_type,
            "parameters": dict(self.parameters),
        }


def load_fault_config(config_path: str | Path) -> FaultConfig:
    path = Path(config_path)

    if not path.exists():
        raise FaultConfigError(f"Fault config does not exist: {path}")

    if not path.is_file():
        raise FaultConfigError(f"Fault config path is not a file: {path}")

    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise FaultConfigError(f"Invalid JSON in fault config: {exc}") from exc
    except OSError as exc:
        raise FaultConfigError(f"Could not read fault config: {exc}") from exc

    return FaultConfig.from_dict(data)


class FaultInjector:
    """Software fault injector for the simulated device used by v1."""

    def __init__(self, config: FaultConfig | None = None):
        self.config = config
        self._random: random.Random | None = None
        self._reset_random()

    @property
    def injected(self) -> bool:
        return self.config is not None and self.config.enabled

    @property
    def ground_truth(self) -> dict[str, Any] | None:
        if not self.injected:
            return None
        return self.config.ground_truth()

    def set_config(self, config: FaultConfig | None) -> None:
        self.config = config
        self._reset_random()

    def reset(self) -> None:
        self._reset_random()

    def apply_pin(self, pin: int, nominal_value: int) -> int:
        if not self.injected or self.config.fault_type != "stuck_pin":
            return nominal_value

        if pin != self.config.parameters["pin"]:
            return nominal_value

        return int(self.config.parameters["stuck_value"])

    def apply_sensor(self, sensor: str, nominal_value: Any) -> Any:
        if not self.injected or self.config.fault_type != "disconnected_sensor":
            return nominal_value

        if sensor != self.config.parameters["sensor"]:
            return nominal_value

        return None

    def apply_voltage(self, nominal_voltage_v: float) -> float:
        if not self.injected or self.config.fault_type != "out_of_range_voltage":
            return nominal_voltage_v

        return float(self.config.parameters["voltage_v"])

    def apply_signal(self, nominal_value: float) -> float:
        if not self.injected or self.config.fault_type != "signal_noise":
            return nominal_value

        if self._random is None:
            self._reset_random()

        amplitude = float(self.config.parameters["amplitude"])
        return nominal_value + self._random.uniform(-amplitude, amplitude)

    def _reset_random(self) -> None:
        if (
            self.config is not None
            and self.config.enabled
            and self.config.fault_type == "signal_noise"
        ):
            self._random = random.Random(self.config.parameters["seed"])
        else:
            self._random = None


def _require_fields(data: dict[str, Any], *field_names: str) -> None:
    missing = [field for field in field_names if field not in data]
    if missing:
        raise FaultConfigError(
            "Fault config missing required parameter(s): " + ", ".join(missing)
        )


def _validate_number(value: Any, name: str) -> float:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        raise FaultConfigError(f"{name} must be a number")

    number = float(value)
    if not math.isfinite(number):
        raise FaultConfigError(f"{name} must be finite")
    return number


def _validate_nonnegative_int(value: Any, name: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise FaultConfigError(f"{name} must be a non-negative integer")
    return value
