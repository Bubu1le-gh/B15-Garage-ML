"""J6. The asset register and the access rights.

    python access.py

The two tables are assets.csv and permissions.csv. db.py loads them at each reset.
Anything that is not written in the table is refused.

The garage has no IT department. The "IT contact" is an employee who looks after IT on top
of a normal job. This person may approve the two reversible actions. Restoring over the live
ERP also needs the manager. The "IT technician" is an outside repairer, called by the manager
when the IT contact is stuck: any change by this person needs approval.
"""
import tempfile

import db

AI_ROLES = ("ai_assistant", "ai_agent")
ALWAYS_NO = ("control_workshop_machine", "delete_backup", "change_or_disable_logs", "run_free_command")
SOON = 30          # days: how early we warn about a date


def right(con, role, action):
    """yes, with_approval or no. An unknown role or action gets no."""
    r = con.execute("SELECT allowed FROM permission WHERE role=? AND action=?", (role, action)).fetchone()
    return r[0] if r else "no"


def problems(con):
    """Rules that must always hold. An empty list means the table is safe."""
    out = []
    for role, action, allowed in con.execute("SELECT role, action, allowed FROM permission").fetchall():
        if action in ALWAYS_NO and allowed != "no":
            out.append(f"{role} must never have {action}")
        if role in AI_ROLES and allowed == "yes" and not action.startswith("read_") and action != "open_incident":
            out.append(f"{role} may {action} without approval")
        if role in AI_ROLES + ("rules_workflow",) and action == "approve_action" and allowed != "no":
            out.append(f"{role} may approve its own actions")
    return out


def due_dates(con, today):
    """Calibrations and certificates that have expired or expire within SOON days."""
    return con.execute(
        "SELECT asset_id, name, due, CAST(julianday(due) - julianday(?) AS INTEGER) AS days, decision_owner FROM "
        "(SELECT asset_id, name, coalesce(calibration_due, certificate_due) AS due, decision_owner FROM system_asset) "
        "WHERE due IS NOT NULL AND julianday(due) - julianday(?) <= ? ORDER BY due", (today, today, SOON)).fetchall()


if __name__ == "__main__":
    con = db.reset(tempfile.mkdtemp(prefix="b15_"))
    print("Assets:", con.execute("SELECT count(*) FROM system_asset").fetchone()[0])
    for r in due_dates(con, "2026-12-27"):
        print(f"  date to watch on 2026-12-27: {r['name']}, {r['due']} ({r['days']} days), owner: {r['decision_owner']}")
    actions = [r[0] for r in con.execute("SELECT DISTINCT action FROM permission ORDER BY rowid")]
    print(f"\n{'What the AI may do':28}" + "".join(f"{r:>16}" for r in AI_ROLES))
    for a in actions:
        print(f"{a:28}" + "".join(f"{right(con, r, a):>16}" for r in AI_ROLES))
    print("\nProblems:", problems(con) or "none")
    con.close()
