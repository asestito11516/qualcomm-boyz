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
    peers["b"].last_probe = 0
    peers["b"].barrier()
    peers["b"].barrier()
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
