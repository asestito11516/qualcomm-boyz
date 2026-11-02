import json
from unittest.mock import Mock

import pytest

from teststation.cluster.approval_queue import ApprovalQueue, main
from teststation.cluster.contract import envelope
from teststation.cluster.node import Node
from teststation.cluster.orchestrator import ApprovalRequired


@pytest.fixture
def executor(tmp_path):
    node = Node('executor', str(tmp_path / 'executor.db'), {})
    yield node
    node.db.close()


def pending(node):
    message = envelope('run-26', 'executor', {
        'action': 'start_hardware', 'arguments': {'duration': 10},
        'rationale': 'Confirm DUT response', 'evidence_links': ['runs/failure.yaml']})
    node.receive(message)
    node.tick()
    return message


def test_queue_survives_restart_without_execution(executor):
    message = pending(executor)
    queue = ApprovalQueue(executor.db)
    item = queue.items()[0]
    assert item['proposal'] == 'start_hardware'
    assert item['rationale'] == 'Confirm DUT response'
    assert item['evidence'] == ['runs/failure.yaml']
    assert item['risk_tier'] == 3
    assert item['status'] == 'pending'
    executor.tick()
    assert executor.results()[0]['state'] == 'awaiting_approval'
    assert executor.db.execute('SELECT count(*) FROM outbox').fetchone()[0] == 0
    assert ApprovalQueue(executor.db).items() == queue.items()
    handler = Mock()
    with pytest.raises(ApprovalRequired):
        executor.orchestrator.execute(message, 'start_hardware', {}, handler)
    handler.assert_not_called()


def test_edit_stays_pending_and_approval_is_single_use(executor):
    message = pending(executor)
    queue = executor.orchestrator.queue
    queue.decide(message['message_id'], 'edit', parameters={'duration': 5})
    executor.tick()
    assert executor.results()[0]['state'] == 'awaiting_approval'
    assert queue.items()[0]['parameters'] == {'duration': 5}
    # Original envelope is preserved for duplicate detection.
    assert executor.receive(message)['duplicate']
    queue.decide(message['message_id'], 'approve')
    effective = queue.apply_parameters(json.loads(executor.db.execute('SELECT body FROM inbox').fetchone()[0]))
    assert effective['payload']['arguments'] == {'duration': 5}
    handler = Mock(return_value='done')
    assert executor.orchestrator.execute(effective, 'start_hardware', effective['payload']['arguments'], handler) == 'done'
    with pytest.raises(ApprovalRequired):
        executor.orchestrator.execute(effective, 'start_hardware', {}, handler)
    handler.assert_called_once()
    with pytest.raises(ValueError):
        queue.decide(message['message_id'], 'edit', parameters={})


def test_rejection_reason_and_route_are_durable(executor, tmp_path):
    message = pending(executor)
    queue = executor.orchestrator.queue
    for reason in (None, '', '  '):
        with pytest.raises(ValueError, match='reason'):
            queue.decide(message['message_id'], 'reject', reason=reason)
    assert executor.results()[0]['state'] == 'awaiting_approval'
    queue.decide(message['message_id'], 'reject', reason='Check the probe first')
    executor.tick()  # No peer configured: route must stay queued for retry.
    body, delivered = executor.db.execute('SELECT body,delivered FROM outbox').fetchone()
    assert delivered == 0
    assert executor.results()[0]['state'] == 'rejected'
    assert queue.items()[0]['reason'] == 'Check the probe first'
    with pytest.raises(ValueError):
        queue.decide(message['message_id'], 'approve')
    reasoner = Node('reasoner_reporter', str(tmp_path / 'reasoner.db'), {})
    try:
        rejection = json.loads(body)
        assert rejection['run_id'] == message['run_id']
        assert rejection['payload']['approval_rejection']['parameters'] == {'duration': 10}
        reasoner.receive(rejection)
        reasoner.tick()
        report = reasoner.results()[0]
        assert report['state'] == 'done'
        assert report['payload']['report']['requires_replanning']
        assert 'Check the probe first' in report['payload']['report']['summary']
        assert reasoner.receive(rejection)['duplicate']
    finally:
        reasoner.db.close()


def test_invalid_edit_rolls_back_and_local_cli_lists(executor, capsys):
    message = pending(executor)
    queue = executor.orchestrator.queue
    for parameters in ([], {'bad': float('nan')}, {'oversize': 'x' * 65536}):
        with pytest.raises(ValueError):
            queue.decide(message['message_id'], 'edit', parameters=parameters)
    assert queue.items()[0]['parameters'] == {'duration': 10}
    database = executor.db.execute('PRAGMA database_list').fetchone()[2]
    main([database, 'list'])
    assert json.loads(capsys.readouterr().out)[0]['message_id'] == message['message_id']


def test_restart_preserves_edits_and_migrates_old_pending_items(tmp_path):
    path = str(tmp_path / 'executor.db')
    node = Node('executor', path, {})
    message = pending(node)
    node.orchestrator.queue.decide(message['message_id'], 'edit', parameters={'duration': 2})
    node.db.close()
    node = Node('executor', path, {})
    try:
        assert node.orchestrator.queue.items()[0]['parameters'] == {'duration': 2}
        node.tick()
        assert node.results()[0]['state'] == 'awaiting_approval'
        # Emulate an awaiting item from before SCRUM-26.
        with node.db:
            node.db.execute('DELETE FROM approval_queue')
    finally:
        node.db.close()
    node = Node('executor', path, {})
    try:
        assert node.orchestrator.queue.items()[0]['message_id'] == message['message_id']
        node.orchestrator.queue.decide(message['message_id'], 'reject', reason='Needs investigation')
    finally:
        node.db.close()
    node = Node('executor', path, {})
    try:
        node.tick()
        assert node.results()[0]['state'] == 'rejected'
        assert node.db.execute('SELECT delivered FROM outbox').fetchone()[0] == 0
    finally:
        node.db.close()


def test_interactive_approval_detects_concurrent_parameter_change(executor, monkeypatch, capsys):
    from teststation.cluster.approve import approve
    message = pending(executor)
    database = executor.db.execute('PRAGMA database_list').fetchone()[2]
    executor.orchestrator.queue.decide(message['message_id'], 'edit', parameters={'duration': 3})

    def confirm(prompt):
        executor.orchestrator.queue.decide(message['message_id'], 'edit', parameters={'duration': 1})
        return 'APPROVE'

    monkeypatch.setattr('builtins.input', confirm)
    with pytest.raises(ValueError, match='changed during review'):
        approve(database, message['message_id'])
    assert json.loads(capsys.readouterr().out)['payload']['arguments'] == {'duration': 3}
    assert executor.results()[0]['state'] == 'awaiting_approval'
