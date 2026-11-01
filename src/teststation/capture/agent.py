import base64
import json
import logging
import os
import time
from pathlib import Path
from typing import Callable, Protocol


logger = logging.getLogger("teststation.capture")


class StoreClient(Protocol):
    """What a node needs from the store; CaptureStore implements it."""

    def now_ns(self) -> int: ...

    def ingest(self, node_id: str, records: list[dict]) -> list[int]: ...


def measure_clock_offset(client: StoreClient, clock: Callable[[], int], samples: int = 5) -> int:
    """
    Estimate (store clock - node clock) in ns, NTP-style, keeping the
    sample with the smallest round trip.
    """
    best_rtt, best_offset = None, 0
    for _ in range(samples):
        t0 = clock()
        server_ns = client.now_ns()
        t1 = clock()
        if best_rtt is None or t1 - t0 < best_rtt:
            best_rtt, best_offset = t1 - t0, server_ns - (t0 + t1) // 2
    return best_offset


def _fsync_write(path: Path, text: str) -> None:
    tmp = path.with_suffix(".tmp")
    with open(tmp, "w") as fh:
        fh.write(text)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


class NodeCapture:
    """
    Runs on each node. Every capture is fsync'd to a local spool file
    (one JSON line per record) before it is forwarded, so output survives a
    node reboot or store outage. flush() sends records the store has not yet
    acknowledged; re-creating a NodeCapture on the same spool_dir after a
    reboot resumes seq numbering and re-sends anything unacknowledged.
    """

    def __init__(
        self,
        node_id: str,
        spool_dir: str | Path,
        client: StoreClient,
        clock: Callable[[], int] = time.time_ns,
    ):
        self.node_id = node_id
        self.client = client
        self.clock = clock
        self.clock_offset_ns: int | None = None

        spool_dir = Path(spool_dir)
        spool_dir.mkdir(parents=True, exist_ok=True)
        self._spool = spool_dir / f"{node_id}.spool"
        self._ack = spool_dir / f"{node_id}.ack"

        records = self._read_spool()
        self._next_seq = records[-1]["seq"] + 1 if records else 0
        self._acked_seq = int(self._ack.read_text()) if self._ack.exists() else -1

    def _read_spool(self) -> list[dict]:
        """Read the spool, truncating a torn final line left by a power cut."""
        if not self._spool.exists():
            return []

        records, good_end = [], 0
        with open(self._spool, "rb") as fh:
            for line in fh:
                try:
                    if not line.endswith(b"\n"):
                        raise ValueError
                    records.append(json.loads(line))
                except ValueError:
                    break
                good_end += len(line)

        if good_end < self._spool.stat().st_size:
            logger.warning("SPOOL_TRUNCATED node=%s", self.node_id)
            with open(self._spool, "r+b") as fh:
                fh.truncate(good_end)
        return records

    def sync_clock(self) -> int | None:
        try:
            self.clock_offset_ns = measure_clock_offset(self.client, self.clock)
        except Exception as exc:
            logger.warning("CLOCK_SYNC_FAILED node=%s reason=%s", self.node_id, exc)
        return self.clock_offset_ns

    def capture(self, run_id: str, data: bytes) -> int:
        """Durably record one chunk of raw output; returns its seq."""
        seq = self._next_seq
        line = json.dumps({
            "run_id": run_id,
            "seq": seq,
            "node_ts_ns": self.clock(),
            "clock_offset_ns": self.clock_offset_ns,
            "payload": base64.b64encode(data).decode("ascii"),
        })
        with open(self._spool, "a") as fh:
            fh.write(line + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        self._next_seq += 1
        return seq

    def flush(self) -> int:
        """Forward unacknowledged records; returns how many the store confirmed."""
        pending = [r for r in self._read_spool() if r["seq"] > self._acked_seq]
        if not pending:
            return 0

        for r in pending:
            r["payload"] = base64.b64decode(r["payload"])
        try:
            acked = set(self.client.ingest(self.node_id, pending))
        except Exception as exc:
            logger.warning("FORWARD_FAILED node=%s reason=%s", self.node_id, exc)
            return 0

        confirmed = 0
        for r in pending:
            if r["seq"] not in acked:
                break
            confirmed += 1
        if confirmed:
            self._acked_seq = pending[confirmed - 1]["seq"]
            _fsync_write(self._ack, str(self._acked_seq))
        return confirmed
