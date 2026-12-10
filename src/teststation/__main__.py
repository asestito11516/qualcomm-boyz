"""Command line for the whole project.

Python runs this file when the package is started with "python -m
teststation". It only reads the command and hands off to the module that
does the work; it holds no logic of its own.

    python -m teststation validate [FILES OR FOLDERS...]
    python -m teststation evaluate [FILES OR FOLDERS...] [--presets DIR] [--summary FILE]
    python -m teststation report RUN_FILE [--presets DIR] [--output FILE]
    python -m teststation review RUN_FILE --by NAME [--presets DIR]
    python -m teststation summary [RUN_FILES...] [--runs DIR] [--presets DIR] [--output FILE] [--json] [--no-ai] [--link-base URL]
    python -m teststation serve [--presets DIR] [--runs DIR] [--config DIR] [--host HOST] [--port PORT]
    python -m teststation node --role ROLE [--config FILE] [--data-dir DIR] [--limits FILE]
    python -m teststation cluster-demo
    python -m teststation health [--config FILE] [--simulated-fault FAULT]
    python -m teststation approve DATABASE MESSAGE_ID [--by NAME]
    python -m teststation audit DATABASE... [--run RUN_ID] [--approver NAME] [--output FILE]
    python -m teststation safety-demo [--limits FILE]
    python -m teststation safe-hold-demo [--data-dir DIR]
    python -m teststation parallel-station --config FILE [--host HOST] [--port PORT]
    python -m teststation parallel-batch --preset FILE [--config FILE] [--batch-id ID]
    python -m teststation capture {dump,errors} ...
"""

import argparse
import importlib
import json
import sys
from pathlib import Path

from .loader import PresetError, load_preset
from .report import build_report
from .runs import RunError, load_run, mark_reviewed, record_verdict
from .summary import build_run_summary, build_summary, to_markdown


#####################################################
# Turns the files and folders named on the command line into a list of
# files.
#
# A folder stands for every .yaml file in it; this also means the
# commands work in shells that do not expand "*.yaml" themselves
# (PowerShell).
#
# In:  paths   - the paths given on the command line, possibly empty
#      default - the folder to use when none were given
# Out: the list of files, folders expanded in file-name order
#
#####################################################
def _collect(paths, default):
    files = []
    for target in paths or [Path(default)]:
        if target.is_dir():
            files.extend(sorted(target.glob("*.yaml")))
        else:
            files.append(target)
    return files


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
    files = _collect(args.paths, "presets")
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
# Handles the "evaluate" command: decides the verdict on each run file,
# stores it in the file and prints it.
#
# In:  args - the parsed command line; args.paths is the list of files
#             and folders to evaluate (empty means runs/), and
#             args.presets is where to find the presets
# Out: the exit code: 0 if every run passed, 1 if any failed, could not
#      be evaluated, or no files were found
#
#####################################################
def _evaluate(args):
    files = _collect(args.paths, "runs")
    if not files:
        print("no run files found", file=sys.stderr)
        return 1

    bad = 0
    for path in files:
        try:
            verdict = record_verdict(path, args.presets)
        except RunError as e:
            bad += 1
            print(e, file=sys.stderr)
            continue
        print(f"{path}: {verdict['result'].upper()}")
        if verdict["result"] == "failed":
            bad += 1
            print(f"  tagged {verdict['tag']}: {verdict['tag_reason']}" if verdict.get("tag")
                  else f"  untagged: {verdict['tag_reason']}")
        # Under a failed run, one line per step that let it down. A failed
        # verdict is a result, not an error, so it goes to stdout.
        for step in verdict["steps"]:
            if step["status"] == "failed":
                line = f"expected {step.get('expected', '?')}, got {step['actual']} at {step['time']}"
            elif step["status"] == "missing":
                line = f"expected {step.get('expected', 'a reading')}, but no reading was recorded"
            else:
                continue
            if step.get("note") and step["status"] == "failed":
                line += f" ({step['note']})"
            print(f"  {step['step']} ({step['measure']}): {line}")
    # The batch is done; write the lead's summary straight away.
    if args.summary is not None:
        # Covers every run in the batch's folder, not only this batch.
        _write_summary(build_summary(files[0].parent, args.presets), args.summary, json_out=False, link_base=None)
    return 1 if bad else 0


#####################################################
# Writes a summary to a file, or prints it when path is None.
#
# In:  summary   - from summary.build_summary
#      path      - the file to write, or None
#      json_out  - write JSON instead of Markdown
#      link_base - the web app's address for links, or None
#
#####################################################
def _write_summary(summary, path, json_out, link_base):
    text = json.dumps(summary, indent=2) + "\n" if json_out else to_markdown(summary, link_base)
    if path is None:
        print(text, end="")
    else:
        path.write_text(text, encoding="utf-8")
        print(f"summary ({summary['readiness']['label']}, {summary['generation_seconds']} s) written to {path}")


#####################################################
# Handles the "summary" command: a plain-language summary across every
# run, for an engineering lead (summary.py).
#
# In:  args - the parsed command line
# Out: the exit code: 0 when ready, 1 otherwise, so a script can gate on it
#
#####################################################
def _summary(args):
    # Run files named: one plain-language summary per run instead.
    if args.files:
        results, bad = [], 0
        for path in args.files:
            try:
                run, preset = load_run(path, args.presets)
            except RunError as e:
                print(e, file=sys.stderr)
                bad += 1
                continue
            results.append(build_run_summary(path.name, run, preset, use_ai=not args.no_ai))
        if args.json:
            text = json.dumps(results, indent=2) + "\n"
        else:
            text = "".join(f"## {r['file']}\n\n{r['narrative']}\n\n" for r in results)
        if args.output is None:
            print(text, end="")
        else:
            args.output.write_text(text, encoding="utf-8")
        return 1 if bad else 0
    summary = build_summary(args.runs, args.presets, use_ai=not args.no_ai)
    _write_summary(summary, args.output, args.json, args.link_base)
    return 0 if summary["readiness"]["level"] == "ready" else 1


#####################################################
# Handles the "report" command: writes one run's failure report as
# Markdown, to a file or to the screen.
#
# In:  args - the parsed command line; args.path is the run file,
#             args.presets is where to find the presets, and
#             args.output is the file to write (None means print it)
# Out: the exit code: 0 if the report was written, 1 if the run file
#      could not be loaded
#
#####################################################
def _report(args):
    try:
        run, preset = load_run(args.path, args.presets)
    except RunError as e:
        print(e, file=sys.stderr)
        return 1
    text = build_report(args.path.as_posix(), run, preset)
    if args.output is None:
        print(text, end="")
    else:
        # Written by Python rather than with ">" so it is always UTF-8, even
        # in PowerShell.
        args.output.write_text(text, encoding="utf-8")
        print(f"{args.path}: report written to {args.output}")
    return 0


#####################################################
# Handles the "review" command: marks one run's failure report as
# reviewed, so it is no longer a draft.
#
# In:  args - the parsed command line; args.path is the run file,
#             args.by is the reviewer's name, and args.presets is where
#             to find the presets
# Out: the exit code: 0 if the review was stored, 1 if the run file
#      could not be loaded
#
#####################################################
def _review(args):
    try:
        review = mark_reviewed(args.path, args.by, args.presets)
    except RunError as e:
        print(e, file=sys.stderr)
        return 1
    print(f"{args.path}: reviewed by {review.by}")
    return 0


#####################################################
# Handles the "serve" command: starts the web app and runs until
# Ctrl+C.
#
# In:  args - the parsed command line; uses args.presets, args.runs,
#             args.config, args.host and args.port
# Out: the exit code, always 0
#
#####################################################
def _serve(args):
    # Imported here rather than at the top so "validate" does not load the
    # web server code it never uses.
    from .server import serve

    serve(args.presets, args.host, args.port, runs_dir=args.runs, config_dir=args.config)
    return 0


# Commands that belong to another part of the project, and the module whose
# main() runs each one. Everything after the command word is passed on, so
# "teststation node --help" shows the node's own options.
DELEGATED = {
    "faults": ("faults", "generate simulated readings and list the fault catalog"),
    "start": ("cluster.launcher", "start the local peers and connected web app in one terminal"),
    "peer": ("cluster.mesh", "run a replicated peer for both networking workflows"),
    "distributed-demo": ("cluster.mesh_demo", "recordable failover and role reassignment demo"),
    "station": ("cluster.station", "run a networked batch station"),
    "coordinator": ("cluster.coordinator", "discover stations and coordinate parallel batches"),
    "protocol-test": ("cluster.protocol_test", "test the station protocol over real TCP and save a run log"),
    "classifier-suite": ("cluster.evaluation", "score classifier cases against ground truth"),
    "node": ("cluster.node", "run one UNO Q node role"),
    "cluster-demo": ("cluster.demo", "launch four local nodes and check delivery and restarts"),
    "health": ("cluster.health", "check the station is healthy enough to start a run"),
    "approve": ("cluster.approve", "operator approval of a tier 3 action from a local shell"),
    "audit": ("audit", "export the audit log of agent actions and approvals as CSV"),
    "safety-demo": ("safety.demo", "interactive station safety limits demo"),
    "safe-hold-demo": ("safe_hold.demo", "interactive Safe-Hold latch and human release demo"),
    "parallel-station": ("parallel.station", "run a lightweight HTTP station for parallel batches"),
    "parallel-batch": ("parallel.coordinator", "run one preset on every parallel station at once"),
    "capture": ("capture.__main__", "dump raw node output or show ingestion errors"),
}


#####################################################
# Runs a command that lives in another module.
#
# In:  name - the command word, a key of DELEGATED
#      rest - the arguments after it, given to the module's main()
# Out: the exit code, 0 unless the module's main() returns one
#
#####################################################
def _delegate(name, rest):
    module = importlib.import_module(f".{DELEGATED[name][0]}", __package__)
    return module.main(rest) or 0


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

    evaluate = sub.add_parser("evaluate", help="decide and store the verdict on run files")
    evaluate.add_argument(
        "paths", nargs="*", type=Path, help="files or directories (default: runs/)"
    )
    evaluate.add_argument("--presets", type=Path, default=Path("presets"))
    evaluate.add_argument("--summary", type=Path, metavar="FILE",
                          help="after the batch, write the lead's summary (Markdown) here")
    evaluate.set_defaults(func=_evaluate)

    report = sub.add_parser("report", help="write a run's failure report as Markdown")
    report.add_argument("path", type=Path, help="the run file")
    report.add_argument("--presets", type=Path, default=Path("presets"))
    report.add_argument("--output", "-o", type=Path, help="file to write (default: print it)")
    report.set_defaults(func=_report)

    review = sub.add_parser("review", help="mark a run's failure report as reviewed")
    review.add_argument("path", type=Path, help="the run file")
    review.add_argument("--by", required=True, help="the reviewer's name")
    review.add_argument("--presets", type=Path, default=Path("presets"))
    review.set_defaults(func=_review)

    summary = sub.add_parser("summary", help="plain-language summary across every run, for a lead")
    summary.add_argument("files", nargs="*", type=Path, metavar="RUN_FILE",
                         help="summarise these runs one by one instead of all runs together")
    summary.add_argument("--runs", type=Path, default=Path("runs"))
    summary.add_argument("--presets", type=Path, default=Path("presets"))
    summary.add_argument("--output", "-o", type=Path, help="file to write (default: print it)")
    summary.add_argument("--json", action="store_true", help="write JSON instead of Markdown")
    summary.add_argument("--no-ai", action="store_true", help="do not call Gemini even if GCP_API_KEY is set")
    summary.add_argument("--link-base", metavar="URL",
                         help="web app address for links, e.g. http://lab-pc:8000 (default: link run files)")
    summary.set_defaults(func=_summary)

    serve = sub.add_parser("serve", help="run the web app (presets, runs, stations, cluster)")
    serve.add_argument("--presets", type=Path, default=Path("presets"))
    serve.add_argument("--runs", type=Path, default=Path("runs"))
    serve.add_argument(
        "--config", type=Path, default=Path("config"), help="folder with cluster.json and stations/"
    )
    # 127.0.0.1 means "this machine only". Use 0.0.0.0 to allow other
    # machines on the network to open the page.
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8000)
    serve.set_defaults(func=_serve)

    # Listed here only so "teststation --help" shows them; main() hands
    # them to their module before this parser sees their arguments.
    for name, (_, help_text) in DELEGATED.items():
        sub.add_parser(name, help=help_text)

    if argv is None:
        argv = sys.argv[1:]
    if argv and argv[0] in DELEGATED:
        return _delegate(argv[0], argv[1:])

    args = parser.parse_args(argv)
    return args.func(args)


# True when this file is run directly, false when it is imported (as the
# tests do). sys.exit passes main's return value to the shell as the exit
# code.
if __name__ == "__main__":
    sys.exit(main())
