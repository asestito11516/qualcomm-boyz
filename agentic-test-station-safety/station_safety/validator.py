import math
from collections.abc import Mapping
from typing import Any

from .limits import StationLimits


class SafetyViolation(Exception):
    """Raised when a requested command violates station safety limits."""


class SafetyValidator:
    """
    Validates every requested hardware command before execution.
    """

    SUPPORTED_ACTIONS = {
        "set_output",
        "read_pin",
        "retry_test",
    }

    def __init__(self, limits: StationLimits):
        self.limits = limits

    def validate(
        self,
        command: Mapping[str, Any],
        current_temperature_c: float,
    ) -> None:
        if not isinstance(command, Mapping):
            raise SafetyViolation("Command must be a mapping/object")

        self._validate_temperature(current_temperature_c)

        action = command.get("action")

        if not isinstance(action, str) or not action:
            raise SafetyViolation(
                "Command is missing a valid action"
            )

        if action not in self.SUPPORTED_ACTIONS:
            raise SafetyViolation(
                f"Unsupported command action: {action}"
            )

        if action == "set_output":
            self._validate_set_output(command)
        elif action == "read_pin":
            self._validate_read_pin(command)
        elif action == "retry_test":
            self._validate_retry(command)

    def _validate_set_output(
        self,
        command: Mapping[str, Any],
    ) -> None:
        self._require_fields(
            command,
            "pin",
            "voltage_v",
            "current_a",
        )

        self._validate_pin(command["pin"])

        voltage = self._validate_nonnegative_number(
            command["voltage_v"],
            "voltage_v",
        )

        current = self._validate_nonnegative_number(
            command["current_a"],
            "current_a",
        )

        if voltage > self.limits.max_voltage_v:
            raise SafetyViolation(
                f"Requested voltage {voltage} V exceeds "
                f"station maximum of {self.limits.max_voltage_v} V"
            )

        if current > self.limits.max_current_a:
            raise SafetyViolation(
                f"Requested current {current} A exceeds "
                f"station maximum of {self.limits.max_current_a} A"
            )

    def _validate_read_pin(
        self,
        command: Mapping[str, Any],
    ) -> None:
        self._require_fields(command, "pin")
        self._validate_pin(command["pin"])

    def _validate_retry(
        self,
        command: Mapping[str, Any],
    ) -> None:
        self._require_fields(command, "retry_count")

        retry_count = command["retry_count"]

        if (
            not isinstance(retry_count, int)
            or isinstance(retry_count, bool)
        ):
            raise SafetyViolation("retry_count must be an integer")

        if retry_count < 0:
            raise SafetyViolation("retry_count cannot be negative")

        if retry_count > self.limits.max_retries:
            raise SafetyViolation(
                f"Retry count {retry_count} exceeds "
                f"station maximum of {self.limits.max_retries}"
            )

    def _validate_pin(self, pin: Any) -> int:
        if (
            not isinstance(pin, int)
            or isinstance(pin, bool)
            or pin < 0
        ):
            raise SafetyViolation(
                "pin must be a non-negative integer"
            )

        if pin not in self.limits.allowed_pins:
            raise SafetyViolation(
                f"Pin {pin} is not allowed for station "
                f"{self.limits.station_id}"
            )

        return pin

    def _validate_temperature(
        self,
        temperature_c: Any,
    ) -> None:
        temperature = self._validate_number(
            temperature_c,
            "temperature",
        )

        if temperature > self.limits.temperature_ceiling_c:
            raise SafetyViolation(
                f"Current temperature {temperature} C exceeds "
                f"station ceiling of "
                f"{self.limits.temperature_ceiling_c} C"
            )

    @staticmethod
    def _require_fields(
        command: Mapping[str, Any],
        *field_names: str,
    ) -> None:
        missing = [
            field
            for field in field_names
            if field not in command
        ]

        if missing:
            raise SafetyViolation(
                "Command missing required field(s): "
                + ", ".join(missing)
            )

    @staticmethod
    def _validate_number(
        value: Any,
        name: str,
    ) -> float:
        if (
            not isinstance(value, (int, float))
            or isinstance(value, bool)
        ):
            raise SafetyViolation(f"{name} must be a number")

        number = float(value)

        if not math.isfinite(number):
            raise SafetyViolation(f"{name} must be finite")

        return number

    @classmethod
    def _validate_nonnegative_number(
        cls,
        value: Any,
        name: str,
    ) -> float:
        number = cls._validate_number(value, name)

        if number < 0:
            raise SafetyViolation(f"{name} cannot be negative")

        return number
