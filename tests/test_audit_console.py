"""Console output is a best-effort mirror; durable audit records stay intact."""
import json

import pytest

from teststation.cluster.protocol import Audit


def test_console_shows_receipts_results_and_rejections_without_changing_records(tmp_path, capsys):
    audit = Audit(tmp_path / "events.jsonl")
    events = [
        ("ack", {"station_id": "station_1", "run_id": "demo-123"}),
        ("result", {"station_id": "station_1", "run_id": "demo-123",
                    "message": {"payload": {"status": "failed"}}}),
        ("rejected", {"path": "/messages", "reason": "malformed message"}),
    ]
    for event, values in events:
        audit.write(event, **values)
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 3
    assert "ACK station_id=station_1 run_id=demo-123" in lines[0]
    assert "RESULT station_id=station_1 run_id=demo-123 status=failed" in lines[1]
    assert "REJECTED reason=malformed message" in lines[2]
    saved = [json.loads(line) for line in audit.path.read_text().splitlines()]
    for record, (event, values) in zip(saved, events):
        assert record == {"timestamp": record["timestamp"], "event": event, **values}


def test_poll_failures_are_saved_without_console_chatter(tmp_path, capsys):
    audit = Audit(tmp_path / "events.jsonl")
    audit.write("poll_failed", run_id="demo-123", reason="retry")
    assert capsys.readouterr().out == ""
    assert json.loads(audit.path.read_text())["event"] == "poll_failed"


@pytest.mark.parametrize("error", [BrokenPipeError, OSError, ValueError, UnicodeEncodeError])
def test_console_failure_does_not_fail_the_audit_write(tmp_path, monkeypatch, error):
    audit = Audit(tmp_path / "events.jsonl")
    def unavailable(*args, **kwargs):
        if error is UnicodeEncodeError:
            raise UnicodeEncodeError("ascii", "\u00e9", 0, 1, "unsupported")
        raise error("console unavailable")
    with monkeypatch.context() as patch:
        patch.setattr("builtins.print", unavailable)
        audit.write("ack", station_id="station_1", run_id="demo-123")
    assert json.loads(audit.path.read_text())["event"] == "ack"
