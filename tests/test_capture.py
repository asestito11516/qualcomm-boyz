import itertools
import os

import pytest

from teststation.capture.agent import NodeCapture
from teststation.capture.store import CaptureStore


NODES = ["station-1", "station-2", "station-3", "station-4"]
SKEW_NS = {"station-1": 0, "station-2": 3 * 10**9, "station-3": -7 * 10**9, "station-4": 120 * 10**9}


class FakeClock:
    """Shared reference time advancing 1 ms per reading."""

    def __init__(self):
        self._ticks = itertools.count()

    def __call__(self) -> int:
        return 1_760_000_000 * 10**9 + next(self._ticks) * 10**6

    def skewed(self, skew_ns: int):
        return lambda: self() + skew_ns


class OfflineClient:
    def now_ns(self):
        raise ConnectionError("store unreachable")

    def ingest(self, node_id, records):
        raise ConnectionError("store unreachable")


@pytest.fixture
def clock():
    return FakeClock()


@pytest.fixture
def store(tmp_path, clock):
    s = CaptureStore(tmp_path / "capture.db", clock=clock)
    yield s
    s.close()


# All 4 nodes write to one store keyed by run_id with synchronized timestamps


def test_four_nodes_one_store_synchronized_timestamps(tmp_path, store, clock):
    nodes = {
        n: NodeCapture(n, tmp_path / n, store, clock=clock.skewed(SKEW_NS[n]))
        for n in NODES
    }
    for node in nodes.values():
        node.sync_clock()

    # Interleave captures in a known real-time order across skewed clocks.
    order = []
    for i in range(3):
        for n in NODES:
            nodes[n].capture("run-1", f"{n}:{i}".encode())
            order.append(f"{n}:{i}".encode())
    for node in nodes.values():
        node.flush()

    records = store.get_records("run-1")
    assert store.list_nodes("run-1") == NODES
    assert [r.payload for r in records] == order
    for r in records:
        assert r.clock_offset_ns == pytest.approx(-SKEW_NS[r.node_id], abs=10**6)
        assert r.ts_ns == r.node_ts_ns + r.clock_offset_ns


def test_unsynced_capture_is_kept(tmp_path, store):
    node = NodeCapture("station-1", tmp_path, store)
    node.capture("run-1", b"before sync\n")
    node.flush()

    [record] = store.get_records("run-1")
    assert record.clock_offset_ns is None
    assert record.ts_ns == record.node_ts_ns


# Raw logs retrievable per run and per node


def test_raw_logs_per_run_and_node(tmp_path, store):
    for n in NODES:
        node = NodeCapture(n, tmp_path / n, store)
        node.capture("run-a", f"{n} a\n".encode())
        node.capture("run-b", f"{n} b\n".encode())
        node.flush()

    assert store.raw_log("run-a", "station-3") == b"station-3 a\n"
    assert store.raw_log("run-b", "station-3") == b"station-3 b\n"
    assert len(store.get_records("run-a")) == 4
    assert {r.node_id for r in store.get_records("run-b", "station-2")} == {"station-2"}


def test_cli_dump_writes_raw_log(tmp_path, store, capfdbinary):
    from teststation.capture.__main__ import main

    node = NodeCapture("station-1", tmp_path, store)
    node.capture("run-1", b"\x00raw\xff\n")
    node.flush()

    main(["--db", str(store.db_path), "dump", "--run", "run-1", "--node", "station-1"])
    assert capfdbinary.readouterr().out == b"\x00raw\xff\n"


# Nothing is dropped or summarized at capture time


@pytest.mark.parametrize(
    "payload",
    [b"", b"\x00\xff\xfe not utf-8 \r\n\r\n", b"  whitespace  \n\n", os.urandom(1024 * 1024)],
    ids=["empty", "binary", "whitespace", "1MiB-random"],
)
def test_payload_bytes_preserved_exactly(tmp_path, store, payload):
    node = NodeCapture("station-1", tmp_path, store)
    node.capture("run-1", payload)
    node.flush()
    assert store.raw_log("run-1", "station-1") == payload


def test_store_outage_buffers_then_delivers(tmp_path, store):
    node = NodeCapture("station-1", tmp_path, OfflineClient())
    for i in range(10):
        node.capture("run-1", f"{i}\n".encode())
    assert node.flush() == 0

    node.client = store
    assert node.flush() == 10
    assert store.raw_log("run-1", "station-1") == b"".join(f"{i}\n".encode() for i in range(10))


def test_resend_does_not_duplicate(tmp_path, store):
    node = NodeCapture("station-1", tmp_path, store)
    node.capture("run-1", b"once\n")
    node.flush()

    (tmp_path / "station-1.ack").unlink()
    assert NodeCapture("station-1", tmp_path, store).flush() == 1
    assert store.raw_log("run-1", "station-1") == b"once\n"


# Storage survives a node reboot


def test_unsent_output_survives_node_reboot(tmp_path, store):
    node = NodeCapture("station-2", tmp_path, OfflineClient())
    node.capture("run-1", b"before reboot\n")
    del node

    node = NodeCapture("station-2", tmp_path, store)
    node.capture("run-1", b"after reboot\n")
    assert node.flush() == 2
    assert [r.seq for r in store.get_records("run-1", "station-2")] == [0, 1]
    assert store.raw_log("run-1", "station-2") == b"before reboot\nafter reboot\n"


def test_torn_write_from_power_loss_is_truncated(tmp_path, store):
    node = NodeCapture("station-1", tmp_path, OfflineClient())
    node.capture("run-1", b"complete\n")
    with open(tmp_path / "station-1.spool", "a") as fh:
        fh.write('{"run_id": "run-1", "se')

    node = NodeCapture("station-1", tmp_path, store)
    node.capture("run-1", b"next\n")
    node.flush()
    assert store.raw_log("run-1", "station-1") == b"complete\nnext\n"


def test_store_survives_restart(tmp_path):
    store = CaptureStore(tmp_path / "capture.db")
    node = NodeCapture("station-4", tmp_path, store)
    node.capture("run-1", b"persisted\n")
    node.flush()
    store.close()

    assert CaptureStore(tmp_path / "capture.db").raw_log("run-1", "station-4") == b"persisted\n"
