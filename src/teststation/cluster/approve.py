"""Local operator command. Never expose this operation to agent tools or HTTP."""
import argparse
import json
import sqlite3


def approve(database, message_id):
    with sqlite3.connect(database) as db:
        row = db.execute('SELECT body,state FROM inbox WHERE id=?', (message_id,)).fetchone()
        if not row or row[1] != 'awaiting_approval':
            raise ValueError('message is not awaiting approval')
        # Approval is bound to the immutable persisted message, not a model-provided flag.
        print(json.dumps(json.loads(row[0]), indent=2))
        if input('Approve this exact action? Type APPROVE: ') != 'APPROVE':
            raise ValueError('approval cancelled')
        db.execute('INSERT INTO approvals(message_id) VALUES (?)', (message_id,))
        db.execute("UPDATE inbox SET state='pending',error=NULL WHERE id=?", (message_id,))


def main(argv=None):
    parser = argparse.ArgumentParser(prog='teststation approve', description=__doc__)
    parser.add_argument('database')
    parser.add_argument('message_id')
    args = parser.parse_args(argv)
    approve(args.database, args.message_id)


if __name__ == '__main__':
    main()
