# Agentic Test Station Safety Layer

This project implements the safety-limits JIRA ticket for the Arduino UNO Q / OpenClaw test-station project.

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

> Important: the numeric values in `config/station_1.json` are example development values only. They are not verified production-safe limits for the Arduino UNO Q. Confirm real limits with the hardware owner / project mentor before connecting real circuitry.

## Project structure

```text
agentic-test-station-safety/
├── station_safety/
│   ├── __init__.py
│   ├── limits.py
│   ├── validator.py
│   ├── executor.py
│   ├── mock_hardware.py
│   └── logging_config.py
├── config/
│   └── station_1.json
├── tests/
│   └── test_safety.py
├── demo.py
├── pyproject.toml
├── README.md
└── .gitignore
```

## Setup on Windows PowerShell

From the project root:

```powershell
py -m venv .venv
```

Activate it:

```powershell
.\.venv\Scripts\Activate.ps1
```

If PowerShell blocks activation:

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
.\.venv\Scripts\Activate.ps1
```

Install the project and test dependency:

```powershell
python -m pip install --upgrade pip
pip install -e ".[dev]"
```

## Run the automated tests

```powershell
pytest -v
```

All tests should pass.

## Run the manual demo

```powershell
python demo.py
```

You should see:

- Safe commands approved and executed
- Unsafe voltage rejected
- Disallowed pin rejected
- Retry count above the limit rejected

A log file is created at:

```text
logs/safety.log
```

## How to test temperature protection

In `demo.py`, change:

```python
hardware = MockHardware(temperature_c=25.0)
```

to:

```python
hardware = MockHardware(temperature_c=70.0)
```

Then run:

```powershell
python demo.py
```

All commands should be rejected because the example station limit is 60 C.

## How to test conservative defaults

In `demo.py`, change:

```python
limits = load_limits("config/station_1.json")
```

to:

```python
limits = load_limits()
```

Then run:

```powershell
python demo.py
```

The default configuration is fail-closed:

- max voltage = 0 V
- max current = 0 A
- allowed pins = none
- temperature ceiling = 0 C
- max retries = 0

Normal hardware commands should therefore be rejected.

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
