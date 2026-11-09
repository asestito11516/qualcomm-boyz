# Safe-Hold station — standalone Python implementation

Requires Python 3.10 or newer. No third-party packages, network access, prior
project files, or physical hardware are needed. All hardware is simulated.

## Run the interactive demo

Extract the ZIP, open a terminal in the safe-hold-project folder, and run:

    python run_demo.py

On Windows you can also double-click START_DEMO.bat. If your Python command is
`python3`, use that instead of `python` throughout these instructions.

The demo prints station state, output state, safe pins, and any failures after
commands. Enter these commands one at a time:

1. `on` — enables the simulated output (initial temperature is 25 C).
2. `trip` — injects 95 C against the allowed range of 0–80 C.
3. Observe SAFE_HOLD, outputs disabled, motor/heater enable pins false, and
   brake_engaged true. A HUMAN ACTION REQUIRED alert contains the sensor,
   value, limits, incident ID, UTC detection time, and snapshot path.
4. `on` — rejected while the hold is latched.
5. `release` — rejected while the reading remains unsafe, even if approved.
6. `read 25` — returns temperature to normal; the station remains in hold.
7. `release` — enter your name and copy the exact RELEASE <incident-id> phrase
   shown by the console. This creates a one-use approval for that incident.
8. `status` — READY, with outputs still disabled and pins still safe.
9. `on` — explicitly enables outputs again. `quit` safely ends the demo.

Other inputs: `read -1` tests a lower-limit breach; `read nan` tests an invalid
reading; `off` disables output in READY; `retry` retries failed hardware safety
actions during hold. Limits are inclusive: exactly 0 or 80 is allowed.

Data is written to `demo-data/` by default. To choose a directory:

    python -m safe_hold.demo --data-dir my-station-data

Keep the same directory across restarts. A persisted hold is restored and still
requires human approval. Startup always disables outputs and sets safe pins.

## Run tests

    python -m unittest discover -s tests -v

The suite includes a simulated over-limit test and a complete scripted console
interaction. It also covers lower limits, invalid numeric readings, normal
readings not clearing hold, rejected approval, default-deny authorization,
release without restarting outputs, restart/corrupt-latch handling, repeated
breaches, multiple sensors, failed hardware actions, failed storage/notification,
and failed release auditing. Tests use isolated temporary directories.

`TEST_RESULTS.txt` records the completed validation run.

## Behavior and artifacts

All controller operations use one reentrant lock. A breach latches SAFE_HOLD
before any fallible I/O, attempts output shutdown and safe pin setting
independently, persists a hold marker, snapshots the event history, and calls
the notification adapter. Snapshot and notification failures are reported in
`status().delivery_errors`; they never release the hold. Hardware failures are
reported separately and block release until repaired and `retry_safety()` succeeds.

- `hold-latch.json`: persistent active incident marker.
- `snapshot-<incident>-<unique>.json`: atomic JSON snapshot of breach details,
  all event history in the current process, readings, and configured safe pins.
- `human-inbox.jsonl`: persistent demo notification inbox; alerts also appear
  immediately in the terminal. This adapter does not send email or SMS.
- `release-<incident>.json`: event history including operator and approval event.
  Written successfully before the hold marker is removed.

Repeated breaches keep the incident ID and produce fresh snapshots and alerts.
The controller requires current in-range values for every configured sensor
before enabling outputs or accepting release. There is no automatic restart.
Unknown sensor names and nonnumeric inputs raise input errors. NaN/infinity
readings are treated as faults and represented by null in JSON.

## Future integration

`safe_hold/controller.py` contains the reusable controller, the `Limit` value
object, and structural `Hardware` and `Notifier` interfaces. Replace the memory
hardware and file notifier with adapters for your station and alert delivery.
No earlier implementation is imported, copied, or required.

Construct a Controller with:

- hardware: `stop_outputs()`, `set_safe_pins(mapping)`, `set_output(enabled)`.
- notifier: `notify(details)` for your human notification transport.
- data_dir: a writable persistent station-specific directory.
- limits: a mapping such as `{'temperature': Limit(0, 80)}`.
- safe_pins: station-specific pin names and safe boolean levels.
- authorize: `authorize(operator, credential, incident_id) -> bool`.

Feed readings using `sample(sensor, value)`, request output changes with
`set_output(enabled)`, inspect `status()`, and submit explicit human approvals
with `release(operator, credential)`. No authorization callback means release
is always denied. The demo authorizer accepts only a one-use approval created
after its local operator prompts; it never creates approvals on its own.

For deployment, the authorization callback must verify an authenticated human's
incident-specific approval using the host application's identity system. The
console prompts demonstrate human interaction, not identity verification or
proof against someone scripting terminal input. A Python library cannot prevent
a privileged caller from modifying its internals or deleting its files. Keep
hardware adapters and the data directory under trusted application control;
use one controller process per station and directory.

Adapters must finish safety actions before returning, or raise on failure.
Notification delivery should be bounded and production transports should supply
durable delivery/retry guarantees. Failed notifications are exposed, not retried
automatically here. Reading freshness, hardware feedback, watchdogs, and physical
interlocks are integration responsibilities. Pin levels are illustrative and
must be chosen for the actual electrical hardware.

The hold marker uses atomic replacement but does not promise power-loss durability
or survive deleted/unwritable storage. If marker persistence fails, the current
process stays on hold and reports it; restart recovery cannot be guaranteed in
that storage-failure case. This is a simulated implementation, not a certified
hardware safety system.

## Files

    run_demo.py                 Simple demo entry point
    START_DEMO.bat              Windows console launcher
    safe_hold/controller.py    Controller, interfaces, simulated adapters
    safe_hold/demo.py          Interactive operator workflow
    tests/test_safe_hold.py    Automated acceptance and failure tests
    TEST_RESULTS.txt           Validation evidence
