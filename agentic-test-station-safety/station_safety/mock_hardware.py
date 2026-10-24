from typing import Any


class MockHardware:
    """
    Fake hardware implementation for development and automated testing.

    Later this class can be replaced by an implementation that communicates
    through Arduino UNO Q Bridge RPC.
    """

    def __init__(
        self,
        temperature_c: float = 25.0,
    ):
        self.temperature_c = temperature_c
        self.executed_commands: list[dict[str, Any]] = []

    def get_temperature_c(self) -> float:
        return self.temperature_c

    def set_temperature_c(
        self,
        temperature_c: float,
    ) -> None:
        self.temperature_c = temperature_c

    def execute(
        self,
        command: dict[str, Any],
    ) -> dict[str, Any]:
        command_copy = dict(command)
        self.executed_commands.append(command_copy)

        return {
            "success": True,
            "command": command_copy,
        }
