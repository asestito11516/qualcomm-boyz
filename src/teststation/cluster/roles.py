"""Role boundaries. Replace simulation adapters when physical boards are available."""
import statistics

from .classifier import classify
from .gcp_reporter import build_report
from ..safety import SafeCommandExecutor, SafetyValidator, load_limits
from ..safety.mock_hardware import MockHardware

# Executor actions that would touch DUT pins; each must also pass the station's safety limits.
STATION_ACTIONS = ("set_output", "read_pin")


def simulated_dut_io(payload):
    # No physical outputs are enabled by this hello-world implementation.
    return {"mode": "simulation", "dut_response": "hello from DUT"}


# Reference samples the simulated monitor returns for each injected fault,
# against limits of 3.0-3.6 V. Simulation only: lets a run produce each
# failure category on purpose, so the triage classifier can be checked
# against a known answer.
SIMULATED_SAMPLES = {
    "none": [3.29, 3.31, 3.30, 3.32, 3.28],
    "out_of_range": [4.21, 4.19, 4.20, 4.22, 4.18],
    "intermittent": [3.30, 4.40, 3.31, 3.29, 4.38],
    "no_signal": [0.0, 0.0, 0.0, 0.0, 0.0],
    "noisy": [2.1, 4.4, 2.5, 4.0, 1.9],
    "bad_probe": [12.0, 12.0, 12.0, 12.0, 12.0],
}


def simulated_reference_measurement(payload):
    fault = payload.get("simulated_fault", "none")
    if fault not in SIMULATED_SAMPLES:
        raise ValueError(f"unknown simulated_fault {fault!r}; use one of {sorted(SIMULATED_SAMPLES)}")
    samples = SIMULATED_SAMPLES[fault]
    return {"voltage_v": statistics.median(samples), "samples": samples, "min_v": 3.0, "max_v": 3.6}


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
        payload["triage"] = dispatch("classify", {}, lambda: classify(payload))
    elif role == "reasoner_reporter":
        if "approval_rejection" in payload:
            rejection = payload["approval_rejection"]
            payload["report"] = {"summary": "Action rejected: " + rejection["reason"],
                                 "requires_human_review": True, "requires_replanning": True,
                                 "rejected_message_id": rejection["message_id"]}
            dispatch("draft_report", {}, lambda: None)
            return payload
        triage = payload["triage"]
        if triage["classification"] == "pass":
            summary = "Simulated run passed."
        elif triage["classification"] == "unknown" and triage.get("best_guess"):
            summary = (f"Simulated run failed; cause unknown (best guess {triage['best_guess'].replace('_', ' ')}"
                       f" at {triage['confidence']:.0%}, below the {triage['threshold']:.0%} threshold).")
        elif triage["classification"] == "unknown":
            summary = "Simulated run failed; cause unknown (the evidence points equally at more than one cause)."
        else:
            summary = (f"Simulated run failed: {triage['classification'].replace('_', ' ')}"
                       f" ({triage['confidence']:.0%} confidence).")
        payload["report"] = {
            "summary": summary,
            "evidence": ["payload.execution", "payload.reference", "payload.triage"],
            "method": "template_v1", "requires_human_review": True,
        }
        payload["report"] = dispatch("draft_report", {}, lambda: build_report(payload, payload["report"]))
    else:
        raise ValueError("unknown role")
    return payload
