"""Operator queue integration check using real node processes and HTTP delivery."""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import platform
import socket
import sqlite3
import subprocess
import sys
import tempfile
import urllib.error

from .contract import envelope
from .demo import request, wait_for


def run_check():
    evidence = {'status': 'failed', 'machine': platform.machine(),
                'board_time_utc': datetime.now(timezone.utc).isoformat(),
                'io_mode': 'no_physical_adapter', 'checks': []}
    processes, logs = {}, {}
    roles = ('executor', 'reasoner_reporter')
    Path('data').mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='approval-check-', dir='data') as directory:
        sockets = [socket.socket() for _ in roles]
        try:
            for sock in sockets:
                sock.bind(('127.0.0.1', 0))
            config = {role: {'host': '127.0.0.1', 'port': sock.getsockname()[1]}
                      for role, sock in zip(roles, sockets)}
        finally:
            for sock in sockets:
                sock.close()
        config_path = Path(directory) / 'cluster.json'
        config_path.write_text(json.dumps(config))
        urls = {role: f"http://127.0.0.1:{config[role]['port']}" for role in roles}
        database = str(Path(directory) / 'executor.sqlite3')

        def start(role):
            logs[role] = (Path(directory) / (role + '.log')).open('a')
            processes[role] = subprocess.Popen([sys.executable, '-S', '-m', 'teststation.cluster.node',
                '--role', role, '--config', str(config_path), '--data-dir', directory],
                stdout=logs[role], stderr=logs[role])
            wait_for(lambda: request(urls[role] + '/health'))

        def stop(role):
            child = processes.pop(role)
            child.kill()
            child.wait(timeout=5)
            logs.pop(role).close()

        def cli(command, *args, expect_ok=True):
            result = subprocess.run([sys.executable, '-S', '-m', 'teststation', 'approval-queue',
                                     database, command, *args], capture_output=True, text=True, timeout=10)
            if (result.returncode == 0) != expect_ok:
                raise AssertionError('unexpected operator CLI status: ' + command)
            return result.stdout

        def state(message_id, expected):
            return any(row['message_id'] == message_id and row['state'] == expected
                       for row in request(urls['executor'] + '/results'))

        def record(name, **details):
            evidence['checks'].append({'check': name, 'status': 'passed', **details})

        def propose(run):
            message = envelope(run, 'executor', {'action': 'start_hardware', 'arguments': {'duration': 10},
                'rationale': 'Verify DUT after probe review', 'evidence_links': ['runs/synthetic-failure.yaml']})
            request(urls['executor'] + '/messages', message)
            wait_for(lambda: state(message['message_id'], 'awaiting_approval'))
            return message

        try:
            for role in roles:
                start(role)
            message = propose('reject-case')
            mid = message['message_id']
            item = json.loads(cli('list'))[0]
            assert item['risk_tier'] == 3 and item['rationale'] and item['evidence']
            record('queue_metadata_and_explicit_wait', item=item)
            cli('reject', mid, '--reason', '   ', expect_ok=False)
            assert state(mid, 'awaiting_approval')
            record('blank_rejection_reason_blocked')
            cli('edit', mid, '--parameters', '{"duration":5}')
            assert state(mid, 'awaiting_approval')
            stop('executor')
            start('executor')
            assert json.loads(cli('list'))[0]['parameters'] == {'duration': 5}
            assert state(mid, 'awaiting_approval')
            record('edited_parameters_preserved_after_restart')
            stop('reasoner_reporter')
            cli('reject', mid, '--reason', 'Inspect probe before retry')
            wait_for(lambda: state(mid, 'rejected'))
            with sqlite3.connect(database) as db:
                assert db.execute('SELECT count(*) FROM outbox WHERE delivered=0').fetchone()[0] == 1
                assert db.execute("SELECT count(*) FROM action_audit WHERE decision='authorized'").fetchone()[0] == 0
            record('rejection_queued_while_reasoner_offline')
            start('reasoner_reporter')
            rows = wait_for(lambda: request(urls['reasoner_reporter'] + '/results'))
            report = rows[0]['payload']['report']
            feedback = rows[0]['payload']['approval_rejection']
            assert rows[0]['state'] == 'done' and report['requires_replanning']
            assert feedback['reason'] == 'Inspect probe before retry'
            assert feedback['parameters'] == {'duration': 5}
            assert feedback['message_id'] == mid
            record('reasoner_receives_reason_and_edited_proposal', feedback=feedback, report=report)
            with sqlite3.connect(database) as db:
                body = json.loads(db.execute('SELECT body FROM outbox').fetchone()[0])
            assert request(urls['reasoner_reporter'] + '/messages', body)['duplicate']
            assert len(request(urls['reasoner_reporter'] + '/results')) == 1
            cli('approve', mid, expect_ok=False)
            record('rejection_duplicate_deduplicated_and_cannot_be_approved')
            approved = propose('approve-case')
            aid = approved['message_id']
            cli('edit', aid, '--parameters', '{"duration":2}')
            cli('approve', aid)
            wait_for(lambda: state(aid, 'error'))
            row = next(row for row in request(urls['executor'] + '/results') if row['message_id'] == aid)
            assert 'no adapter installed' in row['error']
            with sqlite3.connect(database) as db:
                assert db.execute('SELECT used FROM approvals WHERE message_id=?', (aid,)).fetchone()[0] == 1
                assert db.execute("SELECT count(*) FROM action_audit WHERE message_id=? AND decision='authorized'", (aid,)).fetchone()[0] == 1
            item = next(item for item in json.loads(cli('list')) if item['message_id'] == aid)
            assert item['status'] == 'approved' and item['parameters'] == {'duration': 2}
            cli('approve', aid, expect_ok=False)
            record('approval_single_use_adapter_boundary', parameters=item['parameters'],
                   result=row['error'], physical_execution=False)
            try:
                request(urls['executor'] + '/approvals', {})
                raise AssertionError('HTTP approval must not be available')
            except urllib.error.HTTPError as exc:
                assert exc.code == 404
            record('http_approval_not_exposed')
            evidence['status'] = 'passed'
        finally:
            for role in list(processes):
                stop(role)
    return evidence


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--report', type=Path, default=Path('data/approval-check.json'))
    args = parser.parse_args(argv)
    evidence = run_check()
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(evidence, indent=2) + '\n', encoding='utf-8')
    print(json.dumps({'status': evidence['status'], 'checks': len(evidence['checks'])}))


if __name__ == '__main__':
    main()
