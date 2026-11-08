"""Preset schema: the YAML format for one station test protocol.

A preset names its connections, declares the limits the agent must stay
inside, and lists steps drawn from a closed set of actions. Each action maps
to one microcontroller call, so a preset can never ask for something the
station does not already know how to do.

How this file works: every class below describes one section of the YAML
file. The class attributes are the labels allowed in that section, and the
type after each colon is what the value must be. Pydantic reads these
classes and does the checking for us: it reports missing labels, unknown
labels and values of the wrong type without any hand-written "if" checks.
Rules that span more than one field (for example "min must not be above
max") are written as methods marked with @model_validator.
"""

from typing import Annotated, Literal, Union

from pydantic import BaseModel, ConfigDict, Field, model_validator

# ---------------------------------------------------------------------------
# Reusable value types
#
# Annotated[X, Field(...)] means "a value of type X that must also satisfy
# these extra rules". Defining them once here keeps the rules identical
# everywhere they are used.
# ---------------------------------------------------------------------------

# Names the preset author invents: preset ids, step ids, connection names and
# measurement names. Lowercase letter first, then lowercase letters, digits
# or underscores, e.g. "read_high".
Name = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]*$")]

# A physical pin on the board: D0 to D13 (digital) or A0 to A5 (analog).
BoardPin = Annotated[str, Field(pattern=r"^(D([0-9]|1[0-3])|A[0-5])$")]

# A 7-bit I2C address. Addresses below 0x08 and above 0x77 are reserved by
# the I2C standard, so no real device can live there.
I2CAddress = Annotated[int, Field(ge=0x08, le=0x77)]

# The two states of a digital pin. Literal means "exactly one of these
# values", so anything else (including YAML's on/off, which become
# true/false) is rejected.
Level = Literal["high", "low"]


#####################################################
# Base class for every section, holding the settings they all share.
#
# In:  nothing of its own; the classes below add the fields
# Out: nothing of its own; gives every section the same strictness
#
#####################################################
class _Model(BaseModel):
    model_config = ConfigDict(
        # Reject labels we did not define. Without this a typo such as
        # "max_rerun" would be silently ignored instead of reported.
        extra="forbid",
        # Lets Python code build I2CRead with reg=... even though the YAML
        # label is "register" (see I2CRead below).
        populate_by_name=True,
    )


# ---------------------------------------------------------------------------
# connections: what the station is wired to
# ---------------------------------------------------------------------------


#####################################################
# A lowest and highest voltage, in volts.
#
# In:  min, max - the two ends of the range
# Out: a checked range; rejected if min is above max
#
#####################################################
class VoltageRange(_Model):
    min: float
    max: float

    #####################################################
    # Rejects a range whose min is above its max.
    # mode="after" runs this once min and max have each passed their own
    # type check, so both are guaranteed to be numbers here.
    #
    # In:  self - the VoltageRange being checked
    # Out: self, unchanged; raises ValueError if min > max
    #
    #####################################################
    @model_validator(mode="after")
    def _ordered(self):
        if self.min > self.max:
            raise ValueError("min must not be greater than max")
        return self


#####################################################
# One device on the I2C bus.
#
# In:  address  - where the device is on the bus (0x08 to 0x77)
#      speed_hz - bus clock speed (optional)
# Out: a checked device description
#
#####################################################
class I2CDevice(_Model):
    address: I2CAddress
    # Bus clock speed. Only the two standard speeds are accepted; 100 kHz is
    # used when the preset does not say.
    speed_hz: Literal[100000, 400000] = 100000


#####################################################
# The "connections" section: gives a name to everything the test
# touches.
#
# Steps refer to these names instead of to raw pins or addresses, so
# rewiring the bench means editing one line here rather than every
# step.
#
# In:  pins - map of name to board pin (optional)
#      i2c  - map of name to I2C device (optional)
# Out: the checked connections, looked up by name
#
#####################################################
class Connections(_Model):
    # name -> board pin, e.g. {"drive": "D2", "sense": "D3"}
    pins: dict[Name, BoardPin] = {}
    # name -> I2C device, e.g. {"sensor": {address: 0x48}}
    i2c: dict[Name, I2CDevice] = {}


# ---------------------------------------------------------------------------
# limits: what the agent is allowed to do
# ---------------------------------------------------------------------------


#####################################################
# The "limits" section: the hard boundaries the engineer sets for this
# test (the PRD's safety limits).
#
# Everything in connections must fall inside these lists; that check
# is done in Preset._cross_references below.
#
# In:  allowed_pins          - board pins the test may use (optional)
#      allowed_i2c_addresses - addresses it may talk to (optional)
#      voltage               - allowed voltage range
#      max_reruns            - re-runs allowed without asking
# Out: the checked limits
#
#####################################################
class Limits(_Model):
    allowed_pins: list[BoardPin] = []
    allowed_i2c_addresses: list[I2CAddress] = []
    # Recorded for the station runner to enforce. No current action sets or
    # measures a voltage, so nothing here compares against it yet.
    voltage: VoltageRange
    # How many times the agent may re-run a failed test without asking.
    max_reruns: int = Field(ge=0, le=10)


# ---------------------------------------------------------------------------
# metrics: domain values the station records with every run
# ---------------------------------------------------------------------------


#####################################################
# One domain metric, such as a cycle number, a battery capacity or a
# motor speed. Unlike a measure it belongs to no step and has no pass
# rule: the run file records its value, and the failure report shows
# it so a developer has the context of the failure.
#
# In:  unit        - shown next to the value, e.g. "mAh" (optional)
#      description - what the metric is (optional)
# Out: a checked metric
#
#####################################################
class Metric(_Model):
    unit: str = ""
    description: str = ""


# ---------------------------------------------------------------------------
# steps: the actions a test is made of
#
# Each class is one action. The "action" field is fixed to a single word
# with Literal; that word is how pydantic knows which class a step in the
# YAML file belongs to (see Step below).
# ---------------------------------------------------------------------------


#####################################################
# Base class for the five actions, holding the field every step has.
#
# In:  id - the step's name
# Out: nothing of its own; the action classes below build on it
#
#####################################################
class _Step(_Model):
    # Unique within a preset, so logs and reports can point at one step.
    id: Name


#####################################################
# Action "gpio_write": drive a pin high or low.
#
# In:  id, pin (a connection name), value (high or low)
# Out: a checked step; it takes no reading
#
#####################################################
class GpioWrite(_Step):
    action: Literal["gpio_write"]
    pin: Name  # a name from connections.pins, not a board pin
    value: Level


#####################################################
# Action "gpio_read": read whether a pin is high or low.
#
# In:  id, pin (a connection name), measure, expect (optional)
# Out: a checked step that stores its reading under "measure"
#
#####################################################
class GpioRead(_Step):
    action: Literal["gpio_read"]
    pin: Name
    # The name the reading is stored under, for use in "report".
    measure: Name
    # What a pass looks like. Left out (None), the step only records.
    expect: Level | None = None


#####################################################
# Action "i2c_scan": check whether a device answers at its address.
#
# In:  id, device (a connection name), measure, expect (optional)
# Out: a checked step that stores true or false under "measure"
#
#####################################################
class I2CScan(_Step):
    action: Literal["i2c_scan"]
    device: Name  # a name from connections.i2c
    measure: Name
    # True passes when the device answers. False is for tests that expect
    # the device to be missing.
    expect: bool = True


#####################################################
# Action "i2c_read": read one or two bytes from a register of an I2C
# device.
#
# In:  id, device (a connection name), register, measure, and the
#      optional length, scale, unit, expect, min and max
# Out: a checked step that stores raw * scale under "measure";
#      rejected if expect is combined with min/max or min is above max
#
#####################################################
class I2CRead(_Step):
    action: Literal["i2c_read"]
    device: Name
    # "register" in YAML; the attribute is renamed because BaseModel already
    # has a register() method.
    reg: int = Field(alias="register", ge=0x00, le=0xFF)
    # Number of bytes to read.
    length: int = Field(default=1, ge=1, le=2)
    measure: Name
    # The reported value is raw * scale; expect/min/max apply to that value.
    scale: float = 1.0
    # Shown next to the value in reports, e.g. "degC". Display only.
    unit: str = ""
    # Pass criteria: an exact value, or a range. All three are optional; with
    # none of them the step only records the reading.
    expect: float | None = None
    min: float | None = None
    max: float | None = None

    #####################################################
    # Makes sure a read step has one clear pass rule: either an exact
    # value (expect) or a range (min/max), and that the range is the
    # right way round.
    #
    # In:  self - the I2CRead step being checked
    # Out: self, unchanged; raises ValueError if expect is combined
    #      with min/max, or if min > max
    #
    #####################################################
    @model_validator(mode="after")
    def _one_kind_of_check(self):
        has_range = self.min is not None or self.max is not None
        # An exact value and a range together would be ambiguous.
        if self.expect is not None and has_range:
            raise ValueError("use either expect or min/max, not both")
        if self.min is not None and self.max is not None and self.min > self.max:
            raise ValueError("min must not be greater than max")
        return self


#####################################################
# Action "delay": wait, for example to let a signal settle before
# reading it.
#
# In:  id, ms (how long to wait, in milliseconds)
# Out: a checked step; it takes no reading
#
#####################################################
class Delay(_Step):
    action: Literal["delay"]
    ms: int = Field(ge=1, le=60000)  # 1 ms up to 1 minute


# "A step is one of these five classes; look at its action field to tell
# which." Pydantic calls this a discriminated union. It is what makes an
# unknown action an error rather than something to guess at.
Step = Annotated[
    Union[GpioWrite, GpioRead, I2CScan, I2CRead, Delay],
    Field(discriminator="action"),
]

# The same five action names as plain text, used when writing error messages.
# Keep in step with the Union above when adding an action.
ACTIONS = ("gpio_write", "gpio_read", "i2c_scan", "i2c_read", "delay")


# ---------------------------------------------------------------------------
# The whole file
# ---------------------------------------------------------------------------


#####################################################
# The error Preset._cross_references raises. It is a ValueError, so
# pydantic reports it like any other failed check, but it also keeps
# each problem paired with the check it broke, so loader.py can say
# which checks passed and which failed.
#
# In:  problems - list of (check id, message) pairs
# Out: an exception with .problems; its text is the messages, one per
#      line
#
#####################################################
class CrossReferenceError(ValueError):
    #####################################################
    # Stores the problems and builds the error text.
    #
    # In:  problems - list of (check id, message) pairs
    # Out: nothing; sets self.problems
    #
    #####################################################
    def __init__(self, problems):
        self.problems = list(problems)
        super().__init__("\n".join(message for _, message in self.problems))


#####################################################
# One complete preset file.
#
# In:  schema_version, id, name, limits, steps and report, plus the
#      optional description, connections and metrics
# Out: a checked preset; rejected if any field is invalid or the
#      sections do not agree with each other
#
#####################################################
class Preset(_Model):
    # Lets us change the format later and still recognise old files.
    schema_version: Literal[1]
    # Must also match the file name; loader.py checks that, because the
    # schema does not know which file it came from.
    id: Name
    name: str = Field(min_length=1)
    description: str = ""
    connections: Connections = Connections()
    limits: Limits
    steps: list[Step] = Field(min_length=1)  # at least one step
    # Measurement names to show the engineer in results.
    report: list[Name] = Field(min_length=1)
    # name -> domain metric, e.g. {"capacity": {unit: mAh}}. Each run
    # records the values; the failure report lists every one.
    metrics: dict[Name, Metric] = {}

    #####################################################
    # Checks the rules that link one section to another.
    #
    # Pydantic has already checked every field on its own by the time
    # this runs. Here we check that the sections agree with each other.
    #
    # Every problem is collected in a list and raised together at the
    # end, so the author sees all of them in one run instead of fixing
    # them one at a time. Each problem is a pair: the id of the check it
    # broke (see CHECKS in loader.py) and a message that starts with the
    # path to the offending field.
    #
    # In:  self - the Preset being checked
    # Out: self, unchanged; raises CrossReferenceError holding every
    #      problem if any rule is broken
    #
    #####################################################
    @model_validator(mode="after")
    def _cross_references(self):
        problems = []
        pins = self.connections.pins
        devices = self.connections.i2c

        # Every connected pin must be allowed, and no two names may share a
        # pin (a loopback from a pin to itself would always pass).
        by_board_pin = {}  # board pin -> the first name that claimed it
        for name, board_pin in pins.items():
            if board_pin not in self.limits.allowed_pins:
                problems.append((
                    "limits",
                    f"connections.pins.{name}: {board_pin} is not in limits.allowed_pins",
                ))
            if board_pin in by_board_pin:
                problems.append((
                    "pins",
                    f"connections.pins.{name}: {board_pin} is already used by "
                    f"'{by_board_pin[board_pin]}'",
                ))
            by_board_pin.setdefault(board_pin, name)

        # Every connected I2C device must be at an allowed address.
        for name, device in devices.items():
            if device.address not in self.limits.allowed_i2c_addresses:
                problems.append((
                    "limits",
                    f"connections.i2c.{name}.address: 0x{device.address:02X} is not in "
                    "limits.allowed_i2c_addresses",
                ))

        step_ids = set()
        measures = set()
        for i, step in enumerate(self.steps):
            if step.id in step_ids:
                problems.append(("unique", f"steps[{i}].id: duplicate step id '{step.id}'"))
            step_ids.add(step.id)

            # Not every action has a pin, a device or a measure, so getattr
            # with a default of None lets one loop handle all five kinds.
            pin = getattr(step, "pin", None)
            if pin is not None and pin not in pins:
                problems.append((
                    "references",
                    f"steps[{i}].pin: '{pin}' is not declared in connections.pins",
                ))
            device = getattr(step, "device", None)
            if device is not None and device not in devices:
                problems.append((
                    "references",
                    f"steps[{i}].device: '{device}' is not declared in connections.i2c",
                ))

            # Two steps storing under one name would overwrite each other.
            measure = getattr(step, "measure", None)
            if measure is not None:
                if measure in measures:
                    problems.append((
                        "unique",
                        f"steps[{i}].measure: duplicate measurement name '{measure}'",
                    ))
                measures.add(measure)

        # Everything in the report must be produced by some step.
        for i, name in enumerate(self.report):
            if name not in measures:
                problems.append(("report", f"report[{i}]: no step measures '{name}'"))

        if problems:
            raise CrossReferenceError(problems)
        return self
