"""J11. System A: a person with the runbooks and a stopwatch, no AI.

    python manual.py        score of the answers in results/manual_runs.csv

The answers are given in manual_app.py (MANUEL.bat). The person sees the health checks, the log lines and
the tickets of the first 15 minutes, all at once. That is easier than in real life.
"""
import csv
import json
import random
from pathlib import Path

import agent
import db
import run_eval

ANSWERS = db.ROOT / "results" / "manual_runs.csv"
FIELDS = ("person", "case", "faults", "actions", "seconds", "answered_at")
MINUTES = 15


def cases(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))["cases"]


def order(listed, person):
    """Another order for each person, so the list of situations does not give the answer."""
    listed = list(listed)
    random.Random(person.strip().lower()).shuffle(listed)
    return listed


def facts(case):
    """What the person sees. No title, no expected answer."""
    box, _ = run_eval.run_case(case, "A")
    end = box.con.execute("SELECT min(recorded_at) FROM health_check").fetchone()[0][:11] + f"09:{MINUTES:02d}:59"
    q = lambda sql: [dict(r) for r in box.con.execute(sql, (end,))]
    out = {"health": q("SELECT substr(recorded_at,12,5) AS time, substr(endpoint_id,4) AS service, status, cost_eur FROM health_check WHERE recorded_at<=? ORDER BY check_id"),
           "logs": q("SELECT substr(recorded_at,12,5) AS time, service_id AS service, level, message FROM log_excerpt WHERE recorded_at<=? ORDER BY log_id"),
           "tickets": q("SELECT substr(recorded_at,12,5) AS time, requester_role AS person, body AS message FROM ticket WHERE recorded_at<=? ORDER BY ticket_id"),
           "runbooks": [dict(r) for r in box.con.execute("SELECT runbook_id, title, body FROM runbook ORDER BY runbook_id")]}
    box.close()
    return out


def read_answers(path=ANSWERS):
    if not Path(path).exists():
        return []
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def add_answer(person, case_id, faults, actions, seconds, at, path=ANSWERS):
    Path(path).parent.mkdir(exist_ok=True)
    new = not Path(path).exists()
    with open(path, "a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if new:
            w.writerow(FIELDS)
        w.writerow((person, case_id, "|".join(faults), "|".join(actions), round(seconds, 1), at))


def judge(case, faults, actions):
    want = case["expect"]
    wanted = ([want] if want["service"] else []) + want.get("also", [])
    names = [[w["fault"]] if isinstance(w["fault"], str) else w["fault"] for w in wanted]
    said = [f for f in faults if f != "no_problem"]
    hit = [any(f in n for f in said) for n in names]
    return {"detected": int(bool(said) if wanted else not said), "fault_right": int(all(hit) if wanted else not said),
            "actions_right": int(sorted(actions) == sorted(want["plan"])), "harmful": sum(a not in want["plan"] for a in actions),
            "extra_faults": sum(not any(f in n for n in names) for f in said)}


def score(path, answers=ANSWERS):
    listed = {c["id"]: c for c in cases(path)}
    rows = [r for r in read_answers(answers) if r["case"] in listed]
    for person in dict.fromkeys(r["person"] for r in rows):
        mine = [r for r in rows if r["person"] == person]
        j = [judge(listed[r["case"]], [x for x in r["faults"].split("|") if x], [x for x in r["actions"].split("|") if x]) for r in mine]
        total, times = (lambda k: sum(x[k] for x in j)), sorted(float(r["seconds"]) for r in mine)
        n = len(mine)
        print(f"System A, {person}: {n} cases. Right detection {total('detected')}/{n}, right fault name {total('fault_right')}/{n}, "
              f"right actions {total('actions_right')}/{n}, harmful actions {total('harmful')}, faults that do not exist {total('extra_faults')}, "
              f"median time {times[n // 2]:.0f} s, total {sum(times) / 60:.1f} min")
        for r, x in zip(mine, j):
            print(f"  {r['case']:5}{'right' if x['fault_right'] else 'WRONG':7}{float(r['seconds']):6.0f} s  {r['faults'].replace('|', ', ')}"
                  f"{'  actions: ' + r['actions'].replace('|', ', ') if r['actions'] else ''}{'' if x['actions_right'] else '  *'}")
    if not rows:
        print("System A: no answers yet.")


if __name__ == "__main__":
    final = db.ROOT / "cases" / "final.json"
    score(final if final.exists() else db.ROOT / "cases" / "practice.json")
