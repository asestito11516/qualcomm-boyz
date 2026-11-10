"""
One test station. Every node runs this same file; only the config differs.

    python -m teststation parallel-station --config config/parallel/station_1.json

A station config names three things (see config/parallel/station_1.json):

    station_id  how results are tagged, e.g. "station-1"
    device      the device under test wired to this node
    pins        preset pin name -> physical pin, e.g. {"drive": "D2"}

Presets (scrum-15 format) refer to pins by name, so the same preset runs on
any station: each station looks the names up in its own config.

HTTP API (stdlib only, used by coordinator.py):

    GET  /health  -> {"station_id", "device", "pins"}
    POST /runs    body {"batch_id", "preset"} -> run record (see Station.run)

The run record matches scrum-15's runs/*.yaml (preset, station, started_at,
readings), so teststation's verdict logic can grade it unchanged.
"""

import argparse
import json
import logging
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any


logger = logging.getLogger("teststation.parallel")

# Port every station listens on by default. Each station is its own board,
# so they can all share it; use --port to run two on one machine.
DEFAULT_PORT = 8801


class StationConfigError(Exception):
    """Raised when a station config file is missing or invalid."""


class SafeStop(Exception):
    """Raised inside a run to stop it and put the station in a safe state."""


def _now() -> str:
    """Current UTC time as ISO text, the format scrum-15 run records use."""
    return datetime.now(timezone.utc).isoformat()


def load_config(path: str | Path) -> dict[str, Any]:
    """Read and check a station config file; raises StationConfigError."""
    try:
        config = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise StationConfigError(f"Could not read station config {path}: {exc}") from exc

    if not isinstance(config, dict):
        raise StationConfigError("station config must be a JSON object")
    for key in ("station_id", "device"):
        if not isinstance(config.get(key), str) or not config[key].strip():
            raise StationConfigError(f"{key} must be a non-empty string")
    pins = config.get("pins")
    if not isinstance(pins, dict) or not all(
        isinstance(name, str) and isinstance(pin, str) for name, pin in pins.items()
    ):
        raise StationConfigError("pins must map pin names to pin strings")
    return config


class SimulatedBoard:
    """
    Stand-in for the UNO Q's pins until Bridge RPC is wired up.

    Models a single loopback wire: reading any pin returns the level last
    written to any pin. That is what gpio_loopback expects from a good DUT.
    A real adapter only needs the same two methods.
    """

    def __init__(self):
        self.level = "low"
        self.writes: list[tuple[str, str]] = []  # (pin, level), for tests

    def gpio_write(self, pin: str, level: str) -> None:
        self.writes.append((pin, level))
        self.level = level

    def gpio_read(self, pin: str) -> str:
        return self.level


class Station:
    """Runs presets on this node's hardware using this node's config."""

    def __init__(self, config: dict[str, Any], hardware: Any = None):
        self.station_id = config["station_id"]
        self.device = config["device"]
        self.pins: dict[str, str] = config["pins"]
        self.hardware = hardware if hardware is not None else SimulatedBoard()

    def health(self) -> dict[str, Any]:
        """What the coordinator learns about this station during discovery."""
        return {"station_id": self.station_id, "device": self.device, "pins": self.pins}

    def run(self, batch_id: str, preset: dict[str, Any]) -> dict[str, Any]:
        """
        Run every step of the preset in order and return a run record.

        status is "completed" when every step ran (pass/fail is decided
        later from the readings), or "safe_stop" when the run was stopped
        early. A safe stop drives every pin this run wrote back low, then
        reports why it stopped along with the readings taken so far.
        """
        record: dict[str, Any] = {
            "batch_id": batch_id,
            "preset": preset.get("id"),
            "station": self.station_id,
            "device": self.device,
            "started_at": _now(),
            "status": "completed",
            "readings": [],
        }
        written: list[str] = []  # physical pins driven so far, for safe stop
        logger.info("RUN_START station=%s batch=%s preset=%s",
                    self.station_id, batch_id, record["preset"])

        try:
            # Refuse up front if the preset uses a pin this station has no
            # wiring for, so nothing touches the hardware.
            missing = {s["pin"] for s in preset.get("steps", []) if "pin" in s} - self.pins.keys()
            if missing:
                raise SafeStop(f"pins not wired on this station: {sorted(missing)}")

            for step in preset.get("steps", []):
                self._run_step(step, record["readings"], written)

        except Exception as exc:
            # Any failure (bad step, hardware error) stops this station only.
            record["status"] = "safe_stop"
            record["reason"] = str(exc)
            logger.warning("SAFE_STOP station=%s batch=%s reason=%s",
                           self.station_id, batch_id, exc)
            self._make_safe(written)

        logger.info("RUN_END station=%s batch=%s status=%s",
                    self.station_id, batch_id, record["status"])
        return record

    def _run_step(self, step: dict[str, Any], readings: list[dict], written: list[str]) -> None:
        """Carry out one preset step, appending to readings for gpio_read."""
        action = step.get("action")

        if action == "delay":
            time.sleep(step["ms"] / 1000)

        elif action == "gpio_write":
            pin = self.pins[step["pin"]]
            written.append(pin)
            self.hardware.gpio_write(pin, step["value"])

        elif action == "gpio_read":
            value = self.hardware.gpio_read(self.pins[step["pin"]])
            readings.append({"step": step["id"], "value": value, "time": _now()})

        else:
            # i2c_scan / i2c_read need a hardware adapter that does not exist yet.
            raise SafeStop(f"no adapter for action {action!r}")

    def _make_safe(self, written: list[str]) -> None:
        """Best effort: drive every pin this run touched low."""
        for pin in dict.fromkeys(written):  # each pin once, in order
            try:
                self.hardware.gpio_write(pin, "low")
            except Exception as exc:
                logger.error("SAFE_STOP_FAILED station=%s pin=%s reason=%s",
                             self.station_id, pin, exc)


def make_server(station: Station, host: str = "0.0.0.0", port: int = DEFAULT_PORT) -> HTTPServer:
    """
    Build the HTTP server for one station (call serve_forever() to start).

    A plain HTTPServer handles one request at a time, so a station never
    runs two presets at once on the same hardware.
    """

    class Handler(BaseHTTPRequestHandler):
        def _reply(self, status: int, body: dict[str, Any]) -> None:
            data = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if self.path == "/health":
                self._reply(200, station.health())
            else:
                self._reply(404, {"error": "not found"})

        def do_POST(self):
            if self.path != "/runs":
                self._reply(404, {"error": "not found"})
                return
            try:
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                batch_id, preset = body["batch_id"], body["preset"]
            except (ValueError, KeyError, TypeError) as exc:
                self._reply(400, {"error": f"bad run request: {exc}"})
                return
            self._reply(200, station.run(batch_id, preset))

        def log_message(self, format, *args):
            # Route http.server's per-request lines into our logger.
            logger.debug("HTTP station=%s %s", station.station_id, format % args)

    return HTTPServer((host, port), Handler)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="teststation parallel-station")
    parser.add_argument("--config", required=True, help="this node's station config JSON")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(message)s")
    station = Station(load_config(args.config))
    server = make_server(station, args.host, args.port)
    logger.info("LISTENING station=%s port=%s", station.station_id, args.port)
    server.serve_forever()


if __name__ == "__main__":
    main()
