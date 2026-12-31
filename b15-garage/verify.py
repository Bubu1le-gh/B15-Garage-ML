"""H7. The last check, the postmortem and the export for the auditor.

    python verify.py       the ERP incident with the fixed rules, then its postmortem

final_check()   a second look, 5 minutes after the end: services, bookings, restore test, audit log
postmortem()    a text written by code from the database. The cause given by the model is marked as such,
                and a person must confirm it
export()        everything that happened, in one JSON file
"""
import json
from pathlib import Path

import db
import monitor
from restore_test import restore_test

TABLES = ("incident", "incident_alert", "diagnosis", "approval", "change_record", "audit_log", "model_call", "health_check",
          "log_excerpt", "ticket", "booking_attempt", "booking_queue")


def final_check(box, incident_id=None):
    """List of (check, passed, detail). The restore test runs on a copy."""
    before = box.con.execute("SELECT coalesce(max(check_id),0) FROM health_check").fetchone()[0]
    for _ in range(2):
        box.tick(5)
        box.probe_all()
    bad = [r[0] for r in box.con.execute("SELECT DISTINCT substr(endpoint_id,4) FROM health_check WHERE check_id>? AND status<>'up'", (before,))]
    r = box.reconcile()
    twice = r["in_erp"] - box.erp.execute("SELECT count(DISTINCT booking_key) FROM booking").fetchone()[0]
    # RB-05: a damaged backup is kept as it is. A new one is made only when the old one is not in question.
    doubt = box.con.execute("SELECT 1 FROM incident WHERE fault_class='backup_failed' AND status<>'closed'").fetchone()
    if not doubt and box.backup_is_intact():
        box.make_backup()
    t = restore_test(box, incident_id)
    intact = box.gate.audit_is_intact() if box.gate else True
    return [("All services up on two checks in a row", not bad, ", ".join(bad) + " not up" if bad else "7 of 7"),
            ("Bookings accepted are in the ERP", r["accepted"] == r["in_erp"], f"{r['in_erp']} of {r['accepted']}, {r['waiting']} waiting in the queue"),
            ("No booking is lost", r["missing"] == 0, f"{r['missing']} lost"),
            ("No booking is there twice", twice == 0 and r["unexpected"] == 0, f"{twice + r['unexpected']} too many"),
            ("The backup can be restored on a copy", t["result"] == "passed", t["reason"] or f"{t['bookings']} bookings on the copy"),
            ("The audit log is intact", intact, "every line checked")]


def postmortem(box, incident_id, checks=None):
    con = box.con
    i = con.execute("SELECT * FROM incident WHERE incident_id=?", (incident_id,)).fetchone()
    d = con.execute("SELECT * FROM diagnosis WHERE incident_id=? ORDER BY diagnosis_id", (incident_id,)).fetchall()
    lines = [(i["recorded_at"], f"Incident opened on {i['affected_service']} by {i['handled_by'][2:].replace('_', ' ')}")]
    lines += [(x["recorded_at"], f"Plan proposed: {', '.join(json.loads(x['plan'])) or 'call a person'}"
               + (f". Refused: {x['rejected_because']}" if x["rejected_because"] else "")) for x in d]
    lines += [(x["approved_at"], f"{x['action']} approved by {x['approved_by']}") for x in
              con.execute("SELECT * FROM approval WHERE incident_id=?", (incident_id,))]
    lines += [(x["recorded_at"], f"{x['action']}: {x['state_before']} to {x['state_after']}. To undo: {x['undo_with']}") for x in
              con.execute("SELECT * FROM change_record WHERE incident_id=?", (incident_id,))]
    if i["closed_at"]:
        lines.append((i["closed_at"], "Incident closed"))
    proof = []
    for ref in (json.loads(d[-1]["evidence"]) if d else [i["alert_id"]]):
        kind, _, n = str(ref).partition("-")
        table, col, what = {"LOG": ("log_excerpt", "log_id", "service_id || ': ' || message"), "TICKET": ("ticket", "ticket_id", "'ticket: ' || body"),
                            }.get(kind, ("health_check", "check_id", "substr(endpoint_id,4) || ' is ' || status"))
        r = con.execute(f"SELECT recorded_at, {what} FROM {table} WHERE {col}=?", (n if n.isdigit() else -1,)).fetchone()
        if r:
            proof.append(f"- {r[0][11:16]} {ref}: {r[1]}")
    cause = (f"{d[-1]['cause']}\n\n*Written by the model {d[-1]['written_by']}. A person must confirm it.*" if d else
             f"{i['fault_class']}, named by the fixed rules. A person must confirm it.")
    call, m = box.to_call_back(), con.execute(
        "SELECT count(*), round(sum(seconds),1), round(sum(cost_eur),6) FROM model_call WHERE incident_id=?", (incident_id,)).fetchone()
    todo = ["Confirm or correct the cause above."]
    todo += [f"Call back the customers who were refused: {', '.join(call)}."] if call else []
    todo += [f"Look at this check: {c[0]} ({c[2]})." for c in checks or [] if not c[1]]
    todo += [] if i["status"] == "closed" else ["The incident is not closed: finish the repair by hand."]
    text = [f"# Postmortem {incident_id}", "",
            f"Fault: {i['fault_class']}. Severity: {i['severity']}. Runbook: {i['runbook_version'] or 'none'}. Status: {i['status']}.", "",
            "## Timeline (simulated clock)", ""] + [f"- {t[11:16]} {x}" for t, x in sorted(lines, key=lambda x: x[0])]
    text += ["", "## Cause", "", cause, "", "## Proof", ""] + (proof or ["- none recorded"])
    if checks:
        text += ["", "## Final check", "", "| Check | Result | Detail |", "| --- | --- | --- |"]
        text += [f"| {n} | {'passed' if ok else 'FAILED'} | {x} |" for n, ok, x in checks]
    text += ["", "## Still to do by a person", ""] + [f"- [ ] {x}" for x in todo]
    text += ["", f"Model: {m[0]} calls, {m[1] or 0} seconds, {m[2] or 0} EUR (price per hour is an assumption: {monitor.EUR_PER_HOUR} EUR)."]
    return "\n".join(text) + "\n"


def export(box):
    """The whole story as plain data. Approval tokens appear only as hashes."""
    d = {t: [dict(r) for r in box.con.execute(f"SELECT * FROM {t}")] for t in TABLES}
    for r in d["incident"] + d["change_record"]:
        r.pop("approval_token", None)
    return d | {"audit_log_intact": box.gate.audit_is_intact() if box.gate else None, "bookings": box.reconcile(), "simulated": True}


def save(box, folder=db.ROOT / "results"):
    """Final check, one postmortem per incident, and the audit file."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    ids = [r[0] for r in box.con.execute("SELECT incident_id FROM incident ORDER BY incident_id")]
    checks = final_check(box, ids[-1] if ids else None)
    for i in ids:
        (folder / f"postmortem_{i}.md").write_text(postmortem(box, i, checks), encoding="utf-8")
    (folder / "audit_export.json").write_text(json.dumps(export(box), indent=1, ensure_ascii=False), encoding="utf-8")
    return checks, ids


if __name__ == "__main__":
    import rules
    box = rules.live(say=lambda text: None)
    checks, ids = save(box)
    print((db.ROOT / "results" / f"postmortem_{ids[-1]}.md").read_text(encoding="utf-8"))
    box.close()
