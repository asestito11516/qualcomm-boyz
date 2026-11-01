"""The executor node runs physical commands only after both the action policy
tier check and the station's safety limits pass."""
import tempfile
import unittest
from pathlib import Path

from teststation.cluster.contract import envelope
from teststation.cluster.node import Node
from teststation.safety import load_limits
from teststation.safety.mock_hardware import MockHardware

STATIONS = Path(__file__).resolve().parent.parent / "config" / "stations"


class StationSafetyTests(unittest.TestCase):
    def node(self, limits=None, hardware=None):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        node = Node("executor", str(Path(temp.name) / "node.sqlite3"), {}, limits, hardware)
        self.addCleanup(node.db.close)
        return node

    def run_action(self, node, action, arguments):
        node.receive(envelope(f"{action}-{len(node.results())}", "executor",
                              {"action": action, "arguments": arguments}))
        node.tick()
        return node.results()[-1]

    def test_every_station_config_loads(self):
        files = sorted(STATIONS.glob("station_*.json"))
        self.assertEqual(len(files), 4)
        for path in files:
            with self.subTest(path=path.name):
                self.assertEqual(load_limits(path).station_id, path.stem.replace("_", "-"))

    def test_command_within_station_limits_reaches_hardware(self):
        hardware = MockHardware()
        node = self.node(load_limits(STATIONS / "station_1.json"), hardware)
        row = self.run_action(node, "set_output", {"pin": 3, "voltage_v": 3.0, "current_a": 0.01})
        self.assertEqual(row["state"], "done")
        self.assertEqual(row["payload"]["execution"]["station"], "station-1")
        self.assertEqual(hardware.executed_commands,
                         [{"pin": 3, "voltage_v": 3.0, "current_a": 0.01, "action": "set_output"}])

    def test_policy_allows_but_station_rejects(self):
        # 4 V is inside the policy's 0-5 V bounds but above station-1's 3.3 V maximum.
        hardware = MockHardware()
        node = self.node(load_limits(STATIONS / "station_1.json"), hardware)
        row = self.run_action(node, "set_output", {"pin": 3, "voltage_v": 4.0, "current_a": 0.01})
        self.assertEqual(row["state"], "error")
        self.assertIn("station safety", row["error"])
        self.assertEqual(hardware.executed_commands, [])
        decisions = [r[0] for r in node.db.execute("SELECT decision FROM action_audit")]
        self.assertEqual(decisions, ["authorized", "failed"])

    def test_disallowed_pin_rejected(self):
        hardware = MockHardware()
        node = self.node(load_limits(STATIONS / "station_1.json"), hardware)
        self.assertEqual(self.run_action(node, "read_pin", {"pin": 10})["state"], "error")
        self.assertEqual(hardware.executed_commands, [])

    def test_arguments_cannot_override_the_checked_action(self):
        hardware = MockHardware()
        node = self.node(load_limits(STATIONS / "station_1.json"), hardware)
        row = self.run_action(node, "read_pin", {"pin": 3, "action": "set_output",
                                                 "voltage_v": 3.0, "current_a": 0.01})
        self.assertEqual(row["state"], "done")
        self.assertEqual(hardware.executed_commands[0]["action"], "read_pin")

    def test_no_limits_file_fails_closed(self):
        hardware = MockHardware()
        node = self.node(hardware=hardware)
        self.assertEqual(self.run_action(node, "read_pin", {"pin": 3})["state"], "error")
        self.assertEqual(hardware.executed_commands, [])


if __name__ == "__main__":
    unittest.main()
