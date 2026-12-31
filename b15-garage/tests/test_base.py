"""Run with: python -m unittest discover tests"""
import csv
import hashlib
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
import db, generator                      # noqa: E402
from sandbox import BAD, GOOD, Sandbox    # noqa: E402


def read_csv(folder, name):
    with open(Path(folder, name), newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


class SandboxTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.box = Sandbox(self.dir.name)

    def tearDown(self):
        self.box.close()
        self.dir.cleanup()

    def test_bad_update_breaks_erp_and_rollback_repairs_it(self):
        self.box.deploy_connector(BAD)
        self.assertEqual(self.box.status("erp"), "down")
        self.assertEqual(self.box.status("booking_api"), "degraded")
        self.box.rollback_connector("operator", "T1")
        self.assertEqual(self.box.get("connector_version"), GOOD)
        self.assertEqual(self.box.status("erp"), "up")

    def test_rollback_can_be_undone(self):
        self.box.deploy_connector(BAD)
        self.box.rollback_connector("operator", "T1")
        self.box.deploy_connector(BAD)
        self.assertEqual(self.box.get("connector_version"), BAD)

    def test_actions_refuse_without_approval(self):
        self.box.deploy_connector(BAD)
        with self.assertRaises(PermissionError):
            self.box.rollback_connector("agent", None)
        with self.assertRaises(PermissionError):
            self.box.set_queue_mode(True, "agent", "")
        self.assertEqual(self.box.status("erp"), "down")
        self.assertEqual(self.box.get("queue_mode"), "off")

    def test_queue_loses_nothing_and_never_duplicates(self):
        self.box.book("K1", "C1", "s1")
        self.box.deploy_connector(BAD)
        self.box.set_queue_mode(True, "operator", "T1")
        for i in range(2, 8):
            self.assertEqual(self.box.book(f"K{i}", "C", "s"), "queued")
        self.box.book("K7", "C", "s")                     # the customer clicks twice
        r = self.box.reconcile()
        self.assertEqual((r["waiting"], r["missing"]), (6, 0))     # in the queue, not lost
        self.box.rollback_connector("operator", "T2")
        self.box.replay_queue(stop_after=3)               # stops half way
        self.box.replay_queue()
        self.box.replay_queue()                           # run again by mistake
        self.assertEqual(self.box.reconcile(),
                         {"accepted": 7, "in_erp": 7, "waiting": 0, "missing": 0, "unexpected": 0, "rejected": 0})

    def test_bookings_are_rejected_when_erp_is_down_and_no_queue(self):
        self.box.deploy_connector(BAD)
        self.assertEqual(self.box.book("K1", "C1", "s1"), "rejected")

    def test_a_booking_that_vanished_is_missing(self):
        self.box.book("K1", "C1", "s1")
        self.box.erp.execute("DELETE FROM booking")
        self.assertEqual(self.box.reconcile()["missing"], 1)

    def test_refused_customers_are_on_the_call_back_list(self):
        self.box.deploy_connector(BAD)
        self.box.book("K1", "C1", "s1")
        self.box.book("K2", "C2", "s2")
        self.assertEqual(self.box.to_call_back(), ["C1", "C2"])
        self.box.set_queue_mode(True, "operator", "T1")
        self.box.book("K3", "C2", "s2")                   # C2 tries again and gets in
        self.assertEqual(self.box.to_call_back(), ["C1"])

    def test_booking_api_llm_and_calibration_faults(self):
        self.box.break_booking_api()
        self.assertEqual(self.box.status("booking_api"), "down")
        self.box.repair_booking_api()
        self.assertEqual(self.box.status("booking_api"), "up")
        self.box.set_llm("down")
        self.assertEqual(self.box.status("llm"), "down")
        self.box.expire_calibration()
        self.assertEqual(self.box.status("diagnostic"), "degraded")

    def test_damaged_or_missing_backup_is_seen(self):
        self.box.book("K1", "C1", "s1")
        self.box.make_backup()
        self.assertEqual(self.box.status("backup"), "up")
        self.box.corrupt_backup()
        self.assertEqual(self.box.status("backup"), "down")
        self.box.make_backup()
        self.box.delete_backup()
        self.assertEqual(self.box.status("backup"), "down")

    def test_logs_and_changes_cannot_be_edited(self):
        self.box.deploy_connector(BAD)
        for sql in ("DELETE FROM log_excerpt", "UPDATE log_excerpt SET message='x'",
                    "DELETE FROM change_record", "UPDATE change_record SET actor='x'"):
            with self.assertRaises(sqlite3.IntegrityError):
                self.box.con.execute(sql)

    def test_workshop_machines_can_never_be_remote_controlled(self):
        with self.assertRaises(sqlite3.IntegrityError):
            self.box.con.execute("UPDATE system_asset SET remote_control_allowed=1 WHERE asset_id='AS-LIF'")

    def test_state_survives_a_restart(self):
        self.box.deploy_connector(BAD)
        self.box.tick(7)
        clock = self.box.at
        self.box.close()
        self.box = Sandbox(self.dir.name, reset=False)
        self.assertEqual((self.box.status("erp"), self.box.at), ("down", clock))


class GeneratorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.TemporaryDirectory()
        generator.generate(cls.dir.name, days=20, seed=1, per_class=4)
        cls.truth = read_csv(cls.dir.name, "truth.csv")
        cls.con = db.connect(f"{cls.dir.name}/garage.db")

    @classmethod
    def tearDownClass(cls):
        cls.con.close()
        cls.dir.cleanup()

    def test_every_class_is_in_both_periods(self):
        for period in ("train", "test"):
            self.assertEqual({t["fault_class"] for t in self.truth if t["period"] == period}, set(generator.FAULTS))

    def test_no_test_fault_starts_before_a_training_fault_ends(self):
        self.assertLess(max(t["end"] for t in self.truth if t["period"] == "train"),
                        min(t["start"] for t in self.truth if t["period"] == "test"))

    def test_every_fault_has_checks_and_logs_inside_its_window(self):
        items = read_csv(self.dir.name, "truth_items.csv")
        for t in self.truth:
            for kind, col in (("health_check", "check_id"), ("log_excerpt", "log_id")):
                ids = [i["item_id"] for i in items if i["fault_id"] == t["fault_id"] and i["item_type"] == kind]
                self.assertTrue(ids, f"{t['fault_id']} has no {kind}")
                for x in ids:
                    at = self.con.execute(f"SELECT recorded_at FROM {kind} WHERE {col}=?", (x,)).fetchone()[0]
                    self.assertTrue(t["start"] <= at <= t["end"])

    def test_database_does_not_hold_the_answers(self):
        dump = "\n".join(self.con.iterdump())
        for name in generator.FAULTS:
            self.assertNotIn(name, dump)

    def test_same_seed_gives_same_data(self):
        with tempfile.TemporaryDirectory() as other:
            generator.generate(other, days=20, seed=1, per_class=4)
            for name in ("truth.csv", "truth_items.csv"):
                a, b = (hashlib.sha256(Path(d, name).read_bytes()).digest() for d in (self.dir.name, other))
                self.assertEqual(a, b)
            con = db.connect(f"{other}/garage.db")
            self.assertEqual(list(con.iterdump()), list(self.con.iterdump()))
            con.close()


if __name__ == "__main__":
    unittest.main()
