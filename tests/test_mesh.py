import copy
import json

import pytest

from teststation.cluster.consensus import Unavailable
from teststation.cluster.contract import ROLES, envelope, next_message_id
from teststation.cluster.mesh import Mesh
from teststation.cluster.protocol import batch, check_result


@pytest.fixture
def cluster(tmp_path):
    members = {p: f"http://127.0.0.1:{9500 + i}" for i, p in enumerate("abc")}
    config = {"members": members, "roles": dict(zip(ROLES, ("b", "c", "a", "b")))}
    peers, blocked = {}, set()
    for p in members:
        peers[p] = Mesh(p, config, tmp_path / p)
    def caller(source):
        def call(target, path, message=None, timeout=None):
            if source in blocked or target in blocked:
                raise Unavailable("peer down")
            peer = peers[target]
            if path == "/raft/vote":
                return peer.journal.vote_for(message)
            if path == "/raft/append":
                return peer.journal.append(message)
            if path == "/work":
                return peer.execute(message)
            return peer.public("POST" if message is not None else "GET", path, message)
        return call
    for p, peer in peers.items():
        peer.journal.call = caller(p)
    peers["a"].journal.deadline = 0
    peers["a"].journal.elect()
    yield peers, blocked
    for peer in peers.values():
        peer.close()


def drain(leader, rounds=8):
    for _ in range(rounds):
        leader.journal.barrier()
        pending = [(mid, copy.deepcopy(j)) for mid, j in leader.jobs.items() if j["state"] == "pending"]
        if not pending:
            return
        for item in pending:
            leader._dispatch(item)


def test_pipeline_assignments_results_and_duplicate_admission(cluster):
    peers, _ = cluster
    leader = peers["a"]
    message = envelope("pipeline", "executor", {"trace": []})
    assert leader.submit(message, "pipeline")["duplicate"] is False
    assert peers["c"].public("POST", "/messages", message)["duplicate"] is True
    with pytest.raises(ValueError, match="reused"):
        leader.submit(message | {"payload": {"trace": ["changed"]}}, "pipeline")
    leader.assign({"role": "monitor", "node_id": "b"})
    drain(leader)
    results = leader.results("pipeline")
    assert [r["role"] for r in results] == list(ROLES)
    assert results[1]["node_id"] == "b"
    assert results[-1]["payload"]["trace"] == list(ROLES)
    assert len(leader.jobs) == 4
    assert leader.results("pipeline", "triage")[0]["payload"]["triage"]["classification"] == "pass"


def test_batch_state_and_event_ids_are_identical_on_all_replicas(cluster):
    peers, _ = cluster
    leader = peers["a"]
    message = batch("parallel", "*", [{"action": "simulate_dut"}])
    leader.submit(message, "batch")
    drain(leader)
    # Internal follower snapshots may trail a majority-committed result.
    for _ in range(2):
        leader.journal.barrier()
        for future in list(leader.journal.inflight.values()):
            future.result(timeout=2)
    snapshots = [peer.snapshot("parallel") for peer in peers.values()]
    assert snapshots[0] == snapshots[1] == snapshots[2]
    assert snapshots[0]["status"] == "passed"
    for station in snapshots[0]["stations"]:
        check_result(station["result"]["payload"])
    with pytest.raises(ValueError, match="reused"):
        leader.submit(batch("parallel", "*", [{"action": "no_such_action"}]), "batch")


def test_compact_status_preserves_counts_and_pending_hardware_guard(cluster):
    peers, _ = cluster
    leader = peers["a"]
    leader.submit(envelope("complete", "executor", {}), "pipeline")
    drain(leader)
    leader.submit(envelope("physical", "executor", {"action": "set_output"}), "pipeline")
    full = leader.state()
    compact = leader.public("GET", "/cluster?summary=1")
    assert "jobs" not in compact
    assert compact["completed"] == sum(j["state"] == "done" for j in full["jobs"])
    assert compact["pending"] == 1 and compact["pending_non_replayable"] is True
    assert compact["roles"] == full["roles"] and compact["leader"] == full["leader"]


def test_pending_simulation_moves_after_owner_disappears(cluster):
    peers, blocked = cluster
    leader = peers["a"]
    message = envelope("lost-worker", "executor", {})
    leader.submit(message, "pipeline")
    leader.journal.propose({"op": "claim", "id": message["message_id"], "owner": "b"})
    blocked.add("b")
    leader.journal.barrier()
    leader.assign({"role": "executor", "node_id": "c"})
    drain(leader)
    results = leader.results("lost-worker")
    assert results[0]["node_id"] == "c"
    assert results[-1]["role"] == "reasoner_reporter" and results[-1]["state"] == "done"


def test_non_replayable_command_never_moves_to_another_board(cluster):
    peers, blocked = cluster
    leader = peers["a"]
    message = envelope("hardware", "executor", {"action": "set_output",
        "arguments": {"pin": 3, "voltage_v": 3, "current_a": 0.01}})
    leader.submit(message, "pipeline")
    assert leader.jobs[message["message_id"]]["owner"] == "b"
    blocked.add("b")
    leader.journal.barrier()
    leader.assign({"role": "executor", "node_id": "c"})
    drain(leader)
    result = leader.results("hardware")[0]
    assert result["state"] == "error" and result["node_id"] == "b"
    assert "reconciliation" in result["error"]
    assert peers["c"].workers["executor"].results() == []


def test_interrupted_local_non_replayable_action_is_not_reexecuted(cluster):
    peers, _ = cluster
    leader, worker = peers["a"], peers["b"]
    message = envelope("interrupted", "executor", {"action": "read_pin", "arguments": {"pin": 3}})
    leader.submit(message, "pipeline")
    node = worker.workers["executor"]
    node.receive(message)
    with node.db:
        node.db.execute("INSERT INTO mesh_claims VALUES (?)", (message["message_id"],))
    unrelated = envelope("unrelated", "executor", {})
    leader.submit(unrelated, "pipeline")
    leader.journal.propose({"op": "claim", "id": unrelated["message_id"], "owner": "b"})
    worker.execute({"id": unrelated["message_id"]})
    assert next(r for r in node.results("interrupted"))["state"] == "pending"
    assert not node.audit("interrupted")
    result = worker.execute({"id": message["message_id"]})
    assert result["state"] == "error" and "interrupted" in result["error"]
    assert not node.audit("interrupted")


def test_approval_is_visible_and_remains_local(cluster):
    peers, _ = cluster
    leader, worker = peers["a"], peers["b"]
    message = envelope("approval", "executor", {"action": "start_hardware", "arguments": {}})
    leader.submit(message, "pipeline")
    leader._dispatch((message["message_id"], copy.deepcopy(leader.jobs[message["message_id"]])))
    assert leader.results("approval")[0]["state"] == "awaiting_approval"
    node = worker.workers["executor"]
    with node.db:
        node.db.execute("INSERT INTO approvals VALUES (?,0)", (message["message_id"],))
        node.db.execute("UPDATE inbox SET state='pending' WHERE id=?", (message["message_id"],))
    drain(leader)
    result = leader.results("approval")[0]
    assert result["state"] == "error"  # Existing hardware adapter is intentionally uninstalled.
    assert "no adapter" in result["error"]
    assert "interrupted" not in result["error"]


def test_capability_validation_and_invalid_requests(cluster):
    peers, _ = cluster
    leader = peers["a"]
    with pytest.raises(ValueError):
        leader.assign({"role": "coordinator", "node_id": "b"})
    with pytest.raises(ValueError):
        leader.assign({"role": "monitor", "node_id": "absent"})
    with pytest.raises(ValueError):
        leader.submit(envelope("forged", "monitor", {}, "executor"), "pipeline")
    root = envelope("root", "executor", {})
    leader.submit(root, "pipeline")
    conflicting = envelope("other", "executor", {}, message_id=next_message_id(root["message_id"], "executor"))
    with pytest.raises(ValueError, match="existing job"):
        leader.submit(conflicting, "pipeline")


def test_replay_of_committed_journal_rebuilds_identical_application(cluster, tmp_path):
    peers, _ = cluster
    leader = peers["a"]
    leader.submit(batch("restart", "*", [{"action": "simulate_dut"}]), "batch")
    drain(leader)
    expected = leader.snapshot("restart")
    leader.close()
    replacement = Mesh("a", leader.config, tmp_path / "a")
    peers["a"] = replacement
    assert replacement.snapshot("restart") == expected
    assert replacement.journal.mode == "follower"


def test_retry_budget_is_replicated_and_escalates_to_report(cluster):
    peers, _ = cluster
    leader = peers["a"]
    message = envelope("intermittent", "executor", {"simulated_fault": "intermittent"})
    leader.submit(message, "pipeline")
    # Fail-closed default station has no retry budget, matching legacy Node behavior.
    drain(leader)
    report = leader.results("intermittent")[-1]["payload"]["report"]
    assert report["retry_escalated"] is True
    assert "0 automatic retries" in report["summary"]


def test_bounded_retries_preserve_attempts_and_audit(cluster):
    from dataclasses import replace
    peers, _ = cluster
    leader = peers["a"]
    for peer in peers.values():
        station = peer.workers["executor"].station
        station.validator.limits = replace(station.validator.limits, max_retries=2,
                                          temperature_ceiling_c=60)
    message = envelope("bounded", "executor", {"simulated_fault": "intermittent"})
    leader.submit(message, "pipeline")
    drain(leader, 12)
    executions = [j for j in leader.jobs.values() if j["message"]["target"] == "executor"]
    assert [j["attempt"] for j in executions] == [1, 2, 3]
    assert all(j["retry_limit"] == 2 for j in executions)
    report = leader.results("bounded")[-1]["payload"]["report"]
    assert "after 3 attempts" in report["summary"] and report["retry_escalated"]


def test_retry_safety_denial_produces_operator_review_report(cluster):
    from dataclasses import replace
    peers, _ = cluster
    leader = peers["a"]
    for peer in peers.values():
        station = peer.workers["executor"].station
        station.validator.limits = replace(station.validator.limits, max_retries=2,
                                          temperature_ceiling_c=60)
    leader.submit(envelope("hot", "executor", {"simulated_fault": "intermittent"}), "pipeline")
    drain(leader, 3)
    retry = next(j for j in leader.jobs.values() if j["message"]["target"] == "executor" and j["attempt"] == 2)
    assert retry["ready_at"] > 0
    for peer in peers.values():
        peer.workers["executor"].station.hardware.set_temperature_c(75)
    drain(leader)
    rows = leader.results("hot")
    assert any(row["state"] == "error" and "Station safety" in row["error"] for row in rows)
    assert rows[-1]["payload"]["report"]["retry_escalated"] is True
    assert "Station safety" in rows[-1]["payload"]["report"]["summary"]


def test_client_timeout_reserves_time_for_survivors_and_remembers_working_address(monkeypatch):
    from teststation.cluster import mesh
    import time
    monkeypatch.setattr(mesh, "_CLIENT_HINTS", {})
    calls = []
    def request(url, message, timeout):
        calls.append(url)
        if "dead" in url:
            time.sleep(timeout)
            raise OSError("offline")
        return {"ready": True}
    monkeypatch.setattr(mesh, "rpc", request)
    members = {"a": "http://dead:9300", "b": "http://alive:9300", "c": "http://other:9300"}
    assert mesh.mesh_request(members, "/role/executor/health", timeout=0.3)["ready"]
    calls.clear()
    assert mesh.mesh_request(members, "/role/executor/health", timeout=0.3)["ready"]
    assert calls == ["http://alive:9300/role/executor/health"]


def test_client_learns_leader_instead_of_repeatedly_proxying_through_follower(monkeypatch):
    from teststation.cluster import mesh
    monkeypatch.setattr(mesh, "_CLIENT_HINTS", {})
    calls = []
    def request(url, message, timeout):
        calls.append(url)
        return {"leader": "b"}
    monkeypatch.setattr(mesh, "rpc", request)
    members = {"a": "http://follower:9300", "b": "http://leader:9300", "c": "http://third:9300"}
    mesh.mesh_request(members, "/cluster?summary=1")
    mesh.mesh_request(members, "/role/executor/health")
    assert calls == ["http://follower:9300/cluster?summary=1", "http://leader:9300/role/executor/health"]
