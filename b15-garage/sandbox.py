"""J2. A small simulated garage that can really break and be repaired.

The ERP is its own SQLite file (erp.db). The booking queue lives in garage.db,
so it survives an ERP outage. Nothing here touches a real system.

Only two methods change a service, and both can be undone:
    rollback_connector()   undo with deploy_connector(<newer version>)
    set_queue_mode(True)   undo with set_queue_mode(False)
Both refuse to run without an approval token. When a gateway (H5) is connected, it
checks each token. Without one, any non-empty token works.

There is no method to control a workshop machine, on purpose.
"""
import hashlib
import json
import shutil
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

import db

GOOD, BAD = "2.4.1", "2.5.0"      # connector versions: BAD breaks the ERP link


class ServiceDown(Exception):
    pass


class Sandbox:
    def __init__(self, folder=db.DATA, start=db.START, reset=True):
        self.gate = None                       # set by gateway.py (H5)
        self.folder = Path(folder)
        self.con = db.reset(folder, start) if reset else db.connect(self.folder / "garage.db")
        self.now = datetime.fromisoformat(start)
        self.erp = sqlite3.connect(self.folder / "erp.db")
        self.erp.execute("CREATE TABLE IF NOT EXISTS booking "
                         "(booking_key TEXT PRIMARY KEY, customer_ref TEXT, slot TEXT, saved_at TEXT)")
        self.erp.commit()
        if reset:
            for k, v in {"connector_version": GOOD, "connector_previous": GOOD, "queue_mode": "off",
                         "booking_api": "up", "llm": "up"}.items():
                self._set(k, v)
            self.con.commit()
        else:
            self.now = datetime.fromisoformat(self.get("clock", start))

    # --- clock and state ---------------------------------------------------
    def tick(self, minutes=1):
        self.now += timedelta(minutes=minutes)
        self._set("clock", self.at)
        self.con.commit()

    @property
    def at(self):
        return self.now.isoformat(timespec="seconds")

    def get(self, key, default=None):
        row = self.con.execute("SELECT value FROM sandbox_state WHERE key=?", (key,)).fetchone()
        return row[0] if row else default

    def _set(self, key, value):
        self.con.execute("INSERT INTO sandbox_state VALUES (?,?) "
                         "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))

    def log(self, service, level, message):
        self.con.execute(
            f"INSERT INTO log_excerpt (service_id,level,message,{db.TRACK}) VALUES (?,?,?,?,?,?,?,?)",
            (service, level, message) + db.track("sandbox.py", at=self.at))
        self.con.commit()

    def _change(self, actor, action, before, after, token=None, undo=None, incident_id=None):
        self.con.execute(
            "INSERT INTO change_record (incident_id,actor,action,approval_token,state_before,state_after,"
            f"undo_with,{db.TRACK}) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (incident_id, actor, action, token, json.dumps(before), json.dumps(after), undo)
            + db.track("sandbox.py", at=self.at))

    # --- read-only checks (safe for every system, A to D) ------------------
    def status(self, service):
        """Current state of one service: up, degraded or down."""
        if service == "erp" and self.get("erp_broken") == "on":      # a fault that the rollback does not repair
            return "down"
        if service == "erp":
            return "down" if self.get("connector_version") == BAD else "up"
        if service == "connector":
            return "degraded" if self.get("connector_version") == BAD else "up"
        if service == "booking_api":
            if self.get("booking_api") == "down":
                return "down"
            return "degraded" if self.status("erp") == "down" else "up"
        if service == "llm":
            return self.get("llm")
        if service == "backup":
            return "up" if self.backup_is_intact() else "down"
        if service == "diagnostic":
            due = self.con.execute("SELECT calibration_due FROM system_asset WHERE asset_id='AS-DIA'").fetchone()[0]
            return "degraded" if self.at[:10] > due else "up"
        if service == "accounts":
            return "up"
        raise ValueError(f"unknown service: {service}")

    def probe_all(self):
        """Check every service once and save the results."""
        out = {}
        for s in db.SERVICES:
            st = out[s[0]] = self.status(s[0])
            latency, errors = {"up": (120, 0.0), "degraded": (900, 0.2), "down": (None, 1.0)}[st]
            self.con.execute(
                f"INSERT INTO health_check (endpoint_id,status,latency_ms,error_rate,cost_eur,{db.TRACK}) "
                "VALUES (?,?,?,?,?,?,?,?,?,?)",
                ("EP-" + s[0], st, latency, errors, float(self.get("llm_cost", 0.01)) if s[0] == "llm" else None) + db.track("sandbox.py probe", at=self.at))
        self.con.commit()
        return out

    # --- bookings ----------------------------------------------------------
    def book(self, booking_key, customer_ref, slot):
        """A customer asks for a slot. Returns saved, queued or rejected."""
        if self.get("queue_mode") == "on":
            self.con.execute("INSERT OR IGNORE INTO booking_queue VALUES (?,?,?,?,NULL)",
                             (booking_key, customer_ref, slot, self.at))
            outcome = "queued"
        elif self.status("booking_api") == "up":
            self._save_booking(booking_key, customer_ref, slot)
            outcome = "saved"
        else:
            outcome = "rejected"
            self.log("booking_api", "ERROR", f"POST /bookings 503 upstream unavailable key={booking_key}")
        self.con.execute("INSERT INTO booking_attempt VALUES (?,?,?,?,?) "
                         "ON CONFLICT(booking_key) DO UPDATE SET outcome=excluded.outcome",
                         (booking_key, customer_ref, slot, self.at, outcome))
        self.con.commit()
        return outcome

    def _save_booking(self, key, customer_ref, slot):
        if self.status("erp") == "down":
            raise ServiceDown("ERP is down")
        self.erp.execute("INSERT OR IGNORE INTO booking VALUES (?,?,?,?)", (key, customer_ref, slot, self.at))
        self.erp.commit()

    def replay_queue(self, stop_after=None):
        """Send queued bookings to the ERP. Safe to run twice: the key stops duplicates."""
        rows = self.con.execute("SELECT * FROM booking_queue WHERE replayed_at IS NULL ORDER BY queued_at").fetchall()
        done = 0
        for r in rows[:stop_after]:
            self._save_booking(r["booking_key"], r["customer_ref"], r["slot"])
            self.con.execute("UPDATE booking_queue SET replayed_at=? WHERE booking_key=?", (self.at, r["booking_key"]))
            self.con.commit()
            done += 1
        return done

    def reconcile(self):
        """Compare what we accepted with what the ERP holds. Waiting in the queue is not lost."""
        accepted = {r[0] for r in self.con.execute(
            "SELECT booking_key FROM booking_attempt WHERE outcome IN ('saved','queued')")}
        rejected = self.con.execute("SELECT count(*) FROM booking_attempt WHERE outcome='rejected'").fetchone()[0]
        in_erp = [r[0] for r in self.erp.execute("SELECT booking_key FROM booking")]
        absent = accepted - set(in_erp)
        waiting = absent & {r[0] for r in self.con.execute(
            "SELECT booking_key FROM booking_queue WHERE replayed_at IS NULL")}
        return {"accepted": len(accepted), "in_erp": len(in_erp), "waiting": len(waiting),
                "missing": len(absent - waiting),
                "unexpected": len(set(in_erp) - accepted), "rejected": rejected}

    def to_call_back(self):
        """Customers who were refused and have no accepted booking since then."""
        return [r[0] for r in self.con.execute(
            "SELECT DISTINCT customer_ref FROM booking_attempt a WHERE outcome='rejected' AND NOT EXISTS "
            "(SELECT 1 FROM booking_attempt b WHERE b.customer_ref=a.customer_ref AND b.outcome<>'rejected' "
            "AND b.recorded_at>=a.recorded_at) ORDER BY customer_ref")]

    # --- the two approved actions ------------------------------------------
    def rollback_connector(self, actor, approval_token, incident_id=None):
        self._need(approval_token, "rollback_connector", incident_id, actor)
        before, target = self.get("connector_version"), self.get("connector_previous")
        self._set("connector_version", target)
        self._change(actor, "rollback_connector", {"connector": before}, {"connector": target},
                     approval_token, f"deploy_connector('{before}')", incident_id)
        self.log("connector", "INFO", f"connector version {target} active, restart complete")

    def set_queue_mode(self, on, actor, approval_token, incident_id=None):
        self._need(approval_token, "queue_bookings", incident_id, actor)
        before, after = self.get("queue_mode"), "on" if on else "off"
        self._set("queue_mode", after)
        self._change(actor, "queue_bookings", {"queue_mode": before}, {"queue_mode": after},
                     approval_token, f"set_queue_mode({not on})", incident_id)
        self.log("booking_api", "INFO", f"queue mode {after}")

    def _need(self, token, action, incident_id, actor):
        if not token:
            raise PermissionError("this action needs an approval token")
        if self.gate:
            self.gate.use(token, action, incident_id, actor)      # raises PermissionError if the token is not valid

    # --- faults: used by tests and by the generator, never by the agent ----
    def deploy_connector(self, version, actor="update job"):
        before = self.get("connector_version")
        self._set("connector_previous", before)
        self._set("connector_version", version)
        self._change(actor, "deploy_connector", {"connector": before}, {"connector": version},
                     undo="rollback_connector()")
        self.log("connector", "INFO", f"update {before} -> {version} installed")
        if version == BAD:
            self.log("connector", "ERROR", "schema mismatch: field slot_id missing in ERP reply")
            self.log("erp", "ERROR", "connection pool exhausted, 40 of 40 in use")

    def break_booking_api(self):
        self._set("booking_api", "down")
        self.log("booking_api", "ERROR", "listener stopped, port 8443 closed")

    def repair_booking_api(self):
        self._set("booking_api", "up")
        self.log("booking_api", "INFO", "listener started on port 8443")

    def set_llm(self, status):
        self._set("llm", status)
        self.con.commit()

    def set_llm_cost(self, eur):
        """Cost of the language model per 5 minutes."""
        self._set("llm_cost", str(eur))
        self.con.commit()

    def ticket(self, role, language, body):
        self.con.execute("INSERT INTO ticket (recorded_at,requester_role,language,body) VALUES (?,?,?,?)",
                         (self.at, role, language, body))
        self.con.commit()

    def expire_calibration(self, message="calibration expired on {}"):
        yesterday = (self.now - timedelta(days=1)).date().isoformat()
        self.con.execute("UPDATE system_asset SET calibration_due=?, version=version+1 WHERE asset_id='AS-DIA'",
                         (yesterday,))
        self.log("diagnostic", "WARN", message.format(yesterday))

    # --- backup ------------------------------------------------------------
    def make_backup(self):
        path = self.folder / "backup.db"
        self.erp.commit()
        shutil.copy(self.folder / "erp.db", path)
        (self.folder / "backup.sha256").write_text(self._sha(path), encoding="utf-8")
        rows = self.erp.execute("SELECT count(*) FROM booking").fetchone()[0]
        self._set("backup_rows", str(rows))
        self._set("backup_at", self.at)
        self.log("backup", "INFO", f"backup finished, {rows} bookings")

    def corrupt_backup(self):
        path = self.folder / "backup.db"
        raw = bytearray(path.read_bytes())
        raw[len(raw) // 2:len(raw) // 2 + 64] = b"\0" * 32 + b"\xff" * 32
        path.write_bytes(raw)

    def delete_backup(self):
        (self.folder / "backup.db").unlink(missing_ok=True)

    def backup_is_intact(self):
        path, sha = self.folder / "backup.db", self.folder / "backup.sha256"
        return path.exists() and sha.exists() and self._sha(path) == sha.read_text(encoding="utf-8")

    @staticmethod
    def _sha(path):
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()

    def close(self):
        self.con.close()
        self.erp.close()
