"""Protocol invariants plus the executable, real-process acceptance suite."""
import copy
import json
import threading
import time
import uuid

import pytest

from teststation.cluster.coordinator import Coordinator
from teststation.cluster.protocol import Server, batch, decode, event, request
from teststation.cluster.protocol_test import run_local, run_live
from teststation.cluster.station import Station, handler_for


@pytest.fixture
def station(tmp_path):
    s = Station("s1", str(tmp_path / "station.db"), tmp_path / "station.jsonl")
    yield s
    s.node.db.close()


def test_durable_admission_result_and_idempotency(station, tmp_path):
    message = batch("run", "s1", [{"action": "simulate_dut"}])
    ack = station.receive(message)
    # ACK survives process loss before execution.
    station.node.db.close()
    restored = Station("s1", str(tmp_path / "station.db"), tmp_path / "station.jsonl")
    station.node = restored.node
    assert station.receive(message) == ack
    station.node.tick()
    result = station.result("run")
    assert result["payload"]["status"] == "passed"
    assert station.node.db.execute("SELECT count(*) FROM inbox").fetchone()[0] == 1
    assert station.node.db.execute("SELECT count(*) FROM outbox").fetchone()[0] == 0
    station.node.db.close()
    restored = Station("s1", str(tmp_path / "station.db"), tmp_path / "station.jsonl")
    station.node = restored.node
    assert station.result("run") == result
    assert station.receive(message) == ack
    changed = copy.deepcopy(message)
    changed["payload"]["commands"] = [{"action": "no_such_action"}]
    with pytest.raises(ValueError, match="different content"):
        station.receive(changed)
    with pytest.raises(ValueError, match="different batch"):
        station.receive(batch("run", "s1", [{"action": "simulate_dut"}]))


def test_station_rejects_wrong_direction_identity_and_bad_commands_without_inbox(station):
    for message in [
        batch("run", "s2", [{"action": "simulate_dut"}]),
        batch("run", "s1", []),
        batch("run", "s1", [{"arguments": {}}]),
        batch("run", "s1", [{"action": "simulate_dut", "extra": True}]),
        event("run", "s1", "ack", "batch"),
    ]:
        with pytest.raises(ValueError):
            station.receive(message)
    assert station.node.db.execute("SELECT count(*) FROM inbox").fetchone()[0] == 0


def test_station_safety_and_failure_result(station):
    station.receive(batch("unsafe", "s1", [{"action": "read_pin", "arguments": {"pin": 2}}]))
    station.node.tick()
    result = station.result("unsafe")
    assert result["payload"]["status"] == "failed"
    assert result["payload"]["results"][0]["state"] == "error"
    assert "safety" in result["payload"]["results"][0]["error"]


def test_result_size_failure_is_bounded_and_keeps_command_ids(station):
    message = batch("large", "s1", [{"action": "simulate_dut"}])
    station.receive(message)
    with station.node.db:
        station.node.db.execute("UPDATE inbox SET state='done', result=?", (json.dumps({"huge": "x" * 70000}),))
    result = station.result("large")
    assert result["payload"]["status"] == "failed"
    assert len(json.dumps(result)) < 65536
    assert result["payload"]["results"][0]["message_id"] == str(uuid.uuid5(uuid.NAMESPACE_URL, message["message_id"] + ':0'))


def prepared_coordinator(tmp_path):
    c = Coordinator({"s1": "http://127.0.0.1:1"}, tmp_path / "coordinator.jsonl")
    command = batch("run", "s1", [{"action": "simulate_dut"}])
    c.runs["run"] = {"body": "", "finished": False, "started": time.monotonic(), "stations": {
        "s1": {"state": "pending", "message": command, "last_seen": time.monotonic(), "ack": None, "result": None}}}
    return c, command


def test_result_requires_ack_and_exact_run_station_batch_and_command_ids(tmp_path):
    c, command = prepared_coordinator(tmp_path)
    bid = command["message_id"]
    ack = event("run", "s1", "ack", bid)
    result = event("run", "s1", "result", bid, status="passed", results=[{
        "message_id": str(uuid.uuid5(uuid.NAMESPACE_URL, bid + ':0')),
        "state": "done", "payload": {}, "error": None}])
    with pytest.raises(ValueError, match="out-of-order"):
        c.ingest(result)
    assert c.snapshot("run")["stations"][0]["state"] == "pending"
    c.ingest(ack)
    assert c.ingest(ack)["duplicate"]
    for change in ["station", "run", "batch", "command", "status", "source"]:
        wrong = copy.deepcopy(result)
        if change == "station": wrong["payload"]["station_id"] = "s2"
        elif change == "run": wrong["run_id"] = "other"
        elif change == "batch": wrong["payload"]["batch_message_id"] = "other"
        elif change == "command": wrong["payload"]["results"][0]["message_id"] = "other"
        elif change == "status": wrong["payload"]["status"] = "failed"
        elif change == "source": wrong["source"] = "triage"
        with pytest.raises(ValueError):
            c.ingest(wrong)
        assert c.snapshot("run")["stations"][0]["state"] == "acknowledged"
    with pytest.raises(ValueError, match="wrong station_id or run_id"):
        c.ingest(result, expected_station="s2")
    c.ingest(result)
    assert c.ingest(result)["duplicate"]
    assert c.snapshot("run")["stations"][0]["state"] == "passed"


@pytest.mark.parametrize("raw", ['{"a":1,"a":2}', '{"a":NaN}', '{"a":Infinity}'])
def test_ambiguous_json_rejected(raw):
    with pytest.raises(ValueError):
        decode(raw)


@pytest.mark.parametrize("value", [0, -1, float("nan"), float("inf")])
def test_timeout_must_be_finite_positive(tmp_path, value):
    with pytest.raises(ValueError):
        Coordinator({"s1": "http://127.0.0.1:1"}, tmp_path / "log", station_timeout=value)


def test_reachable_but_stalled_station_has_finite_run_deadline(station, tmp_path):
    server = Server(("127.0.0.1", 0), handler_for(station))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.server_port}"
    c = Coordinator({"s1": url}, tmp_path / "coordinator.jsonl", station_timeout=1, run_timeout=0.3, request_timeout=0.1)
    try:
        c.start(batch("stalled", "*", [{"action": "simulate_dut"}]))
        c.workers[-1].join(3)
        snapshot = c.snapshot("stalled")
        assert snapshot["finished"]
        assert snapshot["stations"][0]["state"] == "failed"
        assert "run_timeout" in (tmp_path / "coordinator.jsonl").read_text()
    finally:
        c.close()
        server.shutdown()
        server.server_close()
        thread.join()


def test_full_acceptance_script_and_saved_verdict(tmp_path):
    path = tmp_path / "acceptance.jsonl"
    report = run_local(path)
    assert report["status"] == "passed", report
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    assert rows[-1]["event"] == "protocol_test_finished"
    assert rows[-1]["status"] == "passed"
    assert {"alternate_station_address", "direct_peer_reads_pending_pass_and_failure",
            "peer_reads_and_rejections_logged"} <= set(report["checks"])


def test_acceptance_failure_is_saved(tmp_path):
    log = tmp_path / "failed.jsonl"
    report = run_live("http://127.0.0.1:1", log)
    assert report["status"] == "failed"
    assert json.loads(log.read_text().splitlines()[-1])["status"] == "failed"


def test_slow_execution_keeps_station_responsive(station, monkeypatch):
    import teststation.cluster.node as node_module
    original = node_module.process
    executing = threading.Event()
    release = threading.Event()

    def slow_process(*args, **kwargs):
        executing.set()
        assert release.wait(4)
        return original(*args, **kwargs)

    monkeypatch.setattr(node_module, "process", slow_process)
    station.receive(batch("slow", "s1", [{"action": "simulate_dut"}]))
    worker = threading.Thread(target=station.work)
    server = Server(("127.0.0.1", 0), handler_for(station))
    serving = threading.Thread(target=server.serve_forever, daemon=True)
    serving.start()
    worker.start()
    try:
        assert executing.wait(2)
        url = f"http://127.0.0.1:{server.server_port}"
        assert request(url + "/result?run_id=slow", timeout=0.2) == {
            "pending": True, "run_id": "slow", "station_id": "s1"}
        assert request(url + "/health", timeout=0.2)["status"] == "ready"
        # Admission also remains available while an earlier batch is running.
        ack = request(url + "/messages", batch("next", "s1", [{"action": "simulate_dut"}]), timeout=0.2)
        assert ack["payload"]["kind"] == "ack"
    finally:
        release.set()
        station.node.stop.set()
        worker.join(5)
        server.shutdown()
        server.server_close()
        serving.join()


def test_new_executor_health_block_is_reported_as_v1_failure(station):
    message = batch('health-blocked', 's1', [{'action': 'simulate_dut'}])
    station.receive(message)
    child_id, raw = station.node.db.execute('SELECT id,body FROM inbox').fetchone()
    child = json.loads(raw)
    health = {'healthy': False, 'checks': [{'check': 'temperature', 'target': 'executor',
              'status': 'failed', 'detail': 'Station overheated'}]}
    child['payload']['health'] = health
    with station.node.db:
        station.node.db.execute('UPDATE inbox SET body=? WHERE id=?', (json.dumps(child), child_id))
    station.node.tick()
    assert station.node.db.execute('SELECT state FROM inbox').fetchone()[0] == 'blocked'
    result = station.result('health-blocked')
    assert result['payload']['status'] == 'failed'
    row = result['payload']['results'][0]
    assert row['state'] == 'error'
    assert row['payload']['health'] == health
    assert 'Station overheated' in row['error']
    assert row['message_id'] == child_id
