"""Station self-health check run before every run (SCRUM-19).

The station checks itself before a run starts, so a setup problem is
reported as one and not blamed on the device under test (DUT):

    node_up           every role in cluster.json answers /health as ready
    station_sensors   the executor reads its temperature sensor, and the
                      station is below its temperature ceiling
    reference_sensor  the monitor's probe returns readings of the station's
                      own reference source (not the DUT)
    reference_sane    those readings fit the reference: not 0 V, nothing the
                      source could not produce, within tolerance
    station_limits    the executor has a station limits file; a warning
                      only, since runs that touch no pins still work

Any failed check makes the station unhealthy. The run is then blocked,
with the failed checks as the explanation, and tagged station/setup.
The result is attached to the run (payload "health" on the cluster,
"health" in a run file), so every run record says what state the station
was in when it ran.
"""
import argparse
import json
import math
import statistics
import sys
import urllib.error
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path

from .contract import ROLES
from .protocol import cluster_endpoints, station_request

# The two places a failure can be put: on the station (its nodes, sensors,
# wiring or setup), or on the device under test.
STATION_TAG = "station/setup"
DUT_TAG = "DUT"

STATUSES = ("passed", "failed", "warning", "not_checked")

# A reading this close to 0 V means the probe sees nothing at all.
RAIL_V = 0.05


class RunBlocked(Exception):
    """A run refused because the station failed its health check."""


def _get(endpoints, path, timeout):
    try:
        return station_request(endpoints, path, timeout=timeout)
    except urllib.error.HTTPError as exc:
        raise ValueError(f"answered {exc.code}") from None


def _finite(value):
    return type(value) in (int, float) and math.isfinite(value)


def judge_reference(reference):
    """
    Checks the monitor's readings of the station's reference source.
    Returns two (status, detail) pairs: is the probe responding, and are
    its readings sane.
    """
    samples = reference.get("samples") if isinstance(reference, dict) else None
    if not isinstance(samples, list) or not samples or not all(_finite(s) for s in samples):
        return (("failed", "the reference probe returned no usable readings"),
                ("not_checked", "no readings to check"))
    responding = ("passed", f"{len(samples)} readings of {reference.get('source', 'the reference')}")

    nominal, tolerance = reference.get("nominal_v"), reference.get("tolerance_v")
    if not (_finite(nominal) and _finite(tolerance)) or tolerance < 0:
        return responding, ("failed", "the reference source has no valid nominal voltage and tolerance")
    median = statistics.median(samples)
    expected = f"expected {nominal} ± {tolerance} V"
    if all(abs(v) <= RAIL_V for v in samples):
        sane = ("failed", f"every reading was 0 V, {expected}: probe disconnected or reference unpowered")
    elif any(v < -0.5 or v > 2 * nominal for v in samples):
        sane = ("failed", f"readings up to {max(samples, key=abs)} V are outside anything the reference "
                          f"could produce ({expected}): bad probe or wrong range")
    elif any(abs(v - nominal) > tolerance for v in samples):
        sane = ("failed", f"median {median:.2f} V, {expected}: probe or reference out of calibration")
    else:
        sane = ("passed", f"median {median:.2f} V, {expected}")
    return responding, sane


def _station_checks(selftest):
    """station_sensors and station_limits from the executor's self-test."""
    station = selftest.get("station") or {}
    temperature, ceiling = station.get("temperature_c"), station.get("temperature_ceiling_c")
    if not _finite(temperature):
        sensors = ("failed", "the temperature sensor did not answer"
                   + (f": {selftest['temperature_error']}" if selftest.get("temperature_error") else ""))
    elif _finite(ceiling) and temperature > ceiling:
        sensors = ("failed", f"the station is at {temperature} °C, above its {ceiling} °C ceiling")
    else:
        sensors = ("passed", f"{temperature} °C" + (f", ceiling {ceiling} °C" if _finite(ceiling) else ""))
    if station.get("allowed_pins"):
        limits = ("passed", f"limits for {station.get('station_id')}")
    else:
        limits = ("warning", "no station limits file: every pin command will be refused")
    return sensors, limits


def check_station(peers, simulated_fault="none", timeout=1.0, requester=None):
    """
    Runs the pre-run check against the nodes in peers (role -> one or more base URLs).
    simulated_fault is passed to the nodes' self-tests (simulation only).
    Returns {"healthy", "checked_at", "checks"}; each check has check,
    target, status and detail.
    """
    get = requester or _get
    checks = []

    def add(check, target, status, detail):
        checks.append({"check": check, "target": target, "status": status, "detail": detail})

    up = {}
    for role in ROLES:
        endpoints = peers.get(role)
        if endpoints is None:
            add("node_up", role, "failed", f"no {role} in cluster.json")
            continue
        try:
            url, answer = get(endpoints, "/health", timeout)
        except (OSError, ValueError) as exc:
            add("node_up", role, "failed", f"not reachable at {endpoints}: {getattr(exc, 'reason', exc)}")
            continue
        if not isinstance(answer, dict):
            add("node_up", role, "failed", f"{url} returned invalid health data")
            continue
        if answer.get("role") != role or answer.get("status") != "ready":
            add("node_up", role, "failed", f"{url} answered as {answer.get('role')} ({answer.get('status')})")
            continue
        add("node_up", role, "passed", f"ready at {url}")
        up[role] = endpoints

    query = "?" + urllib.parse.urlencode({"simulated_fault": simulated_fault}) if simulated_fault != "none" else ""

    def selftest(role):
        if role not in up:
            return None, f"not checked: the {role} is not up"
        try:
            _, answer = get(up[role], "/selftest" + query, timeout)
            if not isinstance(answer, dict):
                raise ValueError("invalid self-test response")
            return answer, None
        except (OSError, ValueError) as exc:
            return None, f"the {role} self-test did not answer: {getattr(exc, 'reason', exc)}"

    executor, why = selftest("executor")
    if executor is None:
        add("station_sensors", "executor", "not_checked" if why.startswith("not") else "failed", why)
    else:
        sensors, limits = _station_checks(executor)
        add("station_sensors", "executor", *sensors)
        add("station_limits", "executor", *limits)

    monitor, why = selftest("monitor")
    if monitor is None:
        add("reference_sensor", "monitor", "not_checked" if why.startswith("not") else "failed", why)
        add("reference_sane", "monitor", "not_checked", "no readings to check")
    else:
        responding, sane = judge_reference(monitor.get("reference"))
        add("reference_sensor", "monitor", *responding)
        add("reference_sane", "monitor", *sane)

    return {
        "healthy": all(c["status"] != "failed" for c in checks),
        "checked_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "checks": checks,
    }


def problems(health):
    """One line per failed check, e.g. 'node_up (monitor): not reachable at ...'."""
    if not isinstance(health, dict) or not isinstance(health.get("checks"), list):
        return ["no valid health result"]
    return [f"{c.get('check')} ({c.get('target')}): {c.get('detail')}"
            for c in health["checks"] if isinstance(c, dict) and c.get("status") == "failed"]


def explain(health):
    """Why a run on this station is blocked, in one sentence."""
    return (f"Run blocked: the station failed its pre-run health check ({STATION_TAG}), "
            "so this is not a DUT failure. " + "; ".join(problems(health)) + ".")


def main(argv=None):
    parser = argparse.ArgumentParser(prog="teststation health", description=__doc__.split("\n\n")[0])
    parser.add_argument("--config", default="config/cluster.json")
    parser.add_argument("--simulated-fault", default="none", help="station fault for the self-tests to simulate")
    args = parser.parse_args(argv)
    config = json.loads(Path(args.config).read_text())
    peers = cluster_endpoints(config)
    health = check_station(peers, args.simulated_fault)
    for c in health["checks"]:
        print(f"{c['status'].upper():<12}{c['check']} ({c['target']}): {c['detail']}")
    if health["healthy"]:
        print("HEALTHY: runs may start")
        return 0
    print(explain(health), file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
