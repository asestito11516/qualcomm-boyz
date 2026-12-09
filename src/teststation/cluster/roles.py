"""Role boundaries. Replace simulation adapters when physical boards are available."""
import statistics

from .classifier import TAGS, classify
from .health import RunBlocked, explain
from .longrun import LongRun
from .retry import classify_history, record_outcome
from ..safety import SafeCommandExecutor, SafetyValidator, load_limits
from ..safety.limits import StationLimits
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
    arguments = payload.get("arguments", {})
    if "scenario_id" in arguments:
        from ..faults import generate_run

        if payload.get("simulated_fault", "none") != "none":
            raise ValueError("use scenario_id or simulated_fault, not both")
        retry = payload.get("retry", {})
        simulation = generate_run(arguments["scenario_id"],
            station_id=arguments.get("station_id", "station_1"), run_id=payload.get("_simulation_run_id"),
            seed=arguments.get("seed", 0), attempt=retry.get("attempt", arguments.get("attempt", 1)),
            affected_station=arguments.get("affected_station", "station_1"))
        samples = [row["voltage_v"] for row in simulation["readings"]]
        # Do not hide dropouts behind a median of the remaining good samples.
        voltage = statistics.median(samples) if all(v is not None for v in samples) else None
        return {"voltage_v": voltage, "samples": samples, "min_v": 3.0, "max_v": 3.6,
                "simulation": simulation}

    fault = payload.get("simulated_fault", "none")
    if fault not in SIMULATED_SAMPLES:
        raise ValueError(f"unknown simulated_fault {fault!r}; use one of {sorted(SIMULATED_SAMPLES)}")
    samples = SIMULATED_SAMPLES[fault]
    return {"voltage_v": statistics.median(samples), "samples": samples, "min_v": 3.0, "max_v": 3.6}


# The station's own reference source, which the monitor measures in the
# pre-run health check (cluster/health.py). It is not the DUT, so a wrong
# reading of it is the station's fault. Placeholder tolerance until the
# real rail is characterised.
REFERENCE_SOURCE = {"source": "station 3.3 V reference", "nominal_v": 3.3, "tolerance_v": 0.15}

# Station faults the self-test can be told to simulate, so a blocked run
# can be shown on purpose. Simulation only, like SIMULATED_SAMPLES.
SIMULATED_STATION_FAULTS = ("none", "sensor_silent", "reference_drift", "bad_probe", "overheated")

SELF_TEST_SAMPLES = {
    "none": [3.30, 3.29, 3.31, 3.30, 3.30],
    "sensor_silent": [],
    "reference_drift": [2.71, 2.70, 2.72, 2.71, 2.69],
    "bad_probe": [12.0, 12.0, 12.0, 12.0, 12.0],
}


def self_test(role, station, fault="none"):
    """What one node reports about itself for the pre-run health check."""
    if fault not in SIMULATED_STATION_FAULTS:
        raise ValueError(f"unknown simulated_fault {fault!r}; use one of {list(SIMULATED_STATION_FAULTS)}")
    result = {"role": role, "status": "ready"}
    if role == "executor":
        limits = station.validator.limits
        try:
            temperature = 75.0 if fault == "overheated" else station.hardware.get_temperature_c()
        except Exception as exc:
            temperature, result["temperature_error"] = None, str(exc)
        # The fail-closed defaults (no limits file) have no real ceiling.
        ceiling = limits.temperature_ceiling_c if limits.allowed_pins else None
        result["station"] = {"station_id": limits.station_id, "allowed_pins": list(limits.allowed_pins),
                             "temperature_c": temperature, "temperature_ceiling_c": ceiling}
    elif role == "monitor":
        samples = SELF_TEST_SAMPLES.get(fault, SELF_TEST_SAMPLES["none"])
        result["reference"] = {**REFERENCE_SOURCE, "samples": samples}
    return result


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
        # A run that carries a failed (or broken) health result never
        # starts. Runs with none are let through for older clients.
        health = payload.get("health")
        if health is not None and (not isinstance(health, dict) or health.get("healthy") is not True):
            raise RunBlocked(explain(health))
        action = payload.get("action", "simulate_dut")
        arguments = payload.get("arguments", {})
        if not isinstance(action, str) or not isinstance(arguments, dict):
            raise ValueError("invalid action request")

        def execute():
            if action == "simulate_dut":
                return simulated_dut_io(payload)
            if action == "set_simulated_voltage":
                return {"mode": "simulation", "voltage_v": arguments["voltage_v"]}
            if action == "start_longrun":
                # SCRUM-46: begin sampling the station every interval_s seconds. The node's
                # worker takes the samples (Node.tick); this only records the schedule.
                # The policy has already bounded all three arguments (they are all numbers).
                LongRun(orchestrator.db, role).start(
                    message["run_id"], arguments["interval_s"], max_drift=arguments["max_drift"],
                    stop_on_failure=bool(arguments["stop_on_failure"]))
                return {"mode": "simulation", "longrun": message["run_id"]}
            if action == "stop_longrun":
                # SCRUM-46: stop the long run whose id is this message's run_id. Stopping only
                # ends sampling (tier 1); the stored trend stays. Stopping a run that already
                # stopped does nothing; an unknown run id is an error.
                LongRun(orchestrator.db, role).stop(message["run_id"], "stopped by operator")
                return {"mode": "simulation", "longrun": message["run_id"], "stopped": True}
            if action in STATION_ACTIONS:
                result = station.execute({**arguments, "action": action})
                if not result.accepted:
                    raise PermissionError("station safety: " + result.reason)
                return {"mode": "simulation", "station": station.validator.limits.station_id,
                        "hardware_result": result.hardware_result}
            raise ValueError("no adapter installed for action: " + action)

        payload["execution"] = dispatch(action, arguments, execute)
    elif role == "monitor":
        payload["reference"] = dispatch("read_reference", {}, lambda: simulated_reference_measurement(
            {**payload, "_simulation_run_id": message["run_id"]}))
    elif role == "triage":
        payload["triage"] = dispatch("classify", {}, lambda: classify(payload))
        retry = payload.get("retry")
        if isinstance(retry, dict) and "root_message_id" in retry:
            payload["retry_history"] = record_outcome(
                payload.get("retry_history", []), retry["attempt"], payload["triage"]
            )
    elif role == "reasoner_reporter":
        dispatch("draft_report", {}, lambda: None)
        triage = payload["triage"]
        tag = triage.get("tag") or TAGS.get(triage["classification"])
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
        if tag:
            summary += f" Tagged {tag}."
        if "health" not in payload:
            summary += " No pre-run station health check was recorded."
        retry = payload.get("retry")
        if not isinstance(retry, dict):
            retry = {}
        escalated = retry.get("escalated") is True
        if escalated:
            summary += f" Operator review needed after {retry['attempt']} attempts. {retry['reason']}."
        elif retry.get("attempt", 1) > 1:
            summary += f" Finished after {retry['attempt']} attempts."
        history = payload.get("retry_history", [])
        threshold = retry.get("persistent_failure_threshold", StationLimits.persistent_failure_threshold)
        classification = classify_history(history, threshold)
        if classification != "undetermined":
            summary += f" Retry classification: {classification}."
        payload["report"] = {
            "summary": summary, "tag": tag,
            "evidence": (["payload.health"] if "health" in payload else [])
                        + ["payload.execution", "payload.reference", "payload.triage"],
            "method": "template_v1", "requires_human_review": True,
        }
        if escalated:
            payload["report"]["retry_escalated"] = True
        if history:
            payload["report"].update(
                retry_classification=classification,
                retry_history=history,
                persistent_failure_threshold=threshold,
            )
    else:
        raise ValueError("unknown role")
    return payload
