"""Partition, crash recovery and conflicting-log tests without timing assumptions."""
import pytest

from teststation.cluster.consensus import Journal, Unavailable


@pytest.fixture
def cluster(tmp_path):
    peers, applied, blocked = {}, {}, set()
    members = {name: f"http://127.0.0.1:{9400 + i}" for i, name in enumerate("abc")}
    def add(name):
        applied[name] = []
        peer = Journal(name, members, tmp_path / f"{name}.db", applied[name].append)
        def call(target, path, message=None, timeout=None):
            if (name, target) in blocked:
                raise Unavailable("partition")
            return (peers[target].append(message) if path == "/raft/append"
                    else peers[target].vote_for(message))
        peer.call = call
        peers[name] = peer
        return peer
    for name in members:
        add(name)
    yield peers, applied, blocked, add
    for peer in peers.values():
        peer.close()


def elect(peer):
    peer.deadline = 0
    peer.elect()
    assert peer.mode == "leader"


def partition(blocked, isolated):
    blocked.update((a, b) for a in "abc" for b in "abc" if a != b and isolated in (a, b))


def test_majority_commit_survives_leader_loss_and_rejoin(cluster):
    peers, applied, blocked, _ = cluster
    elect(peers["a"])
    peers["a"].propose({"op": "first"})
    partition(blocked, "a")
    elect(peers["b"])
    assert {"op": "first"} in applied["b"]
    peers["b"].propose({"op": "second"})
    with pytest.raises(Unavailable):
        peers["a"].propose({"op": "orphan"})
    assert {"op": "orphan"} not in applied["a"]
    blocked.clear()
    # A quorum read no longer waits for the slow/rejoining minority. Wait for
    # catch-up explicitly before comparing internal replicas rather than reads.
    import time
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        peers["b"].barrier()
        for future in list(peers["b"].inflight.values()):
            future.result(timeout=2)
        if all(p.log == peers["b"].log for p in peers.values()):
            break
    assert all(p.log == peers["b"].log for p in peers.values())
    assert peers["a"].mode == "follower"
    assert {"op": "orphan"} not in applied["a"]


def test_isolated_leader_rejects_writes_and_consistent_reads(cluster):
    peers, _, blocked, _ = cluster
    elect(peers["a"])
    partition(blocked, "a")
    for operation in (lambda: peers["a"].propose({"op": "lost"}), peers["a"].barrier):
        with pytest.raises(Unavailable):
            operation()


def test_term_vote_log_and_application_survive_restart(cluster):
    peers, applied, _, add = cluster
    elect(peers["a"])
    peers["a"].propose({"op": "durable"})
    before = peers["a"].term
    peers["a"].close()
    peer = add("a")
    assert peer.term == before and peer.vote == "a"
    assert {"op": "durable"} in applied["a"]
    assert peer.mode == "follower"
    assert not peer.vote_for({"cluster_id": peer.cluster_id, "sender": "b", "term": before,
                              "last_index": len(peer.log), "last_term": before})["granted"]


def test_stale_candidate_cannot_erase_a_committed_entry(cluster):
    peers, _, blocked, _ = cluster
    partition(blocked, "c")
    elect(peers["a"])
    peers["a"].propose({"op": "durable"})
    blocked.clear()
    peers["c"].deadline = 0
    peers["c"].elect()
    assert peers["c"].mode != "leader"


def test_rejects_foreign_cluster_and_database_identity(cluster, tmp_path):
    peers, _, _, _ = cluster
    with pytest.raises(ValueError, match="unknown cluster"):
        peers["a"].vote_for({"cluster_id": "other", "sender": "b", "term": 99})
    with pytest.raises(ValueError, match="different peer"):
        Journal("b", {p: list(urls) for p, urls in peers["a"].members.items()}, tmp_path / "a.db", lambda _: None)


def test_unchanged_heartbeats_do_not_fsync_but_new_log_and_commit_still_do(cluster, monkeypatch):
    peers, _, _, _ = cluster
    elect(peers["a"])
    peers["a"].barrier()  # Followers learn the initial committed election entry.
    writes = []
    saved = peers["b"]._save
    def save():
        writes.append((len(peers["b"].log), peers["b"].commit))
        saved()
    monkeypatch.setattr(peers["b"], "_save", save)
    for _ in range(3):
        peers["a"].barrier()
    assert writes == []
    peers["a"].propose({"op": "durable"})
    peers["a"].barrier()
    assert writes and peers["b"].commit == peers["a"].commit


def test_default_rpc_budget_handles_half_second_peer_responses(tmp_path):
    import json
    import threading
    import time
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    peers, servers = {}, []
    def handler(name):
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass
            def do_POST(self):
                message = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                if self.path == '/raft/append':
                    time.sleep(0.45)  # Exceeds the former 350 ms budget.
                    answer = peers[name].append(message)
                else:
                    answer = peers[name].vote_for(message)
                data = json.dumps(answer).encode()
                self.send_response(200)
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)
        return Handler
    try:
        for name in 'abc':
            server = ThreadingHTTPServer(('127.0.0.1', 0), handler(name))
            servers.append(server)
        members = {name: f'http://127.0.0.1:{s.server_port}' for name, s in zip('abc', servers)}
        for name in members:
            peers[name] = Journal(name, members, tmp_path / (name+'.db'), lambda _: None)
        for server in servers:
            threading.Thread(target=server.serve_forever, daemon=True).start()
        elect(peers['a'])
        peers['a'].propose({'op': 'durable despite latency'})
        peers['a'].barrier()
        assert all(peer.commit == peers['a'].commit for peer in peers.values())
    finally:
        for server in servers:
            server.shutdown()
            server.server_close()
        for peer in peers.values():
            peer.close()


def test_legacy_journal_migrates_with_backup_and_keeps_committed_history(tmp_path):
    import json
    import sqlite3
    path = tmp_path / 'legacy.db'
    members = {n: f'http://{n}:9300' for n in 'abc'}
    peer = Journal('a', members, path, lambda _: None)
    cluster_id = peer.cluster_id
    peer.close()
    entries = [{'term': 2, 'command': {'op': 'first'}}, {'term': 2, 'command': {'op': 'second'}}]
    with sqlite3.connect(path) as db:
        db.execute('UPDATE journal SET body=?', (json.dumps({'node_id': 'a', 'cluster_id': cluster_id,
                   'term': 2, 'vote': 'a', 'commit': 2, 'log': entries}),))
    applied = []
    peer = Journal('a', members, path, applied.append)
    try:
        assert applied == [entry['command'] for entry in entries]
        assert peer.log == entries and peer.commit == 2 and peer.vote == 'a'
        metadata = json.loads(peer.db.execute('SELECT body FROM journal').fetchone()[0])
        assert metadata['format_version'] == 2 and 'log' not in metadata
        with sqlite3.connect(str(path)+'.before-incremental.sqlite3') as backup:
            assert json.loads(backup.execute('SELECT body FROM journal').fetchone()[0])['log'] == entries
    finally:
        peer.close()


def test_appending_and_committing_does_not_rewrite_old_entries(cluster):
    peers, _, _, _ = cluster
    elect(peers['a'])
    peers['a'].propose({'op': 'old'})
    changes = []
    peers['a'].db.set_trace_callback(changes.append)
    peers['a'].propose({'op': 'new'})
    peers['a'].barrier()
    inserts = [query for query in changes if query.startswith('INSERT INTO raft_entries')]
    assert len(inserts) == 1 and 'new' in inserts[0] and 'old' not in inserts[0]
    assert all('"log"' not in query for query in changes if query.startswith('INSERT OR REPLACE INTO journal'))


def test_replication_rounds_do_not_overlap_under_parallel_reads(cluster, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    import threading
    import time
    peers, _, _, _ = cluster
    peer = peers['a']
    elect(peer)
    call = peer.call
    counts = {name: {'active': 0, 'maximum': 0} for name in 'bc'}
    lock = threading.Lock()
    def measured(target, *args, **kwargs):
        with lock:
            counts[target]['active'] += 1
            counts[target]['maximum'] = max(counts[target]['maximum'], counts[target]['active'])
        try:
            time.sleep(0.02)
            return call(target, *args, **kwargs)
        finally:
            with lock:
                counts[target]['active'] -= 1
    monkeypatch.setattr(peer, 'call', measured)
    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(lambda _: peer.barrier(), range(6)))
    assert all(row['maximum'] <= 1 for row in counts.values()) and peer.live >= {'a'}


def test_majority_does_not_wait_for_slow_peer_or_reuse_its_old_ack(cluster, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    import threading
    peers, _, _, _ = cluster
    peer = peers['a']
    elect(peer)
    # Finish election traffic before installing the delayed transport.
    for future in peer.inflight.values():
        future.result()

    call = peer.call
    sent, release, finished = threading.Event(), threading.Event(), threading.Event()
    def delayed(target, path, message=None, timeout=None):
        result = call(target, path, message, timeout)
        if target == 'c':
            sent.set()
            release.wait(5)
        return result
    monkeypatch.setattr(peer, 'call', delayed)
    peer.last_probe = 0
    def read():
        peer.barrier()
        finished.set()
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(read)
        try:
            assert sent.wait(2) and finished.wait(2), 'healthy majority waited for slow peer'
            partition(cluster[2], 'a')
            with pytest.raises(Unavailable):
                peer.barrier()
        finally:
            release.set()
        future.result()


def test_rpc_compresses_large_responses_and_bounds_decoded_size(monkeypatch):
    import json
    import threading
    import urllib.request
    from teststation.cluster import consensus
    from teststation.cluster.protocol import Handler, Server
    value = {"history": "repeated history " * 10000}
    class Replies(Handler):
        def do_GET(self):
            self.reply(200, value)
    server = Server(('127.0.0.1', 0), Replies)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = 'http://127.0.0.1:' + str(server.server_address[1])
    try:
        assert consensus.rpc(url, timeout=3) == value
        with urllib.request.urlopen(url, timeout=3) as response:
            assert response.headers.get('Content-Encoding') is None
            assert json.load(response) == value
        request = urllib.request.Request(url, headers={'Accept-Encoding': 'gzip'})
        with urllib.request.urlopen(request, timeout=3) as response:
            assert response.headers['Content-Encoding'] == 'gzip'
            assert len(response.read()) < 4096
        monkeypatch.setattr(consensus, 'MAX_RPC_BYTES', 4096)
        with pytest.raises(ValueError, match='response too large'):
            consensus.rpc(url, timeout=3)
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
