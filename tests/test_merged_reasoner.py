from unittest.mock import Mock

from teststation.cluster.contract import envelope
from teststation.cluster.node import Node


def test_normal_pipeline_keeps_gcp_report_dispatch_after_merge(tmp_path, monkeypatch):
    generate = Mock(return_value={'summary': 'Cloud report', 'method': 'gcp_vertex_gemini',
                                  'llm_status': 'completed', 'requires_human_review': True})
    monkeypatch.setattr('teststation.cluster.roles.build_report', generate)
    node = Node('reasoner_reporter', str(tmp_path / 'node.db'), {})
    try:
        node.receive(envelope('run', 'reasoner_reporter', {'triage': {'classification': 'pass'}}, 'triage'))
        node.tick()
        row = node.results()[0]
        assert row['state'] == 'done'
        assert row['payload']['report']['method'] == 'gcp_vertex_gemini'
        generate.assert_called_once()
        assert node.db.execute("SELECT count(*) FROM action_audit WHERE action='draft_report' AND decision='completed'").fetchone()[0] == 1
    finally:
        node.db.close()


def test_rejection_preserves_reason_without_cloud_dependency(tmp_path, monkeypatch):
    generate = Mock(side_effect=AssertionError('rejection feedback must survive cloud outage'))
    monkeypatch.setattr('teststation.cluster.roles.build_report', generate)
    node = Node('reasoner_reporter', str(tmp_path / 'node.db'), {})
    try:
        feedback = {'message_id': 'rejected-id', 'proposed_action': 'start_hardware', 'reason': 'Check probe'}
        node.receive(envelope('run', 'reasoner_reporter', {'approval_rejection': feedback}, 'executor'))
        node.tick()
        row = node.results()[0]
        assert row['state'] == 'done'
        assert row['payload']['approval_rejection'] == feedback
        assert row['payload']['report']['requires_replanning']
        assert 'Check probe' in row['payload']['report']['summary']
        generate.assert_not_called()
        assert node.db.execute("SELECT count(*) FROM action_audit WHERE action='draft_report' AND decision='completed'").fetchone()[0] == 1
    finally:
        node.db.close()
