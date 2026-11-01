import logging
from dataclasses import dataclass
from typing import Any

from .validator import SafetyValidator, SafetyViolation


logger = logging.getLogger("teststation.safety")


@dataclass(frozen=True)
class ExecutionResult:
    status: str
    reason: str | None = None
    hardware_result: Any = None

    @property
    def accepted(self) -> bool:
        return self.status == "executed"


class SafeCommandExecutor:
    """
    Only path through which agent-requested hardware commands should run.

    Every command:
    1. Reads current temperature.
    2. Passes through the SafetyValidator.
    3. Is rejected and logged on any violation.
    4. Reaches hardware only after validation succeeds.
    """

    def __init__(
        self,
        validator: SafetyValidator,
        hardware: Any,
    ):
        self.validator = validator
        self.hardware = hardware

    def execute(
        self,
        command: dict[str, Any],
    ) -> ExecutionResult:
        try:
            current_temperature = self.hardware.get_temperature_c()
        except Exception as exc:
            reason = (
                f"Unable to verify station temperature: {exc}"
            )

            logger.warning(
                "REJECTED station=%s reason=%s command=%r",
                self.validator.limits.station_id,
                reason,
                command,
            )

            return ExecutionResult(
                status="rejected",
                reason=reason,
            )

        try:
            self.validator.validate(
                command,
                current_temperature,
            )
        except SafetyViolation as exc:
            reason = str(exc)

            logger.warning(
                "REJECTED station=%s reason=%s command=%r",
                self.validator.limits.station_id,
                reason,
                command,
            )

            return ExecutionResult(
                status="rejected",
                reason=reason,
            )

        logger.info(
            "APPROVED station=%s command=%r",
            self.validator.limits.station_id,
            command,
        )

        try:
            result = self.hardware.execute(command)
        except Exception as exc:
            reason = f"Hardware execution failed: {exc}"

            logger.exception(
                "EXECUTION_ERROR station=%s reason=%s command=%r",
                self.validator.limits.station_id,
                reason,
                command,
            )

            return ExecutionResult(
                status="error",
                reason=reason,
            )

        logger.info(
            "EXECUTED station=%s command=%r",
            self.validator.limits.station_id,
            command,
        )

        return ExecutionResult(
            status="executed",
            hardware_result=result,
        )
