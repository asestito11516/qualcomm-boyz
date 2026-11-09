"""Read run files, and store the verdict with each run.

A run file records one execution of a preset on a station: which preset,
where and when, and the reading each measuring step took.

    preset: gpio_loopback
    station: uno-q-01
    started_at: 2026-10-19T09:14:02Z
    readings:
      - step: read_high
        value: high
        time: 2026-10-19T09:14:02.016Z

"teststation evaluate" compares the readings with the preset (verdict.py)
and writes the result into the same file under "verdict", so the verdict
is kept with the readings it was decided from.

A run file also keeps the station health check taken just before the run
(cluster/health.py) under "health". A failed run is tagged from it:
station/setup if the station was unhealthy, DUT if it was healthy, and
left untagged if no check was recorded. Readings from an unhealthy
station are not trusted, so such a run fails whatever it read.

Checking a run file happens in this order:

    1. read the file and parse the YAML
    2. check its fields against Run below
    3. find the preset it names, which must itself be valid
    4. check that every reading belongs to a step of that preset
       which takes readings, that no step has two readings, and that
       every metric is one the preset declares

"teststation review" marks the run's failure report (report.py) as
reviewed, also by writing into the run file.
"""

import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import AwareDatetime, ValidationError, model_validator, field_validator, Field

from .cluster.health import DUT_TAG, STATION_TAG, STATUSES, problems

from .loader import PresetError, _format_loc, _UniqueKeyLoader, load_preset
from .schema import Name, _Model
from .verdict import evaluate

# Put at the top of every run file this package writes, since writing the
# file again would otherwise lose any comment someone added by hand.
_HEADER = """\
# Test run: the readings one station took while running a preset.
# The verdict section is written by "teststation evaluate". Editing it by
# hand changes nothing; run the command again instead.
"""


#####################################################
# One reading the station took.
#
# In:  step  - the id of the preset step that took it
#      value - what the hardware gave: "high"/"low" for gpio_read,
#              true/false for i2c_scan, the raw whole number for
#              i2c_read. Not checked here: a wrong kind of value is a
#              failed step, which verdict.py reports.
#      time  - when it was taken; must include a timezone, e.g. a
#              trailing Z for UTC
# Out: a checked reading
#
#####################################################
class Reading(_Model):
    step: Name
    value: Any
    time: AwareDatetime


#####################################################
# One check of the station health result.
#
# In:  check  - which check, e.g. node_up or reference_sane
#      target - the node it was about, e.g. monitor
#      status - passed, failed, warning or not_checked
#      detail - what was found, in words
# Out: a checked health check
#
#####################################################
class HealthCheck(_Model):
    check: Name
    target: str = ""
    status: Literal[STATUSES]
    detail: str = ""


#####################################################
# The station health check taken just before the run.
#
# In:  healthy    - true when no check failed
#      checked_at - when the check was taken
#      checks     - every check and its result
# Out: a checked health result; rejects one whose healthy flag does not
#      match its checks
#
#####################################################
class Health(_Model):
    healthy: bool
    checked_at: AwareDatetime
    checks: list[HealthCheck]

    @model_validator(mode="after")
    def _matches_checks(self):
        failed = any(c.status == "failed" for c in self.checks)
        if self.healthy == failed:
            raise ValueError(f"healthy is {str(self.healthy).lower()} but "
                             f"{'a check failed' if failed else 'no check failed'}")
        return self


#####################################################
# One complete run file.
#
# In:  preset     - id of the preset that was run
#      station    - which station ran it (optional)
#      firmware   - firmware/build version of the device under test
#                   (optional)
#      started_at - when the run started (optional)
#      health     - station health when it ran, name -> value, e.g.
#                   {"board_temp_c": 41.2} (optional)
#      metrics    - value of each domain metric the preset declares
#                   (optional)
#      readings   - the readings taken, in any order
#      logs       - log lines to quote in the failure report (optional)
#      verdict    - written by "teststation evaluate"; left out until
#                   the run has been evaluated
#      review     - written by "teststation review"; left out while the
#                   failure report is a draft
# Out: a checked run
#
#####################################################
class Review(_Model):
    by: str = Field(min_length=1)
    at: AwareDatetime


class Run(_Model):
    preset: Name
    station: str = ""
    firmware: str = ""
    started_at: AwareDatetime | None = None
    health: dict[str, Any] = {}
    metrics: dict[Name, Any] = {}
    readings: list[Reading]
    logs: list[str] = []
    verdict: dict | None = None
    review: Review | None = None

    @field_validator("health")
    @classmethod
    def _validate_preflight_health(cls, value):
        # Reports also store free-form measurements here. Only structured
        # preflight results can attribute a failure to the station or DUT.
        if any(key in value for key in ("healthy", "checked_at", "checks")):
            Health.model_validate(value)
        return value


#####################################################
# The error raised for a run file that cannot be evaluated.
# A run that was evaluated and failed is not an error; this is for
# files that are broken or do not match their preset.
#
# In:  path     - the run file the problems are about
#      problems - one plain-text message per problem
# Out: an exception with .path and .problems; printing it gives one
#      line per problem, each starting with the file path
#
#####################################################
class RunError(Exception):
    #####################################################
    # Builds the error and the text shown when it is printed.
    #
    # In:  path     - the run file the problems are about
    #      problems - one plain-text message per problem
    # Out: nothing; sets self.path and self.problems
    #
    #####################################################
    def __init__(self, path, problems):
        self.path = Path(path)
        self.problems = list(problems)
        super().__init__("\n".join(f"{self.path}: {p}" for p in self.problems))


#####################################################
# Reads a run file into plain Python data (stage 1).
#
# In:  path - the run file
# Out: the file as a dict; raises RunError if it cannot be read, is
#      not valid YAML, or is not a mapping
#
#####################################################
def _read(path):
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as e:
        raise RunError(path, [f"cannot read file: {e.strerror}"]) from None
    try:
        data = yaml.load(text, Loader=_UniqueKeyLoader)
    except yaml.MarkedYAMLError as e:
        # YAML counts lines and columns from 0; people count from 1.
        where = ""
        if e.problem_mark is not None:
            where = f"line {e.problem_mark.line + 1}, column {e.problem_mark.column + 1}: "
        raise RunError(path, [f"invalid YAML: {where}{e.problem}"]) from None
    except yaml.YAMLError as e:
        raise RunError(path, [f"invalid YAML: {e}"]) from None
    if not isinstance(data, dict):
        raise RunError(path, ["top level must be a mapping of run fields"])
    return data


#####################################################
# Loads one run file and the preset it was made from.
#
# In:  path        - the run file
#      presets_dir - the folder to find the preset in
# Out: a pair (run, preset); raises RunError if the file is broken, its
#      preset is missing or invalid, or a reading does not fit the
#      preset
#
#####################################################
def load_run(path, presets_dir="presets"):
    path = Path(path)
    data = _read(path)

    # Stage 2: the fields on their own.
    try:
        run = Run.model_validate(data)
    except ValidationError as e:
        problems = []
        for err in e.errors():
            loc = _format_loc(err["loc"])
            problems.append(f"{loc}: {err['msg']}" if loc else err["msg"])
        raise RunError(path, problems) from None

    # Stage 3: the preset. A run of an invalid preset cannot be judged,
    # because its pass rules cannot be trusted.
    preset_path = Path(presets_dir) / f"{run.preset}.yaml"
    if not preset_path.is_file():
        raise RunError(path, [f"preset: no preset '{run.preset}' in {presets_dir}"])
    try:
        preset = load_preset(preset_path)
    except PresetError:
        raise RunError(path, [
            f"preset: '{run.preset}' is not a valid preset; "
            f"run 'teststation validate {preset_path}' to see why"
        ]) from None

    # Stage 4: every reading must belong to a step that takes readings,
    # and each step may have only one. All problems are reported together.
    steps = {step.id: step for step in preset.steps}
    problems = []
    seen = set()
    for i, reading in enumerate(run.readings):
        step = steps.get(reading.step)
        if step is None:
            problems.append(
                f"readings[{i}].step: '{reading.step}' is not a step of preset '{run.preset}'"
            )
        elif getattr(step, "measure", None) is None:
            problems.append(
                f"readings[{i}].step: '{reading.step}' is a {step.action} step, "
                "which takes no reading"
            )
        elif reading.step in seen:
            problems.append(
                f"readings[{i}].step: '{reading.step}' already has a reading in this run"
            )
        seen.add(reading.step)
    # A metric the preset does not declare would be left out of the report.
    for name in run.metrics:
        if name not in preset.metrics:
            problems.append(f"metrics.{name}: preset '{run.preset}' declares no metric '{name}'")
    if problems:
        raise RunError(path, problems)
    return run, preset


#####################################################
# Decides who a failed run's failure belongs to, from its health check.
#
# In:  run - a Run from load_run that failed
# Out: a pair (tag, reason): tag is "station/setup", "DUT" or None when
#      there is no health check to decide it from
#
#####################################################
def _tag(run):
    if "healthy" not in run.health:
        return None, "no station health check was recorded, so this cannot be put on the station or the DUT"
    if run.health["healthy"] is False:
        found = "; ".join(problems(run.health))
        return STATION_TAG, f"the station failed its health check before the run: {found}"
    return DUT_TAG, "the station passed its health check before the run"


#####################################################
# Decides the verdict on a loaded run, without storing it.
#
# In:  run    - a Run from load_run
#      preset - the Preset from load_run
# Out: the verdict as a dict: result, evaluated_at (ISO 8601 text, UTC)
#      and steps, as described at verdict.evaluate. A failed run also
#      has tag and tag_reason (see _tag); tag is left out when there is
#      none.
#
#####################################################
def judge_run(run, preset):
    readings = {reading.step: (reading.value, reading.time) for reading in run.readings}
    outcome = evaluate(preset, readings)
    verdict = {"result": outcome["result"]}
    # Readings from an unhealthy station cannot be trusted either way.
    if run.health.get("healthy") is False:
        verdict["result"] = "failed"
    if verdict["result"] == "failed":
        tag, reason = _tag(run)
        if tag:
            verdict["tag"] = tag
        verdict["tag_reason"] = reason
    verdict["evaluated_at"] = datetime.now(timezone.utc).isoformat()
    verdict["steps"] = outcome["steps"]
    return verdict


#####################################################
# Writes a run back to its file.
#
# The file is written to a temporary file first and then swapped in,
# so a crash part-way through cannot leave a half-written run.
#
# In:  path - the run file
#      run  - the Run to write
# Out: nothing
#
#####################################################
def _save(path, run):
    # Rebuilt field by field so the order in the file is always the same
    # and times are written in one format. Empty optional fields are left
    # out, so the file stays short.
    data = {"preset": run.preset}
    if run.station:
        data["station"] = run.station
    if run.firmware:
        data["firmware"] = run.firmware
    if run.started_at:
        data["started_at"] = run.started_at.isoformat()
    if run.health:
        data["health"] = run.health
    if run.metrics:
        data["metrics"] = run.metrics
    data["readings"] = [
        {"step": r.step, "value": r.value, "time": r.time.isoformat()} for r in run.readings
    ]
    if run.logs:
        data["logs"] = run.logs
    if run.verdict is not None:
        data["verdict"] = run.verdict
    # Every field of Run must be written here, or the next "evaluate" or
    # "review" would silently drop it from the file.
    if run.review is not None:
        data["review"] = {"by": run.review.by, "at": run.review.at.isoformat()}

    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(
        _HEADER + yaml.safe_dump(data, sort_keys=False, allow_unicode=True), encoding="utf-8"
    )
    os.replace(temporary, path)


#####################################################
# Evaluates a run file and writes the verdict into it, replacing any
# verdict stored before.
#
# In:  path        - the run file
#      presets_dir - the folder to find the preset in
# Out: the verdict that was stored; raises RunError as load_run does
#
#####################################################
def record_verdict(path, presets_dir="presets"):
    path = Path(path)
    run, preset = load_run(path, presets_dir)
    run.verdict = judge_run(run, preset)
    _save(path, run)
    return run.verdict


#####################################################
# Marks a run's failure report as reviewed by a person. Until then the
# report is a draft. Marking it again replaces the earlier review.
#
# In:  path        - the run file
#      by          - the reviewer's name
#      presets_dir - the folder to find the preset in
# Out: the Review that was stored; raises RunError as load_run does,
#      or if no name is given
#
#####################################################
def mark_reviewed(path, by, presets_dir="presets"):
    path = Path(path)
    # Checked here so a blank name ("--by ' '") is a RunError the command
    # line can print, not a pydantic error from Review.
    if not by.strip():
        raise RunError(path, ["review.by: give the reviewer's name"])
    run, _ = load_run(path, presets_dir)
    run.review = Review(by=by.strip(), at=datetime.now(timezone.utc))
    _save(path, run)
    return run.review


#####################################################
# Loads every *.yaml run file in a directory.
#
# Like scan_presets, this never raises for a bad file: one broken run
# should not hide the others from the web page.
#
# In:  runs_dir    - the folder of run files; a missing folder counts
#                    as empty
#      presets_dir - the folder to find presets in
# Out: a list with one (path, run, preset, problems) tuple per file, in
#      file-name order; run and preset are None when the file is
#      broken, and problems is empty when it is not
#
#####################################################
def scan_runs(runs_dir, presets_dir="presets"):
    results = []
    for path in sorted(Path(runs_dir).glob("*.yaml")):
        try:
            run, preset = load_run(path, presets_dir)
        except RunError as e:
            results.append((path, None, None, e.problems))
        else:
            results.append((path, run, preset, []))
    return results
