# UNO Q node roles and inter-node contract (SCRUM-16/17, SCRUM-21)

For the distributed runtime with elected coordination, replicated work and
movable roles, see [distributed networking](distributed-networking.md).
`teststation peer` replaces the fixed-role deployment described below while
reusing its processing, policy and safety code. The legacy commands remain
available for compatibility and their existing tests.

Code: `src/teststation/cluster/`. Python 3.10+; the node itself uses only the
standard library plus `teststation.safety`. Run on each UNO Q's Linux side.
This implementation establishes the message pipeline using simulated I/O.
It does not drive physical hardware or call an LLM yet.

## Roles

| Role | Responsibility | Input step | Output |
| --- | --- | --- | --- |
| Executor | Drive DUT I/O through an adapter | execute | execution evidence |
| Monitor | Obtain independent reference measurements | measure | reference evidence |
| Triage | Failure classifier with confidence ([below](#failure-classifier-story-43)) | classify | category and confidence, or unknown |
| Reasoner/Reporter | Interpret accumulated evidence and draft a report | report | reviewable report |

Each process is permanently assigned one role. A separate database belongs to
that role. The demo launches four processes locally; deployment assigns one
process to each of four UNO Q boards. This specialized-role topology is the
scope of story 1.2, rather than the earlier overview's complete station per node.
Martin Diges's interview motivates specialized processing and one reasoning
role; Kamil Sobol's interview motivates independent node state and recovery.

Executor and Monitor currently use explicit simulation adapters in `roles.py`.
Replace those adapters with UNO Q Bridge RPC and real reference inputs in a
later hardware integration task. Triage currently uses a deterministic voltage
threshold classifier; Reasoner/Reporter uses a template. Small model and LLM
integration remain future work. No model can enable physical outputs here.

## Message contract v1

`cluster/message.schema.json` is the JSON Schema; `cluster/contract.py` validates incoming
messages without third-party packages. Enable format checking if using a
general JSON Schema validator. Each HTTP body is at most 65,536 bytes.

```json
{
  "version": 1,
  "message_id": "unique-delivery-id",
  "run_id": "hello-world",
  "step": "execute",
  "source": "client",
  "target": "executor",
  "payload": {"greeting": "hello", "trace": []},
  "timestamp": "2026-10-13T00:00:00Z"
}
```

- `run_id`: correlation identifier across all four roles. Use a new ID for each run.
- `message_id`: stable idempotency key for one delivery, preserved on retries.
  Reuse with different content is rejected. Deduplication is by message ID,
  not run ID; submitting a new ID intentionally starts another processing path.
- `step`: execute, measure, classify, report, matching the destination role.
- `payload`: object carrying accumulated evidence. Executor appends `execution`,
  Monitor appends `reference`, Triage appends `triage`, Reporter appends `report`.
  Each role appends its name to `trace`. These payloads are hello-world v1;
  physical test commands and safety bounds require a later typed contract.
- `timestamp`: UTC creation time of this message, not an ordering mechanism.
- `source` and `target`: enforce the ordered role path. They are routing fields,
  not authentication credentials.

Allowed path: client -> Executor -> Monitor -> Triage -> Reasoner/Reporter.
Every forwarded message preserves `run_id` and receives a deterministic new
`message_id`. Original input and resulting payload remain in each local inbox.

## Transport and restart isolation

`POST /messages` accepts one message and returns HTTP 202 only after persisting
it. The response includes `accepted`, `message_id`, and `duplicate`.
Malformed contracts and conflicting IDs receive HTTP 400.
`GET /health` reports role/readiness. `GET /results` exposes local processing
state (`pending`, `done`, `error`), evidence, and processing errors.

The worker atomically commits its result and outgoing message in SQLite WAL
mode with FULL synchronization. It retries unacknowledged delivery every
worker cycle (0.2 seconds plus network time, 1-second timeout per request).
After process loss, pending inbox and outbox entries resume from the same
database. A lost ACK may cause another delivery; persistent deduplication
prevents another computation. A bad payload becomes an error entry without
blocking other runs. One worker per role/database is required.

This provides at-least-once delivery with deduplicated local simulation
processing. Physical I/O cannot share a SQLite transaction: before enabling
hardware, add command idempotency/reconciliation and the product's hard limits,
approval queue, and safe-stop behavior. Restart does not authorize replaying
physical actions. Disk failure or deleted databases are outside this recovery
guarantee. State has no automatic retention cleanup in this prototype.

## Run and verify

From the repository root:

```powershell
teststation cluster-demo
python -m pytest tests/test_cluster_nodes.py tests/test_cluster_permissions.py tests/test_cluster_safety.py
```

The demo uses temporary databases and available localhost ports. It verifies
the four-role trace, abruptly kills and restarts each role, queues runs while
downstream nodes are offline, and checks prior results and duplicate delivery.
Unit tests cover persisted inbox/outbox recovery, bad-message isolation,
contract rejection, role ownership, and classifier behavior.

For persistent manual operation, open four terminals:

```powershell
teststation node --role executor --limits config/stations/station_1.json
teststation node --role monitor
teststation node --role triage
teststation node --role reasoner_reporter
```

Each node defaults to its own database under `data/nodes/` and reads
`config/cluster.json`. For four boards, set each role's `host` to its preferred
reachable address. For a board on both Ethernet and Wi-Fi, list its other
addresses in `alternate_hosts` and bind the listener to both interfaces:

```json
"monitor": {
  "host": "192.168.10.22",
  "alternate_hosts": ["192.168.20.22"],
  "bind": "0.0.0.0",
  "port": 8712
}
```

Every address for a role must reach the same process and database on that port.
Copy the configuration to all boards and start one assigned role on each.
Node-to-node delivery, health checks, and the web app try the preferred address
first, then alternates on a connection failure. If every address fails, the
outbox keeps the same message ID and retries. Use a trusted isolated lab
network: this prototype HTTP transport has no authentication or TLS.

The demo forces alternate-address delivery on every hop. To run it with local
processes bound to an Ethernet or Wi-Fi IPv4 address, use
`teststation cluster-demo --host LOCAL_IPV4`. On the boards, submit a simulated
run and verify that the reporter's result contains all four roles in order.
To exercise physical failover, repeat with the preferred link disconnected.

Submit a run using the executor endpoint:

```powershell
python -c "from teststation.cluster.contract import envelope; from teststation.cluster.demo import request; print(request('http://127.0.0.1:8711/messages', envelope('manual-1', 'executor', {'trace': []})))"
Invoke-RestMethod http://127.0.0.1:8714/results
```

## Action permissions (SCRUM-21)

`cluster/action_policy.json` is the trusted action-to-tier mapping. `cluster/orchestrator.py`
checks it before adapter dispatch; agent-supplied tiers and approval flags have
no authority. Unknown actions fail closed. Tier 1 runs automatically. Tier 2
runs automatically only with exactly the configured numeric arguments within
inclusive bounds; authorization, completion, denial and failure are durably
logged in SQLite `action_audit`. The reversible example only sets a simulated
voltage in result evidence, bounded to 0–5 V; it never configures a real board.
Tier 3 requires a local operator approval and pauses the message in
`awaiting_approval`, without forwarding it downstream.

Example request payloads:

```json
{"action": "set_simulated_voltage", "arguments": {"voltage_v": 3.3}}
{"action": "start_hardware", "arguments": {}}
```

Inspect `/results`, then on the trusted host run:

```powershell
teststation approve data/nodes/executor.sqlite3 MESSAGE_ID
```

The command displays the persisted request and asks the operator to type
`APPROVE`. Approval is bound to that immutable message ID and consumed before
execution. A crash after consumption requires manual reconciliation; approval
cannot authorize automatic replay. Protect the database, policy files, and
local operator shell from agent access: the unauthenticated HTTP transport is
not a human identity mechanism on its own.

### Approving from the dashboard

The **Approval needed** card on the dashboard shows the exact action, its
arguments and the full request, with an **Approve** button. One click
approves; the web server passes it to the executor's `POST /approve`
(`cluster/approve.py`), which grants it exactly as `teststation approve` does:

- The approval carries the SHA-256 of the persisted request the dashboard
  showed; if the request no longer matches, it is refused (409).
- The server accepts approvals only as JSON from its own pages (a request
  whose `Origin` is another site is refused).
- The audit log records it with approver "dashboard operator" and
  `actor_name` "dashboard operator (via dashboard)".
- Only the executor has an `/approve` address. Start it with
  `TESTSTATION_DASHBOARD_APPROVAL=0` to turn dashboard approval off; the
  shell command still works.

There is no login or approval code, so anything that can reach the web
server or the executor over HTTP can approve a tier 3 action, an agent
included. Keep the cluster on a trusted lab network, and turn dashboard
approval off wherever agents could reach these addresses.
Audit entries describe permission and execution attempts, not exactly-once
physical effects. Hardware and deletion adapters are intentionally uninstalled;
even approved requests fail until trusted adapters are implemented with hardware
limits, reconciliation, and safe-stop behavior. Never register agent-provided
callbacks or expose the operator command as an agent tool.

Tests include forged LLM approval/tier claims, blocked adapter invocation,
unknown actions, reversible bounds/auditing, and approval replay after restart.

## Audit log (SCRUM-31)

`teststation/audit.py` keeps an append-only `audit_log` table in each node's
database: one entry per action, decision and approver, with `ts` (UTC),
`run_id`, `actor` (`agent` or `human`), `actor_name`, `action`, `tier`,
`outcome`, `approver` and `message_id`. SQLite triggers abort any `UPDATE` or
`DELETE` on the table.

- The orchestrator logs every tier check, execution and failure as the
  agent (node role) that handled the message.
- `teststation approve ... --by NAME` logs the human approval (default name:
  the logged-in user). The tier 3 action it allows is then logged with that
  approver, so filtering by approver shows the approval and what it led to.
- `RunStateMachine(run_id, audit=AuditLog(db))` logs every run-state change
  or rejected action, which covers retries (`retry`, `rerun`), approvals
  (`request_approval`, `approved`, `rejected`) and safe-holds (`safe_hold`,
  `report_incident`). Pass `actor="human", name=NAME` for a person's decision.

Export as CSV, merging several nodes' databases by time:

```bash
teststation audit data/nodes/*.sqlite3 --run RUN_ID --approver alice -o audit.csv
```

The web app's Cluster page shows the same log in an "Audit log" card, read
from each node's `GET /audit` through `GET /api/audit`. It has run and approver
filters and an "Export CSV" button (`GET /api/audit/export`). The browser can
only read the log.

The older `action_audit` table is still written for existing callers.

## Station safety limits

Executor actions that touch DUT pins (`read_pin`, `set_output`) pass two
checks in order: the action policy tier above (`set_output` is tier 2,
bounded to pins 0-13, 0-5 V and 0-0.05 A), then the station's own limits
from `config/stations/station_N.json`, enforced by `teststation.safety`
(see [safety.md](safety.md)). A request can pass the policy and still be
rejected by the station, e.g. 4 V on a 3.3 V station. A station rejection
puts the message in `error` with a `station safety:` reason, the audit log
records `authorized` then `failed`, and the command never reaches hardware.

Start the executor with `--limits FILE`. Without it the executor uses the
fail-closed defaults and rejects every pin command. Hardware is
`MockHardware` until a Bridge RPC adapter replaces it.

```json
{"action": "set_output", "arguments": {"pin": 3, "voltage_v": 3.0, "current_a": 0.01}}
{"action": "read_pin", "arguments": {"pin": 3}}
```

### Automatic retries (story 5.1)

The four-role cluster retries `simulate_dut` when Triage classifies the run as
`intermittent`. Passes, DUT defects, station/setup failures and unknown failures
go directly to reporting. Pin commands and approval-gated actions are outside
the automatic retry policy.

The limit is the smaller of 10 automatic retries and the Executor's
`max_retries`. The original execution is attempt 1. Retries wait 1, 2, 4, 8,
then 16 seconds, with a 30-second ceiling on subsequent delays. The Executor
checks the live station temperature and retry count before every re-execution.
The example station files allow two retries. Without a limits file the retry
budget is zero.

Each retry start records its attempt and retry numbers in the run's audit log.
The queue and its deadlines survive a restart. An interrupted attempt consumes
its slot and sends the run for operator review. A run that exhausts its budget
or is blocked by the retry safety check also produces a final report and a
**Needs you** dashboard item.

### Retry outcome classification (story 5.2)

The Reporter labels a pass after an observed failure `intermittent`.
It labels repeated identical failures `persistent` when the final sequence
of consecutive failed attempts has the same triage category and diagnostic
reasons. Otherwise the result is `undetermined`. A retry that starts but
cannot produce a verdict is recorded as an error in the history.

Set `persistent_failure_threshold` in the Executor's station JSON to override
the default of 2 consecutive failures (including the original attempt).
Set `max_retries` to control how many retries can supply evidence, subject to
the automatic retry limit and safety checks above. The classification threshold
is captured when the run starts. In the Cluster page, open the Reporter result's
**Details** to see the label and the numbered outcomes with their diagnostic reasons.

## Failure classifier (story 4.3)

The Triage node puts each failed run in one category with a confidence
score, so the engineer knows where to look first. Code:
`cluster/classifier.py`; tests: `tests/test_classifier.py`.

| Category | Meaning | Typical evidence |
| --- | --- | --- |
| `station_setup` | The station or its wiring, not the DUT | No execution or reference evidence, invalid limits, readings no circuit could produce |
| `dut_defect` | The DUT is consistently wrong | Three or more readings all out of range, close together |
| `intermittent` | The DUT passes sometimes and fails sometimes | Three or more readings, some in range and some out |
| `unknown` | Not enough evidence to say | Confidence below the threshold, or two causes tied |

Each piece of evidence adds weight to one or more categories and records a
plain-language reason. Confidence is the winning category's share of all
the weight plus a fixed amount reserved for "unknown", so thin evidence
gives low confidence. Below the threshold (0.7) the classifier answers
`unknown` instead of guessing, and still reports its `best_guess`. Two
examples of deliberate `unknown`s: a single bad reading cannot tell a
defect from a glitch, and 0 V on every sample fits both an open connection
(station) and an output stuck low (DUT) equally.

The rules are deterministic, so every answer can be explained, and each
result records `latency_ms` against the latency budget (50 ms; well under
1 ms in practice). **The 0.7 threshold and 50 ms budget are placeholders**
until the team agrees them; both are constants at the top of
`classifier.py` and can be overridden per call.

`payload.triage` holds `result` (`pass`/`fail`), `classification`,
`confidence`, `best_guess`, `scores` (each category's share), `reasons`,
`threshold`, `latency_ms`, `latency_budget_ms` and `within_budget`. The
Reasoner/Reporter states the category and confidence in its summary.

### Simulated faults

To check the classifier against a known cause, a run's payload may carry
`simulated_fault`, which shapes the simulated monitor's five reference
samples (limits 3.0–3.6 V). Simulation only: it has no effect once real
reference inputs replace the simulated monitor.

| `simulated_fault` | Samples | Expected classification |
| --- | --- | --- |
| `none` | around 3.3 V | `pass` |
| `out_of_range` | around 4.2 V | `dut_defect` |
| `intermittent` | three 3.3 V, two 4.4 V | `intermittent` |
| `bad_probe` | 12 V | `station_setup` |
| `no_signal` | 0 V | `unknown` (station or DUT, tied; best guess `dut_defect` when the run passed its health check) |
| `noisy` | scattered 1.9–4.4 V | `unknown` (below threshold) |

```json
{"action": "simulate_dut", "arguments": {}, "simulated_fault": "intermittent", "trace": []}
```

The web app's Cluster page has a "Simulated fault" picker, and its Triage
tab shows each result's category, confidence, scores and reasons.

## Cluster designer (SCRUM-53)

The **Designer** page (`/designer`) edits the station configuration:

- It opens from `config/designer.json` (the saved layout) or, if there is
  none yet, the four-role pipeline at the addresses in `config/cluster.json`.
  `cluster.json` always wins for the built-in role nodes, so a hand edit
  shows up in the designer.
- **Save to station** (`PUT /api/designer`) writes the layout to
  `config/designer.json` and, from the node whose implementation is each
  built-in role, that role's `host`, `port` and optional `limits` to
  `config/cluster.json`. Other keys such as `bind` are kept.
- A save is refused (nothing is written) unless every role has exactly one
  node with its own valid host and port, and any limits file is a valid
  file in `config/stations/`. It is also refused if `cluster.json` or
  `designer.json` changed since the page loaded them; reload to see the
  new version. Unsaved edits are kept in the browser as a draft.
- `teststation node` uses a role's `"limits"` (relative to the folder of
  `cluster.json`) when `--limits` is not given, so the station limits chosen
  for the executor in the designer take effect the next time it starts.

```json
{"executor": {"host": "127.0.0.1", "port": 8711, "limits": "stations/station_1.json"}}
```

Custom nodes (sensors, logic, HTTP or shell implementations) and the wiring
are stored in `designer.json` only: runs still pass executor -> monitor ->
triage -> reasoner_reporter in that order.

## Station health check (SCRUM-19)

Before a run starts, the station checks itself, so a setup problem is
reported as one and not blamed on the device under test. Code:
`cluster/health.py` (the check), `cluster/roles.py` (`self_test`, each
node's part); tests: `tests/test_health.py`.

| Check | Target | Fails when |
| --- | --- | --- |
| `node_up` | every role | the node is missing from `cluster.json`, unreachable, or not ready on `/health` |
| `station_sensors` | executor | the temperature sensor does not answer, or the station is above its ceiling |
| `station_limits` | executor | never; a **warning** when there is no limits file (pin commands will be refused) |
| `reference_sensor` | monitor | the probe returns no readings of the station's own 3.3 V reference |
| `reference_sane` | monitor | the readings are 0 V, outside anything the reference could produce, or outside 3.3 ± 0.15 V |

The monitor measures the station's **own reference source**, not the DUT,
so a bad reading there is the station's fault. Each node answers its part
on `GET /selftest`; a check whose node is down is `not_checked`. The
station is healthy when no check `failed`.

```bash
teststation health                    # exit code 0 healthy, 1 unhealthy
teststation health --simulated-fault reference_drift
```

**Blocking.** `POST /api/cluster/submit` runs the check first. If the
station is unhealthy it answers 409 with the explanation, the failed
checks and the tag `station/setup`. Nothing is executed: if the executor
is up the run is still sent, and the executor stores it in state
`blocked` with the health result, so a blocked run has a record too. The
executor refuses any run whose `payload.health` is present and not
healthy.

A run sent straight to the executor's `/messages` with no health result
does not skip the check: `teststation node --role executor` runs the
check itself, attaches the result as `payload.health`, and blocks the run
if the station is unhealthy. `--no-preflight` turns this off; only
`cluster-demo` uses it, since it queues runs while nodes are down on
purpose to test delivery.

**Tags.** Every failure is tagged `station/setup` or `DUT`:

- the triage result has `tag`: `station_setup` → `station/setup`,
  `dut_defect` and `intermittent` → `DUT`, `pass` and `unknown` untagged.
  A failed health result in the payload counts as strong `station_setup`
  evidence whatever the readings were. The report summary states the tag.
- a run file's verdict has `tag` and `tag_reason` when it failed:
  `station/setup` if its health check failed, `DUT` if it passed,
  untagged if none was recorded. A run from an unhealthy station always
  fails, since its readings cannot be trusted.

**Attached to every run record.** `payload.health` travels with the run
through all four nodes, and run files keep it under `health` (written
back by `teststation evaluate`). The web app shows it on the Cluster page
(a live Station health card, and with each processed message) and on the
Runs page. Failure reports (`teststation report`) state the
tag in their summary and list every health check.

### Simulated station faults

Simulation only, like `simulated_fault`: the web form's "Simulated station
fault" picker, `GET /api/health?simulated_fault=…` and `teststation health
--simulated-fault` pass it to the nodes' self-tests.

| Fault | Fails |
| --- | --- |
| `sensor_silent` | `reference_sensor` (no readings) |
| `reference_drift` | `reference_sane` (2.7 V) |
| `bad_probe` | `reference_sane` (12 V) |
| `overheated` | `station_sensors` (75 °C) |

Placeholder values: the 3.3 ± 0.15 V reference is a constant
(`REFERENCE_SOURCE` in `roles.py`) until the real rail is characterised.
