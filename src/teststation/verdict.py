"""Compare a run's readings with its preset and decide pass or fail.

A step that takes a reading can also say what a pass looks like: gpio_read
and i2c_scan with expect, i2c_read with expect or min/max. This file applies
those rules to the readings a station recorded, gives every step a status,
and gives the run as a whole a result:

    passed      the reading met the step's pass rule
    failed      it did not, or it is not a value the step could produce
    missing     the step should have taken a reading but the run has none
    recorded    a reading was taken, but the step sets no pass rule
    no_reading  the step takes no reading (gpio_write, delay)

A run passes only if no step failed and none is missing.

Nothing here reads or writes files; runs.py does that. Keeping the
comparison on its own means it can be tested, and later called by the
station runner, without touching the disk.
"""

import math

from .schema import GpioRead, I2CRead, I2CScan

# Every step status, in the order above.
STATUSES = ("passed", "failed", "missing", "recorded", "no_reading")

# The statuses that make the whole run fail.
FAILING = ("failed", "missing")


#####################################################
# Writes a number without trailing zeros or float noise.
#
# In:  x - an int or float, e.g. 165.0 or 41.27
# Out: its shortest sensible text, e.g. "165" or "41.27"
#
#####################################################
def _number(x):
    return f"{x:.10g}"


#####################################################
# Adds a unit to a value, if the step has one.
#
# In:  text - the value as text, e.g. "41.27"
#      unit - the step's unit, e.g. "degC", or "" for none
# Out: e.g. "41.27 degC", or the text unchanged when there is no unit
#
#####################################################
def _with_unit(text, unit):
    return f"{text} {unit}" if unit else text


#####################################################
# Describes in words what a pass looks like for one step.
#
# In:  step - one step of a preset
# Out: e.g. "high", "device answers", "165", "15 to 35 degC"; None when the
#      step sets no pass rule or takes no reading
#
#####################################################
def _expected(step):
    if isinstance(step, GpioRead):
        return step.expect
    if isinstance(step, I2CScan):
        return "device answers" if step.expect else "no device answers"
    if isinstance(step, I2CRead):
        if step.expect is not None:
            return _with_unit(_number(step.expect), step.unit)
        if step.min is not None and step.max is not None:
            return _with_unit(f"{_number(step.min)} to {_number(step.max)}", step.unit)
        if step.min is not None:
            return _with_unit(f"at least {_number(step.min)}", step.unit)
        if step.max is not None:
            return _with_unit(f"at most {_number(step.max)}", step.unit)
    return None


#####################################################
# Compares one reading with the pass rule of its step.
#
# The station records what the hardware gave it: "high" or "low" for a
# pin, true or false for a scan, and the raw whole number for a
# register read. For i2c_read the reported value is raw * scale, and
# that is what expect, min and max are compared against.
#
# In:  step  - the step the reading belongs to (one that takes readings)
#      value - the reading as recorded in the run file
# Out: a tuple (status, actual, reported, note):
#        status   - "passed", "failed" or "recorded"
#        actual   - the reading as text for people, e.g. "41.27 degC"
#        reported - the reading as a value, after scaling; None if the
#                   reading is not one the step could produce
#        note     - why it failed, e.g. "above the maximum of 35 degC";
#                   empty when there is nothing to add
#
#####################################################
def _judge(step, value):
    if isinstance(step, GpioRead):
        if value not in ("high", "low"):
            return "failed", str(value), None, "not a valid reading: a pin reads high or low"
        if step.expect is None:
            return "recorded", value, value, ""
        return ("passed" if value == step.expect else "failed"), value, value, ""

    if isinstance(step, I2CScan):
        if not isinstance(value, bool):
            return "failed", str(value), None, "not a valid reading: a scan gives true or false"
        actual = "device answers" if value else "no device answers"
        return ("passed" if value == step.expect else "failed"), actual, value, ""

    # i2c_read. bool is a kind of int in Python, so it is ruled out first.
    top = 256**step.length - 1
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= top:
        note = f"not a valid reading: {step.length} byte(s) give a whole number from 0 to {top}"
        return "failed", str(value), None, note
    # round() removes float noise such as 4127 * 0.01 = 41.270000000000003.
    reported = round(value * step.scale, 10)
    actual = _with_unit(_number(reported), step.unit)
    if step.scale != 1:
        actual += f" (raw {value})"

    if step.expect is not None:
        # Compared with a tolerance, since a scaled value is rarely exact.
        same = math.isclose(reported, step.expect, rel_tol=1e-9, abs_tol=1e-9)
        return ("passed" if same else "failed"), actual, reported, ""
    if step.min is not None and reported < step.min:
        limit = _with_unit(_number(step.min), step.unit)
        return "failed", actual, reported, f"below the minimum of {limit}"
    if step.max is not None and reported > step.max:
        limit = _with_unit(_number(step.max), step.unit)
        return "failed", actual, reported, f"above the maximum of {limit}"
    if step.min is None and step.max is None:
        return "recorded", actual, reported, ""
    return "passed", actual, reported, ""


#####################################################
# Decides the verdict for every step of a run, and for the run.
#
# In:  preset   - the Preset the run was made from
#      readings - dict of step id -> (value, time), one per reading the
#                 station took; time is a timezone-aware datetime
# Out: a dict {"result": "passed" or "failed", "steps": [...]}, with one
#      entry per step in preset order. Each entry has step, action and
#      status, and where they apply: measure, expected, actual, value
#      (the reported value), time (ISO 8601 text) and note. Keys with no
#      value are left out, so the stored file stays short.
#
#####################################################
def evaluate(preset, readings):
    steps = []
    for step in preset.steps:
        entry = {
            "step": step.id,
            "action": step.action,
            "measure": getattr(step, "measure", None),
            "expected": _expected(step),
        }
        if entry["measure"] is None:
            # gpio_write and delay: nothing to compare.
            entry["status"] = "no_reading"
        elif step.id not in readings:
            entry["status"] = "missing"
            entry["note"] = "no reading recorded"
        else:
            value, time = readings[step.id]
            status, actual, reported, note = _judge(step, value)
            entry.update(status=status, actual=actual, value=reported, time=time.isoformat(), note=note)
        steps.append({key: v for key, v in entry.items() if v is not None and v != ""})

    failing = any(entry["status"] in FAILING for entry in steps)
    return {"result": "failed" if failing else "passed", "steps": steps}
