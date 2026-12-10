import json
import threading
import time
from pathlib import Path

import pytest

from teststation.parallel.coordinator import discover, run_batch
from teststation.parallel.station import SimulatedBoard, Station, load_config, make_server


CONFIG_DIR = Path(__file__).resolve().parent.parent / "config" / "parallel"

# Same shape as scrum-15's presets/gpio_loopback.yaml, with a longer settle
# so the concurrency test can tell parallel from sequential.
SETTLE_MS = 400
PRESET = {
    "schema_version": 1,
    "id": "gpio_loopback",
    "steps": [
        {"id": "drive_high", "action": "gpio_write", "pin": "drive", "value": "high"},
        {"id": "settle_high", "action": "delay", "ms": SETTLE_MS},
        {"id": "read_high", "action": "gpio_read", "pin": "sense", "measure": "sense_when_high", "expect": "high"},
        {"id": "drive_low", "action": "gpio_write", "pin": "drive", "value": "low"},
        {"id": "read_low", "action": "gpio_read", "pin": "sense", "measure": "sense_when_low", "expect": "low"},
    ],
}


class BrokenSenseBoard(SimulatedBoard):
    """A board whose sense pin fails mid-run, forcing a safe stop."""

    def gpio_read(self, pin):
        raise IOError("sense pin not responding")


@pytest.fixture
def start_station():
    """Start a station server on a free local port; returns (url, server)."""
    servers = []

    def start(config_name, hardware=None):
        station = Station(load_config(CONFIG_DIR / config_name), hardware)
        server = make_server(station, "127.0.0.1", 0)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers.append(server)
        return f"http://127.0.0.1:{server.server_address[1]}", server

    yield start
    for server in servers:
        server.shutdown()
        server.server_close()


# Same station code on both nodes; only the config file differs


def test_station_configs_differ_only_in_identity_device_and_pins():
    one = load_config(CONFIG_DIR / "station_1.json")
    two = load_config(CONFIG_DIR / "station_2.json")
    assert one.keys() == two.keys() == {"station_id", "device", "pins"}
    assert one["station_id"] != two["station_id"]
    assert one["device"] != two["device"]
    assert one["pins"].keys() == two["pins"].keys()  # same names, different wiring
    assert one["pins"] != two["pins"]


# Coordinator discovers both stations and dispatches the same preset to both


def test_discover_finds_both_stations_and_skips_dead_addresses(start_station):
    url_1, _ = start_station("station_1.json")
    url_2, _ = start_station("station_2.json")

    stations = discover([url_1, "http://127.0.0.1:9", url_2], timeout=0.5)

    assert stations.keys() == {"station-1", "station-2"}
    assert stations["station-1"]["url"] == url_1
    assert stations["station-2"]["pins"] == {"drive": "D4", "sense": "D5"}


def test_same_preset_runs_on_both_with_each_stations_own_pins(start_station):
    board_1, board_2 = SimulatedBoard(), SimulatedBoard()
    url_1, _ = start_station("station_1.json", board_1)
    url_2, _ = start_station("station_2.json", board_2)

    results = run_batch(discover([url_1, url_2]), PRESET, batch_id="batch-1")

    # Results come back tagged by station.
    assert results.keys() == {"station-1", "station-2"}
    for station_id, record in results.items():
        assert record["station"] == station_id
        assert record["batch_id"] == "batch-1"
        assert record["preset"] == "gpio_loopback"
        assert record["status"] == "completed"
        assert [(r["step"], r["value"]) for r in record["readings"]] == [
            ("read_high", "high"), ("read_low", "low")]
    # The preset's "drive" pin mapped to each station's own wiring.
    assert board_1.writes == [("D2", "high"), ("D2", "low")]
    assert board_2.writes == [("D4", "high"), ("D4", "low")]


# Stations run concurrently


def test_batch_takes_about_as_long_as_one_station(start_station):
    url_1, _ = start_station("station_1.json")
    url_2, _ = start_station("station_2.json")
    stations = discover([url_1, url_2])

    started = time.monotonic()
    results = run_batch(stations, PRESET)
    elapsed = time.monotonic() - started

    assert all(r["status"] == "completed" for r in results.values())
    # Sequential would take at least 2 x SETTLE_MS.
    assert elapsed < 2 * SETTLE_MS / 1000


# A failure or safe stop on one station does not block the other


def test_safe_stop_on_one_station_does_not_affect_the_other(start_station):
    broken = BrokenSenseBoard()
    url_1, _ = start_station("station_1.json")
    url_2, _ = start_station("station_2.json", broken)

    results = run_batch(discover([url_1, url_2]), PRESET)

    assert results["station-1"]["status"] == "completed"
    assert len(results["station-1"]["readings"]) == 2
    assert results["station-2"]["status"] == "safe_stop"
    assert "sense pin not responding" in results["station-2"]["reason"]
    # The safe stop drove the pin it had set high back low.
    assert broken.writes == [("D4", "high"), ("D4", "low")]


def test_unreachable_station_does_not_affect_the_other(start_station):
    url_1, _ = start_station("station_1.json")
    url_2, server_2 = start_station("station_2.json")
    stations = discover([url_1, url_2])
    server_2.shutdown()  # station-2 goes away after discovery
    server_2.server_close()

    results = run_batch(stations, PRESET, timeout=2)

    assert results["station-1"]["status"] == "completed"
    assert results["station-2"]["status"] == "unreachable"
    assert results["station-2"]["station"] == "station-2"


def test_preset_pin_not_wired_safe_stops_before_touching_hardware():
    board = SimulatedBoard()
    station = Station(load_config(CONFIG_DIR / "station_1.json"), board)
    preset = {"id": "bad", "steps": [{"id": "x", "action": "gpio_write", "pin": "led", "value": "high"}]}

    record = station.run("batch-1", preset)

    assert record["status"] == "safe_stop"
    assert "led" in record["reason"]
    assert board.writes == []


def test_invalid_station_config_is_rejected(tmp_path):
    from teststation.parallel.station import StationConfigError

    path = tmp_path / "station.json"
    path.write_text(json.dumps({"station_id": "", "device": "x", "pins": {}}))
    with pytest.raises(StationConfigError, match="station_id"):
        load_config(path)
