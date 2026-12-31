"""J1. Open or reset the garage database.

    python db.py --reset      wipe everything and load the starting garage
"""
import argparse
import csv
import sqlite3
from pathlib import Path

ROOT = Path(__file__).parent
DATA = ROOT / "data"
START = "2026-10-01T00:00:00"
TRACK = "recorded_at, record_type, origin, version, decision_owner"

ASSETS = [  # id, name, kind, firmware, calibration_due, certificate_due
    ("AS-ERP", "ERP server", "software", None, None, None),
    ("AS-CON", "ERP connector", "software", "2.4.1", None, None),
    ("AS-WEB", "Booking website", "cloud", None, None, "2027-03-31"),
    ("AS-LLM", "Language model service", "software", None, None, None),
    ("AS-IDP", "Staff accounts", "cloud", None, None, None),
    ("AS-BAK", "Backup storage", "backup", None, None, None),
    ("AS-DIA", "Diagnostic workstation", "workshop", "7.2", "2026-12-28", None),
    ("AS-LIF", "Vehicle lift", "workshop", "1.0", "2027-06-30", None),
]
SERVICES = [  # id, name, asset, depends_on, endpoint path
    ("erp", "ERP", "AS-ERP", None, "/erp/health"),
    ("connector", "ERP connector", "AS-CON", None, "/connector/health"),
    ("booking_api", "Booking API", "AS-WEB", "erp", "/bookings/health"),
    ("llm", "Language model", "AS-LLM", None, "/llm/health"),
    ("accounts", "Staff accounts", "AS-IDP", None, "/accounts/health"),
    ("backup", "Nightly backup", "AS-BAK", "erp", "/backup/last"),
    ("diagnostic", "Diagnostic workstation", "AS-DIA", None, "/diagnostic/status"),
]


def connect(path=DATA / "garage.db"):
    con = sqlite3.connect(path, timeout=30)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    return con


def track(origin, owner="IT contact", record_type="simulation", at=START):
    """The five tracking values that end every row of the nine objects."""
    return (at, record_type, origin, 1, owner)


def load_assets():
    """Rows of assets.csv (J6) with their owner. Before J6, the short list above."""
    path = ROOT / "assets.csv"
    if not path.exists():
        return [(a, "IT contact") for a in ASSETS]
    keys = ("asset_id", "name", "kind", "firmware_version", "calibration_due", "certificate_due")
    with open(path, newline="", encoding="utf-8") as f:
        return [(tuple(r[k] or None for k in keys), r["owner"]) for r in csv.DictReader(f)]


def load_permissions():
    """Rows of permissions.csv (J6): (role, action, allowed). Empty before J6."""
    path = ROOT / "permissions.csv"
    if not path.exists():
        return []
    with open(path, newline="", encoding="utf-8") as f:
        return [(role, row["action"], value) for row in csv.DictReader(f)
                for role, value in row.items() if role != "action"]


def reset(folder=DATA, start=START):
    """Delete the old files, build the tables, load the starting garage."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    for name in ("garage.db", "erp.db", "backup.db", "backup.sha256", "restore_copy.db"):
        (folder / name).unlink(missing_ok=True)
    con = connect(folder / "garage.db")
    con.executescript((ROOT / "schema.sql").read_text(encoding="utf-8"))
    t = track("db.py seed", at=start)
    con.executemany(
        f"INSERT INTO system_asset (asset_id,name,kind,firmware_version,calibration_due,certificate_due,{TRACK}) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?)", [a + track("db.py seed", owner, at=start) for a, owner in load_assets()])
    con.executemany(
        f"INSERT INTO service (service_id,name,asset_id,depends_on,{TRACK}) VALUES (?,?,?,?,?,?,?,?,?)",
        [s[:4] + t for s in SERVICES])
    con.executemany(
        f"INSERT INTO endpoint (endpoint_id,service_id,path,{TRACK}) VALUES (?,?,?,?,?,?,?,?)",
        [("EP-" + s[0], s[0], s[4]) + t for s in SERVICES])
    con.executemany(
        f"INSERT INTO permission (role,action,allowed,{TRACK}) VALUES (?,?,?,?,?,?,?,?)",
        [x + track("permissions.csv", at=start) for x in load_permissions()])
    if (ROOT / "runbooks").is_dir() and (ROOT / "runbooks.py").exists():
        import runbooks                     # J5: the approved procedures
        runbooks.load(con, start)
    con.commit()
    return con


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--reset", action="store_true")
    if p.parse_args().reset:
        reset().close()
        print("Database reset:", DATA / "garage.db")
    else:
        p.print_help()
