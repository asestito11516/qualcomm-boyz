# Agentic Test Stations on Arduino UNO Q

Low-cost test stations for hardware engineers, built on a cluster of Arduino
UNO Q boards. Everything is one Python package, `teststation`, with one
command line, one set of dependencies and one test suite.

## Setup

```bash
python -m venv .venv
.venv/Scripts/python -m pip install -e ".[dev]"   # Linux/macOS: .venv/bin/python
```

This installs the `teststation` command (`python -m teststation` works the
same way). Run every test with `python -m pytest`.

The web app also needs [Node.js](https://nodejs.org) 20 or newer, once, to
build it:

```bash
cd frontend
npm install
npm run build
```

## Layout

```text
src/teststation/
├── loader.py schema.py      preset format and validator
├── runs.py verdict.py       run files and pass/fail verdicts
├── report.py                developer-ready failure reports (Markdown)
├── server.py                Flask API, and serves the built web app
├── cluster/                 UNO Q node roles, message contract, action tiers
├── safety/                  per-station safety limits and safe executor
├── capture/                 raw node output store and log normalization
└── run_state/               allowed actions in each state of a test run
frontend/                    React web app (builds into src/teststation/web/)
config/
├── cluster.json             which host and port runs each node role
└── stations/station_N.json  safety limits for each station
presets/                     test presets (YAML)
runs/                        example run files (YAML)
tests/                       tests for every part
docs/                        detailed documentation for each part
```

Runtime state (node databases, capture stores, test scratch space) goes in
`data/` and safety logs in `logs/`; neither is tracked by git. Commands read
`presets/`, `runs/` and `config/` relative to the current folder, so run them
from the repository root.

## Commands

| Command | What it does | Docs |
| --- | --- | --- |
| `teststation validate [FILES]` | Check preset files. | [presets-and-runs.md](docs/presets-and-runs.md) |
| `teststation evaluate [FILES]` | Judge run files and store the verdict in them. | [presets-and-runs.md](docs/presets-and-runs.md#runs-and-verdicts) |
| `teststation report RUN_FILE [-o FILE]` | Write a run's failure report as Markdown. | [presets-and-runs.md](docs/presets-and-runs.md#failure-reports) |
| `teststation review RUN_FILE --by NAME` | Mark a run's failure report as reviewed (it is a draft until then). | [presets-and-runs.md](docs/presets-and-runs.md#failure-reports) |
| `teststation serve` | Web app at http://127.0.0.1:8000. | [below](#web-app) |
| `teststation node --role ROLE [--limits FILE]` | Run one node of the four-role cluster. | [cluster.md](docs/cluster.md) |
| `teststation cluster-demo` | Start four local nodes and check delivery and restart recovery. | [cluster.md](docs/cluster.md#run-and-verify) |
| `teststation classifier-suite FILE [--output FILE]` | Score labeled classifier cases and save a results table and metrics. | [cluster.md](docs/cluster.md#classifier-suite-scoring) |
| `teststation approve DB MESSAGE_ID` | Operator approval for a tier 3 action. Local shell only. | [cluster.md](docs/cluster.md#action-permissions-scrum-21) |
| `teststation safety-demo [--limits FILE]` | Interactive station safety limits demo. | [safety.md](docs/safety.md) |
| `teststation capture dump\|errors` | Dump a node's raw output for a run, or show its ingestion errors. | [below](#log-capture) |

`teststation COMMAND --help` lists each command's options.

## Web app

```bash
teststation serve            # then open http://127.0.0.1:8000
```

| Page | What you can do |
| --- | --- |
| Overview | Counts of presets, runs, online nodes and stations, and a list of what needs attention (invalid files, failed runs, stale or unstored verdicts). |
| Presets | Browse presets, their steps, limits, runs and validity checks. Edit, duplicate or create a preset in a YAML editor that re-checks as you type and only saves a valid preset. |
| Runs | Filter runs by result, see each step's verdict and the out-of-range readings, store verdicts (one run or all), and export a run's failure report as Markdown. |
| Cluster | See which nodes are up, send a run to the executor (any client action, with its policy tier and bounds shown, and optionally a simulated fault), and follow what each node processed, including the triage category and confidence. |
| Stations | Each station's safety limits. |

On **Cluster**, the **Classifier accuracy** panel runs a labeled demo suite,
shows per-fault precision, recall and false-flag rates, and separates injected
faults from verified genuine failures. Run it, then record the result as a
baseline for later comparison. It works with nodes offline; the suite inputs
are editable and the report can be downloaded. See
[classifier suite scoring](docs/cluster.md#classifier-suite-scoring).

Tier 3 actions (`start_hardware`, `delete_data`) show as "awaiting approval"
with the `teststation approve` command to run. The web app cannot approve
anything: by design, approval needs a local operator shell (see
[cluster.md](docs/cluster.md#action-permissions-scrum-21)). The server has
no login, so keep it on a trusted lab network.

`teststation serve` serves the last `npm run build`. While changing the app,
run Flask and the Vite dev server side by side; Vite reloads on every save
and sends `/api` requests to Flask:

```bash
teststation serve
```

```bash
cd frontend && npm run dev   # then open http://localhost:5173
```

The API is in `src/teststation/server.py` (every address is listed at the
top of the file) and tested in `tests/test_server.py`.

## How the parts fit together

```text
client ──▶ Executor ──▶ Monitor ──▶ Triage ──▶ Reasoner/Reporter      (cluster/)
              │
              ├─ action policy tier check           (cluster/orchestrator.py)
              └─ station safety limits              (safety/, config/stations/)
                    └─ hardware (MockHardware until Bridge RPC exists)
```

- **Cluster** (`cluster/`): four node roles pass a versioned message along
  a fixed path, each with its own durable SQLite inbox and outbox. Every
  action is checked against `cluster/action_policy.json` (tier 1 automatic,
  tier 2 bounded, tier 3 needs a human approval).
- **Triage** (`cluster/classifier.py`): sorts each failed run into
  station/setup, DUT defect or intermittent with a confidence score, and
  answers "unknown" below a threshold instead of guessing
  ([cluster.md](docs/cluster.md#failure-classifier-story-43)).
- **Safety** (`safety/`): on the executor, pin commands (`read_pin`,
  `set_output`) must also pass the station's limits file. Without
  `--limits` the executor fails closed and rejects every pin command.
- **Presets and runs** (`loader.py`, `runs.py`, `verdict.py`): describe a
  test in YAML, then compare a run's readings with it to get a verdict.
  `report.py` turns a run into a failure report a developer can reproduce
  from.
- **Log capture** (`capture/`): its parsers read the cluster's contract
  messages and the safety log format.
- **Run state** (`run_state/`): its actions are the same names as the
  cluster's action policy.

### Log capture

Each node spools its raw output to disk and forwards it to one store keyed
by run id, with clock offsets so timestamps from all nodes line up.
Normalizing a run turns each line into a common entry (step, level,
measurement, value, unit, time) or quarantines it with a reason.

```bash
teststation capture --db data/capture.db dump --run RUN_ID --node NODE_ID
teststation capture --db data/capture.db errors --run RUN_ID
```

From Python: `teststation.capture.agent.NodeCapture` on each node,
`teststation.capture.store.CaptureStore` for the store, and
`teststation.capture.normalize.Normalizer` to normalize a run.

### Run state

`teststation.run_state.machine.RunStateMachine` holds one run's state
(`idle`, `setup`, `run`, `evaluate`, `triage`, `await_approval`, `retry`,
`report`, `safe_hold`, `done`). Agents may only take the actions that
`run_state/states.json` allows in the current state. Anything else raises
`IllegalTransition` and is logged.

## Not connected yet

These pieces are in the package, but nothing calls them yet:

- Nodes do not write their output to the capture store.
- Nodes do not track a `RunStateMachine` per `run_id`.
- No code turns a preset into executor commands, or the cluster's results
  into a run file. Presets name pins `D2`, `A0`, while station limits use
  numbers like `2`, so a mapping is needed when that is built.
