from typing import Any

from .fault_injection import FaultConfig, FaultInjector


class SimulatedDevice:
    """Deterministic software DUT that can expose one configured known fault."""

    def __init__(
        self,
        station_id: str,
        fault_config: FaultConfig | None = None,
    ):
        self.station_id = station_id
        self.injector = FaultInjector(fault_config)
        self.nominal_voltage_v = 3.0
        self.nominal_sensor_value = 25.0
        self.nominal_signal_value = 1.0
        self.nominal_pins = {2: 0, 3: 1, 4: 0, 5: 1}

    def reset(self) -> None:
        self.injector.reset()

    def set_fault(self, fault_config: FaultConfig | None) -> None:
        self.injector.set_config(fault_config)

    def collect_observations(self, sample_count: int = 5) -> dict[str, Any]:
        if sample_count <= 0:
            raise ValueError("sample_count must be positive")

        pins = {
            str(pin): self.injector.apply_pin(pin, value)
            for pin, value in self.nominal_pins.items()
        }

        sensor_value = self.injector.apply_sensor(
            "temperature",
            self.nominal_sensor_value,
        )

        signal_samples = [
            round(self.injector.apply_signal(self.nominal_signal_value), 6)
            for _ in range(sample_count)
        ]

        return {
            "pins": pins,
            "temperature_sensor": {
                "connected": sensor_value is not None,
                "value": sensor_value,
            },
            "voltage_v": self.injector.apply_voltage(self.nominal_voltage_v),
            "signal_samples": signal_samples,
        }
