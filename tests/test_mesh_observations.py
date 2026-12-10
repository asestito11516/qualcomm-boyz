from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
import pytest

from teststation.cluster import observations as module
from teststation.cluster.consensus import Unavailable
from teststation.cluster.observations import MeshObservations
from teststation.cluster.protocol import cluster_endpoints


@pytest.fixture
def observed(monkeypatch):
    members = {n: f"http://{n}:9300" for n in 'abc'}
    state = {"has_quorum": True, "roles": {"executor": "b", "monitor": "c"},
             "nodes": [{"id": n, "url": url, "online": True} for n, url in members.items()]}
    view = MeshObservations(members, SimpleNamespace(snapshot=lambda: state))
    return view, cluster_endpoints({"mesh": members}), state


def test_health_uses_shared_summary_and_never_claims_quorum_after_loss(observed):
    view, endpoints, state = observed
    url, health = view.request(endpoints['executor'], '/health')
    assert url == 'http://b:9300' and health['node_id'] == 'b'
    state['has_quorum'] = False
    with pytest.raises(Unavailable):
        view.request(endpoints['executor'], '/health')


def test_concurrent_role_results_share_one_download_without_losing_roles(observed, monkeypatch):
    view, endpoints, _ = observed
    calls = []
    def fetch(*args, **kwargs):
        calls.append(args)
        return [{'role': role, 'run_id': role} for role in endpoints]
    monkeypatch.setattr(module, 'mesh_request', fetch)
    with ThreadPoolExecutor(max_workers=8) as pool:
        replies = list(pool.map(lambda role: view.request(endpoints[role], '/results')[1], list(endpoints) * 2))
    assert len(calls) == 1
    assert all(len(rows) == 1 and rows[0]['role'] == role for role, rows in zip(list(endpoints) * 2, replies))


def test_selftest_follows_role_moves_and_fault_preview_is_not_cached(observed, monkeypatch):
    view, endpoints, state = observed
    calls = []
    def fetch(url, **kwargs):
        calls.append(url)
        return {'role': 'executor'}
    monkeypatch.setattr(module, 'rpc', fetch)
    view.request(endpoints['executor'], '/selftest')
    view.request(endpoints['executor'], '/selftest')
    assert len(calls) == 1 and calls[0].startswith('http://b:9300/')
    state['roles']['executor'] = 'c'
    view.request(endpoints['executor'], '/selftest')
    assert calls[-1].startswith('http://c:9300/')
    view.request(endpoints['executor'], '/selftest?simulated_fault=overheated')
    view.request(endpoints['executor'], '/selftest?simulated_fault=overheated')
    assert len(calls) == 4 and 'overheated' in calls[-1]


def test_cache_failure_is_shared_and_does_not_return_old_success(observed, monkeypatch):
    view, endpoints, _ = observed
    clock = SimpleNamespace(now=100)
    monkeypatch.setattr(module.time, 'monotonic', lambda: clock.now)
    calls = []
    def fetch(*args, **kwargs):
        calls.append(1)
        if len(calls) > 1:
            raise Unavailable('no quorum')
        return [{'role': 'executor'}]
    monkeypatch.setattr(module, 'mesh_request', fetch)
    view.request(endpoints['executor'], '/results')
    clock.now += 2
    for _ in range(3):
        with pytest.raises(Unavailable):
            view.request(endpoints['executor'], '/results')
    assert len(calls) == 2


def test_audit_download_is_shared_and_filters_are_applied_afterwards(observed, monkeypatch):
    view, _, _ = observed
    calls = []
    def fetch(*args, **kwargs):
        calls.append(args)
        return [{'run_id': 'one', 'approver': 'Alice'}, {'run_id': 'two', 'approver': 'Bob'}]
    monkeypatch.setattr(module, 'mesh_request', fetch)
    assert view.audit('one') == [{'run_id': 'one', 'approver': 'Alice'}]
    assert view.audit(approver='Bob') == [{'run_id': 'two', 'approver': 'Bob'}]
    assert len(calls) == 1


def test_display_cache_is_not_used_for_submission_preflight(monkeypatch):
    from teststation import server
    seen = []
    def check(*args, **kwargs):
        seen.append(kwargs.get('requester'))
        return {'healthy': True, 'checks': []}
    monkeypatch.setattr(server, 'check_station', check)
    monkeypatch.setattr(server, '_node_request', lambda endpoints, path, message=None: (endpoints[0], {'accepted': True}))
    app = server.create_app(mesh_members={p: f'http://{p}:9300' for p in 'abc'})
    client = app.test_client()
    assert client.get('/api/health').status_code == 200
    assert client.post('/api/cluster/submit', json={'action': 'simulate_dut'}).status_code == 202
    assert callable(seen[0]) and seen[1] is None
