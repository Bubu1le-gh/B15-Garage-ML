"""Checks for H1 and H2. Run with: python -m unittest discover tests"""
import sys
import tempfile
import unittest
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).parent.parent))
import classify, db, detect, generator    # noqa: E402

T0 = pd.Timestamp("2026-10-01T10:00:00")


def alerts(*rows):
    return pd.DataFrame([dict(check_id=i, service=s, at=T0 + pd.Timedelta(minutes=m)) for i, (s, m) in enumerate(rows)])


class GroupingTests(unittest.TestCase):
    def test_linked_services_make_one_incident(self):
        d = detect.group_alerts(alerts(("connector", 0), ("erp", 5), ("booking_api", 10), ("diagnostic", 10)))
        self.assertEqual(sorted(d["group"]), ["diagnostic", "erp"])

    def test_long_silence_starts_a_new_incident(self):
        self.assertEqual(len(detect.group_alerts(alerts(("llm", 0), ("llm", 40), ("llm", 100)))), 2)

    def test_one_fault_counts_once(self):
        truth = pd.DataFrame([dict(service="llm", start=T0, end=T0 + pd.Timedelta(hours=3))])
        r = detect.evaluate(detect.group_alerts(alerts(("llm", 0), ("llm", 100))), truth)
        self.assertEqual((r["found"], r["incidents"], r["recall"], r["precision"]), (1, 2, 1.0, 0.5))

    def test_rule_needs_two_bad_checks(self):
        c = pd.DataFrame(dict(service=["erp"] * 5, status=["up", "down", "up", "down", "down"]))
        self.assertEqual(list(detect.threshold_alerts(c).index), [4])


class PipelineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.TemporaryDirectory()
        generator.generate(cls.dir.name, days=30, seed=3, per_class=6)
        cls.r = classify.run(cls.dir.name)

    @classmethod
    def tearDownClass(cls):
        cls.dir.cleanup()

    def test_features_never_use_the_future(self):
        checks, logs, _ = self.r["data"]
        now = checks["at"].min() + pd.Timedelta(days=3)
        t = self.r["detector"].templates
        full = detect.features(checks, logs, t)
        past = detect.features(checks[checks["at"] <= now], logs[logs["at"] <= now], t)
        pd.testing.assert_frame_equal(full[full["at"] <= now].reset_index(drop=True), past.reset_index(drop=True))

    def test_classifier_text_stops_15_minutes_after_the_alert(self):
        checks, logs, tickets = self.r["data"]
        inc, t = self.r["incidents"].iloc[0], self.r["detector"].templates
        limit = inc["start"] + classify.AFTER
        past = tuple(d[d["at"] <= limit] for d in (checks, logs, tickets))
        self.assertEqual(classify.describe(inc["group"], inc["start"], (checks, logs, tickets), t),
                         classify.describe(inc["group"], inc["start"], past, t))

    def test_only_test_days_are_scored(self):
        self.assertTrue((self.r["incidents"]["start"] >= self.r["cut"]).all())
        self.assertTrue((self.r["truth"]["start"] >= self.r["cut"]).all())

    def test_saved_incidents_match(self):
        classify.save(self.r["result"], self.dir.name)
        con = db.connect(f"{self.dir.name}/garage.db")
        rows = con.execute("SELECT count(*), count(fault_class), count(approval_token) FROM incident").fetchone()
        linked = con.execute("SELECT count(*) FROM incident_alert a JOIN health_check h USING (alert_id)").fetchone()[0]
        con.close()
        n = len(self.r["result"])
        self.assertEqual(tuple(rows), (n, n, 0))
        self.assertEqual(linked, int(self.r["result"]["alerts"].sum()))


if __name__ == "__main__":
    unittest.main()
