import itertools

import pytest

from teststation.capture.normalize import Entry, Normalizer
from teststation.capture.store import CaptureStore


TS_NS = 1_791_900_131_123_000_000  # 2026-10-13T14:02:11.123Z
OFFSET_NS = 5 * 10**9               # node clocks 5 s behind the store

SAFETY_LOG = b"2026-10-13 14:02:11,123 | WARNING | REJECTED station=station-1 reason=Pin 9 is not allowed\n"
MONITOR_MSG = (
    b'{"version": 1, "message_id": "m-1", "run_id": "run-1", "step": "classify", "source": "monitor",'
    b' "target": "triage", "payload": {"reference": {"voltage_v": 3.3, "min_v": 3.0, "max_v": 3.6}},'
    b' "timestamp": "2026-10-13T14:02:11.123Z"}\n'
)
TRIAGE_MSG = (
    b'{"version": 1, "message_id": "m-2", "run_id": "run-1", "step": "report", "source": "triage",'
    b' "target": "reasoner_reporter", "payload": {"triage": {"classification": "voltage_out_of_range"}},'
    b' "timestamp": "2026-10-13T14:02:11.123Z"}\n'
)
GOOD_OUTPUT = {"station-1": SAFETY_LOG, "monitor": MONITOR_MSG, "triage": TRIAGE_MSG}

_seqs = itertools.count()


@pytest.fixture
def store(tmp_path):
    s = CaptureStore(tmp_path / "capture.db")
    yield s
    s.close()


@pytest.fixture
def normalizer(store):
    n = Normalizer(store)
    yield n
    n.close()


def capture(store, run_id, node, *chunks):
    """Ingest chunks as captured at store time TS_NS by a node 5 s behind."""
    store.ingest(node, [
        {"run_id": run_id, "seq": next(_seqs), "node_ts_ns": TS_NS - OFFSET_NS,
         "clock_offset_ns": OFFSET_NS, "payload": chunk}
        for chunk in chunks
    ])


# Common schema: run_id, node, step, level, measurement, value, unit, ts


def test_all_nodes_normalize_into_common_schema(store, normalizer):
    for node, output in GOOD_OUTPUT.items():
        capture(store, "run-1", node, output)

    assert normalizer.normalize_run("run-1") == 0.0
    # Line timestamps are shifted onto the store clock.
    assert sorted(normalizer.entries("run-1"), key=lambda e: e.node) == [
        Entry("run-1", "monitor", "classify", "INFO", "voltage", 3.3, "V", TS_NS + OFFSET_NS),
        Entry("run-1", "station-1", None, "WARNING", None, None, None, TS_NS + OFFSET_NS),
        Entry("run-1", "triage", "report", "ERROR", None, None, None, TS_NS + OFFSET_NS),
    ]


def test_lines_split_across_chunks_are_reassembled(store, normalizer):
    line = MONITOR_MSG
    capture(store, "run-1", "monitor", line[:10], line[10:] + line[:5], line[5:])

    normalizer.normalize_run("run-1")
    assert len(normalizer.entries("run-1")) == 2
    assert normalizer.quarantined("run-1") == []


# Malformed entries quarantined, not dropped, with an error reason


def test_malformed_lines_quarantined_with_reason(store, normalizer):
    capture(
        store, "run-1", "station-1",
        b"2026-10-13 14:02:11,123 | INFO | APPROVED station=station-1\n"
        b"garbage line\n"
        b"\n"
        b"2026-10-13 14:02:11,123 | LOUD | hi\n",
    )
    capture(store, "run-1", "station-2", b"2026-10-13 14:02:11,123 | INFO | \xff\n")
    capture(store, "run-1", "monitor", b'{"version": 1}\n')

    normalizer.normalize_run("run-1")

    assert len(normalizer.entries("run-1")) == 1
    assert [(q.node, q.line_no, q.reason, q.raw) for q in normalizer.quarantined("run-1")] == [
        ("monitor", 1, "missing contract fields ['message_id', 'payload', 'run_id', 'source', 'step', 'target', 'timestamp']",
         b'{"version": 1}'),
        ("station-1", 2, "expected 'timestamp | LEVEL | message'", b"garbage line"),
        ("station-1", 4, "unknown log level ' LOUD '", b"2026-10-13 14:02:11,123 | LOUD | hi"),
        ("station-2", 1, "not valid UTF-8", b"2026-10-13 14:02:11,123 | INFO | \xff"),
    ]


# Ingestion error rate shown per run


def test_error_rate_per_run(store, normalizer):
    for node, output in GOOD_OUTPUT.items():
        capture(store, "clean-run", node, output)
    capture(store, "noisy-run", "station-1", GOOD_OUTPUT["station-1"] * 3 + b"bad\n")

    assert normalizer.normalize_run("clean-run") == 0.0
    assert normalizer.normalize_run("noisy-run") == 0.25
    assert normalizer.error_rate("noisy-run") == 0.25
    # Re-normalizing replaces rather than accumulates.
    assert normalizer.normalize_run("noisy-run") == 0.25


def test_cli_shows_error_rate(store, capsys):
    from teststation.capture.__main__ import main

    capture(store, "run-1", "station-4", SAFETY_LOG + b"bad\n")
    main(["--db", str(store.db_path), "errors", "--run", "run-1"])

    out = capsys.readouterr().out
    assert "ingestion error rate 50.0% (1 quarantined)" in out
    assert "station-4 line 2: expected" in out
