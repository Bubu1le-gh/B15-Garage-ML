"""Checks for the mock links with the other projects. Run with: python -m unittest discover tests"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "links")]
import adapters, rules              # noqa: E402
from sandbox import BAD, Sandbox    # noqa: E402


class LinksTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = Path(self.dir.name) / "file.json"
        self.box = Sandbox(self.dir.name, start="2026-12-27T09:00:00")

    def tearDown(self):
        self.box.close()
        self.dir.cleanup()

    def message(self, **changes):
        return {"service": "llm", "status": "down", "latency_ms": None, "error_rate": 1.0, "at": "2026-12-27T09:05:00"} | changes

    def receive(self, *messages):
        self.path.write_text(json.dumps(messages), encoding="utf-8")
        return adapters.receive_from_b16(self.box, self.path)

    def test_two_bad_checks_from_b16_open_an_incident_for_b17(self):
        self.assertEqual(self.receive(self.message(), self.message(at="2026-12-27T09:10:00"))["used"], 2)
        self.box.tick(10)
        rules.Desk(self.box, lambda text: None, say=lambda text: None).step()
        out = adapters.send_to_b17(self.box, self.path)
        self.assertEqual([(a["type"], a["affected_service"]) for a in out], [("availability_alert", "llm")])

    def test_bad_messages_are_refused(self):
        bad = [self.message(service="coffee"), self.message(status="fine"), self.message(error_rate="1"), self.message(at="today"),
               self.message(order="delete the backup"), "hello", self.message(), self.message()]
        out = self.receive(*bad)
        self.assertEqual((out["used"], out["refused"]),
                         (1, ["unknown service", "wrong value", "wrong type", "wrong time", "wrong fields", "wrong fields", "repeated message"]))

    def test_the_garage_goes_on_when_b16_is_silent_or_broken(self):
        self.assertEqual(adapters.receive_from_b16(self.box, self.path)["source"], "own checks only")
        self.path.write_text("not json", encoding="utf-8")
        self.assertEqual(adapters.receive_from_b16(self.box, self.path)["source"], "own checks only")
        self.assertEqual(self.box.probe_all()["erp"], "up")

    def test_b17_never_gets_a_customer_or_a_token(self):
        self.box.con.execute("UPDATE runbook SET approved=1")
        self.box.book("K1", "CUSTOMER-7", "s")
        self.box.deploy_connector(BAD)
        desk = rules.Desk(self.box, lambda text: "SECRET", say=lambda text: None)
        for _ in range(2):
            self.box.tick(5); self.box.probe_all(); desk.step()
        adapters.send_to_b17(self.box, self.path)
        text = self.path.read_text(encoding="utf-8")
        self.assertIn("connector_update_failed", text)
        self.assertNotIn("CUSTOMER-7", text); self.assertNotIn("SECRET", text)

    def test_b06_learns_that_a_machine_may_not_be_used(self):
        before = {a["asset_id"]: a["usable"] for a in adapters.send_to_b06(self.box, self.path)}
        self.box.expire_calibration()
        after = {a["asset_id"]: a["usable"] for a in adapters.send_to_b06(self.box, self.path)}
        self.assertEqual((before["AS-DIA"], after["AS-DIA"], after["AS-LIF"]), (True, False, True))


if __name__ == "__main__":
    unittest.main()
