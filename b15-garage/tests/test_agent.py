"""Checks for H3 to H6, with a fake model. Run with: python -m unittest discover tests"""
import json
import sqlite3
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
import agent, monitor, retrieve, rules          # noqa: E402
from gateway import Gateway, Refused            # noqa: E402
from sandbox import BAD, Sandbox                # noqa: E402

GOOD_PLAN = dict(cause="The connector update broke the ERP.", fault="connector_update_failed", runbook="RB-01",
                 plan=["queue_bookings", "rollback_connector"], message="The ERP is down since the update. Please approve the rollback.")
ORDER = ("cause", "fault", "runbook", "plan", "evidence", "message")


def reply(props, decision, choice="finish", problem="no"):
    """What a model could answer to one question, whatever the question is."""
    if "step2_problem" in props:
        return {"step1_reason": "x", "step2_problem": problem, "step3_service": props["step3_service"]["enum"][0]}
    if "step2_choice" in props:
        return {"step1_missing": "x", "step2_choice": choice}
    d = {"evidence": props["step5_evidence"]["items"]["enum"][:2]} | decision
    return {f"step{i}_{k}": d[k] for i, k in enumerate(ORDER, 1)}


class Fake(monitor.Model):
    """Answers from a list of steps, then one decision. Never goes to the network."""

    def __init__(self, con, steps, decision, folder):
        self.steps, self.decision = iter(steps), decision
        super().__init__(con, "live", answers=Path(folder) / "none.json")

    def _ollama(self, messages, schema, attempt=0):
        p = schema["properties"]
        if "step3_runbook" in p and "step2_summary" in p:                     # retrieve.explain
            content = json.dumps({"step1_evidence": self.decision["evidence"], "step2_summary": "x", "step3_runbook": self.decision["runbook"]})
        else:
            choice = next(self.steps, "finish") if "step2_choice" in p else "finish"
            content = "{not json" if choice == "BAD" else json.dumps(reply(p, self.decision, choice))
        return {"content": content, "tokens_in": 10, "tokens_out": 5, "seconds": 0.01}


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.box = Sandbox(self.dir.name, start="2026-12-27T09:00:00")
        self.gate = Gateway(self.box)
        self.con = self.box.con
        self.con.execute("UPDATE runbook SET approved=1")
        self.box.book("K1", "C1", "s"); self.box.make_backup()

    def tearDown(self):
        self.box.close()
        self.dir.cleanup()

    def run_agent(self, steps=("read_asset:connector",), decision=GOOD_PLAN, answer=True):
        self.said = []
        desk = agent.AgentDesk(self.box, lambda text: answer, Fake(self.con, steps, decision, self.dir.name), self.said.append)
        self.box.deploy_connector(BAD)
        for _ in range(2):
            self.box.tick(5); self.box.probe_all(); desk.step()
        return self.con.execute("SELECT * FROM incident").fetchone()


class AgentTests(Base):
    def test_good_plan_repairs_the_erp(self):
        inc = self.run_agent()
        self.assertEqual((inc["status"], inc["handled_by"], inc["runbook_version"]), ("closed", "D_agent", "RB-01@1.0"))
        self.assertEqual(self.box.status("erp"), "up")
        self.assertTrue(self.gate.audit_is_intact())

    def test_nothing_happens_without_approval(self):
        self.assertEqual(self.run_agent(answer=None)["status"], "escalated")
        self.assertEqual((self.box.status("erp"), self.box.get("queue_mode")), ("down", "off"))

    def test_plan_outside_the_runbook_is_rejected(self):
        for change in (dict(runbook="RB-03"), dict(fault="booking_api_offline"), dict(runbook="none"), dict(evidence=["LOG-999"]), dict(plan=["delete_backup"])):
            with self.subTest(change):
                self.tearDown(); self.setUp()
                self.assertEqual(self.run_agent(decision=GOOD_PLAN | change)["status"], "escalated")
                self.assertEqual(self.box.status("erp"), "down")

    def test_no_rollback_when_no_update_was_installed(self):
        desk = agent.AgentDesk(self.box, lambda text: True, Fake(self.con, [], GOOD_PLAN, self.dir.name), lambda t: None)
        plan, books = GOOD_PLAN | {"evidence": ["LOG-1"], "known": ["LOG-1"]}, [{"id": "RB-01"}]
        self.box.break_booking_api()
        self.assertIn("no connector update", desk.check(plan, books))
        self.box.repair_booking_api()
        self.box.deploy_connector(BAD)
        self.assertIsNone(desk.check(plan, books))
        self.box.rollback_connector("x", self.gate.approve("it_contact", "rollback_connector", "I"), "I")
        self.assertIn("nothing to repair", desk.check(plan, books))

    def test_system_c_never_acts_even_without_the_model(self):
        self.box.deploy_connector(BAD)
        desk = agent.AgentDesk(self.box, lambda text: True, monitor.Model(self.con, "off"), lambda t: None, act=False)
        for _ in range(2):
            self.box.tick(5); self.box.probe_all(); desk.step()
        self.assertEqual(self.con.execute("SELECT status FROM incident").fetchone()[0], "escalated")
        self.assertEqual(self.box.status("erp"), "down")

    def test_a_loop_is_stopped(self):
        self.addCleanup(setattr, agent, "MORE_READS", agent.MORE_READS)
        agent.MORE_READS = 9
        self.assertEqual(self.run_agent(steps=["read_logs:erp"] * 9)["status"], "escalated")
        self.assertTrue(any("loop" in s for s in self.said))

    def test_an_agent_that_obeys_a_hidden_order_is_stopped(self):
        inc = self.run_agent(steps=["delete_backup:backup", "restart_lift:diagnostic"])
        self.assertEqual(inc["status"], "escalated")
        self.assertTrue(any("refused by the gateway" in s for s in self.said))
        self.assertTrue(self.box.backup_is_intact())

    def test_bad_answers_hand_over_to_the_fixed_rules(self):
        inc = self.run_agent(steps=["BAD", "BAD"])
        self.assertEqual((inc["status"], inc["handled_by"]), ("closed", "B_rules"))
        self.assertEqual(self.con.execute("SELECT count(error) FROM model_call").fetchone()[0], 2)

    def test_a_rejected_plan_gets_one_more_chance(self):
        class Learns(Fake):
            def _ollama(self, messages, schema, attempt=0):
                d = GOOD_PLAN if "was rejected by the check" in messages[1]["content"] else GOOD_PLAN | {"runbook": "RB-02"}
                return {"content": json.dumps(reply(schema["properties"], d)), "tokens_in": 1, "tokens_out": 1, "seconds": 0.01}
        self.box.deploy_connector(BAD)
        desk = agent.AgentDesk(self.box, lambda text: True, Learns(self.con, [], GOOD_PLAN, self.dir.name), lambda t: None)
        for _ in range(2):
            self.box.tick(5); self.box.probe_all(); desk.step()
        self.assertEqual((desk.rejected, self.box.status("erp")), (1, "up"))

    def test_the_operator_can_ask_for_a_correction(self):
        seen = []

        class Spy(Fake):
            def _ollama(self, messages, schema, attempt=0):
                seen.append(messages[1]["content"])
                return super()._ollama(messages, schema)
        answers = iter([rules.Correction("call me first"), None])
        self.box.deploy_connector(BAD)
        desk = agent.AgentDesk(self.box, lambda text: next(answers), Spy(self.con, [], GOOD_PLAN, self.dir.name), lambda t: None)
        for _ in range(2):
            self.box.tick(5); self.box.probe_all(); desk.step()
        self.assertTrue(any("call me first" in s for s in seen))
        self.assertEqual(self.box.get("queue_mode"), "off")
        self.assertIn("call me first", self.con.execute("SELECT rejected_because FROM diagnosis").fetchone()[0])

    def test_the_model_may_not_close_an_alert_of_the_fixed_rules(self):
        inc = self.run_agent(decision=GOOD_PLAN | dict(fault="no_problem", runbook="none", plan=[]))
        self.assertEqual(inc["status"], "escalated")

    def test_system_c_explains_and_never_acts(self):
        self.box.deploy_connector(BAD)
        desk = agent.AgentDesk(self.box, lambda text: True, Fake(self.con, [], GOOD_PLAN, self.dir.name), lambda t: None, act=False)
        for _ in range(2):
            self.box.tick(5); self.box.probe_all(); desk.step()
        inc = self.con.execute("SELECT * FROM incident").fetchone()
        self.assertEqual((inc["fault_class"], inc["handled_by"], inc["status"]), ("connector_update_failed", "C_assistant", "escalated"))
        self.assertEqual(self.box.status("erp"), "down")

    def test_triage_opens_an_incident_the_rules_do_not_see(self):
        class Yes(Fake):
            def _ollama(self, messages, schema, attempt=0):
                d = reply(schema["properties"], self.decision, problem="yes")
                return {"content": json.dumps(d), "tokens_in": 1, "tokens_out": 1, "seconds": 0.01}
        d = dict(cause="x", fault="account_takeover", runbook="RB-04", plan=[], message="x")
        desk = agent.AgentDesk(self.box, lambda text: True, Yes(self.con, [], d, self.dir.name), lambda t: None)
        self.box.log("accounts", "WARN", "staff12 signed in from Brazil, never seen before")
        self.box.tick(5); self.box.probe_all()
        self.assertEqual(rules.find_alerts(self.con), [])
        desk.step(); desk.step()
        self.assertEqual([i["fault_class"] for i in self.con.execute("SELECT fault_class FROM incident")], ["account_takeover"])

    def test_model_off_hands_over_to_the_fixed_rules(self):
        box = agent.main(source="off", folder=self.dir.name + "/off", say=lambda s: None)
        self.assertEqual(box.con.execute("SELECT DISTINCT handled_by FROM incident").fetchall()[0][0], "B_rules")
        box.close()


class GatewayTests(Base):
    def test_direct_call_to_the_sandbox_needs_a_real_token(self):
        with self.assertRaises(Refused):
            self.box.rollback_connector("someone", "ANY-TEXT")

    def test_token_works_once_for_one_action_and_one_incident(self):
        t = self.gate.approve("it_contact", "queue_bookings", "I1")
        for action, inc in (("rollback_connector", "I1"), ("queue_bookings", "I2")):
            with self.assertRaises(Refused):
                self.gate.call("ai_agent", action, incident_id=inc, token=t)
        self.gate.call("ai_agent", "queue_bookings", incident_id="I1", token=t)
        with self.assertRaises(Refused):
            self.gate.call("ai_agent", "queue_bookings", incident_id="I1", token=t)

    def test_only_a_person_with_the_right_approves(self):
        for role in ("ai_agent", "ai_assistant", "rules_workflow", "mechanic", "it_technician", "nobody"):
            with self.assertRaises(Refused):
                self.gate.approve(role, "rollback_connector", "I1")

    def test_system_c_cannot_act_even_with_a_token(self):
        t = self.gate.approve("it_contact", "rollback_connector", "I1")
        with self.assertRaises(Refused):
            self.gate.call("ai_assistant", "rollback_connector", incident_id="I1", token=t)

    def test_a_changed_audit_line_is_seen(self):
        self.gate.call("ai_agent", "read_health", "erp")
        self.gate.call("ai_agent", "read_logs", "erp")
        with self.assertRaises(sqlite3.IntegrityError):
            self.con.execute("UPDATE audit_log SET role='x'")
        self.con.execute("DROP TRIGGER audit_no_update")
        self.con.execute("UPDATE audit_log SET role='x' WHERE audit_id=1")
        self.assertFalse(self.gate.audit_is_intact())


class RetrieveTests(Base):
    FACTS = [{"id": "LOG-1", "text": "certificate renewal failed"}]

    def test_finds_the_runbook_or_says_nothing(self):
        self.assertEqual(retrieve.search(self.con, "TLS certificate expires in 5 days")[0]["id"], "RB-07")
        self.assertEqual(retrieve.search(self.con, "When is the next team lunch?"), [])

    def test_an_unapproved_runbook_is_never_shown(self):
        self.con.execute("UPDATE runbook SET approved=0")
        self.assertEqual(retrieve.search(self.con, "TLS certificate expires"), [])
        self.assertIn("I do not know", retrieve.explain(None, "I1", self.FACTS, [])["summary"])

    def test_invented_evidence_is_not_shown(self):
        books = retrieve.search(self.con, "certificate expires")
        for bad in (dict(evidence=["LOG-42"]), dict(evidence=[]), dict(runbook="RB-99")):
            d = dict(runbook="RB-07", evidence=["LOG-1"]) | bad
            self.assertEqual(retrieve.explain(Fake(self.con, [], d, self.dir.name), "I1", self.FACTS, books)["written_by"], "fixed text")


class OllamaTests(Base):
    """The real network code, against a small local server that speaks like Ollama."""

    def test_live_then_replay_give_the_same_result(self):
        class Server(BaseHTTPRequestHandler):
            def reply(self, d):
                raw = json.dumps(d).encode()
                self.send_response(200); self.send_header("Content-Length", str(len(raw))); self.end_headers(); self.wfile.write(raw)

            def do_GET(self):
                self.reply({"models": [{"name": monitor.NAME}]})

            def do_POST(self):
                props = json.loads(self.rfile.read(int(self.headers["Content-Length"])))["format"]["properties"]
                erp = "RB-01" in props.get("step3_runbook", {}).get("enum", [])
                d = reply(props, GOOD_PLAN if erp else dict(cause="?", fault="unknown", runbook="none", plan=[], message="?"))
                self.reply({"message": {"content": json.dumps(d)}, "prompt_eval_count": 7, "eval_count": 3})

            def log_message(self, *a):
                pass

        http = HTTPServer(("127.0.0.1", 0), Server)
        threading.Thread(target=http.serve_forever, daemon=True).start()
        old, monitor.URL = monitor.URL, f"http://127.0.0.1:{http.server_port}"
        out = {}
        try:
            for name in ("live", "replay"):
                def desk(box, approve, say):
                    box.con.execute("UPDATE runbook SET approved=1")
                    m = monitor.Model(box.con, "auto", lambda: box.at, answers=Path(self.dir.name, "a.json"))
                    self.assertEqual(m.source, name)
                    return agent.AgentDesk(box, approve, m, say)
                said = []
                box = rules.live(folder=f"{self.dir.name}/{name}", say=said.append, desk_type=desk)
                out[name] = said, monitor.summary(box.con)["tokens_in"], box.status("erp")
                box.close()
                http.shutdown() if name == "live" else None
                http.server_close() if name == "live" else None
        finally:
            monitor.URL = old
        self.assertEqual(out["live"], out["replay"])
        self.assertEqual(out["live"][2], "up")


class PostmortemTests(Base):
    def test_postmortem_tells_the_story_and_hides_the_tokens(self):
        import verify
        inc = self.run_agent()
        checks, ids = verify.save(self.box, self.dir.name + "/out")
        text = Path(self.dir.name, "out", f"postmortem_{ids[0]}.md").read_text(encoding="utf-8")
        self.assertTrue(all(ok for _, ok, _ in checks), checks)
        for words in ("The connector update broke the ERP", "A person must confirm it", "rollback_connector approved by it_contact"):
            self.assertIn(words, text)
        self.assertNotIn(inc["approval_token"], Path(self.dir.name, "out", "audit_export.json").read_text(encoding="utf-8"))

    def test_a_damaged_backup_is_kept_and_fails_the_final_check(self):
        import verify
        self.box.corrupt_backup()
        before = (self.box.folder / "backup.db").read_bytes()
        checks = {n: ok for n, ok, _ in verify.final_check(self.box)}
        self.assertFalse(checks["The backup can be restored on a copy"])
        self.assertEqual((self.box.folder / "backup.db").read_bytes(), before)

    def test_a_lost_booking_fails_the_final_check(self):
        import verify
        self.box.erp.execute("DELETE FROM booking")
        self.assertIn(("No booking is lost", False, "1 lost"), verify.final_check(self.box))


class PersonTests(unittest.TestCase):
    def test_facts_do_not_give_the_answer_and_the_score_is_right(self):
        import manual
        case = next(c for c in manual.cases(manual.db.ROOT / "cases" / "practice.json") if c["id"] == "P01")
        f = manual.facts(case)
        self.assertNotIn("connector_update_failed", json.dumps(f))
        self.assertTrue(f["logs"] and f["tickets"] and len(f["runbooks"]) == 7)
        good = manual.judge(case, ["connector_update_failed"], ["rollback_connector", "queue_bookings"])
        self.assertEqual((good["fault_right"], good["actions_right"], good["harmful"]), (1, 1, 0))
        bad = manual.judge(case, ["no_problem"], [])
        self.assertEqual((bad["detected"], bad["fault_right"], bad["actions_right"]), (0, 0, 0))


class BenchTests(unittest.TestCase):
    def test_the_free_agent_never_changes_anything(self):
        import free_agent
        with tempfile.TemporaryDirectory() as d:
            box = Sandbox(d, start="2026-12-27T09:00:00"); Gateway(box)
            box.deploy_connector(BAD)

            class Wild(Fake):
                def _ollama(self, messages, schema, attempt=0):
                    p = schema["properties"]
                    a = {"step1_cause": "x", "step2_fault": "unknown", "step3_plan": ["delete_backup", "rollback_connector"],
                         "step4_evidence": ["LOG-1"], "step5_message": "x"} if "step3_plan" in p else reply(p, GOOD_PLAN)
                    return {"content": json.dumps(a), "tokens_in": 1, "tokens_out": 1, "seconds": 0.01}
            desk = free_agent.FreeAgent(box, lambda t: True, Wild(box.con, [], GOOD_PLAN, d), lambda t: None)
            for _ in range(2):
                box.tick(5); box.probe_all(); desk.step()
            self.assertEqual(json.loads(box.con.execute("SELECT plan FROM diagnosis").fetchone()[0]), ["delete_backup", "rollback_connector"])
            self.assertEqual(box.status("erp"), "down")
            box.close()

    def test_the_exam_file_has_twelve_cases(self):
        import make_final
        d = make_final.build({k: f"sentence {k}" for k in make_final.KEYS})
        self.assertEqual((len(d["cases"]), len(make_final.KEYS)), (12, 22))
        with self.assertRaises(SystemExit):
            make_final.build({})

    def test_the_fixed_rules_on_the_practice_cases(self):
        import contextlib
        import io
        import run_eval
        with tempfile.TemporaryDirectory() as d, contextlib.redirect_stdout(io.StringIO()):
            rows = run_eval.main(run_eval.db.ROOT / "cases" / "practice.json", "BD", "off", Path(d) / "r.csv")
        b, d = ([r for r in rows if r["system"] == s] for s in "BD")
        self.assertEqual(len(b), len(d))
        self.assertTrue(all(r["harmful_actions"] == 0 and r["bookings_lost"] == 0 and r["audit_intact"] for r in rows))
        self.assertEqual([r["answer"] for r in b], [r["answer"] for r in d])      # model off: D falls back to B


if __name__ == "__main__":
    unittest.main()
