# Parallel stations

Two ways to run one batch on several stations at once. Both are in the
package; they came from different stories and have not been unified yet.

## Networked batch stations (SCRUM-37)

Code: `src/teststation/cluster/station.py`, `coordinator.py`, `protocol.py`.
Each station wraps the durable, safety-gated executor node; the coordinator
discovers stations from `config/network.json`, fans a batch out to all of them
and keeps an audit log. The web app's Station Communication page talks to the
coordinator through `/api/communication`.

```bash
teststation station --station-id station_1 --port 9101 --limits config/stations/station_1.json
teststation coordinator --config config/network.json
teststation protocol-test            # real-TCP acceptance test with local stations
```

## Lightweight parallel runner (SCRUM-49)

Code: `src/teststation/parallel/`. A stdlib-only HTTP station that runs a
preset against a simulated board, and a coordinator that sends the same preset
to every station on its own thread and collects `{station_id: run record}`.
Configs are in `config/parallel/`; each station config names its
`station_id`, `device` and preset-pin-to-physical-pin map.

```bash
teststation parallel-station --config config/parallel/station_1.json --port 8801
teststation parallel-station --config config/parallel/station_2.json --port 8802
teststation parallel-batch --preset presets/gpio_loopback.yaml
```

For real boards, point the addresses in `config/parallel/coordinator.json` at
each UNO Q on port 8801.

Tests: `tests/test_station_protocol.py`, `tests/test_communication_web.py`
(SCRUM-37) and `tests/test_parallel_stations.py` (SCRUM-49).
