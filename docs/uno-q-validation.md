# UNO Q runtime validation (SCRUM-51 / T.1)

## Result and scope

On November 2, 2026 (America/Chicago), the USB-connected UNO Q successfully
ran all four node processes on its Linux MPU: Executor, Monitor, Triage and
Reasoner/Reporter. This is one physical board hosting four processes, not a
four-board deployment. No DUT/sensor wiring is connected. Measurements remain
simulated and no MCU firmware or physical pins are modified by these tests.

Environment: Debian 13.1, Linux 6.16.7, aarch64, Python 3.13.5, Arduino App CLI
0.6.6. ADB access works. The board has neither pip nor the application's Python
dependencies installed. The board clock reads September 9, 2025; evidence
records host and board timestamps separately. Wi-Fi (`wlan0`) is down and
there is no external network interface with an IP address during the initial offline smoke test.

Evidence from the tested source commit `e6c279d`:
[JSON report](validation/uno-q-smoke-20261102.json) and
[board stdout log](validation/uno-q-smoke-20261102.log). All 13 board checks
passed; the host suite passed 242 tests and 9 subtests. The board also verified
that `gcp-check` returns `disabled_missing_key` without making a cloud call.

## Problem found and fixed

Unmodified main (`d5c2981`) fails before starting a node with
`ModuleNotFoundError: No module named 'yaml'`. Importing the package eagerly
loads preset/run helpers, and the top-level CLI also imports them even for
cluster commands. Those imports are now lazy. The existing public exports
remain available and preset/web commands still use their normal dependencies.
Nodes, the cluster demo and the GCP REST client can run with standard Python
without installing packages or modifying the board's system Python.

## Repeat the board test from Windows

Install ADB on the host and connect UNO Q with a USB data cable. In the repo:

```powershell
python scripts/uno_q_smoke.py --output data/uno-q-smoke.json
# Multiple devices: add --serial YOUR_DEVICE_SERIAL
```

The script requires exactly one authorized device unless a serial is selected.
It packages only Python/JSON runtime files and configuration, copies them into
a fresh `/home/arduino/cs620-tests/scrum-51-*` directory, then runs:

```sh
PYTHONPATH=src python3 -S -m teststation cluster-demo --report report.json
```

The test uses ephemeral loopback ports and temporary SQLite databases. It
terminates only its own child processes. It leaves the source, smoke.log and
report.json in the test directory; no service is installed. The host receives
JSON evidence and a `.log` sibling. The archive hash identifies tested source;
the host record also includes the commit and dirty state. Secrets and `.env`
files are excluded from deployment. Existing Arduino Apps are untouched.

The evidence verifies:

- The complete four-role trace and a human-review report.
- Abrupt restart of every role, queued delivery and retained previous results.
- Duplicate message delivery without duplicate downstream processing.
- Five injected faults: DUT defect, intermittent, unknown (no signal/noise),
  and station setup (bad probe), with expected classifications checked.
- `start_hardware` waits for approval; unknown actions and unconfigured pin
  reads fail closed. None of these blocked requests reaches downstream nodes.

## GCP Gemini configuration

The optional reporter uses the GCP Vertex AI **express-mode** REST endpoint
with an `x-goog-api-key` header. Use a key authorized for this service; an
AI Studio Gemini API key targets a different API and is not interchangeable.
See Google's [express-mode REST documentation](https://docs.cloud.google.com/gemini-enterprise-agent-platform/reference/express-mode/api-reference)
and [API key setup](https://docs.cloud.google.com/gemini-enterprise-agent-platform/models/start/api-keys).

Copy `.env.gcp.example` to `.env.gcp` on the board and set `GCP_API_KEY` and
`GCP_MODEL` (an available Gemini model ID from your GCP console). Files are not
automatically loaded: export them in the shell that starts the Reasoner:

```sh
set -a
. ./.env.gcp
set +a
PYTHONPATH=src python3 -m teststation gcp-check
PYTHONPATH=src python3 -m teststation node --role reasoner_reporter
```

`gcp-check` makes one request with synthetic evidence and returns 0 only for a
completed cloud response. With no key it makes no request and returns 1.
A model ID is required when a key is present; no potentially retired model
is silently selected. No extra SDK is required. Standard project/region OAuth
and service-account credentials are not implemented by this express-mode client.

The reporter submits only execution/reference/triage evidence. It has no tools
and only replaces the report summary; policy checks and human approval remain
in the trusted executor. A missing key keeps the original template. Invalid
configuration, HTTP failures, timeouts, blocked/incomplete or malformed output
keep that template with an explicit `llm_status`. Keys and raw API error bodies
are never persisted in reports. HTTP requests time out after 60 seconds, with
one retry for a timeout/network failure or HTTP 429/500/502/503/504. The attempt
count is recorded. A timed-out request may still be billed.
Node processing can retry after a crash, so a cloud
request could be billed again if the process dies before persisting its result.

The initial smoke test had no cloud key or Internet connection. Subsequent
live validation on November 2, 2026 used working Wi-Fi and `gemini-3.8-flash`.
The original 1,024-token configuration reproduced `finishReason=MAX_TOKENS`
(726 thought tokens and 294 candidate tokens). The former combined status
`blocked_or_incomplete` obscured this cause. The client now uses an 8,192-token
output ceiling, LOW thinking for Gemini 3, and a 1,024-token thinking budget
for Gemini 2.5. Model selection remains explicit via `GCP_MODEL`.

Reports now retain safe finish-reason, latency, token-usage and response-ID
metadata. Token exhaustion, safety blocking, empty/incomplete responses and
timeouts are distinct statuses. Thoughts and raw API errors are not persisted.
The prompt explicitly distinguishes observed median voltage from a target,
and classifier latency from DUT execution latency; generated suggestions
still require human review.

[Live board evidence](validation/uno-q-live-gcp-20261102.json) records real
provider reports for pass, DUT defect and uncertain/noisy cases through all
four node processes. It also verifies Reasoner restart with queued delivery,
three completed audited report dispatches despite duplicate submissions, and
a hardware request staying awaiting approval with no downstream execution.
A credential-free board smoke test separately covers all four restarts,
five simulated faults and three safety/policy guards.

Repeat the live test on the board in a shell with `GCP_API_KEY` and `GCP_MODEL`
exported (three report dispatches, at most six cloud attempts, using synthetic evidence):

```sh
PYTHONPATH=src python3 -S -m teststation gcp-cluster-check --report data/live-gcp.json
```

The command exits nonzero if any expected report uses a fallback. An optional
`--key-file` reads a local credential file into process environment; it is not
copied into evidence or source packages. `--model` can override `GCP_MODEL`.
Test child processes/databases are isolated and cleaned up after completion.

Physical Bridge RPC, sensor/pin verification, real independent reference
measurements and distributing roles across four boards remain unverified.


## Completed live follow-up

Final runtime commit: `80d5532`. The host compared SHA-256 hashes for every
Python/JSON runtime file against the files actually used on the UNO Q.
The final live run completed all three reports with `STOP`, one attempt each,
and API latencies of 6.034 s (pass), 6.669 s (DUT defect) and 25.612 s
(uncertain/noisy). The same final files passed the
[13-check offline board regression](validation/uno-q-smoke-after-llm-fix-20261102.json).
Host regression: 249 tests and 9 subtests passed.

An earlier follow-up run encountered one real request timeout and correctly
fell back; this motivated the bounded transient retry. The final passing run
did not need a retry. Timeout/retry exhaustion and safety/empty/token-limit
responses are covered in automated tests; provider outages cannot be ruled
out by a passing run.

The temporary credential file was removed after validation. No API key is
included in the source package or evidence. Only the Reasoner/Reporter uses
the live LLM; Executor I/O and Monitor measurements are simulated, and Triage
remains deterministic. No continuously running service is installed by the
test; all test child processes are stopped on completion.


## SCRUM-26 merged approval queue validation

`feature/scrum-26` is merged into `feature/scrum-51`. Both local operator
approval commands and GCP commands are preserved. Normal triage results retain
the GCP report-generation dispatch. Rejection feedback takes the explicit
replanning path and preserves the exact reason without requiring a cloud call;
a cloud outage cannot hide a rejection. Both paths retain one audited report
dispatch. Merge-boundary tests explicitly verify these behaviors.

The combined code passed 257 host tests and 9 subtests, plus these real UNO Q
checks on November 2, 2026:

- [13-check four-role regression](validation/uno-q-smoke-approval-merged-20261102.json).
- [8-check approval integration](validation/uno-q-approval-merged-20261102.json):
  metadata, nonblank rejection reason, edited parameters surviving restart,
  offline Reasoner outbox retry, full feedback/reason delivery, deduplicated
  rejection and terminal decision enforcement, single-use operator approval,
  and no HTTP approval endpoint.

Repeat the approval check on the board:

```sh
PYTHONPATH=src python3 -S -m teststation approval-cluster-check --report data/approval-merged.json
```

The approval check launches isolated executor and Reasoner processes and makes
operator decisions through the local CLI against SQLite. Approval authorizes
one adapter dispatch; `start_hardware` deliberately ends with `no adapter
installed` because there is no physical adapter. This verifies the permission
boundary, not a successful hardware action. All temporary child processes are
stopped at the end. No live GCP request was made during this merge validation;
the prior live evidence remains above, and automated tests verify that the
merged normal report path still calls the GCP reporter.
