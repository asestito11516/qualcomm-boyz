"""
Runs one batch on every station at the same time.

    python -m teststation parallel-batch --preset presets/gpio_loopback.yaml

Steps:
    1. discover  ask each address in config/parallel/coordinator.json for /health and
                 keep the ones that answer, keyed by the station_id they report
    2. dispatch  send the same preset to every discovered station, one
                 thread per station, so all stations run concurrently
    3. collect   return {station_id: run record}; a station that fails,
                 safe-stops or cannot be reached gets its own record and
                 never holds up the others

For real boards, change the addresses in config/parallel/coordinator.json to each UNO Q's
address on port 8801.
"""

import argparse
import json
import logging
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any


logger = logging.getLogger("teststation.parallel")

CONFIG = Path("config") / "parallel" / "coordinator.json"


def _request(url: str, body: dict[str, Any] | None = None, timeout: float = 2.0) -> dict[str, Any]:
    """GET url, or POST body as JSON when given, and return the JSON reply."""
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as response:
        return json.load(response)


def discover(urls: list[str], timeout: float = 2.0) -> dict[str, dict[str, Any]]:
    """
    Find which stations are up.

    Returns {station_id: {"url", "device", "pins"}}. Addresses that do not
    answer are logged and skipped; a second address reporting a station_id
    already seen is skipped too, since results are tagged by that id.
    """
    stations: dict[str, dict[str, Any]] = {}
    for url in urls:
        try:
            info = _request(f"{url}/health", timeout=timeout)
        except Exception as exc:
            logger.warning("DISCOVER_FAILED url=%s reason=%s", url, exc)
            continue

        station_id = info.get("station_id")
        if station_id in stations:
            logger.warning("DUPLICATE_STATION station=%s url=%s", station_id, url)
            continue
        stations[station_id] = {"url": url, "device": info.get("device"), "pins": info.get("pins")}
        logger.info("DISCOVERED station=%s url=%s", station_id, url)
    return stations


def run_batch(
    stations: dict[str, dict[str, Any]],
    preset: dict[str, Any],
    batch_id: str | None = None,
    timeout: float = 300.0,
) -> dict[str, dict[str, Any]]:
    """
    Dispatch the same preset to every station concurrently.

    Returns {station_id: run record}. Each station runs in its own thread,
    so the batch takes as long as the slowest station, not the sum. A
    station that errors or cannot be reached gets status "unreachable";
    every other station's result is unaffected.
    """
    batch_id = batch_id or str(uuid.uuid4())

    def run_one(station_id: str) -> dict[str, Any]:
        url = stations[station_id]["url"]
        logger.info("DISPATCH station=%s batch=%s", station_id, batch_id)
        try:
            return _request(f"{url}/runs", {"batch_id": batch_id, "preset": preset}, timeout)
        except Exception as exc:
            # Caught here, inside this station's thread, so it cannot reach
            # the other stations.
            logger.warning("RUN_FAILED station=%s batch=%s reason=%s", station_id, batch_id, exc)
            return {"batch_id": batch_id, "preset": preset.get("id"), "station": station_id,
                    "status": "unreachable", "reason": str(exc), "readings": []}

    if not stations:
        return {}
    with ThreadPoolExecutor(max_workers=len(stations)) as pool:
        futures = {station_id: pool.submit(run_one, station_id) for station_id in stations}
        return {station_id: future.result() for station_id, future in futures.items()}


def load_preset(path: str | Path) -> dict[str, Any]:
    """
    Read a preset file. Presets are YAML (scrum-15), so this needs PyYAML;
    JSON is valid YAML, so a .json preset also works. Not yet routed through
    teststation.loader.load_preset, which would add schema validation.
    """
    import yaml  # imported here so the station side stays stdlib-only

    return yaml.safe_load(Path(path).read_text(encoding="utf-8"))


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="teststation parallel-batch")
    parser.add_argument("--preset", required=True, help="preset file to run on every station")
    parser.add_argument("--config", default=str(CONFIG), help="JSON with a 'stations' URL list")
    parser.add_argument("--batch-id", default=None)
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(message)s")
    urls = json.loads(Path(args.config).read_text(encoding="utf-8"))["stations"]
    stations = discover(urls)
    results = run_batch(stations, load_preset(args.preset), args.batch_id)
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
