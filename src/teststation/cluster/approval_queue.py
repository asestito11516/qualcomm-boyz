"""Durable operator queue. Decisions are local-only; agents cannot grant approval."""
import json
import uuid

from .contract import envelope, validate


class ApprovalQueue:
    def __init__(self, db):
        self.db = db
        db.execute("""CREATE TABLE IF NOT EXISTS approval_queue (
            message_id TEXT PRIMARY KEY, proposal TEXT NOT NULL,
            parameters TEXT NOT NULL, rationale TEXT NOT NULL,
            evidence TEXT NOT NULL, risk_tier INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending', reason TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            decided_at TEXT)""")
        db.commit()

    def enqueue(self, message, action, arguments, tier):
        payload = message['payload']
        rationale = payload.get('rationale', 'Policy requires human review for this action.')
        evidence = payload.get('evidence_links', [])
        if not isinstance(rationale, str) or not rationale.strip():
            raise ValueError('rationale must be non-empty text')
        if not isinstance(evidence, list) or any(not isinstance(link, str) or not link.strip() for link in evidence):
            raise ValueError('evidence_links must be a list of non-empty strings')
        with self.db:
            self.db.execute("""INSERT OR IGNORE INTO approval_queue
                (message_id,proposal,parameters,rationale,evidence,risk_tier)
                VALUES (?,?,?,?,?,?)""", (message['message_id'], action,
                json.dumps(arguments, allow_nan=False), rationale, json.dumps(evidence), tier))

    def items(self):
        cursor = self.db.execute('SELECT * FROM approval_queue ORDER BY rowid')
        rows = [dict(zip([column[0] for column in cursor.description], row)) for row in cursor.fetchall()]
        for row in rows:
            row['parameters'] = json.loads(row['parameters'])
            row['evidence'] = json.loads(row['evidence'])
        return rows

    def decide(self, message_id, decision, *, reason=None, parameters=None, expected_parameters=None):
        if decision not in ('approve', 'reject', 'edit'):
            raise ValueError('unknown decision')
        if decision == 'reject' and (not isinstance(reason, str) or not reason.strip()):
            raise ValueError('rejection reason is required')
        if decision == 'edit' and not isinstance(parameters, dict):
            raise ValueError('parameters must be an object')
        # Serialize concurrent operators and make decision + route atomic.
        self.db.execute('BEGIN IMMEDIATE')
        try:
            row = self.db.execute("""SELECT q.proposal,q.parameters,q.rationale,q.evidence,q.risk_tier,i.body
                FROM approval_queue q JOIN inbox i ON i.id=q.message_id
                WHERE q.message_id=? AND q.status='pending' AND i.state='awaiting_approval'""",
                (message_id,)).fetchone()
            if not row:
                raise ValueError('message is not awaiting approval')
            if expected_parameters is not None and json.loads(row[1]) != expected_parameters:
                raise ValueError('parameters changed during review; review the item again')
            message = json.loads(row[5])
            if decision == 'edit':
                message['payload']['arguments'] = parameters
                validate(message)
                self.db.execute('UPDATE approval_queue SET parameters=? WHERE message_id=?',
                                (json.dumps(parameters, allow_nan=False), message_id))
            else:
                if decision == 'approve':
                    self.db.execute('INSERT OR REPLACE INTO approvals(message_id,used) VALUES (?,0)', (message_id,))
                    self.db.execute("UPDATE inbox SET state='pending',error=NULL WHERE id=?", (message_id,))
                else:
                    outgoing = envelope(message['run_id'], 'reasoner_reporter', {
                        'approval_rejection': {'message_id': message_id, 'proposed_action': row[0],
                            'parameters': json.loads(row[1]), 'rationale': row[2],
                            'evidence_links': json.loads(row[3]), 'risk_tier': row[4], 'reason': reason.strip()}
                    }, source='executor', message_id=str(uuid.uuid5(uuid.NAMESPACE_URL, message_id + ':rejected')))
                    self.db.execute('INSERT INTO outbox(id,body) VALUES (?,?)',
                                    (outgoing['message_id'], json.dumps(outgoing)))
                    self.db.execute("UPDATE inbox SET state='rejected',error=? WHERE id=?", (reason.strip(), message_id))
                self.db.execute("""UPDATE approval_queue SET status=?,reason=?,decided_at=CURRENT_TIMESTAMP
                    WHERE message_id=?""", ('approved' if decision == 'approve' else 'rejected', reason, message_id))
            self.db.execute('INSERT INTO action_audit(message_id,action,tier,decision) VALUES (?,?,?,?)',
                            (message_id, row[0], row[4], 'operator_' + decision))
            self.db.commit()
        except Exception:
            self.db.rollback()
            raise

    def apply_parameters(self, message):
        row = self.db.execute('SELECT parameters FROM approval_queue WHERE message_id=?',
                              (message['message_id'],)).fetchone()
        if row:
            message['payload']['arguments'] = json.loads(row[0])
        return message


def main(argv=None):
    import argparse
    import sqlite3
    parser = argparse.ArgumentParser(prog='teststation approval-queue', description=__doc__)
    parser.add_argument('database')
    sub = parser.add_subparsers(dest='command', required=True)
    sub.add_parser('list')
    for command in ('approve', 'reject', 'edit'):
        cmd = sub.add_parser(command)
        cmd.add_argument('message_id')
        if command == 'reject':
            cmd.add_argument('--reason', required=True)
        if command == 'edit':
            cmd.add_argument('--parameters', required=True, type=json.loads)
    args = parser.parse_args(argv)
    with sqlite3.connect(args.database) as db:
        queue = ApprovalQueue(db)
        if args.command == 'list':
            print(json.dumps(queue.items(), indent=2))
        else:
            queue.decide(args.message_id, args.command, reason=getattr(args, 'reason', None),
                         parameters=getattr(args, 'parameters', None))
