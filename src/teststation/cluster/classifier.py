"""Failure classifier run by the Triage node (story 4.3).

Puts each failed run in one category, with a confidence score, so the
engineer knows where to look first:

    station_setup   the station or its wiring, not the device under test
    dut_defect      the device under test is consistently wrong
    intermittent    the device passes sometimes and fails sometimes
    unknown         not enough evidence to say; returned instead of guessing

Every piece of evidence adds weight to one or more categories and records
a plain-language reason. Confidence is the winning category's share of all
the weight plus a fixed amount reserved for "unknown" (UNKNOWN_PRIOR), so
thin evidence gives low confidence: one bad reading cannot tell a defect
from a glitch, and a wrong flag is worse than none. Below
CONFIDENCE_THRESHOLD the answer is "unknown".

Each answer also carries the tag from the station health check
(cluster/health.py): station_setup is tagged station/setup, dut_defect
and intermittent are tagged DUT, and pass and unknown are not tagged,
so a setup problem is never reported as a product bug. A run whose
pre-run health check failed is put on the station whatever it read.

Deterministic rules rather than a model: fast enough for the Triage
node's budget, and every result can be explained from its reasons.
"""

import math
import statistics
import time

from .health import DUT_TAG, STATION_TAG, problems

CATEGORIES = ("station_setup", "dut_defect", "intermittent")

# Placeholders until the team agrees real values (story 4.3 acceptance
# criteria). Both can be overridden per call.
CONFIDENCE_THRESHOLD = 0.7
LATENCY_BUDGET_MS = 50.0

# Weight held back for "something we have not thought of". With no other
# evidence against it, a category needs weight 2.33 to reach 0.7.
UNKNOWN_PRIOR = 1.0

# A reading this close to 0 V means no signal at all: an open connection
# or unpowered device (station) or an output stuck low (DUT). The evidence
# cannot tell which.
RAIL_V = 0.05

METHOD = "rule_scoring_v1"

TAGS = {"station_setup": STATION_TAG, "dut_defect": DUT_TAG, "intermittent": DUT_TAG}


def _finite(value):
    return type(value) in (int, float) and math.isfinite(value)


def _readings(reference):
    """The monitor's samples, falling back to its single voltage_v."""
    samples = reference.get("samples")
    if isinstance(samples, list) and samples and all(_finite(s) for s in samples):
        return list(samples)
    if _finite(reference.get("voltage_v")):
        return [reference["voltage_v"]]
    return []


def _evidence(payload):
    """Returns (passed, weights, reasons) for one run's payload."""
    weights = dict.fromkeys(CATEGORIES, 0.0)
    reasons = []

    def add(category, weight, reason):
        weights[category] += weight
        reasons.append({"category": category, "weight": weight, "reason": reason})

    # The pre-run health check, when the run carries one.
    health = payload.get("health")
    healthy = isinstance(health, dict) and health.get("healthy") is True
    if health is not None and not healthy:
        add("station_setup", 3.0, "the station failed its pre-run health check: " + "; ".join(problems(health)))

    if not isinstance(payload.get("execution"), dict):
        add("station_setup", 3.0, "the executor recorded no execution evidence")

    reference = payload.get("reference")
    if not isinstance(reference, dict):
        add("station_setup", 3.0, "the monitor recorded no reference measurement")
        return False, weights, reasons

    low, high = reference.get("min_v"), reference.get("max_v")
    if not (_finite(low) and _finite(high)) or low > high:
        add("station_setup", 3.0, "the reference limits are missing or invalid")
        return False, weights, reasons

    readings = _readings(reference)
    if not readings:
        add("station_setup", 3.0, "the monitor returned no usable reading")
        return False, weights, reasons

    inside = [low <= v <= high for v in readings]
    if all(inside) and not any(weights.values()):
        return True, weights, reasons
    n, n_out = len(readings), inside.count(False)

    if 0 < n_out < n:
        add("intermittent", min(2.0 + 0.5 * (n - 2), 4.0),
            f"{n_out} of {n} readings were out of range and the rest were in range")
    elif n_out == n:
        window = high - low
        if all(abs(v) <= RAIL_V for v in readings):
            reason = "every reading was 0 V: no signal (open connection, unpowered DUT, or output stuck low)"
            add("station_setup", 2.0, reason)
            add("dut_defect", 2.0, reason)
            if healthy:
                add("dut_defect", 1.0, "the station read its own reference correctly just before the run, "
                                       "so the probe was connected")
        elif any(v < -0.5 or v > 2 * high for v in readings):
            add("station_setup", 3.0,
                "readings are outside anything the circuit could produce, which points at the measurement path")
        else:
            spread = max(readings) - min(readings)
            if n > 1 and window > 0 and spread > window:
                add("intermittent", 1.5, f"every reading was out of range but they varied by {spread:.2f} V")
                add("station_setup", 0.5, "readings this noisy can come from a loose connection")
            else:
                add("dut_defect", min(1.0 + 0.75 * (n - 1), 4.0),
                    f"all {n} readings were consistently out of range"
                    f" (median {statistics.median(readings):.2f} V, limits {low}–{high} V)")
                if n == 1:
                    reasons.append({"category": None, "weight": 0.0,
                                    "reason": "a single reading cannot tell a defect from a one-off glitch"})
    return False, weights, reasons


def classify(payload, threshold=CONFIDENCE_THRESHOLD, budget_ms=LATENCY_BUDGET_MS):
    """
    Classifies one run from the evidence the earlier roles put in its
    payload. Returns a dict with the result ("pass" or "fail"), the
    classification ("pass", a category, or "unknown"), the confidence
    (0 to 1), the best guess (None when categories tie), the tag
    ("station/setup", "DUT", or None when not tagged), every
    category's score, the reasons, and the time taken against the
    latency budget.
    """
    started = time.perf_counter()
    passed, weights, reasons = _evidence(payload)
    if passed:
        classification, confidence = "pass", 1.0
        scores = dict.fromkeys(CATEGORIES, 0.0)
        best = None
    else:
        total = sum(weights.values()) + UNKNOWN_PRIOR
        scores = {c: round(w / total, 3) for c, w in weights.items()}
        top = max(weights.values())
        leaders = [c for c in CATEGORIES if weights[c] == top]
        confidence = top / total
        # Two categories tied for first is a guess whatever the score, so
        # there is no best guess to report either.
        best = leaders[0] if len(leaders) == 1 else None
        classification = best if best and confidence >= threshold else "unknown"
    latency_ms = (time.perf_counter() - started) * 1000
    return {
        "result": "pass" if passed else "fail",
        "classification": classification,
        "confidence": round(confidence, 3),
        "best_guess": best,
        "tag": TAGS.get(classification),
        "threshold": threshold,
        "scores": scores,
        "reasons": reasons,
        "method": METHOD,
        "latency_ms": round(latency_ms, 3),
        "latency_budget_ms": budget_ms,
        "within_budget": latency_ms <= budget_ms,
    }
