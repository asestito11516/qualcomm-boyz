# Agentic Test Stations on Arduino UNO Q

Low-cost test stations for hardware engineers, built on a cluster of Arduino
UNO Q boards. This repository currently contains the **preset format**: the
YAML files that describe a test, the validator that checks them, and a small
web page for browsing them.

## Setup

```bash
python -m venv .venv
.venv/Scripts/python -m pip install -e ".[dev]"   # Linux/macOS: .venv/bin/python
```

## Using presets

Check every file in `presets/`, or name specific files:

```bash
python -m teststation validate
python -m teststation validate presets/gpio_loopback.yaml
```

Each file prints `OK` or one line per problem, and the command exits with
status 1 if any file is rejected:

```
presets/my_test.yaml: steps[2].pin: 'led' is not declared in connections.pins
presets/my_test.yaml: report[0]: no step measures 'led_state'
```

Browse the presets in a browser at http://127.0.0.1:8000:

```bash
python -m teststation serve
```

The page lists every preset and shows the connections, limits and steps of
the one you select. Under "Validity checks" it lists each check the
validator makes and whether the file passed it, failed it (with the error
messages) or was not checked because an earlier check failed. It re-reads
the files on each refresh. Use `--host 0.0.0.0` to
reach it from another machine, and `--presets DIR` to point it elsewhere.

From Python:

```python
from teststation import load_preset, PresetError

preset = load_preset("presets/gpio_loopback.yaml")   # raises PresetError
```

`check_preset(path)` returns the per-check results the web page shows: one
entry per check with a `status` of `passed`, `failed` or `not_checked`.

Run the tests with `python -m pytest`.

## Writing a new preset

1. Copy the starter preset closest to your test into a new file in
   `presets/`. The file name must be the preset's `id` plus `.yaml`.
2. Under `connections`, give a name to each pin or I2C device the test
   touches. Steps refer to these names, so rewiring later means changing one
   line.
3. Under `limits`, list exactly the pins and I2C addresses the test may use.
   The validator rejects a connection that falls outside them.
4. Write the `steps` in the order they should run. A step that takes a
   reading names it with `measure` and says what a pass looks like with
   `expect`, or with `min` and `max`.
5. List the measurements the engineer should see under `report`.
6. Run `python -m teststation validate` and fix what it reports.

### Example

```yaml
schema_version: 1
id: gpio_loopback
name: GPIO loopback
description: Drives one pin and checks that a second pin follows it.

connections:
  pins:
    drive: D2
    sense: D3

limits:
  allowed_pins: [D2, D3]
  voltage: { min: 0.0, max: 3.3 }
  max_reruns: 2

steps:
  - id: drive_high
    action: gpio_write
    pin: drive
    value: high
  - id: read_high
    action: gpio_read
    pin: sense
    measure: sense_when_high
    expect: high

report: [sense_when_high]
```

### Top-level fields

| Field | Required | Meaning |
| --- | --- | --- |
| `schema_version` | yes | Always `1`. |
| `id` | yes | Lowercase letters, digits and underscores. Must match the file name. |
| `name` | yes | Name shown to the engineer. |
| `description` | no | What the test checks. |
| `connections` | no | Named pins and I2C devices (below). |
| `limits` | yes | What the test is allowed to touch (below). |
| `steps` | yes | One or more steps, run in order. |
| `report` | yes | One or more measurement names to show in results. |

### `connections`

| Field | Meaning |
| --- | --- |
| `pins` | Map of name to board pin: `D0` to `D13` or `A0` to `A5`. Two names cannot share a pin. |
| `i2c` | Map of name to a device with `address` (`0x08` to `0x77`) and optional `speed_hz` (`100000`, the default, or `400000`). |

### `limits`

| Field | Required | Meaning |
| --- | --- | --- |
| `allowed_pins` | no | Board pins the test may use. Every pin in `connections` must be listed. |
| `allowed_i2c_addresses` | no | I2C addresses the test may talk to. Every device in `connections` must be listed. |
| `voltage` | yes | `min` and `max` in volts. |
| `max_reruns` | yes | How many times a failed test may be re-run without asking, `0` to `10`. |

`voltage` and `max_reruns` are recorded for the station to enforce when it
runs the test. No current action sets or measures a voltage, so the
validator only checks that `min` is not above `max`.

### Steps

Every step has a unique `id` and an `action`. The actions are a fixed list;
anything else is rejected.

| Action | Fields | What it does |
| --- | --- | --- |
| `gpio_write` | `pin`, `value` (`high` or `low`) | Drives a pin. |
| `gpio_read` | `pin`, `measure`, optional `expect` (`high` or `low`) | Reads a pin. |
| `i2c_scan` | `device`, `measure`, optional `expect` (default `true`) | Checks whether the device answers at its address. |
| `i2c_read` | `device`, `register` (`0x00` to `0xFF`), `measure`, optional `length`, `scale`, `unit`, `expect`, `min`, `max` | Reads 1 or 2 bytes from a register. |
| `delay` | `ms` (`1` to `60000`) | Waits. |

For `i2c_read`, the reported value is the raw reading multiplied by `scale`
(default `1.0`), and `expect`, `min` and `max` are compared against that
value. Use `expect` for an exact match or `min`/`max` for a range, not both.
A step with none of them only records the reading.

`measure` names must be unique within a preset.

### What the validator rejects

- YAML that does not parse, including a key repeated in the same mapping.
- Missing required fields, unknown fields and unknown actions.
- Values of the wrong type or outside the ranges above.
- A step that uses a pin or device not declared in `connections`.
- A connection outside `limits`.
- Duplicate step ids or measurement names.
- A `report` entry that no step measures.
- An `id` that does not match the file name.

Field-level problems are reported first; cross-reference problems (the last
five items) are reported once the fields themselves are valid.
