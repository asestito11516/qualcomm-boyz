# Agentic Test Station Safety Layer

This part of the project implements the safety-limits JIRA ticket for the Arduino UNO Q / OpenClaw test-station project.

## What it covers

- Per-station limits file
- Maximum voltage
- Maximum current
- Allowed pins
- Temperature ceiling
- Maximum retry count
- Every command validated before execution
- Out-of-bounds commands rejected
- Rejections logged with reasons
- Conservative fail-closed defaults when no limits file is supplied
- Mock hardware so the project can be tested without an Arduino board
- Enforced by the cluster's executor node for `read_pin` and `set_output`

> Important: the numeric values in `config/stations/station_*.json` are example development values only. They are not verified production-safe limits for the Arduino UNO Q. Confirm real limits with the hardware owner / project mentor before connecting real circuitry.

## Where it lives

```text
src/teststation/safety/
├── limits.py           StationLimits, load_limits (fail-closed defaults)
├── validator.py        SafetyValidator
├── executor.py         SafeCommandExecutor
├── mock_hardware.py    MockHardware
├── logging_config.py   logs/safety.log
└── demo.py             teststation safety-demo
config/stations/station_1.json ... station_4.json
tests/test_safety.py
```

The cluster's executor node uses this layer for every pin command; see
[cluster.md](cluster.md#station-safety-limits).

## Run the automated tests

From the repository root (setup is in the [top-level README](../README.md)):

```powershell
python -m pytest tests/test_safety.py -v
```

## Run the manual demo

```powershell
teststation safety-demo                                   # station_1 limits
teststation safety-demo --limits config/stations/station_2.json
```

The menu lets you send set-output, read-pin and retry commands and see
which are allowed or blocked. Rejections are logged to `logs/safety.log`.

- **Temperature protection:** choose option 4 and set the mock temperature
  above 60 C. Every command is then rejected, because the example station
  ceiling is 60 C.
- **Conservative defaults:** choose option 7. With no limits file, the
  defaults are fail-closed (0 V, 0 A, no pins, 0 C ceiling, 0 retries), so
  normal hardware commands are rejected.

## Future Arduino integration

`MockHardware` is intentionally replaceable. Later, the team can add something like a `BridgeHardware` implementation that communicates with the UNO Q / Bridge RPC.

The safety path should remain:

```text
OpenClaw / Agent
      |
      v
SafeCommandExecutor
      |
      v
SafetyValidator
      |
      v
Bridge RPC / Hardware
```

Do not let OpenClaw or any other agent-facing code call the hardware bridge directly.
