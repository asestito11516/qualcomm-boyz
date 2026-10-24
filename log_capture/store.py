import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable


SCHEMA = """
CREATE TABLE IF NOT EXISTS records (
    run_id           TEXT    NOT NULL,
    node_id          TEXT    NOT NULL,
    seq              INTEGER NOT NULL,
    node_ts_ns       INTEGER NOT NULL,
    clock_offset_ns  INTEGER,
    ts_ns            INTEGER NOT NULL,
    payload          BLOB    NOT NULL,
    PRIMARY KEY (node_id, seq)
);
CREATE INDEX IF NOT EXISTS idx_records_run ON records (run_id, node_id, seq);
"""


@dataclass(frozen=True)
class RawRecord:
    """
    One chunk of raw node output, byte-for-byte.

    ts_ns is the synchronized time on the store clock:
    node_ts_ns + clock_offset_ns (offset is None if the node had not synced).
    """

    run_id: str
    node_id: str
    seq: int
    node_ts_ns: int
    clock_offset_ns: int | None
    ts_ns: int
    payload: bytes


class CaptureStore:
    """
    Single store for raw output from all nodes, keyed by run_id.

    The store's clock is the reference clock nodes sync to. Records are
    idempotent on (node_id, seq), so re-sends after a node reboot never
    duplicate.
    """

    def __init__(self, db_path: str | Path, clock: Callable[[], int] = time.time_ns):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._clock = clock
        self._conn = sqlite3.connect(self.db_path)
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=FULL")
        self._conn.executescript(SCHEMA)

    def close(self) -> None:
        self._conn.close()

    def now_ns(self) -> int:
        return self._clock()

    def ingest(self, node_id: str, records: list[dict]) -> list[int]:
        """Store a node's records; returns the seqs now held by the store."""
        with self._conn:
            self._conn.executemany(
                "INSERT OR IGNORE INTO records"
                " (run_id, node_id, seq, node_ts_ns, clock_offset_ns, ts_ns, payload)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        r["run_id"],
                        node_id,
                        r["seq"],
                        r["node_ts_ns"],
                        r["clock_offset_ns"],
                        r["node_ts_ns"] + (r["clock_offset_ns"] or 0),
                        bytes(r["payload"]),
                    )
                    for r in records
                ],
            )
        return [r["seq"] for r in records]

    def list_nodes(self, run_id: str) -> list[str]:
        rows = self._conn.execute(
            "SELECT DISTINCT node_id FROM records WHERE run_id = ? ORDER BY node_id",
            (run_id,),
        ).fetchall()
        return [row[0] for row in rows]

    def get_records(self, run_id: str, node_id: str | None = None) -> list[RawRecord]:
        """A run's records: in synchronized time order, or in seq order for one node."""
        if node_id is None:
            sql = "SELECT * FROM records WHERE run_id = ? ORDER BY ts_ns, node_id, seq"
            params = (run_id,)
        else:
            sql = "SELECT * FROM records WHERE run_id = ? AND node_id = ? ORDER BY seq"
            params = (run_id, node_id)

        rows = self._conn.execute(sql, params).fetchall()
        return [RawRecord(*row) for row in rows]

    def raw_log(self, run_id: str, node_id: str) -> bytes:
        """A node's raw output for a run, concatenated byte-for-byte."""
        return b"".join(r.payload for r in self.get_records(run_id, node_id))
