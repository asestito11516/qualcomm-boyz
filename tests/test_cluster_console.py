import copy
import subprocess
import time

import pytest

from teststation.cluster import console as console_module
from teststation.cluster.board_agent import BoardAgent
from teststation.cluster.console import ClusterConsole, ConsoleError
from teststation.cluster.contract import ROLES, envelope
from teststation.server import create_app


@pytest.fixture
def observed(monkeypatch):
    members = {n: f"http://{n}:9300" for n in "abc"}
    state = {"leader": "a", "term": 1, "commit_index": 4, "quorum": 2,
             "roles": dict(zip(ROLES, ("a", "b", "c", "a"))), "jobs": [],
             "capabilities": {n: list(ROLES) for n in members}}
    available = set(members)
    mutable = {"quorum": True}
    calls = []
    def request(members, path, message=None, timeout=5):
        calls.append((path, message))
        if not mutable["quorum"]:
            raise OSError("no majority")
        if path == "/roles":
            state["roles"][message["role"]] = message["node_id"]
            return {**message, "committed": True}
        return copy.deepcopy(state)
    monkeypatch.setattr(console_module, "mesh_request", request)
    def probe(self, item):
        node, urls = item
        return {"id": node, "label": self.label(node), "url": urls[0], "online": node in available}
    monkeypatch.setattr(ClusterConsole, "_probe", probe)
    console = ClusterConsole(members, controller=object(), labels={"a": "station-1", "b": "station-2", "c": "station-3"})
    yield console, state, available, mutable, calls
    console.close()


def test_live_changes_report_election_role_move_and_peer_loss(observed):
    console, state, available, _, _ = observed
    first = console.snapshot(force=True)
    assert first["leader"] == "a" and first["online"] == 3 and first["required"] == 2
    available.remove("a")
    state.update(leader="b", term=2)
    state["roles"]["executor"] = "b"
    second = console.snapshot(force=True)
    assert second["status"] == "degraded" and second["has_quorum"]
    assert {e["kind"] for e in second["events"]} >= {"node_offline", "leader_elected", "role_changed"}
    assert any(n["id"] == "b" and n["coordinator"] for n in second["nodes"])


def test_quorum_loss_preserves_last_roles_but_does_not_claim_a_current_leader(observed):
    console, _, available, mutable, _ = observed
    before = console.snapshot(force=True)
    available.difference_update(("a", "b"))
    mutable["quorum"] = False
    current = console.snapshot(force=True)
    assert current["roles"] == before["roles"] and current["roles_stale"]
    assert current["leader"] is None and not current["has_quorum"] and current["status"] == "paused"
    assert any(e["kind"] == "quorum_lost" for e in current["events"])


def test_role_changes_commit_and_validate_online_capable_targets(observed):
    console, state, available, _, calls = observed
    reply = console.assign({"role": "monitor", "node_id": "c"})
    assert reply["committed"] and reply["cluster"]["roles"]["monitor"] == "c"
    assert ("/roles", {"role": "monitor", "node_id": "c"}) in calls
    available.remove("b")
    with pytest.raises(ConsoleError, match="online target"):
        console.assign({"role": "monitor", "node_id": "b"})
    state["capabilities"]["c"] = ["triage"]
    with pytest.raises(ConsoleError, match="cannot perform"):
        console.assign({"role": "monitor", "node_id": "c"})
    with pytest.raises(ConsoleError):
        console.assign({"role": [], "node_id": "c"})


def test_failure_demo_rejects_second_loss_and_pending_hardware(observed):
    console, state, available, _, _ = observed
    available.remove("c")
    with pytest.raises(ConsoleError, match="lose the majority"):
        console.start_failover("a")
    available.add("c")
    state["jobs"] = [{"state": "pending", "message": envelope("hardware", "executor", {"action": "set_output"})}]
    with pytest.raises(ConsoleError, match="pin/approval"):
        console.start_failover("a")


def test_summary_without_job_history_keeps_counts_and_blocks_unsafe_outage(observed):
    console, state, _, _, _ = observed
    del state["jobs"]
    state.update(completed=2000, pending=1, pending_non_replayable=True)
    result = console.snapshot(force=True)
    assert result["completed"] == 2000 and result["pending"] == 1
    with pytest.raises(ConsoleError, match="pin/approval"):
        console.start_failover("a")


def test_role_status_page_uses_one_shared_summary_instead_of_four_quorum_reads(observed):
    console, _, _, _, calls = observed
    app = create_app(mesh_members=console.members)
    app.extensions["cluster_console"] = console
    client = app.test_client()
    rows = client.get("/api/cluster").get_json()["nodes"]
    assert len(rows) == 4 and all(row["online"] for row in rows)
    client.get("/api/communication/distributed")
    assert [path for path, _ in calls] == ["/cluster?summary=1"]


def test_console_api_reports_real_role_commit_and_rejects_legacy_mode(observed):
    console, _, _, _, _ = observed
    app = create_app(mesh_members=console.members)
    app.extensions["cluster_console"] = console
    client = app.test_client()
    assert client.get("/api/communication/distributed").get_json()["online"] == 3
    response = client.post("/api/communication/distributed/roles", json={"role": "triage", "node_id": "b"})
    assert response.status_code == 200 and response.get_json()["cluster"]["roles"]["triage"] == "b"
    assert client.post("/api/communication/distributed/failover", json={"node_id": []}).status_code == 400
    legacy = create_app().test_client()
    assert legacy.get("/api/communication/distributed").get_json() == {"enabled": False}
    assert legacy.post("/api/communication/distributed/roles", json={"role": "triage", "node_id": "b"}).status_code == 400


def test_failover_observation_retries_transient_network_errors():
    console = ClusterConsole({"a": "http://a", "b": "http://b", "c": "http://c"})
    attempts = []
    def observe():
        attempts.append(1)
        if len(attempts) == 1:
            raise OSError("election response dropped")
        return {"finished": True}
    assert console._until(observe, 2) == {"finished": True}
    assert len(attempts) == 2


def test_board_recovery_is_armed_before_killing_the_service(tmp_path):
    commands = []
    def run(args, **kwargs):
        commands.append(args)
        return subprocess.CompletedProcess(args, 0, stdout="")
    agent = BoardAgent(tmp_path, runner=run)
    result = agent.execute({"action": "failover", "deployment": "a" * 32, "node_id": "uno_1"})
    assert commands[0][0] == "systemd-run" and "--on-active=60s" in commands[0]
    assert commands[1][2] == "kill" and commands[2][2] == "stop"
    assert result["automatic_recovery_seconds"] == 60


def test_distributed_pipeline_uses_committed_trace_instead_of_legacy_outbox(monkeypatch):
    from teststation.cluster import mesh
    rows = [{"role": role, "node_id": "a", "state": "done", "run_id": "proof",
             "payload": {"trace": list(ROLES)}} for role in ROLES]
    monkeypatch.setattr(mesh, "mesh_request", lambda *args, **kwargs: rows)
    app = create_app(mesh_members={"a": "http://a:9300", "b": "http://b:9300", "c": "http://c:9300"})
    result = app.test_client().get("/api/communication/pipeline/proof").get_json()
    assert result["mode"] == "distributed" and result["verified"]
    assert all(row["result"]["node_id"] == "a" and row["deliveries"] == [] for row in result["roles"])
