# Distributed networking and the one-minute demo

## One command from the laptop for real boards

Run from the repository root on your laptop:

```powershell
python start.py
```

On the first run, enter all board SSH addresses in the prompt, separated by
spaces. Or supply them in the same command:

```powershell
python start.py --boards arduino@board1.local arduino@board2.local arduino@board3.local arduino@board4.local
```

SSH authentication and any initial sudo password prompts happen in this same
laptop terminal. No board terminal needs to be opened or left running. The
laptop needs Python 3.10+, Node.js 20+/npm and the OpenSSH client. The boards
need Debian/systemd, Python 3.10+ and an enabled SSH server/account. The launcher
can install missing Python venv support via sudo from the laptop. Initial
Python/web dependency installation needs internet access.

The launcher:

1. Saves the board inventory and a dedicated SSH key under data/boards/.
   Passwords are not saved; the public key is appended to each account's
   authorized keys, preserving existing entries. OpenSSH accepts first-use
   host keys and rejects changed known keys.
2. Detects each board's address over SSH, assigns stable node IDs, and writes
   the shared membership automatically. It rejects two addresses pointing at
   the same physical board.
3. Transfers only backend Python/configuration source, creates the board Python
   environment and installs missing dependencies. Existing code checkouts,
   databases and unrelated services are not overwritten.
4. Installs a named user service on every board, enables startup at boot and
   restart on process failure, and verifies connections between the boards.
5. Builds/opens the connected laptop web app. No coordinator address entry or
   per-board shell commands are required.

Run python start.py again after setup to reuse the inventory and start any
stopped services. Unchanged code/config does not restart healthy services.
A teammate can enroll the same boards from their laptop: existing deployment
and node identities are recovered, preserving shared run history. Keep SSH
hostnames stable when DHCP changes; the launcher refreshes peer IP addresses
while preserving voter identities and journal state. If an already-enrolled
board is offline, an available majority can still start the web app. New
initial enrollment requires access to each board being enrolled.

Board services keep running when you close the laptop terminal. The service
uses a managed directory under ~/.local/share/teststation/DEPLOYMENT/ and a
user unit named 	eststation-DEPLOYMENT.service. Login lingering enables user
services at boot and after logout; see the official
[loginctl documentation](https://www.freedesktop.org/software/systemd/man/latest/loginctl.html).
No SSH session must remain open. The launcher only manages its own deployment.

```powershell
python start.py --status       # check services from the laptop
python start.py --stop         # stop the enrolled services
python start.py --no-browser
python start.py --port 8018
python start.py --check        # verify health, pipeline, batch; then close laptop web app
```

--stop does not delete data or disable future boot startup. The generated
inventory and mesh configuration are in data/boards/boards.json and
data/boards/mesh.json; you do not edit either to assign addresses/roles.
Changing the number of voters is a separate migration, not an automatic reset.
Board execution defaults to fail-closed pin limits; simulated DUT actions work
without configuring physical I/O. This launcher does not wire a DUT or install
an actual hardware adapter.

## Record on the actual boards

The web app's **Cluster > Station communication** tab also provides live
distributed-system controls. It is the only Station Communication entry; the
old standalone sidebar URL redirects to Cluster.

- Peer cards show the current coordinator, online/offline state and assigned
  roles. Majority availability, election term and completed work update live.
- Use a role's selector and **Assign** to commit a new owner without restarting
  the cluster. Offline or incapable targets are disabled.
- **Test coordinator failover** (or **Test worker failover** for another selected
  peer) arms automatic recovery, stops that peer, waits for a working majority,
  and submits a new simulated pipeline and batch while it is offline. The page
  shows the election, role movement, completed work and restored peer. The
  server refuses tests that would lose the majority or interrupt pending
  non-replayable/approval-gated work. Only one test can run at a time.
- Recovery is armed on the board before it is stopped and survives closing
  the laptop web app. Normal completion restores the peer early; the independent
  recovery timer is a fallback. Live events are observations from this web
  session, not fabricated historical events.

The pipeline display verifies committed stage results and identifies the actual
worker for each stage. It does not wait for the legacy outbox receipts, which
the replicated runtime does not generate.

Status polling uses a compact quorum-confirmed summary instead of repeatedly
downloading history. Large peer responses negotiate gzip compression (with the
same decoded size limit), and peer listeners accept bursts of connections from
consensus, workers, and UI readers. Failover observations retry dropped reads
within a bounded deadline. The failover demo allows 20 seconds for an election
and 30 seconds for work, then restores the peer immediately. An independent
60-second board timer restores it even if the laptop closes during the test.

UI health checks, result lists and audit downloads
share short-lived observations, and browser polls wait for the previous request
to finish. A missing quorum still appears as unavailable. Submission preflight,
role assignment and execution continue to require fresh checks; display caches
do not authorize actions. Peer RPCs allow one second and elections use a randomized
three-to-five-second timeout to tolerate Wi-Fi/hotspot jitter.
Journal entries are persisted individually in SQLite, so appending work does
not rewrite old results. Existing journals migrate automatically and keep a
`journal.sqlite3.before-incremental.sqlite3` backup. The updated journal format
requires the updated runtime; restore the backup when rolling back to older code.
Fresh acknowledgments from a majority complete each consensus round; one slow
peer is allowed to catch up in the background without delaying every UI request.
Normal startup can serve a confirmed majority while another peer reconnects.

After completing initial setup, run on the laptop:

```powershell
python start.py --demo
```

This changes a role, submits a pipeline and a parallel simulated batch to the
real board services, crashes the elected coordinator process over SSH, checks
recovery, then repeats with an assigned worker. All stopped peers are restored
in a finally block, including cancellation. It refuses a crash demo while
non-replayable hardware/approval work is pending. Evidence is saved to
data/boards/last-demo.json. Initial provisioning should finish before you
start recording; actual LAN/board timings have not been measured here.

## Local development without boards

Use an explicit flag for simulated peers on one computer:

```powershell
python start.py --local
python start.py --local --demo
```

The local app starts four peer processes and the web app in one terminal;
Ctrl+C or typing stop shuts down those local processes together. It retains
its databases/logs under data/local-cluster/. The local recording demo uses
free ports and independent temporary databases under data/distributed-demo/,
and verified local runs took about 40 seconds. --local --demo --pace 0 skips
caption holds; --pace 2 holds them longer. These local simulated stations do
not represent separate physical boards or movable physical circuits.

## What to say during the recording

1. "These are four peers with independent databases. The coordinator is an
   elected responsibility, and roles can move without restarting a node."
2. "I assign triage to another node, then submit a pipeline run and a parallel
   batch. Now the coordinator process is killed."
3. "The surviving majority elects a replacement. Both admitted workflows
   finish using replicated state. The failed peer rejoins from its own disk."
4. "Next an assigned worker is killed. Its simulated work moves to a survivor.
   With only two of four peers left, new work pauses instead of splitting."

The four batch stations in this local demo are **virtual simulated stations**.
Moving their simulation to another process does not demonstrate moving a wire,
DUT, sensor, or physical test fixture between boards.

## Advanced: manual deployment and legacy commands

Normal operation uses `python start.py` on the laptop; it generates and
distributes configuration and starts the services automatically. The commands
in this section are lower-level tools for development/debugging.

Use the same `config/mesh.json` on every board. Replace localhost addresses
with reachable board IPv4 addresses/hostnames. `members` maps permanent peer
IDs to one HTTP URL or a list of alternate interface URLs. Each address for a
peer must reach the same process and database. Every peer can perform every
role by default; optional `capabilities` maps **every** peer ID to its supported
roles. Every role must have a capable initial owner in `roles`. The elected
leader coordinates work in addition to its assigned processing roles.

On each board, start the **same runtime**, changing only its peer ID:

`````powershell
python -m teststation peer --node-id uno_1 --config config/mesh.json --host 0.0.0.0
python -m teststation peer --node-id uno_2 --config config/mesh.json --host 0.0.0.0
python -m teststation peer --node-id uno_3 --config config/mesh.json --host 0.0.0.0
python -m teststation peer --node-id uno_4 --config config/mesh.json --host 0.0.0.0
```

These replace `node --role ...`, `station ...` and `coordinator ...` for the
distributed workflows. Those older commands and the standalone
parallel-stations prototype (`parallel-station`, `parallel-batch`; see
[parallel-stations.md](parallel-stations.md)) remain available for compatibility; they do not
gain replication merely by running alongside peers. Do not route a distributed
demo through the old coordinator's address. Peer databases default to
`data/mesh/PEER_ID/`. Existing legacy databases are not imported or overwritten.

Keep at least a majority available: three of four peers, or two of three.
A four-peer cluster tolerates **one** failed/unreachable peer at a time.
The demo restarts the first failed peer before demonstrating a separate
worker failure. For tolerating two simultaneous failures, configure five
peers from the start. Changing voting members requires a separate planned
migration; live membership changes are not implemented. The board launcher
rejects a changed voter set instead of resetting its databases. Never delete
an active peer's journal to change identity, vote history or configuration.

Use a trusted lab network. Peer IDs and configuration fingerprints prevent
accidental cross-cluster traffic; they are not authentication. HTTP endpoints
have no TLS or user login. A client with access to the lab endpoints can submit
work and change role assignments. Local operator approvals remain local.

## Client usage for both workflows

Use `mesh_request` with the **whole** member list so losing the entry peer does
not strand the client. Followers proxy to the current leader. Requests during
an election or without a quorum receive HTTP 503; the helper tries another
peer until its timeout. Preserve the same request envelope when retrying an
uncertain submission. A validation rejection (HTTP 400) is not retried.

```python
import json
from pathlib import Path
from teststation.cluster.contract import envelope
from teststation.cluster.protocol import batch
from teststation.cluster.mesh import mesh_request

members = json.loads(Path("data/boards/mesh.json").read_text())["members"]

# Move a role for future jobs. In-flight work retains its committed owner;
# replay-safe work moves automatically if that owner becomes unreachable.
mesh_request(members, "/roles", {"role": "monitor", "node_id": "uno_3"})

# Existing v1 message envelope and the same four processing implementations.
request = envelope("pipeline-001", "executor", {"trace": []})
mesh_request(members, "/messages", request)
print(mesh_request(members, "/results?run_id=pipeline-001"))

# Existing parallel batch shape, with replicated admission and aggregation.
request = batch("batch-001", "*", [{"action": "simulate_dut"}])
mesh_request(members, "/batches", request)
print(mesh_request(members, "/runs/batch-001"))

print(mesh_request(members, "/cluster"))  # leader, term, quorum, owners, jobs
```

`/results` accepts `run_id` and `role` filters and includes the actual worker
`node_id`. `/runs/ID` returns the existing coordinator snapshot shape, and
`/audit?run_id=ID` returns committed job audit evidence. `/health` is local
process liveness, **not** a guarantee of quorum. `/cluster` and application
reads require quorum and go through the leader; a disconnected old leader
does not serve its stale results as current. The one-command launcher supplies
a role-aware transport for the existing web API and a same-origin batch gateway
at `/_mesh`. Standalone `teststation serve` continues using its legacy
configuration. The terminal crash demo does not require a frontend build.

## Recovery and execution guarantees

`consensus.py` implements a static-membership Raft journal. Terms, votes,
entries and commit index are saved in SQLite WAL mode with FULL synchronization.
Candidates need a majority vote and an up-to-date log. A new leader commits
a current-term entry before serving requests. Admission, role changes, worker
claims, completion evidence, retry metadata and downstream job creation are
majority committed. A leader must contact a fresh majority for writes and
consistent reads. Heartbeats run independently of queued client work. Rejoining
peers reconcile divergent uncommitted suffixes and apply the committed history.

Pipeline and batch request IDs deduplicate durable admissions. Conflicting
reuse is rejected. Pipeline stages and batch children have deterministic IDs;
ACK and result event identities are deterministic on every replica. Workers
also retain the existing durable Node inbox and its action policy, audit log,
station limits and local operator approval boundary. A completion and creation
of its next stage are one deterministic replicated state transition.

`simulate_dut`, `set_simulated_voltage`, and the non-executor processing stages
can be computed again after a lost response or worker failure. Their **logical
completion is committed once**; computation can occur more than once. This is
not a claim of exactly-once physical effects. Only a capable, reachable peer
is selected for a replacement role. If no capable peer survives, work waits.

Intermittent simulated DUT failures use the existing eligibility/backoff policy.
Attempt counts and retry deadlines survive leader changes. The retry budget is
the smallest encountered executor station budget, capped at 10. Every retry
checks the executing station's temperature and limits. Exhaustion or a failed
retry safety check produces an operator-review report with the reason; the
failed attempt also remains visible as an explicit error.

Other executor actions are pinned **at admission** to their original worker
(and original physical station for batches). They never migrate automatically,
even if the assigned executor role changes before processing. A lost pinned
worker produces an operator-reconciliation error. A durable local execution
claim prevents automatically replaying an interrupted pin action after restart.
Approval-gated requests remain `awaiting_approval` on that worker; use the
existing trusted local `approve data/mesh/PEER/executor.sqlite3 MESSAGE_ID`
command. No HTTP approval operation was added. Approval still does not install
a real hardware adapter.

## Limits and verification

This is a lab prototype, not a production consensus library. It has static
membership, trusted HTTP, bounded RPC sizes and no log compaction or retention
policy. Preserve peer disks; permanent loss of a majority's disks is outside
the recovery guarantee. All peers must use identical configuration, and durable
databases reject a different peer identity or configuration fingerprint. In
board-managed clusters, the immutable deployment ID and voter IDs identify
the journal while refreshed DHCP addresses change only routing. Voter set,
role/capability configuration and deployment identity remain protected. The
legacy manually configured runtime retains its full configuration fingerprint.

`````powershell
python -m pytest
python -m teststation distributed-demo --pace 0
```

The consensus tests exercise partitions, minority leaders, fresh-majority reads,
durable votes, stale candidates, conflicting uncommitted entries, and rejoin.
Mesh tests exercise pipeline/batch completion, replicated results, conflicting
IDs, role changes, simulation failover, non-replayable commands, local approvals
and retry budgets. The demo verifies actual TCP communication and abrupt
process termination, rather than simulating a failure by toggling a UI badge.
