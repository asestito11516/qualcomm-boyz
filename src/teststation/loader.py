"""Read preset files and report which validity checks each one passes.

schema.py says what a valid preset is. This file does the work of getting
from a file on disk to a checked Preset object, in four stages:

    1. read the file          -> "cannot read file"
    2. parse the YAML         -> "invalid YAML: line 3, column 1: ..."
    3. check it against the schema
                              -> "steps[0].value: Input should be ..."
    4. check id == file name  -> "id: 'x' must match the file name 'y'"

Every problem found is filed under one of the checks listed in CHECKS, so
callers can ask either question:

    load_preset(path)   "give me the preset, or raise PresetError"
    check_preset(path)  "tell me which checks passed, failed or could not
                         be run"

Both are built on _inspect, so they can never disagree.
"""

from pathlib import Path

import yaml
from pydantic import ValidationError

from .schema import ACTIONS, CrossReferenceError, Preset

# Every validity check, in the order they are run, as (id, description).
# The id is what code uses; the description is what people are shown.
CHECKS = (
    # Stage 1 and 2: getting from a file to data.
    ("readable", "The file can be read"),
    ("yaml", "The file is valid YAML"),
    # Stage 3a: each field on its own.
    ("required", "All required fields are present"),
    ("known", "No unknown fields or actions"),
    ("values", "Every value has the right type and range"),
    # Stage 3b: the sections agree with each other.
    ("limits", "Connections stay inside the limits"),
    ("pins", "No two connection names share a pin"),
    ("references", "Steps only use declared pins and devices"),
    ("unique", "Step ids and measurement names are unique"),
    ("report", "Every reported measurement is produced by a step"),
    # Stage 4.
    ("id", "The id matches the file name"),
)

_CHECK_IDS = [check_id for check_id, _ in CHECKS]
_FIELD_CHECKS = ("required", "known", "values")


#####################################################
# The error raised for a preset file that cannot be used.
#
# In:  path     - the preset file the problems are about
#      problems - one plain-text message per problem
# Out: an exception with .path and .problems; printing it gives one
#      line per problem, each starting with the file path
#
#####################################################
class PresetError(Exception):
    #####################################################
    # Builds the error and the text shown when it is printed.
    #
    # In:  path     - the preset file the problems are about
    #      problems - one plain-text message per problem
    # Out: nothing; sets self.path and self.problems
    #
    #####################################################
    def __init__(self, path, problems):
        self.path = Path(path)
        # Kept as a list so callers (the web page, for one) can show each
        # problem separately.
        self.problems = list(problems)
        # The text shown when the error is printed: one line per problem,
        # each starting with the file path.
        super().__init__("\n".join(f"{self.path}: {p}" for p in self.problems))


#####################################################
# A YAML reader that rejects repeated keys instead of keeping the last
# one.
#
# Plain YAML parsing quietly accepts a file that has, say, "limits:"
# twice and keeps only the second. For a file that sets safety limits
# that is a dangerous thing to do silently, so we make it an error.
#
# SafeLoader (rather than Loader) is used because it only builds plain
# data and can never run code embedded in a YAML file.
#
# In:  YAML text, passed by yaml.load(text, Loader=_UniqueKeyLoader)
# Out: the file as Python dicts and lists; raises ConstructorError on
#      a repeated key
#
#####################################################
class _UniqueKeyLoader(yaml.SafeLoader):
    #####################################################
    # Called by PyYAML for every mapping (set of "label: value" lines)
    # in the file. Does the normal work, but first refuses a mapping
    # that has the same key twice.
    #
    # In:  node - PyYAML's parsed form of one mapping
    #      deep - passed through to PyYAML unchanged
    # Out: the mapping as a dict; raises ConstructorError, carrying the
    #      line and column, on a repeated key
    #
    #####################################################
    def construct_mapping(self, node, deep=False):
        seen = set()
        # node.value is the list of (key, value) pairs in one mapping.
        for key_node, _ in node.value:
            key = self.construct_object(key_node, deep=deep)
            if key in seen:
                # start_mark carries the line and column, so the message can
                # say where the repeat is.
                raise yaml.constructor.ConstructorError(
                    None, None, f"duplicate key '{key}'", key_node.start_mark
                )
            seen.add(key)
        return super().construct_mapping(node, deep=deep)


#####################################################
# Turns pydantic's error location into a path a person can read.
#
# In:  loc - a tuple such as ("steps", 0, "gpio_write", "pin")
# Out: a string such as "steps[0].pin"
#
#####################################################
def _format_loc(loc):
    out = ""
    for i, part in enumerate(loc):
        if isinstance(part, int):
            # A number is a position in a list.
            out += f"[{part}]"
        elif i and isinstance(loc[i - 1], int) and part in ACTIONS:
            # pydantic inserts the matched action name after a step index
            continue
        else:
            # A label; put a dot before it unless it is the first part.
            out += ("." if out else "") + str(part)
    return out


#####################################################
# Converts one pydantic ValidationError into our problems, each filed
# under the check it broke.
#
# In:  error - the ValidationError raised by Preset.model_validate
# Out: a pair (failures, partial):
#        failures - list of (check id, "path.to.field: what is wrong")
#        partial  - True if a step had a missing or unknown action, in
#                   which case the rest of that step was not looked at
#
#####################################################
def _classify(error: ValidationError):
    failures = []
    partial = False
    for err in error.errors():
        loc = _format_loc(err["loc"])
        kind = err["type"]

        # Raised by Preset._cross_references, which has already filed each
        # problem under its check and written its path.
        original = err.get("ctx", {}).get("error")
        if isinstance(original, CrossReferenceError):
            failures.extend(original.problems)
            continue

        if kind == "union_tag_invalid":
            # The step has an action we do not know. Pydantic's own wording
            # ("Input tag ... does not match any of the expected tags") is
            # hard to read, so we write our own.
            partial = True
            check = "known"
            loc += ".action"
            message = f"unknown action '{err['ctx']['tag']}'; use one of: {', '.join(ACTIONS)}"
        elif kind == "union_tag_not_found":
            # The step has no action at all.
            partial = True
            check = "required"
            loc += ".action"
            message = "Field required"
        else:
            if kind == "missing":
                check = "required"
            elif kind == "extra_forbidden":
                check = "known"
            else:
                check = "values"
            # Errors we raise ourselves with ValueError arrive with this
            # prefix added by pydantic; strip it.
            message = err["msg"].removeprefix("Value error, ")
        failures.append((check, f"{loc}: {message}" if loc else message))
    return failures, partial


#####################################################
# Runs every check on one file. load_preset and check_preset are both
# thin wrappers around this.
#
# A check that depends on an earlier one is not run when the earlier
# one fails: there is nothing to parse in a file that cannot be read,
# and no point comparing sections whose fields are wrong.
#
# In:  path - the .yaml file to check
# Out: a tuple (preset, failures, not_run):
#        preset   - the Preset if every check passed, otherwise None
#        failures - list of (check id, message), in the order found
#        not_run  - set of ids of the checks that could not be run
#
#####################################################
def _inspect(path):
    path = Path(path)

    # Stage 1: read the file.
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as e:
        failures = [("readable", f"cannot read file: {e.strerror}")]
        return None, failures, set(_CHECK_IDS[1:])

    # Stage 2: parse the YAML text into Python dicts and lists.
    after_yaml = set(_CHECK_IDS[2:])
    try:
        data = yaml.load(text, Loader=_UniqueKeyLoader)
    except yaml.MarkedYAMLError as e:
        # A "marked" error knows where in the file it happened. YAML counts
        # lines and columns from 0; people count from 1.
        where = ""
        if e.problem_mark is not None:
            where = f"line {e.problem_mark.line + 1}, column {e.problem_mark.column + 1}: "
        return None, [("yaml", f"invalid YAML: {where}{e.problem}")], after_yaml
    except yaml.YAMLError as e:
        return None, [("yaml", f"invalid YAML: {e}")], after_yaml

    # An empty file parses to None and a file of dashes parses to a list.
    # Both are valid YAML but cannot be a preset; say so plainly rather than
    # letting pydantic report it in its own terms.
    if not isinstance(data, dict):
        return None, [("yaml", "top level must be a mapping of preset fields")], after_yaml

    # Stage 3: check the data against the schema.
    preset = None
    failures = []
    not_run = set()
    try:
        preset = Preset.model_validate(data)
    except ValidationError as e:
        failures, partial = _classify(e)
        failed = {check for check, _ in failures}
        if failed & set(_FIELD_CHECKS):
            # Pydantic only compares the sections with each other once every
            # field is valid, so none of the later checks have been run.
            not_run = set(_CHECK_IDS) - {"readable", "yaml", *_FIELD_CHECKS}
            if partial:
                # Part of a step was skipped, so a field check that found
                # nothing cannot honestly be called passed.
                not_run |= set(_FIELD_CHECKS) - failed
            return None, failures, not_run

    # Stage 4: the id must be the file name without ".yaml", so a preset can
    # always be found from its id and two files cannot claim the same one.
    # The fields are valid by this point, so this runs even if stage 3 found
    # that the sections disagree.
    if data["id"] != path.stem:
        failures.append(("id", f"id: '{data['id']}' must match the file name '{path.stem}'"))

    return (None if failures else preset), failures, not_run


#####################################################
# Loads and validates one preset file.
#
# In:  path - the .yaml file to load
# Out: the checked Preset; raises PresetError if the file cannot be
#      read, is not valid YAML, breaks the schema, or has an id that
#      does not match its file name
#
#####################################################
def load_preset(path) -> Preset:
    preset, failures, _ = _inspect(path)
    if failures:
        raise PresetError(path, [message for _, message in failures])
    return preset


#####################################################
# Turns the outcome of _inspect into one entry per check.
#
# In:  failures - list of (check id, message)
#      not_run  - set of ids of the checks that could not be run
# Out: a list in CHECKS order, each entry a dict with
#        id       - the check's id
#        label    - its description
#        status   - "passed", "failed" or "not_checked"
#        problems - the messages filed under it (empty unless failed)
#
#####################################################
def _summarise(failures, not_run):
    checks = []
    for check_id, label in CHECKS:
        problems = [message for failed, message in failures if failed == check_id]
        if problems:
            status = "failed"
        elif check_id in not_run:
            status = "not_checked"
        else:
            status = "passed"
        checks.append({"id": check_id, "label": label, "status": status, "problems": problems})
    return checks


#####################################################
# Reports which validity checks one preset file passes.
#
# In:  path - the .yaml file to check
# Out: a list with one dict per check, as described at _summarise;
#      never raises for a bad file
#
#####################################################
def check_preset(path):
    _, failures, not_run = _inspect(path)
    return _summarise(failures, not_run)


#####################################################
# Loads every *.yaml file in a directory.
#
# Unlike load_preset this never raises for a bad file: one broken
# preset should not hide the others from the web page.
#
# In:  directory - the folder to look in
# Out: a list with one (path, preset, problems, checks) tuple per
#      file, in file-name order:
#        preset   - the Preset, or None when the file is invalid
#        problems - every error message; empty when the file is valid
#        checks   - one dict per check, as described at _summarise
#
#####################################################
def scan_presets(directory):
    results = []
    # sorted() so the order is the same on every machine.
    for path in sorted(Path(directory).glob("*.yaml")):
        preset, failures, not_run = _inspect(path)
        problems = [message for _, message in failures]
        results.append((path, preset, problems, _summarise(failures, not_run)))
    return results
