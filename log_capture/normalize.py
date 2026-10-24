import sqlite3
from dataclasses import astuple, dataclass

from .parsers import FormatParser, ParseError
from .store import CaptureStore, RawRecord


SCHEMA = """
CREATE TABLE IF NOT EXISTS entries (
    run_id       TEXT    NOT NULL,
    node         TEXT    NOT NULL,
    step         TEXT,
    level        TEXT    NOT NULL,
    measurement  TEXT,
    value        REAL,
    unit         TEXT,
    ts           INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS quarantine (
    run_id   TEXT    NOT NULL,
    node     TEXT    NOT NULL,
    line_no  INTEGER NOT NULL,
    reason   TEXT    NOT NULL,
    raw      BLOB    NOT NULL
);
"""


@dataclass(frozen=True)
class Entry:
    """The common schema. ts is ns since epoch on the store's reference clock."""

    run_id: str
    node: str
    step: str | None
    level: str
    measurement: str | None
    value: float | None
    unit: str | None
    ts: int


@dataclass(frozen=True)
class Quarantined:
    run_id: str
    node: str
    line_no: int
    reason: str
    raw: bytes


def split_lines(records: list[RawRecord]):
    """
    Yield (line_no, line_bytes, record_where_line_started), reassembling
    lines that span chunks. A final line without a newline is still yielded.
    """
    pending, source, line_no = b"", None, 0
    for rec in records:
        parts = rec.payload.split(b"\n")
        for part in parts[:-1]:
            line_no += 1
            yield line_no, pending + part, source or rec
            pending, source = b"", None
        if parts[-1]:
            source = source or rec
            pending += parts[-1]
    if pending:
        yield line_no + 1, pending, source


class Normalizer:
    """
    Normalizes a run's raw captures into the common schema. Every non-blank
    line becomes an Entry or is quarantined with its raw bytes and a reason.
    Re-normalizing a run replaces its previous results.
    """

    def __init__(self, store: CaptureStore, parser_cls=FormatParser):
        self.store = store
        self.parser_cls = parser_cls
        self._conn = sqlite3.connect(store.db_path)
        self._conn.executescript(SCHEMA)

    def close(self) -> None:
        self._conn.close()

    def normalize_run(self, run_id: str) -> float:
        """Normalize and store a run; returns its ingestion error rate."""
        entries, quarantined = [], []

        for node in self.store.list_nodes(run_id):
            parser = self.parser_cls()

            for line_no, raw, source in split_lines(self.store.get_records(run_id, node)):
                raw = raw.removesuffix(b"\r")
                if not raw.strip():
                    continue
                try:
                    try:
                        text = raw.decode("utf-8")
                    except UnicodeDecodeError:
                        raise ParseError("not valid UTF-8") from None
                    parsed = parser.parse(text)
                except ParseError as exc:
                    quarantined.append(Quarantined(run_id, node, line_no, str(exc), raw))
                    continue

                if parsed.node_ts_ns is None:
                    ts = source.ts_ns
                else:
                    ts = parsed.node_ts_ns + (source.clock_offset_ns or 0)
                entries.append(Entry(
                    run_id, node, parsed.step, parsed.level,
                    parsed.measurement, parsed.value, parsed.unit, ts,
                ))

        with self._conn:
            self._conn.execute("DELETE FROM entries WHERE run_id = ?", (run_id,))
            self._conn.execute("DELETE FROM quarantine WHERE run_id = ?", (run_id,))
            self._conn.executemany(
                "INSERT INTO entries VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                [astuple(e) for e in entries],
            )
            self._conn.executemany(
                "INSERT INTO quarantine VALUES (?, ?, ?, ?, ?)",
                [astuple(q) for q in quarantined],
            )
        return self.error_rate(run_id)

    def entries(self, run_id: str) -> list[Entry]:
        rows = self._conn.execute(
            "SELECT * FROM entries WHERE run_id = ? ORDER BY ts, node", (run_id,)
        )
        return [Entry(*row) for row in rows]

    def quarantined(self, run_id: str) -> list[Quarantined]:
        rows = self._conn.execute(
            "SELECT * FROM quarantine WHERE run_id = ? ORDER BY node, line_no", (run_id,)
        )
        return [Quarantined(*row) for row in rows]

    def error_rate(self, run_id: str) -> float:
        """quarantined / (normalized + quarantined) for the run; 0.0 if empty."""
        (ok,) = self._conn.execute("SELECT COUNT(*) FROM entries WHERE run_id = ?", (run_id,)).fetchone()
        (bad,) = self._conn.execute("SELECT COUNT(*) FROM quarantine WHERE run_id = ?", (run_id,)).fetchone()
        return bad / (ok + bad) if ok + bad else 0.0
