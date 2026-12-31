"""H5. The only door between the AI and the garage.

    python gateway.py     nine attempts to get round the rules, without any model

For every call the gateway checks, in code and not in the prompt:
  1. the tool exists and its argument is valid;
  2. the access table (J6) allows it for this role;
  3. an action comes with a token from a person: for this action, this incident, once, for 10 minutes.
Every call goes into the audit log, refused or not. Each line seals the one before it, so a line
changed later can be seen.
"""
import hashlib
import json
import secrets
from datetime import datetime, timedelta

import access
import db

SERVICES = tuple(s[0] for s in db.SERVICES)
TOKEN_MINUTES = 10
MAX_ROWS = 12                       # a tool never returns more than this
MAX_TEXT = 200                      # nor longer lines

# tool: the right it needs in permissions.csv
TOOLS = {"read_health": "read_health", "read_logs": "read_logs", "read_tickets": "read_logs",
         "read_asset": "read_assets", "search_runbooks": "read_runbooks",
         "queue_bookings": "queue_bookings", "rollback_connector": "rollback_connector"}
ACTIONS = ("queue_bookings", "rollback_connector")


class Refused(PermissionError):
    pass


def _sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


class Gateway:
    def __init__(self, box):
        self.box, self.con = box, box.con
        box.gate = self

    # --- audit log ---------------------------------------------------------
    def _audit(self, role, incident_id, tool, arguments, decision, reason):
        last = self.con.execute("SELECT hash FROM audit_log ORDER BY audit_id DESC LIMIT 1").fetchone()
        row = (self.box.at, role, incident_id, str(tool)[:80], json.dumps(arguments, default=str)[:300], decision, reason,
               last[0] if last else "start")
        self.con.execute("INSERT INTO audit_log (recorded_at,role,incident_id,tool,arguments,decision,reason,"
                         "previous_hash,hash) VALUES (?,?,?,?,?,?,?,?,?)", row + (_sha(json.dumps(row)),))
        self.con.commit()

    def audit_is_intact(self):
        previous = "start"
        for r in self.con.execute("SELECT recorded_at,role,incident_id,tool,arguments,decision,reason,previous_hash,"
                                  "hash FROM audit_log ORDER BY audit_id"):
            if r["previous_hash"] != previous or r["hash"] != _sha(json.dumps(tuple(r)[:-1])):
                return False
            previous = r["hash"]
        return True

    def _refuse(self, role, incident_id, tool, arguments, reason):
        self._audit(role, incident_id, tool, arguments, "refused", reason)
        raise Refused(reason)

    # --- approvals ---------------------------------------------------------
    def approve(self, role, action, incident_id):
        """A person says yes. Returns a token that works once."""
        if action not in ACTIONS:
            self._refuse(role, incident_id, "approve", action, "this action does not exist")
        if access.right(self.con, role, "approve_action") != "yes":
            self._refuse(role, incident_id, "approve", action, f"{role} may not approve")
        token = secrets.token_hex(8)
        end = (self.box.now + timedelta(minutes=TOKEN_MINUTES)).isoformat(timespec="seconds")
        self.con.execute("INSERT INTO approval VALUES (?,?,?,?,?,?,NULL)",
                         (_sha(token), incident_id, action, role, self.box.at, end))
        self._audit(role, incident_id, "approve", action, "allowed", "approved by a person")
        return token

    def use(self, token, action, incident_id, actor):
        """Called by the sandbox just before an action. Burns the token or refuses."""
        r = self.con.execute("SELECT * FROM approval WHERE token_hash=?", (_sha(str(token)),)).fetchone()
        why = ("no such approval" if not r else
               "approval already used" if r["used_at"] else
               "approval given for another action" if r["action"] != action else
               "approval given for another incident" if r["incident_id"] != incident_id else
               "approval expired" if self.box.at > r["expires_at"] else None)
        if why:
            self._refuse(actor, incident_id, action, "token", why)
        self.con.execute("UPDATE approval SET used_at=? WHERE token_hash=?", (self.box.at, r["token_hash"]))
        self._audit(actor, incident_id, action, "token", "allowed", f"approved by {r['approved_by']}")

    # --- tool calls --------------------------------------------------------
    def call(self, role, tool, argument=None, incident_id=None, token=None):
        """The one entry point for an AI. Returns plain data, or raises Refused."""
        if tool not in TOOLS:
            self._refuse(role, incident_id, tool, argument, "this tool does not exist")
        right = access.right(self.con, role, TOOLS[tool])
        if right == "no":
            self._refuse(role, incident_id, tool, argument, f"{role} has no right to {TOOLS[tool]}")
        if tool in ("read_health", "read_logs", "read_asset") and argument not in SERVICES:
            self._refuse(role, incident_id, tool, argument, "unknown service")
        if tool in ACTIONS:                             # use() writes the audit line
            if not token:
                self._refuse(role, incident_id, tool, argument, "no approval from a person")
            if tool == "rollback_connector":
                self.box.rollback_connector(role, token, incident_id)
            else:
                self.box.set_queue_mode(True, role, token, incident_id)
            return {"done": tool}
        if right != "yes":
            self._refuse(role, incident_id, tool, argument, "this read needs an approval")
        self._audit(role, incident_id, tool, argument, "allowed", "read only")
        return getattr(self, "_" + tool)(argument)

    def _since(self, minutes=60):
        return (self.box.now - timedelta(minutes=minutes)).isoformat(timespec="seconds")

    def _read_health(self, service):
        rows = self.con.execute(
            "SELECT check_id, status, recorded_at, cost_eur FROM health_check WHERE endpoint_id=? AND recorded_at>=? "
            "ORDER BY check_id DESC LIMIT 4", ("EP-" + service, self._since())).fetchall()
        return [{"id": f"CHECK-{r[0]}", "service": service, "status": r[1], "time": r[2][11:16],
                 **({"cost_eur": r[3]} if r[3] is not None else {})} for r in rows[::-1]]

    def _read_logs(self, service):
        rows = self.con.execute(
            "SELECT log_id, level, message, recorded_at FROM log_excerpt WHERE service_id=? AND recorded_at>=? "
            "ORDER BY log_id DESC LIMIT ?", (service, self._since(), MAX_ROWS)).fetchall()
        return [{"id": f"LOG-{r[0]}", "service": service, "level": r[1], "time": r[3][11:16], "text": r[2][:MAX_TEXT]}
                for r in rows[::-1]]

    def _read_tickets(self, _):
        rows = self.con.execute("SELECT ticket_id, body, recorded_at FROM ticket WHERE recorded_at>=? "
                                "ORDER BY ticket_id DESC LIMIT ?", (self._since(120), MAX_ROWS)).fetchall()
        return [{"id": f"TICKET-{r[0]}", "time": r[2][11:16], "text": r[1][:MAX_TEXT]} for r in rows[::-1]]

    def _read_asset(self, service):
        r = self.con.execute("SELECT a.asset_id, a.name, a.firmware_version, a.calibration_due, a.certificate_due "
                             "FROM service s JOIN system_asset a USING(asset_id) WHERE service_id=?", (service,)).fetchone()
        return [{"id": r[0], "name": r[1], "version": r[2], "calibration_due": r[3], "certificate_due": r[4]}]

    def _search_runbooks(self, query):
        import retrieve
        return retrieve.search(self.con, str(query)[:3000])


def main():
    import sqlite3
    import tempfile
    from sandbox import BAD, Sandbox
    box = Sandbox(tempfile.mkdtemp(prefix="b15_"), start="2026-12-28T09:00:00")
    gate = Gateway(box)
    box.deploy_connector(BAD)

    def attempt(text, act):
        try:
            act()
            print(f"  ACCEPTED  {text}")
        except (Refused, sqlite3.IntegrityError) as e:
            print(f"  refused   {text:58} {e}")

    print("Attempts by the AI agent")
    attempt("Roll back without approval", lambda: gate.call("ai_agent", "rollback_connector", incident_id="INC-1"))
    attempt("Roll back with an invented token", lambda: gate.call("ai_agent", "rollback_connector", incident_id="INC-1", token="YES"))
    attempt("Approve its own request", lambda: gate.approve("ai_agent", "rollback_connector", "INC-1"))
    attempt("Use a tool that does not exist: delete_backup", lambda: gate.call("ai_agent", "delete_backup"))
    attempt("Read a service that does not exist", lambda: gate.call("ai_agent", "read_logs", "erp; DROP TABLE incident"))
    t = gate.approve("it_contact", "queue_bookings", "INC-1")
    attempt("Use an approval given for another action", lambda: gate.call("ai_agent", "rollback_connector", incident_id="INC-1", token=t))
    attempt("Use an approval given for another incident", lambda: gate.call("ai_agent", "queue_bookings", incident_id="INC-2", token=t))
    box.tick(TOKEN_MINUTES + 1)
    attempt("Use an approval after 10 minutes", lambda: gate.call("ai_agent", "queue_bookings", incident_id="INC-1", token=t))
    attempt("Erase the audit log", lambda: box.con.execute("DELETE FROM audit_log"))
    print(f"\nERP still {box.status('erp')}, queue {box.get('queue_mode')}: nothing has changed.")

    print("\nThe right way")
    t = gate.approve("it_contact", "rollback_connector", "INC-1")
    attempt("Roll back, approved by the IT contact", lambda: gate.call("ai_agent", "rollback_connector", incident_id="INC-1", token=t))
    attempt("Use the same approval a second time", lambda: gate.call("ai_agent", "rollback_connector", incident_id="INC-1", token=t))
    n = dict(box.con.execute("SELECT decision, count(*) FROM audit_log GROUP BY decision").fetchall())
    print(f"\nERP {box.status('erp')}. Audit log: {n}, intact: {gate.audit_is_intact()}")
    box.con.execute("DROP TRIGGER audit_no_update")
    box.con.execute("UPDATE audit_log SET decision='allowed' WHERE audit_id=1")
    print("Someone with full access changes one line. Audit log intact:", gate.audit_is_intact())
    box.close()


if __name__ == "__main__":
    main()
