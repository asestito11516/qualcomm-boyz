"""Role boundaries. Replace simulation adapters when physical boards are available."""
import math


def simulated_dut_io(payload):
    # No physical outputs are enabled by this hello-world implementation.
    return {"mode": "simulation", "dut_response": "hello from DUT"}


def simulated_reference_measurement(payload):
    return {"voltage_v": 3.3, "min_v": 3.0, "max_v": 3.6}


def process(role, message):
    payload = dict(message["payload"])
    trace = payload.get("trace", [])
    if not isinstance(trace, list) or any(not isinstance(item, str) for item in trace):
        raise ValueError("trace must be a list of role names")
    payload["trace"] = trace + [role]
    if role == "executor":
        payload["execution"] = simulated_dut_io(payload)
    elif role == "monitor":
        payload["reference"] = simulated_reference_measurement(payload)
    elif role == "triage":
        reference = payload.get("reference", {})
        values = [reference.get(key) for key in ("voltage_v", "min_v", "max_v")]
        valid = all(type(value) in (int, float) and math.isfinite(value) for value in values)
        if not valid or values[1] > values[2]:
            classification = "unknown"
        else:
            classification = "pass" if values[1] <= values[0] <= values[2] else "voltage_out_of_range"
        payload["triage"] = {"classification": classification, "method": "deterministic_threshold_v1"}
    elif role == "reasoner_reporter":
        classification = payload["triage"]["classification"]
        payload["report"] = {
            "summary": f"Simulated hello-world run: {classification}.",
            "evidence": ["payload.execution", "payload.reference", "payload.triage"],
            "method": "template_v1", "requires_human_review": True,
        }
    else:
        raise ValueError("unknown role")
    return payload
