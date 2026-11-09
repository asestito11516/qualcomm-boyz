"""Local operator command. Never expose this operation to agent tools or HTTP."""
import argparse
import getpass
import json
import sqlite3

from ..audit import AuditLog


def approve(database, message_id, by=None):
    # by is the approver's name for the audit log; defaults to the
    # logged-in user of this (trusted, local) shell.
    by = by or getpass.getuser()
    with sqlite3.connect(database) as db:
        # Created before the approval below so its table setup does not
        # commit the approval half-done.
        audit = AuditLog(db)
        row = db.execute('SELECT body,state FROM inbox WHERE id=?', (message_id,)).fetchone()
        if not row or row[1] != 'awaiting_approval':
            raise ValueError('message is not awaiting approval')
        # Approval is bound to the immutable persisted message, not a model-provided flag.
        message = json.loads(row[0])
        print(json.dumps(message, indent=2))
        if input('Approve this exact action? Type APPROVE: ') != 'APPROVE':
            raise ValueError('approval cancelled')
        db.execute('INSERT INTO approvals(message_id) VALUES (?)', (message_id,))
        db.execute("UPDATE inbox SET state='pending',error=NULL WHERE id=?", (message_id,))
        # SCRUM-31: the human decision, in the same commit as the approval.
        # Only tier 3 actions wait for approval, so the tier is always 3.
        audit.record(message['run_id'], 'human', message['payload'].get('action', 'simulate_dut'), 'approved',
                     actor_name=by, tier=3, approver=by, message_id=message_id)


def main(argv=None):
    parser = argparse.ArgumentParser(prog='teststation approve', description=__doc__)
    parser.add_argument('database')
    parser.add_argument('message_id')
    parser.add_argument('--by', help="the approver's name for the audit log (default: the logged-in user)")
    args = parser.parse_args(argv)
    approve(args.database, args.message_id, args.by)


if __name__ == '__main__':
    main()
