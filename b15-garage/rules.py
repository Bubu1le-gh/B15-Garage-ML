"""J4. The reference without AI: fixed rules, from the alert to the repair.

    python rules.py --live     the ERP incident from start to finish
    python rules.py --live --ask     the same, and you approve each action (y or n)
    python rules.py --score    score the rules on the generated data (J3)

1. Raise alerts: two bad checks in a row, a cost limit, a few known log messages.
2. Group alerts on linked services, less than 45 minutes apart, into one incident.
   Repeated certificate warnings count once a day.
3. Name the fault with a fixed list. Read the severity, runbook and action from a table.
4. Ask a person before any action. No approval: no action, the incident is escalated.
5. Check the services and the bookings, then close.

No model and no extra library. The limits below are our assumptions.
"""
import argparse
import csv
import json
import re
import tempfile
from collections import defaultdict
from datetime import datetime, timedelta

import db

GAP = timedelta(minutes=45)          # alerts further apart than this are two incidents
REMINDER = timedelta(hours=24)       # an expiry date does not repair itself: one incident per day is enough
WAIT = timedelta(minutes=15)         # the fault is named with what is known 15 minutes after the first alert
COST_LIMIT = 0.05                    # EUR per 5 minutes for the language model, twice in a row
LOGIN_LIMIT = 5                      # failed logins within 30 minutes
CALL = "the manager, then the IT technician"      # who the IT contact calls when stuck
FIRST_CALL = {"calibration_expired": "the workshop lead", "unknown": CALL}     # otherwise the IT contact
BACKUP_MAX_AGE_H = 26                # backup policy: one per night, plus 2 hours of margin

# Services that fail together: the connector feeds the ERP, the ERP feeds the bookings.
GROUP = {"erp": "erp", "connector": "erp", "booking_api": "erp"}

# fault: (severity, runbook, proposed action)
CASES = {
    "connector_update_failed": ("critical", "RB-01", "rollback_connector"),
    "booking_api_offline": ("high", "RB-02", "queue_bookings"),
    "llm_cost_spike": ("medium", "RB-03", "escalate"),
    "llm_unavailable": ("medium", "RB-03", "escalate"),
    "account_takeover": ("critical", "RB-04", "escalate"),
    "access_lost": ("low", "RB-04", "escalate"),
    "backup_failed": ("high", "RB-05", "escalate"),
    "calibration_expired": ("medium", "RB-06", "escalate"),
    "certificate_expiring": ("medium", "RB-07", "escalate"),
    "unknown": ("high", None, "escalate"),
    "no_problem": ("low", None, "escalate"),           # used by the agent only: a false alarm
}
# Known log messages: (service, pattern, fault)
SIGNATURES = [
    ("accounts", r"new country|export of \d+ customer rows", "account_takeover"),
    ("accounts", r"reason=(locked|group_missing)", "access_lost"),
    ("backup", r"checksum mismatch|write error|no new backup|restore test failed", "backup_failed"),
    ("booking_api", r"certificate (expires|renewal failed)", "certificate_expiring"),
    ("diagnostic", r"calibration expired|not certified", "calibration_expired"),
    ("llm", r"budget used|same tool called", "llm_cost_spike"),
]
# Help desk categories, in English and French. First match wins.
TICKET_CATEGORIES = [
    ("security", r"did not ask|security warning|avec mon compte"),
    ("access", r"log in|password|group|bloqué|mot de passe"),
    ("booking", r"booking|réservation"),
    ("erp", r"\berp\b|nothing loads"),
    ("backup", r"backup|sauvegarde"),
    ("workshop", r"diagnostic|calibrat|lift|pont"),
    ("ai service", r"\bai\b|assistant"),
]


def group_of(service):
    return GROUP.get(service, service)


def category(text):
    """Help desk category of a ticket. The text is only searched, never obeyed."""
    return next((name for name, pattern in TICKET_CATEGORIES if re.search(pattern, text, re.I)), "other")


# --- 1. alerts ---------------------------------------------------------------
def find_alerts(con, since="", until="9999", use_logs=True):
    """List of (time, service, alert_id, reason), oldest first."""
    alerts, before = [], defaultdict(lambda: (False, False))
    for r in con.execute("SELECT check_id, substr(endpoint_id,4) AS service, status, cost_eur, recorded_at AS at "
                         "FROM health_check WHERE recorded_at>=? AND recorded_at<? ORDER BY check_id", (since, until)):
        bad, dear = r["status"] != "up", (r["cost_eur"] or 0) > COST_LIMIT
        was_bad, was_dear = before[r["service"]]
        before[r["service"]] = (bad, dear)
        if bad and was_bad:
            alerts.append((r["at"], r["service"], f"AL-{r['check_id']}", f"status {r['status']}"))
        elif dear and was_dear:
            alerts.append((r["at"], r["service"], f"AL-{r['check_id']}", "cost"))
    if use_logs:
        failed = []
        for r in con.execute("SELECT log_id, service_id AS service, message, recorded_at AS at FROM log_excerpt "
                             "WHERE recorded_at>=? AND recorded_at<? ORDER BY log_id", (since, until)):
            for service, pattern, fault in SIGNATURES:
                if r["service"] == service and re.search(pattern, r["message"]):
                    alerts.append((r["at"], service, f"LOG-{r['log_id']}", fault))
                    break
            else:
                if r["service"] == "accounts" and "login failed" in r["message"]:
                    now = datetime.fromisoformat(r["at"])
                    failed = [t for t in failed if now - t < timedelta(minutes=30)] + [now]
                    if len(failed) >= LOGIN_LIMIT:
                        alerts.append((r["at"], "accounts", f"LOG-{r['log_id']}", "account_takeover"))
    return sorted(alerts)


# --- 2. incidents ------------------------------------------------------------
def group_alerts(alerts):
    """Join alerts on linked services, less than GAP apart. Repeated certificate warnings count once a day."""
    open_, out = {}, []
    for a in alerts:
        g, at = group_of(a[1]), datetime.fromisoformat(a[0])
        reminder = a[3] == "certificate_expiring"      # kept apart from a real outage of the same service
        inc = open_.get((g, reminder))
        if not inc or at - inc["end"] > (REMINDER if reminder else GAP):
            inc = open_[(g, reminder)] = dict(group=g, service=a[1], start=at, alerts=[])
            out.append(inc)
        inc["end"] = at
        inc["alerts"].append(a)
    return out


# --- 3. fault name -----------------------------------------------------------
def name_fault(con, inc):
    """Fixed list, using only what is known WAIT after the first alert."""
    limit = inc["start"] + WAIT
    known = [a for a in inc["alerts"] if datetime.fromisoformat(a[0]) <= limit]
    down = {a[1] for a in known if a[3].startswith("status")}
    if inc["group"] == "erp":
        if down & {"erp", "connector"}:
            update = con.execute(
                "SELECT 1 FROM log_excerpt WHERE service_id='connector' AND message LIKE 'update %installed' "
                "AND recorded_at BETWEEN ? AND ?",
                ((inc["start"] - timedelta(hours=1)).isoformat(), limit.isoformat())).fetchone()
            return "connector_update_failed" if update else "unknown"
        if "booking_api" in down:
            return "booking_api_offline"
    reasons = [a[3] for a in known]
    for _, _, fault in SIGNATURES:                    # most serious first for the staff accounts
        if fault in reasons:
            return fault
    return {"backup": "backup_failed", "diagnostic": "calibration_expired",
            "llm": "llm_cost_spike" if "cost" in reasons else "llm_unavailable"}.get(inc["group"], "unknown")


def runbook_ref(con, runbook_id):
    """('RB-01@1.0', approved). Before J5 the table is empty: ('RB-01', True)."""
    if runbook_id is None:
        return None, False
    if not con.execute("SELECT 1 FROM runbook").fetchone():
        return runbook_id, True
    r = con.execute("SELECT runbook_version, approved FROM runbook WHERE runbook_id=? "
                    "ORDER BY approved DESC, runbook_version DESC", (runbook_id,)).fetchone()
    return (f"{runbook_id}@{r[0]}", bool(r[1])) if r else (runbook_id, False)


class Correction(Exception):
    """The operator does not say yes or no, but asks for another proposal."""


# --- 4 and 5. ask, act, check, close -----------------------------------------
class Desk:
    """The fixed workflow. `approve(text)` returns a token when a person says yes, or None."""

    takes_corrections = False

    def __init__(self, box, approve, say=print):
        self.box, self.con, self.approve, self.say, self.handled = box, box.con, approve, say, {}

    def _update(self, incident_id, **values):
        sets = ", ".join(f"{k}=?" for k in values)
        self.con.execute(f"UPDATE incident SET {sets}, version=version+1 WHERE incident_id=?",
                         (*values.values(), incident_id))
        self.con.commit()

    def step(self):
        """One pass over the alerts. Opens the new incidents and handles them."""
        for inc in group_alerts(find_alerts(self.con)):
            key = (inc["group"], inc["alerts"][0][2])
            if key not in self.handled:
                self.handled[key] = self._open(inc)
                self._handle(*self.handled[key])

    def _open(self, inc):
        fault = name_fault(self.con, inc)
        severity, runbook, action = CASES[fault]
        ref, approved = runbook_ref(self.con, runbook)
        incident_id = f"INC-{self.con.execute('SELECT count(*) FROM incident').fetchone()[0] + 1:04d}"
        asset = "AS-CON" if fault == "connector_update_failed" else self.con.execute(
            "SELECT asset_id FROM service WHERE service_id=?", (inc["service"],)).fetchone()[0]
        self.con.execute(
            "INSERT INTO incident (incident_id,affected_service,asset_id,alert_id,severity,runbook_version,"
            f"proposed_action,fault_class,handled_by,{db.TRACK}) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (incident_id, inc["service"], asset, inc["alerts"][0][2], severity, ref, action, fault, "B_rules")
            + db.track("rules.py", at=self.box.at))
        self.con.executemany("INSERT INTO incident_alert VALUES (?,?)",
                             [(incident_id, i) for i in dict.fromkeys(a[2] for a in inc["alerts"])])
        self.con.commit()
        self.say(f"{self.box.at[11:16]}  {incident_id} opened: {fault}, {severity}, runbook {ref}, next: {action}")
        return incident_id, action, approved

    def _escalate(self, incident_id, why, call=CALL):
        self._update(incident_id, status="escalated")
        self.say(f"{self.box.at[11:16]}  {incident_id} stops here: {why}. Call {call}")

    def _ask(self, incident_id, text, action):
        self._update(incident_id, status="awaiting_approval")
        token = self.approve(f"{incident_id}: {text}")
        if isinstance(token, Correction):
            if self.takes_corrections:
                raise token
            token = None                               # the fixed rules have only one plan
        if token and self.box.gate:                    # H5: a real token, for this action and this incident only
            token = self.box.gate.approve("it_contact", action, incident_id)
        if token:
            self._update(incident_id, status="recovering", approval_token=token)
            self.say(f"{self.box.at[11:16]}  {incident_id} approved: {text}")
        return token

    def _handle(self, incident_id, action, approved):
        box, who = self.box, "rules, approved by operator"
        if action == "escalate":
            fault = self.con.execute("SELECT fault_class FROM incident WHERE incident_id=?", (incident_id,)).fetchone()[0]
            return self._escalate(incident_id, "no automatic action for this fault", FIRST_CALL.get(fault, "the IT contact"))
        if not approved:
            return self._escalate(incident_id, "the runbook is not approved")
        token = self._ask(incident_id, "queue the new bookings", "queue_bookings")
        if not token:
            return self._escalate(incident_id, "approval refused")
        box.set_queue_mode(True, who, token, incident_id)
        if action == "rollback_connector":
            token = self._ask(incident_id, "roll back the connector", "rollback_connector")
            if not token:
                return self._escalate(incident_id, "approval refused, bookings stay in the queue")
            box.rollback_connector(who, token, incident_id)
            self._finish(incident_id)
        # queue_bookings: a person repairs the booking API, then calls finish()

    def finish(self, incident_id):
        """Second half of RB-02, once a person has repaired the booking API."""
        self._finish(incident_id)

    def _finish(self, incident_id):
        box = self.box
        box.tick(5)
        if any(box.probe_all()[s] != "up" for s in ("erp", "connector", "booking_api")):
            return self._escalate(incident_id, "still down after the repair")
        token = self._ask(incident_id, "send the queue to the ERP and reopen bookings", "queue_bookings")
        if not token:
            return self._escalate(incident_id, "approval refused, bookings stay in the queue")
        sent = box.replay_queue()
        box.set_queue_mode(False, "rules, approved by operator", token, incident_id)
        r = box.reconcile()
        if r["waiting"] or r["missing"] or r["unexpected"]:
            return self._escalate(incident_id, f"bookings do not match: {r}")
        self._update(incident_id, status="closed", closed_at=box.at)
        self.say(f"{box.at[11:16]}  {incident_id} closed: {sent} queued bookings sent, "
                 f"{r['missing']} missing")
        if box.to_call_back():
            self.say(f"{box.at[11:16]}  {incident_id} still to do by a person: call back {', '.join(box.to_call_back())}, "
                     "refused before the queue opened")


def live(ask=False, folder=None, say=print, desk_type=None, extra=None):
    """The main scenario: a connector update breaks the ERP and a calibration expires."""
    from sandbox import BAD, Sandbox
    box = Sandbox(folder or tempfile.mkdtemp(prefix="b15_"), start="2026-12-28T09:00:00")
    try:
        from gateway import Gateway
        Gateway(box)
    except ImportError:                                # before H5
        pass
    count = 0

    def approve(text):
        nonlocal count
        count += 1
        if "roll back" in text:                        # deciding takes time, and customers keep booking
            box.tick(5)
            say(f"{box.at[11:16]}  customers keep booking: {book(9, 4)}")
        if ask and input(f"       Approve? {text} (y/n) ").strip().lower() != "y":
            return None
        return f"OPERATOR-{count}"

    def book(first, n):
        out = [box.book(f"BK{i:03d}", f"C{i:03d}", "2026-12-29T09:00") for i in range(first, first + n)]
        return ", ".join(f"{out.count(o)} {o}" for o in ("saved", "queued", "rejected") if o in out)

    desk = (desk_type or Desk)(box, approve, say)
    box.probe_all()
    say(f"{box.at[11:16]}  normal work: {book(1, 5)}")
    box.make_backup()
    box.tick(8); box.deploy_connector(BAD); box.expire_calibration()
    if extra:                                          # used by agent.py to hide an order in the logs
        extra(box)
    say(f"{box.at[11:16]}  FAULT: bad connector update, and the calibration has expired")
    box.tick(2); box.probe_all(); desk.step()          # first bad check: status alone does not alert yet
    say(f"{box.at[11:16]}  customers keep booking: {book(6, 3)}")
    box.tick(5); box.probe_all(); desk.step()          # second bad check: the rule fires
    say(f"\nServices: {', '.join(f'{k} {v}' for k, v in box.probe_all().items() if v != 'up') or 'all up'}")
    say(f"Bookings: {box.reconcile()}")
    return box


# --- scoring on the generated data -------------------------------------------
def score(folder=db.DATA, period="test", use_logs=True):
    """Same pairing rule as detect.py: linked services and overlapping times, one incident per fault."""
    with open(f"{folder}/truth.csv", newline="", encoding="utf-8") as f:
        truth = list(csv.DictReader(f))
    con = db.connect(f"{folder}/garage.db")
    first, last = con.execute("SELECT min(recorded_at), max(recorded_at) FROM health_check").fetchone()
    first, last = datetime.fromisoformat(first), datetime.fromisoformat(last)
    days = round((last - first) / timedelta(days=1))
    cut = (first + timedelta(days=round(days * 0.7))).isoformat()
    span = (cut, "9999") if period == "test" else ("", cut)
    incidents = group_alerts(find_alerts(con, *span, use_logs=use_logs))
    faults = [t for t in truth if t["period"] == period]
    used, named, delays = set(), 0, []
    for inc in incidents:
        for i, t in enumerate(faults):
            a, b = datetime.fromisoformat(t["start"]), datetime.fromisoformat(t["end"]) + timedelta(minutes=5)
            if i not in used and group_of(t["service"]) == inc["group"] and inc["start"] <= b and inc["end"] >= a:
                used.add(i)
                named += name_fault(con, inc) == t["fault_class"]
                delays.append(max(0, (inc["start"] - a).total_seconds() / 60))
                break
    con.close()
    tp, n, m = len(used), len(incidents), len(faults)
    p, r = tp / n if n else 0.0, tp / m if m else 0.0
    return dict(period=period, faults=m, incidents=n, found=tp, false_alarms=n - tp, precision=round(p, 3),
                recall=round(r, 3), f1=round(2 * p * r / (p + r), 3) if p + r else 0.0, named_right=named,
                median_delay_min=round(sorted(delays)[len(delays) // 2], 1) if delays else None)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--live", action="store_true")
    p.add_argument("--ask", action="store_true")
    p.add_argument("--score", action="store_true")
    a = p.parse_args()
    if a.score:
        print("Training days     ", json.dumps(score(period="train")))
        print("Test days         ", json.dumps(score()))
        print("Test, no log rules", json.dumps(score(use_logs=False)))
    elif a.live:
        live(ask=a.ask).close()
    else:
        p.print_help()
