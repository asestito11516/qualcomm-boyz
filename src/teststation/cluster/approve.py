"""Local operator command. Never expose this operation to agent tools or HTTP."""
import argparse
import json
import sqlite3

from .approval_queue import ApprovalQueue


def approve(database, message_id):
    with sqlite3.connect(database) as db:
        row = db.execute('SELECT body,state FROM inbox WHERE id=?', (message_id,)).fetchone()
        if not row or row[1] != 'awaiting_approval':
            raise ValueError('message is not awaiting approval')
        # Approval is bound to the immutable persisted message, not a model-provided flag.
        queue = ApprovalQueue(db)
        message = queue.apply_parameters(json.loads(row[0]))
        print(json.dumps(message, indent=2))
        if input('Approve this exact action? Type APPROVE: ') != 'APPROVE':
            raise ValueError('approval cancelled')
        queue.decide(message_id, 'approve', expected_parameters=message['payload'].get('arguments', {}))


def main(argv=None):
    parser = argparse.ArgumentParser(prog='teststation approve', description=__doc__)
    parser.add_argument('database')
    parser.add_argument('message_id')
    args = parser.parse_args(argv)
    approve(args.database, args.message_id)


if __name__ == '__main__':
    main()
