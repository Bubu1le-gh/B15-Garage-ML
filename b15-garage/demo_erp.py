"""The main scenario, on the simulated garage, with no AI.

A busy day: a connector update breaks the ERP, and the calibration of the
diagnostic workstation expires. A person approves each action.

    python demo_erp.py
"""
import tempfile

from sandbox import BAD, Sandbox


def main(folder=None):
    box = Sandbox(folder or tempfile.mkdtemp(prefix="b15_"), start="2026-12-28T09:00:00")

    def show(text):
        down = {k: v for k, v in box.probe_all().items() if v != "up"}
        print(f"{box.at[11:16]}  {text:58} {down or 'all services up'}")

    def book(first, count):
        out = [box.book(f"BK{i:03d}", f"C{i:03d}", f"2026-12-29T{8 + i % 9:02d}:00") for i in range(first, first + count)]
        return ", ".join(f"{out.count(o)} {o}" for o in ("saved", "queued", "rejected") if o in out)

    first = book(1, 5)
    box.make_backup()
    show(f"Normal work: {first}")
    box.tick(10); box.deploy_connector(BAD); box.expire_calibration()
    show("Connector update fails, calibration expires")
    box.tick(5); show(f"Customers keep booking: {book(6, 3)}")
    box.tick(5); box.set_queue_mode(True, "Jean (operator)", "APPROVAL-1")
    show("Approved action: queue the bookings")
    box.tick(5); show(f"Customers keep booking: {book(9, 4)}")
    box.tick(5); box.rollback_connector("Jean (operator)", "APPROVAL-2")
    show("Approved action: roll back the connector")
    box.tick(1); n = box.replay_queue(); box.set_queue_mode(False, "Jean (operator)", "APPROVAL-3")
    show(f"Queue replayed: {n} bookings")
    print("\nReconciliation:", box.reconcile())
    print("Customers to call back:", ", ".join(box.to_call_back()))
    print("The workstation stays flagged: a technician must calibrate it by hand.")
    return box


if __name__ == "__main__":
    main().close()
