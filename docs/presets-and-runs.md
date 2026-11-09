# Presets, runs and verdicts

The **preset format** (the YAML files that describe a test, and the
validator that checks them), **limit evaluation** (comparing a run's
readings with its preset to give a pass/fail verdict), and the Presets and
Runs pages of the web app, and **failure reports**. Code:
`src/teststation/` (`loader.py`, `schema.py`, `runs.py`, `verdict.py`,
`report.py`, `server.py`) and `frontend/`. Setup is
in the [top-level README](../README.md).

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

Or use the web app (`teststation serve`, see the
[top-level README](../README.md#web-app)). **Presets** lists every preset
and shows the connections, limits and steps of the one you select, and
links to its runs. Under "Validity checks" it lists each check the
validator makes and whether the file passed it, failed it (with the error
messages) or was not checked because an earlier check failed. **Edit**,
**Duplicate** and **New preset** open a YAML editor that re-runs the checks
as you type; it only saves a preset that passes every check. **Runs** shows
each run's verdict (see [Runs and verdicts](#runs-and-verdicts)), and
**Store verdict** / **Evaluate all** do the same as `teststation evaluate`.
Use `--host 0.0.0.0` to reach it from another machine, and `--presets DIR`
or `--runs DIR` to point it elsewhere.

From Python:

```python
from teststation import load_preset, PresetError

preset = load_preset("presets/gpio_loopback.yaml")   # raises PresetError
```

`check_preset(path)` returns the per-check results the web app shows: one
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
| `metrics` | no | Domain metrics each run records, such as a cycle number or capacity (below). |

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

### `metrics`

Map of name to a domain metric: a value the station records with each run
that belongs to no step and has no pass rule, such as a cycle number,
battery capacity, motor speed or torque. Each run gives the values under its
own `metrics`, and the [failure report](#failure-reports) lists every
declared metric.

| Field | Meaning |
| --- | --- |
| `unit` | Optional, shown next to the value, e.g. `mAh`. |
| `description` | Optional, what the metric is. |

```yaml
metrics:
  cycle_number: { description: Charge cycles so far }
  capacity: { unit: mAh }
```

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

## Runs and verdicts

A **run file** in `runs/` records one execution of a preset: which preset,
which station, when, and the reading each measuring step took. Evaluating a
run compares every reading with the limits its step sets in the preset, then
writes the verdict back into the same file, so the verdict is stored with the
run.

```bash
python -m teststation evaluate                      # every file in runs/
python -m teststation evaluate runs/gpio_loopback_002.yaml
```

```
runs/gpio_loopback_002.yaml: FAILED
  read_low (sense_when_low): expected low, got high at 2026-10-19T09:20:47.030000+00:00
```

The command exits with status 1 if any run failed or could not be evaluated.
The web app's Runs page shows the same verdict, with a table of the
out-of-range values (expected, actual and time) and every step's verdict.

The files in `runs/` now are examples written by hand, two or three per
starter preset, until the station runner writes real ones. They cover a
pass, a pin stuck high, a temperature out of range, the wrong device ID and a
missing reading.

From Python:

```python
from teststation import load_run, judge_run, record_verdict, RunError

verdict = record_verdict("runs/gpio_loopback_002.yaml")   # raises RunError
verdict["result"]                                         # "passed" or "failed"
```

`evaluate(preset, readings)` in `verdict.py` does the comparison on its own,
without touching files, for the station runner to call.

### Run file

```yaml
preset: gpio_loopback
station: uno-q-02
started_at: 2026-10-19T09:20:47Z
readings:
  - step: read_high
    value: high
    time: 2026-10-19T09:20:47.015Z
  - step: read_low
    value: high
    time: 2026-10-19T09:20:47.030Z
```

| Field | Required | Meaning |
| --- | --- | --- |
| `preset` | yes | Id of the preset that was run. It must exist in `presets/` and be valid. |
| `station` | no | Which station ran it. |
| `firmware` | no | Firmware/build version of the device under test. |
| `started_at` | no | When the run started. |
| `health` | no | Station health when it ran, as name: value, e.g. `board_temp_c: 41.2`. |
| `metrics` | no | Value of each domain metric, by name. Every name must be declared in the preset's `metrics`. |
| `readings` | yes | One entry per reading taken, in any order. |
| `logs` | no | Log lines to quote in the failure report. |
| `verdict` | no | Written by `teststation evaluate`; leave it out. |
| `review` | no | Written by `teststation review`; leave it out. |

Each reading has the `step` id that took it, the `value`, and the `time` it
was taken. Times must include a timezone, e.g. a trailing `Z` for UTC. The
value is what the hardware gave:

| Action | `value` |
| --- | --- |
| `gpio_read` | `high` or `low` |
| `i2c_scan` | `true` if the device answered, `false` if not |
| `i2c_read` | The raw whole number read (0 to 255 for 1 byte, 0 to 65535 for 2). It is multiplied by the step's `scale` before comparing. |

A run file is rejected, rather than given a verdict, if a reading names a step
the preset does not have, a step that takes no reading (`gpio_write`,
`delay`), or a step that already has a reading in the run, or if it gives a
metric the preset does not declare.

### The verdict

Every step of the preset gets one status:

| Status | Meaning |
| --- | --- |
| `passed` | The reading met the step's `expect`, or lay within `min` and `max` (both inclusive). |
| `failed` | It did not, or it is not a value the step could produce. |
| `missing` | The step should have taken a reading, but the run has none. |
| `recorded` | A reading was taken, but the step sets no limit. |
| `no_reading` | The step takes no reading (`gpio_write`, `delay`). |

The run passes only if no step is `failed` or `missing`. Each step's entry
also holds `expected`, `actual` and `time`, plus a `note` such as `above the
maximum of 35 degC`.

Running `evaluate` again replaces the stored verdict. If a preset is edited
after its runs were evaluated, the web app marks each stored verdict that
would now come out differently, so you know to run `evaluate` again.

## Failure reports

A failure report holds everything a developer needs to reproduce a run
without asking for a re-run. It is built from the run file and its preset
each time, as Markdown:

```bash
python -m teststation report runs/i2c_sensor_read_002.yaml              # print it
python -m teststation report runs/i2c_sensor_read_002.yaml -o report.md # save it
```

| Section | From |
| --- | --- |
| Status | `DRAFT` until someone runs `teststation review`, then who reviewed it and when. |
| Summary | Result, preset, station, `firmware` and times. |
| Measurements vs limits | Each measuring step's expected value, actual value, status, time and note. |
| Domain metrics | Every metric the preset declares, with the run's value or "not recorded". |
| Steps to reproduce | Load the firmware, wire the connections, then each step in words with its pin, address and pass rule. |
| Preset parameters | The preset's connections and limits. |
| Station health | The run's `health`. |
| Log excerpts | The run's `logs`. |

Once a person has checked the report, mark it reviewed. This writes their
name and the time into the run file under `review`; marking it again
replaces the earlier review, and `teststation evaluate` keeps it.

```bash
python -m teststation review runs/i2c_sensor_read_002.yaml --by "Wilson Noll"
```

From Python: `build_report(name, run, preset)` returns the Markdown and
`mark_reviewed(path, by)` stores the review.
