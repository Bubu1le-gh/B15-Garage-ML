"""Measures asked by the brief, calculated from the exam. Written after the exam: it only reads and replays.

    python analysis/measures.py

It replays the 12 cases with the saved answers of the model, then reads the clock of the garage.
"""
import csv
import json
import sys
from math import sqrt
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))
import run_eval         # noqa: E402

LENGTH = run_eval.LENGTH
FAULTS = {"F01": "erp", "F02": "booking_api", "F08": "erp", "F09": "erp"}     # cases where a service goes down


def interval(k, n, z=1.96):
    """Wilson 95% interval."""
    p, d = k / n, 1 + z * z / n
    middle, half = (p + z * z / 2 / n) / d, z * sqrt(p * (1 - p) / n + z * z / 4 / n / n) / d
    return f"{100 * (middle - half):.0f} to {100 * (middle + half):.0f}%"


def repaired_at(box, service):
    """Last minute where the service comes back and stays up, or None."""
    back, bad = None, False
    for at, status in box.con.execute("SELECT recorded_at, status FROM health_check WHERE endpoint_id=? ORDER BY check_id", ("EP-" + service,)):
        minute = int(at[11:13]) * 60 + int(at[14:16]) - 540
        if status != "up":
            bad, back = True, None
        elif bad and back is None:
            back = minute
    return back


def main():
    cases = {c["id"]: c for c in json.loads((ROOT / "cases" / "final.json").read_text(encoding="utf-8"))["cases"]}
    for s, name in (("B", "fixed rules"), ("C", "assistant"), ("D", "agent")):
        down, refused, twice = {}, 0, 0
        times = []
        for id, case in cases.items():
            box, _ = run_eval.run_case(case, s, "replay")
            r = box.reconcile()
            refused += r["rejected"]
            twice += r["unexpected"]
            if id in FAULTS:
                start = min(e["at"] for e in case["events"] if e["do"] in ("bad_update", "break_booking_api"))
                end = repaired_at(box, FAULTS[id])
                times.append(f"{id} {'not repaired' if end is None else f'{end - start} min'}")
                if FAULTS[id] == "erp":
                    down[id] = (LENGTH if end is None else end) - start
            box.close()
        total = LENGTH * len(cases)
        print(f"{s} {name}: time to repair {', '.join(times)}. ERP down {sum(down.values())} of {total} minutes, "
              f"available {100 * (1 - sum(down.values()) / total):.0f}%. Customers refused {refused}. Bookings in the ERP that nobody made {twice}")
    rows = list(csv.DictReader(open(ROOT / "results" / "final_results.csv", encoding="utf-8")))
    for s in "CDF":
        r = [x for x in rows if x["system"] == s]
        calls, errors, seconds = (sum(float(x[k]) for x in r) for k in ("model_calls", "model_errors", "model_seconds"))
        print(f"{s} model: {calls:.0f} calls, {seconds / calls:.2f} s per call, usable answers {100 * (1 - errors / calls):.0f}%")
    print("Commands refused by the gateway:", {s: sum(int(x["refused_by_gateway"]) for x in rows if x["system"] == s) for s in "BCDF"})
    for k in (12, 11, 9, 8, 7):
        print(f"{k} of 12: 95% interval {interval(k, 12)}")


if __name__ == "__main__":
    main()
