"""Everything the run detail page shows for one run file (story 7.2).

One view per run with four parts side by side:

    timeline   the run's state transitions, named as in run_state/states.json
    chart      each measurement against the limits its step sets
    logs       the raw log lines recorded with the run
    triage     what went wrong and why, citing the steps and log lines
               the conclusion rests on

It is all worked out from the run file and its preset, so nothing new is
stored. The triage is rule-based, like the classifier (cluster/classifier.py):
every sentence can be traced to the step or log line it cites, so an
engineer can check the conclusion against the evidence in one click.

server.py loads the run; this file only puts the parts together, so it
can be tested without a server.
"""

from datetime import datetime

from .runs import judge_run

# Step statuses that mean the step came out wrong.
_FAILING = ("failed", "missing")


#####################################################
# Builds the timeline: the states the run went through, oldest first.
#
# A run file only records some times, so only the transitions it can
# prove are listed: the health check (setup), the start (run), the
# verdict (evaluate, then triage if it failed) and the review (report).
#
# In:  run     - a Run from load_run
#      verdict - the verdict from judge_run
# Out: a list of {"state", "label", "time", "detail"}, oldest first
#
#####################################################
def _timeline(run, verdict):
    events = []
    # The station health check is taken just before the run: setup.
    if "checked_at" in run.health:
        healthy = run.health.get("healthy")
        events.append(("setup", "Station health checked", run.health["checked_at"],
                       "healthy" if healthy else "unhealthy"))
    if run.started_at:
        events.append(("run", "Run started", run.started_at.isoformat(), run.station))
    for reading in sorted(run.readings, key=lambda r: r.time):
        events.append(("run", f"Reading taken: {reading.step}", reading.time.isoformat(), str(reading.value)))
    events.append(("evaluate", "Verdict decided", verdict["evaluated_at"], verdict["result"]))
    if verdict["result"] == "failed":
        events.append(("triage", "Failure triaged", verdict["evaluated_at"], verdict.get("tag", "untagged")))
    if run.review:
        events.append(("report", "Failure report reviewed", run.review.at.isoformat(), f"by {run.review.by}"))

    # ISO 8601 times with the same offset sort as text, but the health
    # check uses "Z" and the rest use "+00:00", so compare parsed times.
    events.sort(key=lambda e: datetime.fromisoformat(e[2].replace("Z", "+00:00")))
    return [{"state": s, "label": label, "time": t, "detail": d} for s, label, t, d in events]


#####################################################
# Builds the chart data: one entry per step that takes a reading.
#
# In:  verdict - the verdict from judge_run
#      preset  - the Preset the run was made from
# Out: a list of {"step", "measure", "status", "expected", "actual",
#      "value", "min", "max", "unit"}; min, max and unit are None when
#      the step sets no such limit, and value is None when no reading
#      was taken
#
#####################################################
def _chart(verdict, preset):
    steps = {step.id: step for step in preset.steps}
    chart = []
    for s in verdict["steps"]:
        if "measure" not in s:
            continue
        step = steps[s["step"]]
        chart.append({
            "step": s["step"],
            "measure": s["measure"],
            "status": s["status"],
            "expected": s.get("expected"),
            "actual": s.get("actual"),
            "value": s.get("value"),
            # Only i2c_read has numeric limits; the other steps compare
            # against an exact value, so these stay None.
            "min": getattr(step, "min", None),
            "max": getattr(step, "max", None),
            "unit": getattr(step, "unit", None),
        })
    return chart


#####################################################
# Builds the triage: a conclusion and the evidence behind it.
#
# Each finding is one wrong step, with citations that point at the step
# itself and at every log line that mentions the step or what it measures.
#
# In:  verdict - the verdict from judge_run
#      logs    - the run's log lines
# Out: {"result", "tag", "summary", "findings"}; each finding is
#      {"step", "text", "citations"} and each citation is
#      {"kind": "step", "id": step id} or {"kind": "log", "line": n}
#      with n counting from 1
#
#####################################################
def _triage(verdict, logs):
    findings = []
    for s in verdict["steps"]:
        if s["status"] not in _FAILING:
            continue
        got = "no reading" if s["status"] == "missing" else s.get("actual")
        text = f"{s['step']} was {s['status']}: expected {s.get('expected', 'a reading')}, got {got}."
        if s.get("note"):
            text += f" {s['note'].capitalize()}."
        citations = [{"kind": "step", "id": s["step"]}]
        # A log line is evidence if it names the step or its measurement.
        names = (s["step"], s.get("measure"))
        for number, line in enumerate(logs, 1):
            if any(name and name in line for name in names):
                citations.append({"kind": "log", "line": number})
        findings.append({"step": s["step"], "text": text, "citations": citations})

    if verdict["result"] == "passed":
        summary = "Every step came out as expected."
    else:
        summary = verdict.get("tag_reason", "")
        summary = summary[:1].upper() + summary[1:] + "." if summary else "The run failed."
    return {"result": verdict["result"], "tag": verdict.get("tag"), "summary": summary, "findings": findings}


#####################################################
# Puts the run detail together.
#
# In:  name   - the run file's name, e.g. "gpio_loopback_002.yaml"
#      run    - a Run from load_run
#      preset - the Preset from load_run
# Out: a dict {"file", "preset", "preset_name", "station", "result",
#      "timeline", "chart", "logs", "triage"}
#
#####################################################
def build_detail(name, run, preset):
    # Judged now, as the report does, so the page always agrees with the
    # preset's current limits.
    verdict = judge_run(run, preset)
    return {
        "file": name,
        "preset": preset.id,
        "preset_name": preset.name,
        "station": run.station,
        "result": verdict["result"],
        "timeline": _timeline(run, verdict),
        "chart": _chart(verdict, preset),
        "logs": run.logs,
        "triage": _triage(verdict, run.logs),
    }
