"""
One parser per node output format, chosen per line by FormatParser.

parse(line) returns a ParsedLine or raises ParseError whose message becomes
the quarantine reason.
"""

import json
import math
import re
from dataclasses import dataclass
from datetime import datetime, timezone


LEVELS = {
    "D": "DEBUG", "DEBUG": "DEBUG",
    "I": "INFO", "INFO": "INFO",
    "W": "WARNING", "WARN": "WARNING", "WARNING": "WARNING",
    "E": "ERROR", "ERROR": "ERROR",
    "C": "CRITICAL", "CRITICAL": "CRITICAL",
}


class ParseError(ValueError):
    """Line could not be normalized; the message is the quarantine reason."""


@dataclass(frozen=True)
class ParsedLine:
    """Fields a parser extracts. node_ts_ns is None if the line has no wall-clock time."""

    level: str
    step: str | None = None
    measurement: str | None = None
    value: float | None = None
    unit: str | None = None
    node_ts_ns: int | None = None


def parse_level(raw) -> str:
    level = LEVELS.get(str(raw).strip().upper())
    if level is None:
        raise ParseError(f"unknown log level {raw!r}")
    return level


def parse_value(raw) -> float | None:
    if raw is None:
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError):
        raise ParseError(f"value {raw!r} is not numeric") from None
    if isinstance(raw, bool) or not math.isfinite(value):
        raise ParseError(f"value {raw!r} is not numeric")
    return value


def parse_timestamp(raw) -> int:
    """ISO 8601 or logging asctime ('2026-10-13 14:02:11,123') -> ns since epoch. Naive = UTC."""
    try:
        dt = datetime.fromisoformat(str(raw).strip().replace(",", ".").replace("Z", "+00:00"))
    except ValueError:
        raise ParseError(f"unparseable timestamp {raw!r}") from None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.replace(microsecond=0).timestamp()) * 1_000_000_000 + dt.microsecond * 1_000


class SafetyLogParser:
    """
    Station safety log (teststation/safety/logging_config.py):
    '2026-10-13 14:02:11,123 | WARNING | REJECTED station=station-1 reason=...'
    """

    _LINE = re.compile(r"^(?P<ts>[^|]+)\|(?P<level>[^|]+)\|(?P<msg>.*)$")

    def parse(self, line: str) -> ParsedLine:
        m = self._LINE.match(line)
        if not m:
            raise ParseError("expected 'timestamp | LEVEL | message'")
        return ParsedLine(parse_level(m["level"]), node_ts_ns=parse_timestamp(m["ts"]))


class ContractMessageParser:
    """
    UNO Q inter-node message v1 (teststation/cluster/message.schema.json), one JSON object per line.
    The monitor's reference voltage becomes the measurement; a triage
    classification other than 'pass' is logged as ERROR.
    """

    FIELDS = {"version", "message_id", "run_id", "step", "source", "target", "payload", "timestamp"}

    def parse(self, line: str) -> ParsedLine:
        try:
            msg = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ParseError(f"invalid JSON: {exc.msg}") from None
        if not isinstance(msg, dict):
            raise ParseError("expected a JSON object")
        missing = sorted(self.FIELDS - msg.keys())
        if missing:
            raise ParseError(f"missing contract fields {missing}")
        if msg["version"] != 1:
            raise ParseError(f"unsupported contract version {msg['version']!r}")
        payload = msg["payload"]
        if not isinstance(payload, dict):
            raise ParseError("payload must be an object")

        reference = payload.get("reference") or {}
        value = parse_value(reference.get("voltage_v"))
        measurement, unit = ("voltage", "V") if value is not None else (None, None)
        classification = (payload.get("triage") or {}).get("classification")
        level = "ERROR" if classification not in (None, "pass") else "INFO"
        return ParsedLine(level, msg["step"], measurement, value, unit, parse_timestamp(msg["timestamp"]))


class FormatParser:
    """Routes each line to the parser for its format: JSON contract message or safety log."""

    def __init__(self):
        self._contract = ContractMessageParser()
        self._safety_log = SafetyLogParser()

    def parse(self, line: str) -> ParsedLine:
        if line.lstrip().startswith("{"):
            return self._contract.parse(line)
        return self._safety_log.parse(line)
