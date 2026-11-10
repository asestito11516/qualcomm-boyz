"""Append-only audit log of agent actions, human decisions and approvers.

Every entry answers "who did what, how risky was it, what happened, and
who allowed it":

    ts          when it happened, UTC, e.g. 2026-11-08T17:58:08.768Z
    run_id      the test run it belongs to
    actor       "agent" or "human"
    actor_name  which agent (node role, e.g. "executor") or which person
    action      the action name, e.g. "start_hardware", "retry", "safe_hold"
    tier        the action's risk tier from cluster/action_policy.json
                (1, 2 or 3), empty when the action has no tier
    outcome     what happened, e.g. "authorized", "completed", "approved",
                "failed", or a run-state change such as "triage -> retry"
    approver    the person who approved it, empty if nobody had to
    message_id  the cluster message it belongs to, empty if none

Entries live in an "audit_log" table in a SQLite database. On a node that
is the node's own database, so the entry is stored next to the action it
describes. The table refuses UPDATE and DELETE, so once an entry is
written it cannot be changed or removed through SQLite.

Who writes entries:

    cluster/orchestrator.py  every tier check, execution and failure
    cluster/approve.py       every human approval of a tier 3 action
    run_state/machine.py     every run-state change, including retries,
                             approvals and safe-holds, when given a log

Read the log, filtered by run and/or approver, as CSV:

    teststation audit DATABASE [DATABASE ...] [--run RUN_ID]
                      [--approver NAME] [--output FILE]

Several databases (one per node) are merged into one list by time.
"""

import argparse
import csv
import io
import sqlite3
import sys
from contextlib import nullcontext
from datetime import datetime, timezone
from pathlib import Path

# The columns of an entry, in the order they are stored and exported.
COLUMNS = (
    "ts", "run_id", "actor", "actor_name", "action",
    "tier", "outcome", "approver", "message_id",
)

# Who can act. An agent is any node role; a human is an operator.
ACTORS = ("agent", "human")

# The table, plus two triggers that make it append-only: any UPDATE or
# DELETE on it is aborted with an error, so entries cannot be edited or
# removed after they are written.
SCHEMA = """
CREATE TABLE IF NOT EXISTS audit_log (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    ts          TEXT    NOT NULL,
    run_id      TEXT,
    actor       TEXT    NOT NULL CHECK (actor IN ('agent', 'human')),
    actor_name  TEXT,
    action      TEXT    NOT NULL,
    tier        INTEGER,
    outcome     TEXT    NOT NULL,
    approver    TEXT,
    message_id  TEXT
);
CREATE INDEX IF NOT EXISTS idx_audit_log_run ON audit_log (run_id);
CREATE INDEX IF NOT EXISTS idx_audit_log_approver ON audit_log (approver);
CREATE TRIGGER IF NOT EXISTS audit_log_no_update BEFORE UPDATE ON audit_log
BEGIN SELECT RAISE(ABORT, 'audit log is append-only'); END;
CREATE TRIGGER IF NOT EXISTS audit_log_no_delete BEFORE DELETE ON audit_log
BEGIN SELECT RAISE(ABORT, 'audit log is append-only'); END;
"""


#####################################################
# The current time as text, in UTC with milliseconds, e.g.
# "2026-11-08T17:58:08.768Z". The fixed format means sorting the text
# also sorts by time, which is how entries from several databases are
# merged.
#
# In:  nothing
# Out: the timestamp text
#
#####################################################
def now():
    stamp = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
    return stamp.replace("+00:00", "Z")


class AuditLog:
    """The audit_log table in one SQLite database.

    Takes an open sqlite3 connection, the same way the cluster's
    Orchestrator does, so a node keeps its audit entries in its own
    database. Creates the table on first use.
    """

    #####################################################
    # Makes sure the table and its append-only triggers exist.
    #
    # In:  db - an open sqlite3 connection
    # Out: nothing
    #
    #####################################################
    def __init__(self, db):
        self.db = db
        self.db.executescript(SCHEMA)
        self.db.commit()

    #####################################################
    # Adds one entry and commits it straight away, so it survives a crash
    # right after. Set commit=False to include it in the caller's transaction.
    #
    # In:  run_id     - the run the entry belongs to (None if unknown)
    #      actor      - "agent" or "human"
    #      action     - the action name
    #      outcome    - what happened
    #      actor_name - which agent or person acted (optional)
    #      tier       - the action's risk tier, 1-3 (optional)
    #      approver   - the person who approved it (optional)
    #      message_id - the cluster message it belongs to (optional)
    # Out: nothing; raises ValueError if actor is not "agent" or "human"
    #
    #####################################################
    def record(self, run_id, actor, action, outcome, *, actor_name=None,
               tier=None, approver=None, message_id=None, commit=True):
        if actor not in ACTORS:
            raise ValueError(f"actor must be one of {ACTORS}, not {actor!r}")
        with self.db if commit else nullcontext():
            self.db.execute(
                "INSERT INTO audit_log (" + ", ".join(COLUMNS) + ")"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (now(), run_id, actor, actor_name, action,
                 tier, outcome, approver, message_id),
            )

    #####################################################
    # Finds who approved a cluster message, so the actions that approval
    # allowed can be logged with the approver's name too. Filtering by
    # approver then shows both the approval and what it led to.
    #
    # In:  message_id - the cluster message
    # Out: the name of the person who last approved it, or None
    #
    #####################################################
    def approver_for(self, message_id):
        row = self.db.execute(
            "SELECT approver FROM audit_log"
            " WHERE message_id = ? AND actor = 'human' AND outcome = 'approved'"
            " ORDER BY id DESC LIMIT 1",
            (message_id,),
        ).fetchone()
        return row[0] if row else None

    #####################################################
    # Reads entries, oldest first, optionally only one run's and/or only
    # one approver's.
    #
    # In:  run_id   - only entries of this run (None means every run)
    #      approver - only entries this person approved (None means all)
    # Out: a list of dicts, one per entry, with the keys in COLUMNS
    #
    #####################################################
    def entries(self, run_id=None, approver=None):
        sql = "SELECT " + ", ".join(COLUMNS) + " FROM audit_log WHERE 1=1"
        params = []
        if run_id is not None:
            sql += " AND run_id = ?"
            params.append(run_id)
        if approver is not None:
            sql += " AND approver = ?"
            params.append(approver)
        rows = self.db.execute(sql + " ORDER BY id", params).fetchall()
        return [dict(zip(COLUMNS, row)) for row in rows]


#####################################################
# Turns entries into CSV text, with a header row. Empty values (None)
# become empty cells.
#
# In:  entries - a list of dicts as returned by AuditLog.entries
# Out: the CSV text
#
#####################################################
def to_csv(entries):
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=COLUMNS, lineterminator="\n")
    writer.writeheader()
    writer.writerows(entries)
    return out.getvalue()


#####################################################
# Handles the "audit" command: reads the audit log from one or more
# databases, filters it, and prints it or writes it to a file as CSV.
#
# In:  argv - the arguments after "audit"; None reads the real command
#             line
# Out: the exit code: 0 if the CSV was written, 1 if a database file does
#      not exist
#
#####################################################
def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="teststation audit",
        description="Export the audit log of agent actions and approvals as CSV.",
    )
    parser.add_argument("databases", nargs="+", type=Path,
                        help="node databases, e.g. data/nodes/executor.sqlite3")
    parser.add_argument("--run", help="only this run's entries")
    parser.add_argument("--approver", help="only entries this person approved")
    parser.add_argument("--output", "-o", type=Path, help="CSV file to write (default: print it)")
    args = parser.parse_args(argv)

    entries = []
    for path in args.databases:
        # Checked first, because sqlite3.connect would quietly create an
        # empty database for a mistyped path.
        if not path.is_file():
            print(f"{path}: no such database", file=sys.stderr)
            return 1
        db = sqlite3.connect(path)
        try:
            entries += AuditLog(db).entries(args.run, args.approver)
        finally:
            db.close()
    # Merge the databases into one timeline. sorted() keeps entries with
    # the same timestamp in the order they were read.
    entries.sort(key=lambda entry: entry["ts"])

    text = to_csv(entries)
    if args.output is None:
        print(text, end="")
    else:
        # Written by Python rather than with ">" so it is always UTF-8, even
        # in PowerShell. newline="" stops Windows doubling the line ends.
        with args.output.open("w", encoding="utf-8", newline="") as stream:
            stream.write(text)
        print(f"{len(entries)} audit entries written to {args.output}")
    return 0
