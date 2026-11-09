"""The new web adapter talks to real, unchanged protocol HTTP services."""
import json
import threading
import time

import pytest

from teststation.cluster.coordinator import Coordinator, handler_for as coordinator_handler
from teststation.cluster.protocol import Server, batch
from teststation.cluster.protocol_test import wait_for
from teststation.cluster.station import Station, handler_for as station_handler
from teststation.server import create_app


@pytest.fixture
def live_web(tmp_path):
    stations, servers, threads, urls = [], [], [], {}
    for sid in ['station_1', 'station_2']:
        s = Station(sid, str(tmp_path / f'{sid}.db'), tmp_path / f'{sid}.jsonl')
        server = Server(('127.0.0.1', 0), station_handler(s))
        worker = threading.Thread(target=s.work, daemon=True)
        serving = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.05}, daemon=True)
        worker.start()
        serving.start()
        stations.append(s)
        servers.append(server)
        threads.extend([worker, serving])
        urls[sid] = f'http://127.0.0.1:{server.server_port}'
    c = Coordinator(urls, tmp_path / 'coordinator.jsonl', station_timeout=1, run_timeout=4, request_timeout=0.2)
    server = Server(('127.0.0.1', 0), coordinator_handler(c))
    serving = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.05}, daemon=True)
    serving.start()
    servers.append(server)
    threads.append(serving)
    app = create_app(tmp_path / 'presets', tmp_path / 'runs', tmp_path / 'config')
    yield app.test_client(), f'http://127.0.0.1:{server.server_port}', c, tmp_path
    c.close()
    for s in stations:
        s.node.stop.set()
    for server in servers:
        server.shutdown()
        server.server_close()
    for thread in threads:
        thread.join(5)
    for s in stations:
        s.node.db.close()


def test_discovery_uses_real_coordinator_and_sorted_station_ids(live_web):
    client, url, _, _ = live_web
    response = client.get('/api/communication/stations', query_string={'coordinator': url})
    assert response.status_code == 200
    value = response.get_json()
    assert value['coordinator'] == url
    assert [s['station_id'] for s in value['stations']] == ['station_1', 'station_2']
    assert all(s['status'] == 'ready' for s in value['stations'])
    assert value['checked_at']


@pytest.mark.parametrize('scenario,expected', [('success','passed'),('failure','failed')])
def test_web_batch_reaches_existing_executor_and_returns_wire_evidence(live_web, scenario, expected):
    client, url, _, root = live_web
    response = client.post('/api/communication/batches', json={'coordinator':url, 'scenario':scenario})
    assert response.status_code == 202
    sent = response.get_json()
    rid = sent['run']['run_id']
    assert sent['request']['payload']['kind'] == 'batch'
    assert sent['request']['payload']['station_id'] == '*'
    def finished():
        reply = client.get('/api/communication/runs/' + rid, query_string={'coordinator':url})
        assert reply.status_code == 200
        state = reply.get_json()
        return state if state['finished'] else None
    result = wait_for(finished)
    assert result['status'] == expected
    for row in result['stations']:
        assert row['state'] == expected
        assert row['ack']['payload']['station_id'] == row['station_id']
        assert row['result']['run_id'] == rid
        assert row['result']['payload']['batch_message_id'] == row['ack']['payload']['batch_message_id']
        if expected == 'failed':
            assert 'unknown action' in row['result']['payload']['results'][0]['error']
    assert any(row['event']=='batch_finished' and row['run_id']==rid
               for row in map(json.loads, (root/'coordinator.jsonl').read_text().splitlines()))


def test_malformed_message_is_rejected_and_logged_without_starting_run(live_web):
    client, url, c, root = live_web
    response = client.post('/api/communication/rejection-check', json={'coordinator':url})
    assert response.status_code == 200
    proof = response.get_json()
    assert proof['rejected'] is True
    assert proof['http_status'] == 400
    assert proof['sent'] == {'broken':True}
    assert 'contract fields' in proof['response']['error']
    assert not c.runs
    assert any(row['event']=='rejected' for row in map(json.loads,(root/'coordinator.jsonl').read_text().splitlines()))


@pytest.mark.parametrize('target', [None, 42, 'file:///etc/passwd', 'http://host:bad', 'http://user:pass@host:9200', 'http://host/other'])
def test_invalid_coordinator_address_is_a_clear_client_error(tmp_path, target):
    client=create_app(tmp_path/'presets',tmp_path/'runs',tmp_path/'config').test_client()
    response=client.post('/api/communication/batches',json={'coordinator':target})
    assert response.status_code==400
    assert response.get_json()['error']


def test_offline_coordinator_does_not_return_fake_success(tmp_path):
    client=create_app(tmp_path/'presets',tmp_path/'runs',tmp_path/'config').test_client()
    response=client.get('/api/communication/stations',query_string={'coordinator':'http://127.0.0.1:1'})
    assert response.status_code==502
    assert 'Could not reach' in response.get_json()['error']


def test_scenario_is_restricted_and_unknown_run_is_not_invented(live_web):
    client,url,c,_=live_web
    assert client.post('/api/communication/batches',json={'coordinator':url,'scenario':'start_hardware'}).status_code==400
    assert not c.runs
    response=client.get('/api/communication/runs/absent',query_string={'coordinator':url})
    assert response.status_code==502
    assert response.get_json()['upstream_status']==400


def test_station_batch_also_records_new_main_action_audit(live_web):
    import sqlite3
    client, url, _, root = live_web
    response = client.post('/api/communication/batches', json={'coordinator':url, 'scenario':'success'})
    assert response.status_code == 202
    rid = response.get_json()['run']['run_id']
    def finished():
        snapshot = client.get('/api/communication/runs/'+rid, query_string={'coordinator':url}).get_json()
        return snapshot if snapshot['finished'] else None
    assert wait_for(finished)['status'] == 'passed'
    for sid in ['station_1','station_2']:
        with sqlite3.connect(root / f'{sid}.db') as database:
            rows = database.execute('SELECT actor,actor_name,action,outcome FROM audit_log WHERE run_id=?', (rid,)).fetchall()
        assert ('agent','executor','simulate_dut','authorized') in rows
        assert ('agent','executor','simulate_dut','completed') in rows
