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
there is no external network interface with an IP address during this test.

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
are never persisted in reports. HTTP requests time out after 15 seconds, with
no automatic cloud retry. Node processing can retry after a crash, so a cloud
request could be billed again if the process dies before persisting its result.

No live cloud request was made in this validation: no key is configured, and
the board has no Internet connection. Request shape, failure behavior and
credential handling are covered with mocked responses in automated tests.
Provide network access and valid GCP environment variables to perform the
live `gcp-check`; then run the Reasoner with those same variables.

Physical Bridge RPC, sensor/pin verification, real independent reference
measurements and distributing roles across four boards remain unverified.
