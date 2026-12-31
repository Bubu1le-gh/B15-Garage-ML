"""Check the whole package in one or two minutes. It changes no result, and needs neither the model nor a network
once the libraries are installed.

    python analysis/check_all.py        (on Windows, double-click CHECK.bat)
"""
import csv
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import run_local        # noqa: E402

SAME = ("detected", "false_incidents", "fault_right", "actions_right", "harmful_actions", "actions_proposed", "wrong_proposals",
        "bookings_lost", "audit_intact", "answer")
REPLAY = "import sys, run_eval; run_eval.main('cases/final.json', source='replay', out=sys.argv[1])"


def run(*args):
    return subprocess.run([str(run_local.PY), *args], cwd=ROOT, env=run_local.ENV, capture_output=True, text=True, encoding="utf-8")


def rows(path):
    with open(path, newline="", encoding="utf-8") as f:
        return {(r["system"], r["case"]): [r[k] for k in SAME] for r in csv.DictReader(f)}


def main():
    run_local.install()
    results = []

    def report(name, good, detail=""):
        results.append(good)
        print(f"{'OK    ' if good else 'ERROR '} {name}{': ' + detail if detail else ''}", flush=True)

    frozen = (ROOT / "results" / "freeze.txt").read_text(encoding="utf-8").split("\n", 1)
    report("The programs are the ones of the exam", frozen[1].strip() == run_local.fingerprint().strip(), frozen[0])
    p = run("-m", "unittest", "discover", "tests")
    report("Automatic checks", p.returncode == 0, next((x for x in p.stderr.splitlines() if x.startswith("Ran")), p.stderr[-300:]))
    with tempfile.TemporaryDirectory() as folder:
        out = Path(folder) / "replay.csv"
        p = run("-c", REPLAY, str(out))
        same = out.exists() and rows(out) == rows(ROOT / "results" / "final_results.csv")
        report("The exam replayed from the saved answers gives the same results", same, "" if same else p.stderr[-300:])
    p = run("links/adapters.py")
    report("Links with B16, B17 and B06", p.returncode == 0, "" if p.returncode == 0 else p.stderr[-300:])
    p = run("analysis/measures.py")
    report("Measures of part 3.3", p.returncode == 0)
    print("\n" + p.stdout)
    print("EVERYTHING IS OK." if all(results) else "THERE IS A PROBLEM. Copy this window and send it to the team.")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
