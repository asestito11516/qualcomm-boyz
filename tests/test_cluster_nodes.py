import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from teststation.cluster.contract import envelope, validate
from teststation.cluster.node import Node
from teststation.cluster.roles import process
from teststation.cluster.orchestrator import Orchestrator


class ContractAndRecoveryTests(unittest.TestCase):
    def temporary_directory(self):
        scratch = Path(__file__).resolve().parent / "data"
        scratch.mkdir(exist_ok=True)
        return tempfile.TemporaryDirectory(prefix="test-", dir=scratch)

    def test_invalid_contracts(self):
        message = envelope("run-1", "executor", {})
        for change in ({"version": 2}, {"step": "report"}, {"source": "monitor"},
                       {"timestamp": "2026-10-12T12:00:00"}, {"payload": []}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                validate(message | change)

    def test_pending_inbox_and_outbox_survive_restart(self):
        with self.temporary_directory() as directory:
            database = str(Path(directory) / "executor.sqlite3")
            message = envelope("run-1", "executor", {})
            node = Node("executor", database, {})
            node.receive(message)
            node.db.close()  # Restart after ACK, before processing.
            node = Node("executor", database, {})
            node.tick()  # No peer configured: delivery remains queued.
            original = node.db.execute("SELECT body FROM outbox").fetchone()[0]
            node.db.close()
            node = Node("executor", database, {})
            self.assertTrue(node.receive(message)["duplicate"])
            node.tick()
            self.assertEqual(node.results()[0]["state"], "done")
            self.assertEqual(node.db.execute("SELECT body FROM outbox").fetchall(), [(original,)])
            self.assertEqual(node.db.execute("SELECT delivered FROM outbox").fetchone()[0], 0)
            with self.assertRaises(ValueError):
                node.receive(message | {"payload": {"different": True}})
            node.db.close()
            with self.assertRaises(ValueError):
                Node("monitor", database, {})

    def test_bad_run_does_not_block_good_run(self):
        with self.temporary_directory() as directory:
            node = Node("executor", str(Path(directory) / "node.sqlite3"), {})
            node.receive(envelope("bad", "executor", {"trace": "wrong"}))
            node.receive(envelope("good", "executor", {}))
            node.tick()
            self.assertEqual([row["state"] for row in node.results()], ["error", "done"])
            node.db.close()

    def test_classifier_handles_fault_and_missing_evidence(self):
        execution = {"mode": "simulation"}
        for reference, expected in (({}, "station_setup"),
                                     # One bad reading cannot tell a defect from a glitch.
                                     ({"voltage_v": 5, "min_v": 3, "max_v": 3.6}, "unknown"),
                                     ({"samples": [5, 5, 5, 5], "min_v": 3, "max_v": 3.6}, "dut_defect")):
            db = sqlite3.connect(":memory:")
            self.addCleanup(db.close)
            result = process("triage", envelope("test", "triage", {"execution": execution, "reference": reference},
                                                "monitor"), Orchestrator(db))
            self.assertEqual(result["triage"]["classification"], expected)


if __name__ == "__main__":
    unittest.main()
