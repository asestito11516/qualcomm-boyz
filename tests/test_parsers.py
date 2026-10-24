"""Unit tests for each node output format parser."""

import json

import pytest

from teststation.capture.parsers import (
    ContractMessageParser,
    FormatParser,
    ParsedLine,
    ParseError,
    SafetyLogParser,
)


TS_NS = 1_791_900_131_123_000_000  # 2026-10-13T14:02:11.123Z


def message(step="classify", source="monitor", target="triage", **payload):
    return json.dumps({
        "version": 1, "message_id": "m-1", "run_id": "run-1", "step": step,
        "source": source, "target": target, "payload": payload,
        "timestamp": "2026-10-13T14:02:11.123Z",
    })


class TestSafetyLog:  # teststation/safety/logging_config.py
    def test_rejection(self):
        assert SafetyLogParser().parse(
            "2026-10-13 14:02:11,123 | WARNING | REJECTED station=station-1 "
            "reason=Requested voltage 5.0 V exceeds station maximum of 3.3 V command={'action': 'set_voltage'}"
        ) == ParsedLine("WARNING", node_ts_ns=TS_NS)

    def test_approval(self):
        parsed = SafetyLogParser().parse(
            "2026-10-13 14:02:11,123 | INFO | APPROVED station=station-2 command={'action': 'read_temperature'}"
        )
        assert parsed.level == "INFO" and parsed.measurement is None

    @pytest.mark.parametrize("line, reason", [
        ("just text", "expected 'timestamp | LEVEL | message'"),
        ("not-a-time | INFO | hi", "unparseable timestamp"),
        ("2026-10-13 14:02:11,123 | LOUD | hi", "unknown log level"),
    ])
    def test_malformed(self, line, reason):
        with pytest.raises(ParseError, match=reason):
            SafetyLogParser().parse(line)


class TestContractMessage:  # teststation/cluster/message.schema.json
    def test_reference_measurement(self):
        line = message(reference={"voltage_v": 3.3, "min_v": 3.0, "max_v": 3.6})
        assert ContractMessageParser().parse(line) == ParsedLine(
            "INFO", "classify", "voltage", 3.3, "V", TS_NS
        )

    def test_failed_triage_is_error(self):
        line = message("report", "triage", "reasoner_reporter",
                       triage={"classification": "voltage_out_of_range"})
        assert ContractMessageParser().parse(line) == ParsedLine("ERROR", "report", node_ts_ns=TS_NS)

    def test_passed_triage_is_info(self):
        line = message("report", "triage", "reasoner_reporter", triage={"classification": "pass"})
        assert ContractMessageParser().parse(line).level == "INFO"

    @pytest.mark.parametrize("line, reason", [
        ('{"version": 1', "invalid JSON"),
        ("[1, 2]", "expected a JSON object"),
        ('{"version": 1}', "missing contract fields"),
        (message().replace('"version": 1', '"version": 2'), "unsupported contract version 2"),
        (message(reference={"voltage_v": "high"}), "is not numeric"),
    ])
    def test_malformed(self, line, reason):
        with pytest.raises(ParseError, match=reason):
            ContractMessageParser().parse(line)


class TestFormatRouting:
    def test_json_goes_to_contract_parser(self):
        assert FormatParser().parse(message()).step == "classify"

    def test_text_goes_to_safety_log_parser(self):
        assert FormatParser().parse("2026-10-13 14:02:11,123 | ERROR | EXECUTION_ERROR").level == "ERROR"
