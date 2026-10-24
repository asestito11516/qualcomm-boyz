import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from teststation.cluster.contract import envelope
from teststation.cluster.node import Node
from teststation.cluster.orchestrator import ApprovalRequired


class PermissionTests(unittest.TestCase):
    def setUp(self):
        scratch = Path(__file__).resolve().parent / "data"
        scratch.mkdir(exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(dir=scratch)
        self.path = str(Path(self.temp.name) / 'node.sqlite3')
        self.node = Node('executor', self.path, {})
        self.addCleanup(self.temp.cleanup)
        self.addCleanup(lambda: self.node.db.close())

    def test_llm_hardware_request_cannot_self_approve(self):
        message = envelope('llm-run', 'executor', {
            'action': 'start_hardware', 'tier': 1, 'approved': True,
            'arguments': {}, 'approval': {'approved': True}})
        self.node.receive(message)
        self.node.tick()
        self.assertEqual(self.node.results()[0]['state'], 'awaiting_approval')
        adapter = Mock()
        with self.assertRaises(ApprovalRequired):
            self.node.orchestrator.execute(message, 'start_hardware', {}, adapter)
        adapter.assert_not_called()
        self.assertEqual(self.node.db.execute('SELECT count(*) FROM outbox').fetchone()[0], 0)

    def test_approval_is_exact_and_consumed_before_execution(self):
        message = envelope('run', 'executor', {'action': 'start_hardware'})
        other = envelope('other', 'executor', {})
        self.node.db.execute('INSERT INTO approvals(message_id) VALUES (?)', (message['message_id'],))
        self.node.db.commit()
        adapter = Mock(return_value='ok')
        with self.assertRaises(ApprovalRequired):
            self.node.orchestrator.execute(other, 'start_hardware', {}, adapter)
        self.assertEqual(self.node.orchestrator.execute(message, 'start_hardware', {}, adapter), 'ok')
        self.node.db.close()
        self.node = Node('executor', self.path, {})
        with self.assertRaises(ApprovalRequired):
            self.node.orchestrator.execute(message, 'start_hardware', {}, adapter)
        adapter.assert_called_once()

    def test_reversible_bounds_and_audit(self):
        for value, expected in ((3.3, 'done'), (6, 'error'), (True, 'error')):
            self.node.receive(envelope(str(value), 'executor', {
                'action': 'set_simulated_voltage', 'arguments': {'voltage_v': value}}))
            self.node.tick()
            self.assertEqual(self.node.results()[-1]['state'], expected)
        decisions = [row[0] for row in self.node.db.execute('SELECT decision FROM action_audit')]
        self.assertIn('completed', decisions)
        self.assertEqual(decisions.count('denied_bounds'), 2)

    def test_unknown_action_fails_closed(self):
        adapter = Mock()
        with self.assertRaises(PermissionError):
            self.node.orchestrator.execute(envelope('run', 'executor', {}), 'shell', {}, adapter)
        adapter.assert_not_called()


if __name__ == '__main__':
    unittest.main()

