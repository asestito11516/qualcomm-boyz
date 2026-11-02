# UNO Q node roles and inter-node contract (SCRUM-16/17, SCRUM-21)

Code: `src/teststation/cluster/`. Python 3.10+; the node itself uses only the
standard library plus `teststation.safety`. Run on each UNO Q's Linux side.
This implementation establishes the message pipeline using simulated I/O.
It does not drive physical hardware. The reporter optionally calls GCP Gemini
when configured; see [UNO Q validation](uno-q-validation.md#gcp-gemini-configuration).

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
threshold classifier; Reasoner/Reporter uses a template. Small model integration remains future work. GCP Gemini reporting is optional
and configured through environment variables. No model can enable physical outputs here.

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
`config/cluster.json`. For four boards, change `config/cluster.json` hosts to their reachable addresses and use `bind: "0.0.0.0"`
on the corresponding entries. Copy the same config to all boards and start
only the assigned role on each. Use a trusted isolated network: this prototype
HTTP transport has no authentication or TLS. Physical four-board validation
is still required; local processes prove the software message/recovery path.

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
cannot authorize automatic replay. No HTTP approval endpoint exists. Protect
the database, policy files, and local operator shell from agent access: the
existing unauthenticated HTTP transport is not a human identity mechanism.
Audit entries describe permission and execution attempts, not exactly-once
physical effects. Hardware and deletion adapters are intentionally uninstalled;
even approved requests fail until trusted adapters are implemented with hardware
limits, reconciliation, and safe-stop behavior. Never register agent-provided
callbacks or expose the operator command as an agent tool.

Tests include forged LLM approval/tier claims, blocked adapter invocation,
unknown actions, reversible bounds/auditing, and approval replay after restart.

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
| `no_signal` | 0 V | `unknown` (station or DUT, tied) |
| `noisy` | scattered 1.9–4.4 V | `unknown` (below threshold) |

```json
{"action": "simulate_dut", "arguments": {}, "simulated_fault": "intermittent", "trace": []}
```

The web app's Cluster page has a "Simulated fault" picker, and its Triage
tab shows each result's category, confidence, scores and reasons.


## Approval queue and reject-and-route (SCRUM-26)

Tier 3 requests become durable queue items before any adapter executes. Each
item contains the proposed action, parameters, rationale, evidence links, risk
tier, status and decision timestamps. Send `rationale` and `evidence_links`
in the executor payload; older callers receive a policy rationale and an empty
link list. The policy determines the risk tier, never the request.

Local operator commands (use the executor database):

```bash
teststation approval-queue data/nodes/executor.sqlite3 list
teststation approval-queue data/nodes/executor.sqlite3 edit MESSAGE_ID --parameters '{"duration": 5}'
teststation approval-queue data/nodes/executor.sqlite3 approve MESSAGE_ID
teststation approval-queue data/nodes/executor.sqlite3 reject MESSAGE_ID --reason "Check the probe first"
```

`list` includes pending and decided items so rejections remain visible.
`edit` replaces the parameters but leaves the item awaiting a separate approval;
the original received envelope stays immutable for duplicate detection. Approve
freezes those parameters and authorizes one dispatch, still subject to station
safety limits and installed adapters. `teststation approve` remains an interactive
alias. Neither editing nor listing executes an action. Decisions and edits are
recorded in the action audit. Only pending items can be decided or edited.

Reject requires nonblank text and atomically marks the item rejected and writes
an `approval_rejection` message to the durable outbox. The executor sends this
directly to `reasoner_reporter` with the original message/run IDs, action, edited
parameters, rationale, evidence, risk tier and rejection reason. Delivery retries
until acknowledged; duplicate delivery is idempotent. The Reasoner retains that
feedback and produces a report marked `requires_replanning`, without executing
or automatically resubmitting the rejected proposal. Its current implementation
is a template reporter, so generating a revised plan remains future work.

These commands require trusted local shell/database access. There are no HTTP
write endpoints for queue decisions, since the node HTTP service has no operator
authentication. Existing awaiting items are loaded into the queue on restart.
