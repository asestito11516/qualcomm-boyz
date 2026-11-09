"""Trusted dispatch boundary; request payloads never supply permissions or handlers."""
import json
import math
from pathlib import Path

from ..audit import AuditLog


class ApprovalRequired(PermissionError):
    pass


class Orchestrator:
    def __init__(self, database):
        self.db = database
        self.policy = json.loads(Path(__file__).with_name('action_policy.json').read_text())
        self.db.executescript('''
            CREATE TABLE IF NOT EXISTS action_audit (
                id INTEGER PRIMARY KEY, message_id TEXT NOT NULL, action TEXT NOT NULL,
                tier INTEGER, decision TEXT NOT NULL, created_at TEXT DEFAULT CURRENT_TIMESTAMP);
            CREATE TABLE IF NOT EXISTS approvals (
                message_id TEXT PRIMARY KEY, used INTEGER NOT NULL DEFAULT 0);
        ''')
        self.db.commit()
        # SCRUM-31: the run-level audit log (actor, run, approver), kept in
        # the same node database as the action_audit table above.
        self.audit = AuditLog(self.db)

    def record(self, message, action, tier, decision, approver=None):
        message_id = message['message_id']
        with self.db:
            self.db.execute('INSERT INTO action_audit(message_id,action,tier,decision) VALUES (?,?,?,?)',
                            (message_id, action, tier, decision))
        # The agent acting is the node role the message was sent to.
        # approver is set only for a tier 3 action a human approved.
        self.audit.record(message['run_id'], 'agent', action, decision, actor_name=message['target'],
                          tier=tier, approver=approver, message_id=message_id)

    def execute(self, message, action, arguments, handler):
        message_id = message['message_id']
        approver = None
        rule = self.policy.get(action)
        tier = rule.get('tier') if rule else None
        if type(tier) is not int or tier not in (1, 2, 3):
            self.record(message, action, tier, 'denied_unknown')
            raise PermissionError('unknown action or invalid policy')
        if tier == 2:
            bounds = rule.get('bounds', {})
            if not bounds or set(arguments) != set(bounds) or any(
                type(arguments[key]) not in (int, float) or not math.isfinite(arguments[key])
                or not limits[0] <= arguments[key] <= limits[1]
                for key, limits in bounds.items()
            ):
                self.record(message, action, tier, 'denied_bounds')
                raise PermissionError('reversible action outside policy bounds')
        if tier == 3:
            # Consume before dispatch: process loss must never authorize hardware replay.
            with self.db:
                approved = self.db.execute(
                    'UPDATE approvals SET used=1 WHERE message_id=? AND used=0', (message_id,)).rowcount
            if not approved:
                self.record(message, action, tier, 'approval_required')
                raise ApprovalRequired('local human approval required')
            # Name the human who allowed this, on every entry it leads to.
            approver = self.audit.approver_for(message_id)
        self.record(message, action, tier, 'authorized', approver)
        try:
            result = handler()
        except Exception:
            self.record(message, action, tier, 'failed', approver)
            raise
        self.record(message, action, tier, 'completed', approver)
        return result
