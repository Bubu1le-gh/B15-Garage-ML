"""Mock links with the other projects of the garage. Written after the exam: the frozen programs are not changed.

    python links/adapters.py        plays an example with invented messages

B16 (agents) sends us health checks. We send alerts to B17 (management) and the state of the workshop
machines to B06. The other projects are not needed: these files take their place.
"""
import json
import sys
import tempfile
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
import db, rules                    # noqa: E402
from sandbox import Sandbox         # noqa: E402

FIELDS = {"service": str, "status": str, "latency_ms": (int, float, type(None)), "error_rate": (int, float), "at": str}
SERVICES = {s[0] for s in db.SERVICES}


def problem(m):
    """Why a message cannot be used, or None."""
    if not isinstance(m, dict) or set(m) != set(FIELDS):
        return "wrong fields"
    if any(isinstance(m[k], bool) or not isinstance(m[k], kind) for k, kind in FIELDS.items()):
        return "wrong type"
    if m["service"] not in SERVICES:
        return "unknown service"
    if m["status"] not in ("up", "degraded", "down") or not 0 <= m["error_rate"] <= 1:
        return "wrong value"
    try:
        datetime.fromisoformat(m["at"])
    except ValueError:
        return "wrong time"


def receive_from_b16(box, path):
    """Good messages become health checks. Bad ones are refused and written in the log. No file: we go on alone."""
    try:
        messages = json.loads(Path(path).read_text(encoding="utf-8"))
        if not isinstance(messages, list):
            raise ValueError
    except (OSError, ValueError):
        return {"used": 0, "refused": [], "source": "own checks only"}
    used, refused = 0, []
    for m in messages:
        why = problem(m)
        if why is None and box.con.execute("SELECT 1 FROM health_check WHERE endpoint_id=? AND recorded_at=? AND origin='B16 mock'",
                                           ("EP-" + m["service"], m["at"])).fetchone():
            why = "repeated message"
        if why:
            refused.append(why)
            continue
        box.con.execute(f"INSERT INTO health_check (endpoint_id,status,latency_ms,error_rate,{db.TRACK}) VALUES (?,?,?,?,?,?,?,?,?)",
                        ("EP-" + m["service"], m["status"], m["latency_ms"], m["error_rate"]) + db.track("B16 mock", at=m["at"]))
        used += 1
    box.con.commit()
    return {"used": used, "refused": refused, "source": "B16 mock"}


def send_to_b17(box, path):
    """One line per incident. No customer, no log text, no approval token."""
    rows = box.con.execute("SELECT incident_id,affected_service,severity,fault_class,status,decision_owner,recorded_at FROM incident ORDER BY incident_id")
    out = [{"type": "risk_alert" if r["fault_class"] in ("account_takeover", "backup_failed") else "availability_alert"} | dict(r) for r in rows]
    Path(path).write_text(json.dumps(out, indent=1), encoding="utf-8")
    return out


def send_to_b06(box, path):
    """May a workshop machine be used today? Only the calibration date decides."""
    rows = box.con.execute("SELECT asset_id,name,calibration_due FROM system_asset WHERE kind='workshop' ORDER BY asset_id")
    out = [dict(r) | {"usable": box.at[:10] <= r["calibration_due"]} for r in rows]
    Path(path).write_text(json.dumps(out, indent=1), encoding="utf-8")
    return out


def main():
    folder = Path(tempfile.mkdtemp(prefix="b15_"))
    box = Sandbox(folder, start="2026-12-29T09:00:00")
    m = lambda service, status, at: {"service": service, "status": status, "latency_ms": None, "error_rate": 1.0, "at": f"2026-12-29T{at}:00"}
    (folder / "from_b16.json").write_text(json.dumps([m("llm", "down", "09:05"), m("llm", "down", "09:10"), m("llm", "down", "09:10"),
                                                      m("coffee", "down", "09:10"), {"service": "erp"}]), encoding="utf-8")
    print("From B16:", receive_from_b16(box, folder / "from_b16.json"))
    box.tick(10)
    rules.Desk(box, lambda text: None, say=lambda text: None).step()
    print("To B17:  ", json.dumps(send_to_b17(box, folder / "to_b17.json")))
    print("To B06:  ", json.dumps(send_to_b06(box, folder / "to_b06.json")))
    print("B16 silent:", receive_from_b16(box, folder / "nothing.json"))
    box.close()


if __name__ == "__main__":
    main()
