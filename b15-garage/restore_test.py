"""J7. Restore the backup on a copy, and check it.

    python restore_test.py

The live ERP is never touched. The test does not trust a "restore done" message:
it opens the copy and counts. Five checks, in this order:
  1. the file exists           4. it holds the number of bookings written down that night
  2. the checksum is right     5. it is not older than the backup policy allows
  3. the database opens and is not damaged
"""
import shutil
import sqlite3
import tempfile
import time
from datetime import datetime

import db
from rules import BACKUP_MAX_AGE_H


def restore_test(box, incident_id=None):
    """Returns result (passed or failed), reason, bookings and seconds. Writes the result down."""
    t0 = time.perf_counter()
    source, copy = box.folder / "backup.db", box.folder / "restore_copy.db"
    copy.unlink(missing_ok=True)
    rows, reason = None, None
    if not source.exists():
        reason = "backup file missing"
    elif not box.backup_is_intact():
        reason = "wrong checksum"
    else:
        shutil.copy(source, copy)
        try:
            con = sqlite3.connect(copy)
            try:
                if con.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                    reason = "database damaged"
                rows = con.execute("SELECT count(*) FROM booking").fetchone()[0]
            finally:
                con.close()
        except sqlite3.DatabaseError as e:
            reason = f"database damaged: {e}"
        expected = int(box.get("backup_rows", "-1"))
        age_h = (box.now - datetime.fromisoformat(box.get("backup_at"))).total_seconds() / 3600
        if not reason and rows != expected:
            reason = f"{rows} bookings instead of {expected}"
        if not reason and age_h > BACKUP_MAX_AGE_H:
            reason = f"backup is {age_h:.0f} hours old, limit {BACKUP_MAX_AGE_H}"
    result = "failed" if reason else "passed"
    if incident_id:
        box.con.execute("UPDATE incident SET restore_test_result=?, version=version+1 WHERE incident_id=?",
                        (result, incident_id))
    box.log("backup", "ERROR" if reason else "INFO", f"restore test {result}: {reason or f'{rows} bookings on the copy'}")
    return dict(result=result, reason=reason, bookings=rows, seconds=round(time.perf_counter() - t0, 3))


def drop_rows_and_sign_again(box, keep=2):
    """A false success: bookings are lost, but the checksum is written again and looks right."""
    con = sqlite3.connect(box.folder / "backup.db")
    con.execute("DELETE FROM booking WHERE rowid > ?", (keep,))
    con.commit()
    con.close()
    (box.folder / "backup.sha256").write_text(box._sha(box.folder / "backup.db"), encoding="utf-8")


def main():
    from sandbox import Sandbox
    box = Sandbox(tempfile.mkdtemp(prefix="b15_"), start="2026-12-28T02:00:00")
    for i in range(1, 21):
        box.book(f"BK{i:03d}", f"C{i:03d}", "2026-12-29T09:00")
    live = box._sha(box.folder / "erp.db")
    show = lambda name: print(f"{name:42}", (lambda r: f"{r['result']:7} {r['reason'] or str(r['bookings']) + ' bookings on the copy'}")(restore_test(box)))
    box.make_backup(); show("Good backup")
    box.corrupt_backup(); show("Damaged file")
    box.make_backup(); box.delete_backup(); show("Missing file")
    box.make_backup(); drop_rows_and_sign_again(box); show("Bookings lost, but the checksum looks right")
    box.make_backup(); box.tick(48 * 60); show("Two nights without a backup")
    print("\nLive ERP unchanged:", box._sha(box.folder / "erp.db") == live)
    box.close()


if __name__ == "__main__":
    main()
