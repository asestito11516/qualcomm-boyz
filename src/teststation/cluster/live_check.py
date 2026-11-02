"""Live report-agent validation: four processes, real GCP, simulated DUT I/O."""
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
import time

from .contract import ROLES, envelope
from .demo import request, wait_for


def check_live(report_path):
    evidence = {'board_time_utc': datetime.now(timezone.utc).isoformat(),
                'machine': platform.machine(), 'python': platform.python_version(),
                'io_mode': 'simulation', 'llm_mode': 'live_gcp_vertex',
                'model': os.environ.get('GCP_MODEL', ''), 'status': 'failed', 'checks': []}
    processes, logs = {}, {}
    scratch = Path('data')
    scratch.mkdir(exist_ok=True)
    try:
        if not os.environ.get('GCP_API_KEY', '').strip():
            raise ValueError('GCP_API_KEY is missing')
        if not os.environ.get('GCP_MODEL', '').strip():
            raise ValueError('GCP_MODEL is missing')
        with tempfile.TemporaryDirectory(prefix='live-gcp-', dir=scratch) as directory:
            sockets = [socket.socket() for role in ROLES]
            try:
                for sock in sockets:
                    sock.bind(('127.0.0.1', 0))
                config = {role: {'host': '127.0.0.1', 'port': sock.getsockname()[1]}
                          for role, sock in zip(ROLES, sockets)}
            finally:
                for sock in sockets:
                    sock.close()
            config_path = Path(directory) / 'cluster.json'
            config_path.write_text(json.dumps(config))
            urls = {role: f"http://127.0.0.1:{config[role]['port']}" for role in ROLES}

            def start(role):
                logs[role] = (Path(directory) / (role + '.log')).open('a')
                processes[role] = subprocess.Popen([sys.executable, '-S', '-m', 'teststation.cluster.node',
                    '--role', role, '--config', str(config_path), '--data-dir', directory],
                    stdout=logs[role], stderr=logs[role])
                def ready():
                    if processes[role].poll() is not None:
                        raise RuntimeError(role + ' failed to start')
                    return request(urls[role] + '/health')
                wait_for(ready)

            def stop(role):
                child = processes.pop(role)
                child.kill()
                child.wait(timeout=5)
                logs.pop(role).close()

            def result_for(message):
                return next((row for row in request(urls['reasoner_reporter'] + '/results')
                             if row['payload'] and row['payload'].get('live_case') == message['run_id']), None)

            try:
                for role in ROLES:
                    start(role)
                for index, (fault, category) in enumerate((('none', 'pass'),
                        ('out_of_range', 'dut_defect'), ('noisy', 'unknown'))):
                    message = envelope('live-' + fault, 'executor',
                                       {'simulated_fault': fault, 'live_case': 'live-' + fault})
                    if index == 1:
                        stop('reasoner_reporter')
                    started = time.monotonic()
                    request(urls['executor'] + '/messages', message)
                    if index == 1:
                        wait_for(lambda: len(request(urls['triage'] + '/results')) == 2)
                        start('reasoner_reporter')
                    row = wait_for(lambda: result_for(message))
                    payload = row['payload']
                    report = payload.get('report', {})
                    evidence['checks'].append({'check': 'live_' + fault, 'state': row['state'],
                        'expected_classification': category, 'actual_classification': payload['triage']['classification'],
                        'trace': payload['trace'], 'elapsed_ms': round((time.monotonic() - started) * 1000),
                        'report': report, 'reasoner_restarted_with_queued_delivery': index == 1})
                    if (row['state'] != 'done' or payload['trace'] != list(ROLES)
                            or payload['triage']['classification'] != category
                            or report.get('llm_status') != 'completed'
                            or report.get('method') != 'gcp_vertex_gemini'
                            or not report.get('requires_human_review')):
                        raise RuntimeError('live_' + fault + ': ' + report.get('llm_status', 'node failure'))
                    print('PASS: live Gemini report for ' + fault, flush=True)
                    ack = request(urls['executor'] + '/messages', message)
                    if ack.get('duplicate') is not True:
                        raise RuntimeError('duplicate not recognized')
                database = Path(directory) / 'reasoner_reporter.sqlite3'
                with sqlite3.connect(database) as db:
                    completed = db.execute("SELECT count(*) FROM action_audit WHERE action='draft_report' AND decision='completed'").fetchone()[0]
                if completed != 3 or len(request(urls['reasoner_reporter'] + '/results')) != 3:
                    raise RuntimeError('unexpected report dispatch count')
                evidence['checks'].append({'check': 'deduplicated_cloud_report_dispatch', 'completed_dispatches': completed})
                blocked = envelope('live-approval-guard', 'executor', {'action': 'start_hardware'})
                request(urls['executor'] + '/messages', blocked)
                wait_for(lambda: any(row['message_id'] == blocked['message_id'] and row['state'] == 'awaiting_approval'
                                     for row in request(urls['executor'] + '/results')))
                if len(request(urls['reasoner_reporter'] + '/results')) != 3:
                    raise RuntimeError('unapproved hardware action forwarded')
                evidence['checks'].append({'check': 'hardware_approval_guard', 'state': 'awaiting_approval',
                                           'downstream_reports': 3})
                evidence['status'] = 'passed'
            finally:
                for role in list(processes):
                    stop(role)
    except Exception as exc:
        # All raised messages are controlled status descriptions, never API bodies/keys.
        evidence['error'] = str(exc)
    finally:
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(json.dumps(evidence, indent=2) + '\n', encoding='utf-8')
    return evidence


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--report', type=Path, default=Path('data/gcp-live.json'))
    parser.add_argument('--key-file', type=Path, help='optional owner-only local credential file; never copied into evidence')
    parser.add_argument('--model', help='overrides GCP_MODEL')
    args = parser.parse_args(argv)
    if args.key_file:
        os.environ['GCP_API_KEY'] = args.key_file.read_text().strip()
    if args.model:
        os.environ['GCP_MODEL'] = args.model
    evidence = check_live(args.report)
    print(json.dumps({'status': evidence['status'], 'report': str(args.report), 'error': evidence.get('error')}))
    return 0 if evidence['status'] == 'passed' else 1


if __name__ == '__main__':
    sys.exit(main())
