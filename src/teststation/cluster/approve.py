"""Human approval of a tier 3 action. Never expose this to agent tools.

Two ways in, both ending in grant() below:

    teststation approve DB MESSAGE_ID    a local operator shell; the
                                         operator types APPROVE
    the dashboard's Approve button       POST /approve on the executor, via
                                         the web server; see DashboardApproval

The dashboard way has no login or code: anything that can reach the web
server or the executor can approve. Keep both on a trusted lab network, and
set TESTSTATION_DASHBOARD_APPROVAL=0 on the executor to turn it off.
"""
import argparse
import getpass
import hashlib
import hmac
import json
import os
import re
import sqlite3

from ..audit import AuditLog

# Set to 0 (or off/false/no) on the executor to turn dashboard approval off.
SWITCH_ENV = "TESTSTATION_DASHBOARD_APPROVAL"
# The approver recorded when the dashboard does not name one.
DASHBOARD_APPROVER = "dashboard operator"
# What an approver's name may look like in the audit log.
_NAME = re.compile(r"[A-Za-z][A-Za-z0-9 ._-]{0,63}")


#####################################################
# A fingerprint of the persisted request, so an approval from the
# dashboard is bound to exactly what the operator was shown.
#
# In:  body - the inbox row's body text
# Out: its SHA-256 as hex
#
#####################################################
def request_digest(body):
    return hashlib.sha256(body.encode()).hexdigest()


#####################################################
# Grants one approval: the shared step of the shell and dashboard ways.
#
# In:  db          - the executor's database connection
#      message_id  - the message awaiting approval
#      by          - the approver's name, for the audit log
#      expected    - the request_digest the approver saw (None: not checked)
#      via         - "shell" or "dashboard", shown in the audit log
#      confirm     - called with the message before granting; return False
#                    to cancel (the shell asks the operator to type APPROVE)
# Out: the approved message; raises ValueError if it cannot be approved
#
#####################################################
def grant(db, message_id, by, expected=None, via="shell", confirm=None):
    with db:
        # Created before the approval below so its table setup does not
        # commit the approval half-done.
        audit = AuditLog(db)
        row = db.execute('SELECT body,state FROM inbox WHERE id=?', (message_id,)).fetchone()
        if not row or row[1] != 'awaiting_approval':
            raise ValueError('message is not awaiting approval')
        if expected is not None and not hmac.compare_digest(request_digest(row[0]), expected):
            raise ValueError('the request changed since it was shown; review it again')
        # Approval is bound to the immutable persisted message, not a model-provided flag.
        message = json.loads(row[0])
        if confirm is not None and not confirm(message):
            raise ValueError('approval cancelled')
        db.execute('INSERT INTO approvals(message_id) VALUES (?)', (message_id,))
        db.execute("UPDATE inbox SET state='pending',error=NULL WHERE id=?", (message_id,))
        # SCRUM-31: the human decision, in the same commit as the approval.
        # Only tier 3 actions wait for approval, so the tier is always 3.
        audit.record(message['run_id'], 'human', message['payload'].get('action', 'simulate_dut'), 'approved',
                     actor_name=by if via == "shell" else f"{by} (via {via})", tier=3, approver=by,
                     message_id=message_id)
    return message


def approve(database, message_id, by=None):
    # by is the approver's name for the audit log; defaults to the
    # logged-in user of this (trusted, local) shell.
    by = by or getpass.getuser()

    def confirm(message):
        print(json.dumps(message, indent=2))
        return input('Approve this exact action? Type APPROVE: ') == 'APPROVE'

    with sqlite3.connect(database) as db:
        grant(db, message_id, by, confirm=confirm)


class ApprovalRefused(Exception):
    """Why a dashboard approval was refused, with the HTTP status to send."""

    def __init__(self, status, reason):
        super().__init__(reason)
        self.status = status


#####################################################
# Dashboard approval on the executor: one click on the dashboard's
# Approve button. On unless TESTSTATION_DASHBOARD_APPROVAL=0.
#
# The request must carry the fingerprint (request_digest) of what the
# dashboard showed, so a request that changed since is not approved.
#
#####################################################
class DashboardApproval:
    def __init__(self, enabled=None):
        if enabled is None:
            enabled = os.environ.get(SWITCH_ENV, "1").strip().lower() not in ("0", "off", "false", "no")
        self.enabled = enabled

    def approve(self, db, request):
        if not self.enabled:
            raise ApprovalRefused(403, f"dashboard approval is off on this executor ({SWITCH_ENV}=0); "
                                       "use teststation approve")
        if not isinstance(request, dict):
            raise ApprovalRefused(400, "expected a JSON object")
        message_id, expected = request.get("message_id"), request.get("request_sha256")
        if not isinstance(message_id, str) or not isinstance(expected, str):
            raise ApprovalRefused(400, "message_id and request_sha256 are required")
        by = request.get("by") or DASHBOARD_APPROVER
        if not isinstance(by, str) or not _NAME.fullmatch(by.strip()):
            raise ApprovalRefused(400, "approver name may only use letters, digits, spaces, . _ -")
        try:
            return grant(db, message_id, by.strip(), expected=expected, via="dashboard")
        except ValueError as exc:
            raise ApprovalRefused(409, str(exc)) from None


def main(argv=None):
    parser = argparse.ArgumentParser(prog='teststation approve', description=__doc__.split("\n")[0])
    parser.add_argument('database')
    parser.add_argument('message_id')
    parser.add_argument('--by', help="the approver's name for the audit log (default: the logged-in user)")
    args = parser.parse_args(argv)
    approve(args.database, args.message_id, args.by)


if __name__ == '__main__':
    main()
