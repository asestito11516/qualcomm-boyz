# Fault generator and catalog

From the repository root:

```powershell
python -m teststation faults catalog
python -m teststation faults generate H1 --station station_1 --seed 42
python -m teststation faults generate F1 --attempt 2 --seed 42
```

Each generate command prints one run and appends it to `data/fault-runs.jsonl`.
Use `--log PATH` to choose another log. Each record includes a run ID, UTC
timestamp, station, scenario ID, seed, attempt, actual injected fault, limits
and ten samples at 100-ms intervals. Samples are generated immediately;
elapsed times model a recording, without waiting in real time. Reusing a seed
reproduces readings. Missing samples are null. Controls log `injected_fault: none`.

The fictional device measures voltage (3.0–3.6 V, matching the existing
monitor) and temperature (illustrative 20–40 °C). Both limits are inclusive.
`src/teststation/fault_catalog.json` lists all 27 tracker scenarios and their
expected behavior. The generator covers clean readings, high/low/multiple
faults, no response, stuck sensors, dropouts, flaky attempts and drift.

Attempts are supplied by the caller, starting at 1: F1 fails the first attempt,
then clears; F2 repeats fail/pass/fail. D3 affects `--affected-station`
(default station_1); call it with other station IDs to get nominal readings.
C4, D3, G1 and I3 supply single-station evidence; the catalog describes the
remaining orchestration. Approval, stop, node/restart and report scenarios
require the existing harness/controller and are explicitly rejected by the
reading generator. This does not implement the separate 81-run batch task.

For the existing cluster monitor, send the usual `simulate_dut` action with:

```json
{"action": "simulate_dut", "arguments": {"scenario_id": "H1", "station_id": "station_1", "seed": 42}}
```

The monitor stores the generated run under `reference.simulation`, so the
durable pipeline result contains its injection record. Existing
`simulated_fault` names continue to work. Use either mechanism per message.
The retry controller's `retry.attempt` overrides `arguments.attempt`.
Standalone CLI runs are logged to JSONL; monitor runs use the existing durable
node results rather than an additional JSONL file.

Expected catalog behavior is a test oracle, not a claim that the current
agent passes. The existing classifier checks voltage only and does not yet
recognize stuck readings, temperature faults or drift as distinct causes.
H4 models absent device readings within a completed simulation result; it
does not hang a node or simulate an actual network timeout.
