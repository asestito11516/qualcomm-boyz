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
├── audit.py                 append-only audit log of actions and approvals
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
| `teststation health` | Run the pre-run station health check; exit 1 if unhealthy. | [cluster.md](docs/cluster.md#station-health-check-scrum-19) |
| `teststation classifier-suite FILE [--output FILE]` | Score labeled classifier cases and save a results table and metrics. | [cluster.md](docs/cluster.md#classifier-suite-scoring) |
| `teststation approve DB MESSAGE_ID [--by NAME]` | Operator approval for a tier 3 action. Local shell only. | [cluster.md](docs/cluster.md#action-permissions-scrum-21) |
| `teststation audit DB... [--run ID] [--approver NAME] [-o FILE]` | Export the audit log of agent actions and approvals as CSV. | [cluster.md](docs/cluster.md#audit-log-scrum-31) |
| `teststation safety-demo [--limits FILE]` | Interactive station safety limits demo. | [safety.md](docs/safety.md) |
| `teststation capture dump\|errors` | Dump a node's raw output for a run, or show its ingestion errors. | [below](#log-capture) |

`teststation COMMAND --help` lists each command's options.

## Web app

```bash
teststation serve            # then open http://127.0.0.1:8000
```

| Page | What you can do |
| --- | --- |
| Dashboard | Station status for the operator, refreshed every 3 seconds: nodes online, station health, what's running and which step it is on, the last 5/10/20 verdicts (cluster runs and run files, with their station/setup or DUT tag), and a "Needs you" list (approvals with the command to run, an unhealthy station, runs stopped by an error). |
| Overview | Counts of presets, runs, online nodes and stations, and a list of what needs attention (invalid files, failed runs, stale or unstored verdicts). |
| Presets | Browse presets, their steps, limits, runs and validity checks. Edit, duplicate or create a preset in a YAML editor that re-checks as you type and only saves a valid preset. |
| Runs | Filter runs by result or by tag (station/setup or DUT), see each step's verdict, the out-of-range readings and the station health check taken before the run, and store verdicts (one run or all). |
| Cluster | See which nodes are up and the station's health, send a run to the executor (any client action, with its policy tier and bounds shown, and optionally a simulated DUT or station fault; an unhealthy station blocks the run with the reason), and follow what each node processed, including the triage category, confidence and station/setup or DUT tag. |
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

The dashboard runs on the cluster itself: `teststation serve` on the
machine (or UNO Q) that can reach the nodes, nothing else to install.
To open it from a laptop on the lab network, serve with
`--host 0.0.0.0` and browse to `http://<that machine>:8000/dashboard`.
Its data comes from `GET /api/dashboard?n=10`
(`src/teststation/dashboard.py`).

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

## Parallel station networking

The coordinator discovers the stations listed in `config/network.json` by
station ID and dispatches a batch to them concurrently. Stations can also
read a peer's result for a run they have both received. Use the same
configuration file on the coordinator and each station.

On a lab network, replace the loopback URLs with the boards' reachable IPv4
addresses or hostnames. For a board connected by Ethernet and Wi-Fi, list
both addresses under the same station ID, with the preferred address first:

```json
{
  "stations": {
    "station_1": ["http://192.168.10.21:9101", "http://192.168.20.21:9101"],
    "station_2": ["http://192.168.10.22:9102", "http://192.168.20.22:9102"]
  }
}
```

Use a single URL for a station with one reachable address. On each board,
start one station process for its ID and port, using its own data directory.
Bind to `0.0.0.0` to accept IPv4 connections on both interfaces. Ethernet
and Wi-Fi addresses for the same station must reach that same process and
database. Run these services on a trusted lab network with routing and
firewall rules that allow each board and the coordinator to reach the others.

```bash
teststation station --config config/network.json --station-id station_1 --port 9101 --host 0.0.0.0 --data-dir data/station_1
teststation station --config config/network.json --station-id station_2 --port 9102 --host 0.0.0.0 --data-dir data/station_2
teststation coordinator --config config/network.json --host 0.0.0.0
```

After submitting a batch, query station 1 for station 2's result. Station 1
contacts station 2 directly and returns the existing v1 result envelope or
a pending response, and logs the completed read in its `station.jsonl`.

```bash
curl 'http://192.168.10.21:9101/peer-result?station_id=station_2&run_id=RUN_ID'
```

Run the full acceptance test before a demo:

```bash
teststation protocol-test
teststation protocol-test --host LOCAL_IPV4
teststation protocol-test --coordinator http://COORDINATOR_IP:9200 --log data/network/live-protocol-test.jsonl
```

The first command starts four local stations and a coordinator, tests
concurrent dispatch, direct peer reads, alternate addresses, and a mid-run
station loss, and writes the verdict to `data/network/protocol-test.jsonl`.
The second runs the same local test bound to a specific interface address.
The live smoke test sends a simulated batch and verifies coordinator results
and direct reads between the running boards. To check each physical link,
run it with the address configuration for that link. Live mode leaves the
stations running.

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
- **Station health** (`cluster/health.py`): before every run, checks the
  nodes are up, the sensors respond and the reference reading is sane.
  An unhealthy station blocks the run, and every failure is tagged
  `station/setup` or `DUT`
  ([cluster.md](docs/cluster.md#station-health-check-scrum-19)).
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
