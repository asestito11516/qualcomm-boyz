"""Command line: validate preset files, or serve the preset picker.

Python runs this file when the package is started with "python -m
teststation". It only reads the command and hands off to loader.py or
server.py; it holds no logic of its own.

    python -m teststation validate [FILES OR FOLDERS...]
    python -m teststation serve [--presets DIR] [--host HOST] [--port PORT]
"""

import argparse
import sys
from pathlib import Path

from .loader import PresetError, load_preset


#####################################################
# Handles the "validate" command: checks each file and prints OK or
# its problems.
#
# In:  args - the parsed command line; args.paths is the list of files
#             and folders to check (empty means presets/)
# Out: the exit code: 0 if every file passed, 1 if any was rejected or
#      no files were found
#
#####################################################
def _validate(args):
    # Build the list of files to check. With no arguments, use presets/.
    # A folder stands for every .yaml file in it; this also means the command
    # works in shells that do not expand "*.yaml" themselves (PowerShell).
    files = []
    for target in args.paths or [Path("presets")]:
        if target.is_dir():
            files.extend(sorted(target.glob("*.yaml")))
        else:
            files.append(target)
    if not files:
        print("no preset files found", file=sys.stderr)
        return 1

    failed = 0
    for path in files:
        try:
            load_preset(path)
        except PresetError as e:
            failed += 1
            # Problems go to stderr and successes to stdout, so a script can
            # capture just the errors.
            print(e, file=sys.stderr)
        else:
            print(f"{path}: OK")
    # Exit code 0 means success and anything else means failure. Returning 1
    # when a file is rejected lets CI fail the build on a bad preset.
    return 1 if failed else 0


#####################################################
# Handles the "serve" command: starts the web page and runs until
# Ctrl+C.
#
# In:  args - the parsed command line; uses args.presets, args.host
#             and args.port
# Out: the exit code, always 0
#
#####################################################
def _serve(args):
    # Imported here rather than at the top so "validate" does not load the
    # web server code it never uses.
    from .server import serve

    serve(args.presets, args.host, args.port)
    return 0


#####################################################
# Reads the command line and runs the chosen command.
#
# In:  argv - the list of arguments, e.g. ["validate", "presets"];
#             left as None, argparse reads the real command line
#             (the tests pass a list instead)
# Out: the exit code returned by the command that ran
#
#####################################################
def main(argv=None):
    parser = argparse.ArgumentParser(prog="teststation")
    # Each subparser is one command word, with its own arguments.
    sub = parser.add_subparsers(dest="command", required=True)

    validate = sub.add_parser("validate", help="check preset files")
    validate.add_argument(
        "paths", nargs="*", type=Path, help="files or directories (default: presets/)"
    )
    # Remember which function handles this command.
    validate.set_defaults(func=_validate)

    serve = sub.add_parser("serve", help="run the preset picker web page")
    serve.add_argument("--presets", type=Path, default=Path("presets"))
    # 127.0.0.1 means "this machine only". Use 0.0.0.0 to allow other
    # machines on the network to open the page.
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8000)
    serve.set_defaults(func=_serve)

    args = parser.parse_args(argv)
    return args.func(args)


# True when this file is run directly, false when it is imported (as the
# tests do). sys.exit passes main's return value to the shell as the exit
# code.
if __name__ == "__main__":
    sys.exit(main())
