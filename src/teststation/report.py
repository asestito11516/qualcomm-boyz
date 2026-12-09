"""Write a developer-ready failure report for one run, as Markdown.

The report holds everything a developer needs to reproduce a failure
without asking for a re-run:

    status                  draft, or who reviewed it and when
    summary                 result, preset, station, firmware/build, times
    measurements vs limits  every step that takes a reading
    domain metrics          every metric the preset declares
    steps to reproduce      firmware, wiring, then each step in words
    preset parameters       connections and limits
    station health          as recorded in the run file
    log excerpts            as recorded in the run file

The report is built from the run file and its preset every time, so it is
never out of date. The verdict in it is judged afresh, so it always agrees
with the preset parameters printed beside it. "teststation review" marks
it reviewed (runs.mark_reviewed); until then it says DRAFT.
"""

from .runs import judge_run
from .schema import Delay, GpioRead, GpioWrite, I2CRead, I2CScan
from .verdict import _expected, _number, _with_unit

# Said in place of a value the run file does not have.
_NOT_RECORDED = "not recorded"


#####################################################
# Makes a value safe to put in a Markdown table cell.
#
# In:  value - anything; None counts as empty
# Out: the value as text, with "|" escaped and line breaks removed
#
#####################################################
def _cell(value):
    text = "" if value is None else str(value)
    # A bare "|" would start a new column, and a line break would end the
    # row, so either one in a value would break the table.
    return text.replace("|", "\\|").replace("\n", " ")


#####################################################
# Builds a Markdown table.
#
# In:  headers - the column titles
#      rows    - one list of values per row, as many as headers
# Out: the table as a list of lines
#
#####################################################
def _table(headers, rows):
    # Markdown needs a row of "---" under the headers, one per column, to
    # know the lines above and below are a table.
    lines = ["| " + " | ".join(headers) + " |", "|" + " --- |" * len(headers)]
    lines += ["| " + " | ".join(_cell(v) for v in row) + " |" for row in rows]
    return lines


#####################################################
# Describes one step in words, with the pin or address it touches, for
# the steps to reproduce.
#
# In:  step   - one step of the preset
#      preset - the Preset it belongs to
# Out: e.g. "Drive `drive` (D2) high", "Wait 10 ms", "Read `sense`
#      (D3), stored as `sense_when_high`; expect high"
#
#####################################################
def _describe(step, preset):
    # Steps name their pins and devices; these turn a name into the board
    # pin or bus address, which is what someone at the bench needs. The
    # preset has already been checked, so every name is in them.
    pins = preset.connections.pins
    devices = preset.connections.i2c

    # The two actions that take no reading are complete in one phrase.
    if isinstance(step, GpioWrite):
        return f"Drive `{step.pin}` ({pins[step.pin]}) {step.value}"
    if isinstance(step, Delay):
        return f"Wait {step.ms} ms"

    # The other three take a reading. Each starts with what it reads, and
    # all three end the same way: where the reading is stored and what a
    # pass looks like.
    if isinstance(step, GpioRead):
        text = f"Read `{step.pin}` ({pins[step.pin]})"
    else:
        # i2c_scan and i2c_read both talk to a device on the bus.
        device = devices[step.device]
        where = f"`{step.device}` (0x{device.address:02X} at {device.speed_hz} Hz)"
        if isinstance(step, I2CScan):
            text = f"Check whether {where} answers"
        else:
            text = f"Read {step.length} byte(s) from register 0x{step.reg:02X} of {where}"
            # Said only when it changes the value, since the limits apply to
            # the scaled value, not the raw one.
            if step.scale != 1:
                text += f", times {_number(step.scale)}"
    text += f", stored as `{step.measure}`"
    # None when the step only records its reading.
    expected = _expected(step)
    return text + (f"; expect {expected}" if expected else "")


#####################################################
# Says where a failure is put: on the station or the DUT, and why.
#
# In:  verdict - from judge_run, for a failed run
# Out: e.g. "station/setup: the station failed its health check ..."
#
#####################################################
def _tag_cell(verdict):
    return f"{verdict.get('tag', 'untagged')}: {verdict.get('tag_reason', '')}".rstrip(": ")


#####################################################
# The pre-run station health check, one table row per check.
#
# In:  health - run.health: the result of cluster/health.py, free-form
#               station readings, or {}
# Out: a list of Markdown lines
#
#####################################################
def _health_section(health):
    if not health:
        return ["No station health was recorded with this run."]
    if "healthy" not in health:
        # Free-form station readings, e.g. {"board_temp_c": 41.2}.
        return _table(["Check", "Value"], [[k, v] for k, v in health.items()])
    checks = health.get("checks") or []
    lines = [f"**{'Healthy' if health.get('healthy') else 'UNHEALTHY'}**, checked at "
             f"{health.get('checked_at', _NOT_RECORDED)}.", ""]
    if checks:
        lines += _table(["Check", "Node", "Status", "Detail"],
                        [[c.get("check"), c.get("target"), c.get("status"), c.get("detail")] for c in checks])
    return lines


#####################################################
# Builds the failure report for one run.
#
# In:  name   - what to call the run, usually its file name, e.g.
#               "runs/gpio_loopback_002.yaml"
#      run    - a Run from load_run
#      preset - the Preset from load_run
# Out: the report as Markdown text
#
#####################################################
def build_report(name, run, preset):
    # Judged now rather than taken from run.verdict, which may be missing
    # or stale (see the module docstring).
    verdict = judge_run(run, preset)
    failed = verdict["result"] == "failed"
    # The report is built as a list of lines and joined at the end. Each
    # section adds a blank line, its heading and another blank line
    # first, since Markdown needs the blank lines to see a new block.
    lines = [f"# {'Failure' if failed else 'Run'} report: {preset.name}", ""]

    # A review is stored only by "teststation review", so a run without
    # one has not been checked by a person yet.
    if run.review is None:
        lines.append(
            f"**Status: DRAFT.** Not reviewed yet. Mark it reviewed with "
            f"`teststation review {name} --by NAME`."
        )
    else:
        lines.append(f"**Status: reviewed** by {run.review.by} at {run.review.at.isoformat()}.")

    lines += ["", "## Summary", ""]
    lines += _table(["Field", "Value"], [
        ["Result", verdict["result"].upper()],
        ["Run file", f"`{name}`"],
        ["Preset", f"{preset.name} (`{preset.id}`)"],
        ["Station", run.station or _NOT_RECORDED],
        ["Firmware/build", run.firmware or _NOT_RECORDED],
        ["Started", run.started_at.isoformat() if run.started_at else _NOT_RECORDED],
        ["Evaluated", verdict["evaluated_at"]],
    ] + ([["Failure tag", _tag_cell(verdict)]] if failed else []))

    # One row per step that takes a reading. The verdict leaves out the
    # keys that do not apply (verdict.evaluate), so "measure" is only there
    # for those steps, and .get() fills the gaps:
    #   no "expected" - the step sets no pass rule; it only records
    #   no "actual"   - the step is missing its reading
    lines += ["", "## Measurements vs limits", ""]
    lines += _table(
        ["Step", "Measure", "Expected", "Actual", "Status", "Time", "Note"],
        [
            [s["step"], s["measure"], s.get("expected", "a reading"), s.get("actual", "no reading"),
             s["status"], s.get("time"), s.get("note")]
            for s in verdict["steps"] if "measure" in s
        ],
    )

    # Walks the preset's metrics, not the run's, so a metric the station
    # forgot to record still shows, as "not recorded". load_run has
    # already rejected a run metric the preset does not declare.
    lines += ["", "## Domain metrics", ""]
    if preset.metrics:
        rows = []
        for metric_name, metric in preset.metrics.items():
            if metric_name in run.metrics:
                value = _with_unit(str(run.metrics[metric_name]), metric.unit)
            else:
                value = _NOT_RECORDED
            rows.append([metric_name, value, metric.description])
        lines += _table(["Metric", "Value", "Description"], rows)
    else:
        lines.append("The preset declares no domain metrics.")

    # A numbered list. The firmware and wiring steps are only there when
    # the run and preset have them, so the number is counted as we go
    # rather than written into each line.
    lines += ["", "## Steps to reproduce", ""]
    number = 1
    if run.firmware:
        lines.append(f"{number}. Load firmware/build `{run.firmware}` on the device under test.")
        number += 1
    wiring = [f"`{n}` to {pin}" for n, pin in preset.connections.pins.items()]
    wiring += [f"`{n}` at I2C address 0x{d.address:02X}" for n, d in preset.connections.i2c.items()]
    if wiring:
        lines.append(f"{number}. Wire the device under test: {', '.join(wiring)}.")
        number += 1
    station = f" on station {run.station}" if run.station else ""
    lines.append(f"{number}. Run preset `{preset.id}`{station}. Its steps, in order:")
    # Indented four spaces so Markdown shows them as a list inside the
    # last item, numbered from 1.
    for i, step in enumerate(preset.steps, 1):
        lines.append(f"    {i}. `{step.id}`: {_describe(step, preset)}")

    # Each list is joined into one cell; ", ".join gives "" for an empty
    # list, and "or" then puts "none" in its place.
    limits = preset.limits
    lines += ["", "## Preset parameters", ""]
    lines += _table(["Parameter", "Value"], [
        ["Pins", ", ".join(f"{n} = {p}" for n, p in preset.connections.pins.items()) or "none"],
        ["I2C devices", ", ".join(
            f"{n} = 0x{d.address:02X} at {d.speed_hz} Hz" for n, d in preset.connections.i2c.items()
        ) or "none"],
        ["Allowed pins", ", ".join(limits.allowed_pins) or "none"],
        ["Allowed I2C addresses", ", ".join(f"0x{a:02X}" for a in limits.allowed_i2c_addresses) or "none"],
        ["Voltage", f"{_number(limits.voltage.min)} to {_number(limits.voltage.max)} V"],
        ["Max re-runs", limits.max_reruns],
    ])

    lines += ["", "## Station health", ""]
    lines += _health_section(run.health)

    lines += ["", "## Log excerpts", ""]
    if run.logs:
        # A fenced block shows the lines exactly as logged, without
        # Markdown reading "*" or "_" in them as formatting.
        lines += ["```text", *run.logs, "```"]
    else:
        lines.append("No log lines were recorded with this run.")

    return "\n".join(lines) + "\n"
