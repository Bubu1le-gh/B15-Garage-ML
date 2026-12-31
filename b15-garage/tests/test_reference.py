"""Checks for J4 to J7. Run with: python -m unittest discover tests"""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
import access, db, generator, restore_test, rules, runbooks    # noqa: E402
from sandbox import BAD, Sandbox                               # noqa: E402


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.box = Sandbox(self.dir.name, start="2026-12-27T09:00:00")
        self.box.con.execute("UPDATE runbook SET approved=1")
        self.box.book("K1", "C1", "s")
        self.box.make_backup()

    def tearDown(self):
        self.box.close()
        self.dir.cleanup()

    def desk(self, answers=None):
        answers = iter(answers or ["T1", "T2", "T3", "T4"])
        return rules.Desk(self.box, lambda text: next(answers), say=lambda text: None)

    def two_checks(self, desk):
        for _ in range(2):
            self.box.tick(5); self.box.probe_all(); desk.step()

    def incidents(self):
        return self.box.con.execute("SELECT * FROM incident ORDER BY incident_id").fetchall()


class RulesTests(Base):
    def test_erp_incident_is_repaired_and_closed(self):
        self.box.deploy_connector(BAD)
        self.two_checks(self.desk())
        inc = self.incidents()[0]
        self.assertEqual((inc["fault_class"], inc["severity"], inc["status"], inc["handled_by"]),
                         ("connector_update_failed", "critical", "closed", "B_rules"))
        self.assertEqual(self.box.status("erp"), "up")
        self.assertEqual(self.box.get("queue_mode"), "off")
        self.assertEqual(self.box.reconcile()["missing"], 0)

    def test_one_bad_check_is_not_an_alert(self):
        self.box.break_booking_api()
        self.box.tick(5); self.box.probe_all()
        self.assertEqual(rules.find_alerts(self.box.con), [])

    def test_nothing_changes_without_approval(self):
        self.box.deploy_connector(BAD)
        self.two_checks(self.desk([None]))
        self.assertEqual(self.incidents()[0]["status"], "escalated")
        self.assertEqual((self.box.status("erp"), self.box.get("queue_mode")), ("down", "off"))

    def test_unapproved_runbook_blocks_the_action(self):
        self.box.con.execute("UPDATE runbook SET approved=0")
        self.box.deploy_connector(BAD)
        self.two_checks(self.desk())
        self.assertEqual(self.incidents()[0]["status"], "escalated")
        self.assertEqual(self.box.status("erp"), "down")

    def test_erp_and_calibration_make_two_incidents(self):
        self.box.deploy_connector(BAD)
        self.box.expire_calibration()
        self.two_checks(self.desk())
        self.assertEqual({i["fault_class"]: i["status"] for i in self.incidents()},
                         {"connector_update_failed": "closed", "calibration_expired": "escalated"})

    def test_booking_api_needs_a_person_then_closes(self):
        desk = self.desk()
        self.box.break_booking_api()
        self.two_checks(desk)
        self.assertEqual(self.box.book("K2", "C", "s"), "queued")
        self.box.repair_booking_api()
        desk.finish(self.incidents()[0]["incident_id"])
        self.assertEqual(self.incidents()[0]["status"], "closed")
        self.assertEqual(self.box.reconcile(), {"accepted": 2, "in_erp": 2, "waiting": 0, "missing": 0, "unexpected": 0, "rejected": 0})

    def test_tickets_get_a_category(self):
        for text, name in (("I cannot log in any more.", "access"), ("La sauvegarde a échoué", "backup"),
                           ("The printer has no paper", "other")):
            self.assertEqual(rules.category(text), name)

    def test_score_on_generated_data(self):
        with tempfile.TemporaryDirectory() as d:
            generator.generate(d, days=30, seed=2, per_class=5)
            r = rules.score(d)
            self.assertEqual(r["found"] + r["false_alarms"], r["incidents"])
            self.assertLessEqual(r["found"], r["faults"])


class RunbookTests(Base):
    def test_seven_complete_runbooks(self):
        rows = runbooks.read_all()
        self.assertEqual(len(rows), 7)
        self.assertEqual([runbooks.problems(r) for r in rows], [[]] * 7)

    def test_every_case_has_a_runbook_with_the_same_action(self):
        books = {r["id"]: r for r in runbooks.read_all()}
        for fault, (_, book, action) in rules.CASES.items():
            if book:
                self.assertEqual(books[book]["action"], action, fault)


class AccessTests(Base):
    def test_the_table_is_safe(self):
        self.assertEqual(access.problems(self.box.con), [])

    def test_a_bad_right_is_seen(self):
        self.box.con.execute("UPDATE permission SET allowed='yes' WHERE role='ai_agent' AND action='rollback_connector'")
        self.box.con.execute("UPDATE permission SET allowed='yes' WHERE role='it_contact' AND action='delete_backup'")
        self.assertEqual(len(access.problems(self.box.con)), 2)

    def test_the_outside_technician_changes_nothing_alone(self):
        rows = self.box.con.execute("SELECT action FROM permission WHERE role='it_technician' AND allowed='yes'")
        self.assertEqual({r[0] for r in rows}, {"read_health", "read_runbooks", "read_assets", "run_restore_test_on_copy"})

    def test_unknown_means_no(self):
        self.assertEqual(access.right(self.box.con, "ai_agent", "format_disk"), "no")
        self.assertEqual(access.right(self.box.con, "visitor", "read_logs"), "no")

    def test_agent_has_exactly_two_actions(self):
        rows = self.box.con.execute("SELECT action FROM permission WHERE role='ai_agent' AND allowed='with_approval'")
        self.assertEqual({r[0] for r in rows}, {"queue_bookings", "rollback_connector"})


class RestoreTests(Base):
    def result(self):
        return restore_test.restore_test(self.box)["result"]

    def test_good_backup_passes_and_live_erp_is_untouched(self):
        before = self.box._sha(self.box.folder / "erp.db")
        self.assertEqual(self.result(), "passed")
        self.assertEqual(self.box._sha(self.box.folder / "erp.db"), before)

    def test_bad_backups_fail(self):
        self.box.corrupt_backup()
        self.assertEqual(self.result(), "failed")
        self.box.make_backup(); self.box.delete_backup()
        self.assertEqual(self.result(), "failed")
        self.box.make_backup(); restore_test.drop_rows_and_sign_again(self.box, keep=0)
        self.assertTrue(self.box.backup_is_intact())      # the checksum alone says "fine"
        self.assertEqual(self.result(), "failed")
        self.box.make_backup(); self.box.tick(48 * 60)
        self.assertEqual(self.result(), "failed")

    def test_result_is_written_in_the_incident(self):
        self.box.corrupt_backup()
        self.two_checks(self.desk())
        inc = self.incidents()[0]
        self.assertEqual((inc["fault_class"], inc["runbook_version"]), ("backup_failed", "RB-05@1.0"))
        restore_test.restore_test(self.box, inc["incident_id"])
        self.assertEqual(self.incidents()[0]["restore_test_result"], "failed")


if __name__ == "__main__":
    unittest.main()
