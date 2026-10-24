"""Role boundaries. Replace simulation adapters when physical boards are available."""
import math

from ..safety import SafeCommandExecutor, SafetyValidator, load_limits
from ..safety.mock_hardware import MockHardware

# Executor actions that would touch DUT pins; each must also pass the station's safety limits.
STATION_ACTIONS = ("set_output", "read_pin")


def simulated_dut_io(payload):
    # No physical outputs are enabled by this hello-world implementation.
    return {"mode": "simulation", "dut_response": "hello from DUT"}


def simulated_reference_measurement(payload):
    return {"voltage_v": 3.3, "min_v": 3.0, "max_v": 3.6}


def process(role, message, orchestrator, station=None):
    if station is None:
        station = SafeCommandExecutor(SafetyValidator(load_limits()), MockHardware())
    payload = dict(message["payload"])
    trace = payload.get("trace", [])
    if not isinstance(trace, list) or any(not isinstance(item, str) for item in trace):
        raise ValueError("trace must be a list of role names")
    payload["trace"] = trace + [role]
    def dispatch(action, arguments, handler):
        return orchestrator.execute(message, action, arguments, handler)

    if role == "executor":
        action = payload.get("action", "simulate_dut")
        arguments = payload.get("arguments", {})
        if not isinstance(action, str) or not isinstance(arguments, dict):
            raise ValueError("invalid action request")

        def execute():
            if action == "simulate_dut":
                return simulated_dut_io(payload)
            if action == "set_simulated_voltage":
                return {"mode": "simulation", "voltage_v": arguments["voltage_v"]}
            if action in STATION_ACTIONS:
                result = station.execute({**arguments, "action": action})
                if not result.accepted:
                    raise PermissionError("station safety: " + result.reason)
                return {"mode": "simulation", "station": station.validator.limits.station_id,
                        "hardware_result": result.hardware_result}
            raise ValueError("no adapter installed for action: " + action)

        payload["execution"] = dispatch(action, arguments, execute)
    elif role == "monitor":
        payload["reference"] = dispatch("read_reference", {}, lambda: simulated_reference_measurement(payload))
    elif role == "triage":
        dispatch("classify", {}, lambda: None)
        reference = payload.get("reference", {})
        values = [reference.get(key) for key in ("voltage_v", "min_v", "max_v")]
        valid = all(type(value) in (int, float) and math.isfinite(value) for value in values)
        if not valid or values[1] > values[2]:
            classification = "unknown"
        else:
            classification = "pass" if values[1] <= values[0] <= values[2] else "voltage_out_of_range"
        payload["triage"] = {"classification": classification, "method": "deterministic_threshold_v1"}
    elif role == "reasoner_reporter":
        dispatch("draft_report", {}, lambda: None)
        classification = payload["triage"]["classification"]
        payload["report"] = {
            "summary": f"Simulated hello-world run: {classification}.",
            "evidence": ["payload.execution", "payload.reference", "payload.triage"],
            "method": "template_v1", "requires_human_review": True,
        }
    else:
        raise ValueError("unknown role")
    return payload
