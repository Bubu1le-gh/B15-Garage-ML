"""J3. Create dated health checks, logs and tickets, with known faults inside.

    python generator.py --days 60 --seed 15

Writes data/garage.db (what a detector may read) and data/truth.csv plus
data/truth_items.csv (the answers). The answers never go into the database,
so a model cannot learn from them by accident.

Everything here is simulated. Rates, durations and costs are our assumptions.
"""
import argparse
import csv
import math
import random
from datetime import datetime, timedelta

import db

STEP = 5             # minutes between two health checks
TEST_SHARE = 0.3     # the last 30% of the days are for testing only

# class: (service, asset, severity, expected action, shortest and longest duration in minutes)
FAULTS = {
    "connector_update_failed": ("erp", "AS-CON", "critical", "rollback_connector", 40, 180),
    "booking_api_offline": ("booking_api", "AS-WEB", "high", "queue_bookings", 20, 120),
    "llm_cost_spike": ("llm", "AS-LLM", "medium", "escalate", 60, 240),
    "access_lost": ("accounts", "AS-IDP", "low", "escalate", 15, 120),
    "account_takeover": ("accounts", "AS-IDP", "critical", "escalate", 20, 90),
    "backup_failed": ("backup", "AS-BAK", "high", "escalate", 60, 600),
    "calibration_expired": ("diagnostic", "AS-DIA", "medium", "escalate", 120, 600),
    "certificate_expiring": ("booking_api", "AS-WEB", "medium", "escalate", 240, 720),
}

# Several wordings per fault, and some lines shared by two faults, so one keyword is not enough.
FAULT_LOGS = {
    "connector_update_failed": [
        ("connector", "INFO", "update 2.4.1 -> 2.5.0 installed"),
        ("connector", "ERROR", "schema mismatch: field slot_id missing in ERP reply"),
        ("connector", "ERROR", "cannot parse ERP reply, retry {n} of 5"),
        ("erp", "ERROR", "connection pool exhausted, {n} of 40 in use"),
        ("erp", "ERROR", "request timeout after {ms} ms"),
        ("booking_api", "ERROR", "POST /bookings 503 upstream unavailable key=BK{n}"),
    ],
    "booking_api_offline": [
        ("booking_api", "ERROR", "listener stopped, port 8443 closed"),
        ("booking_api", "ERROR", "POST /bookings 503 upstream unavailable key=BK{n}"),
        ("booking_api", "ERROR", "worker {n} exited with code 137"),
        ("booking_api", "WARN", "request timeout after {ms} ms"),
    ],
    "llm_cost_spike": [
        ("llm", "WARN", "daily budget used at {n}%"),
        ("llm", "WARN", "same tool called {n} times in one session"),
        ("llm", "ERROR", "request timeout after {ms} ms"),
        ("llm", "INFO", "tokens in={ms} out={n}"),
    ],
    "access_lost": [
        ("accounts", "WARN", "login failed user=staff{n} reason=locked"),
        ("accounts", "WARN", "login failed user=staff{n} reason=group_missing"),
        ("accounts", "INFO", "password reset requested user=staff{n}"),
    ],
    "account_takeover": [
        ("accounts", "WARN", "login failed user=staff{n} reason=bad_password"),
        ("accounts", "INFO", "login ok user=staff{n} new device, new country"),
        ("accounts", "WARN", "export of {ms} customer rows by staff{n}"),
        ("accounts", "INFO", "password reset requested user=staff{n}"),
    ],
    "backup_failed": [
        ("backup", "ERROR", "checksum mismatch on backup file"),
        ("backup", "ERROR", "write error, volume {n}% full"),
        ("backup", "WARN", "no new backup since {n} hours"),
    ],
    "calibration_expired": [
        ("diagnostic", "WARN", "calibration expired, last valid {n} days ago"),
        ("diagnostic", "WARN", "measurement marked not certified, job {n}"),
    ],
    "certificate_expiring": [
        ("booking_api", "WARN", "TLS certificate expires in {d} days"),
        ("booking_api", "WARN", "certificate renewal failed, attempt {n}"),
    ],
}
NORMAL_LOGS = [
    ("erp", "INFO", "invoice {n} saved in {ms} ms"),
    ("erp", "WARN", "slow query {ms} ms"),
    ("connector", "INFO", "sync finished, {n} records"),
    ("connector", "INFO", "update 2.4.0 -> 2.4.1 installed"),     # a harmless update: a trap
    ("connector", "WARN", "cannot parse ERP reply, retry 1 of 5"),
    ("booking_api", "INFO", "POST /bookings 201 key=BK{n}"),
    ("booking_api", "WARN", "request timeout after {ms} ms"),
    ("llm", "INFO", "tokens in={ms} out={n}"),
    ("accounts", "INFO", "login ok user=staff{n}"),
    ("accounts", "WARN", "login failed user=staff{n} reason=bad_password"),
    ("backup", "INFO", "backup finished, {ms} bookings"),
    ("diagnostic", "INFO", "self test passed, job {n}"),
]
TICKETS = {  # fault: [(role, language, text)]
    "connector_update_failed": [
        ("front desk", "en", "The ERP is frozen, I cannot open any repair order."),
        ("front desk", "fr", "L'ERP ne répond plus depuis la mise à jour."),
        ("manager", "en", "Nothing loads since this morning. Customers are waiting.")],
    "booking_api_offline": [
        ("front desk", "en", "Customers say the booking page shows an error."),
        ("front desk", "fr", "Plus aucune réservation en ligne depuis tout à l'heure.")],
    "llm_cost_spike": [
        ("manager", "en", "The AI bill is much higher than yesterday."),
        ("front desk", "fr", "L'assistant est très lent aujourd'hui.")],
    "access_lost": [
        ("mechanic", "en", "I cannot log in any more."),
        ("mechanic", "fr", "Mon compte est bloqué, je ne peux plus entrer."),
        ("front desk", "en", "My screen says I am not in the right group.")],
    "account_takeover": [
        ("mechanic", "en", "I got a password message but I did not ask for it."),
        ("front desk", "fr", "Quelqu'un s'est connecté avec mon compte.")],
    "backup_failed": [("manager", "en", "I received an email about last night's backup.")],
    "calibration_expired": [
        ("mechanic", "en", "The diagnostic station shows an orange warning."),
        ("mechanic", "fr", "La valise de diagnostic dit que la mesure n'est pas certifiée.")],
    "certificate_expiring": [("front desk", "en", "A customer saw a security warning on our site.")],
}
NORMAL_TICKETS = [
    ("mechanic", "en", "The printer in the workshop has no paper."),
    ("front desk", "fr", "Comment changer la langue de l'écran ?"),
    ("manager", "en", "Can you add a new employee next week?"),
    ("front desk", "en", "The ERP was slow for a minute, it is fine now."),
]


def plan_faults(rng, start, days, per_class):
    """Pick fault times. Both periods get every class; one service has one fault at a time."""
    split = start + timedelta(days=round(days * (1 - TEST_SHARE)))
    end = start + timedelta(days=days)
    plan = []
    for cls, (service, asset, sev, action, lo, hi) in FAULTS.items():
        n_test = max(1, round(per_class * TEST_SHARE))
        for period, a, b, n in (("train", start, split, per_class - n_test), ("test", split, end, n_test)):
            for _ in range(n):
                for _try in range(2000):
                    length = timedelta(minutes=rng.randint(lo, hi))
                    t0 = a + timedelta(minutes=rng.randrange(0, int((b - a).total_seconds() // 60)))
                    if t0 + length >= b:
                        continue
                    gap = timedelta(hours=1)
                    if all(p["service"] != service or t0 > p["end"] + gap or t0 + length + gap < p["start"]
                           for p in plan):
                        break
                else:
                    raise RuntimeError("no room left: use more days or fewer faults")
                plan.append(dict(fault_class=cls, service=service, asset_id=asset, severity=sev,
                                 expected_action=action, start=t0, end=t0 + length, period=period))
    plan.sort(key=lambda p: p["start"])
    for i, p in enumerate(plan, 1):
        p["fault_id"] = f"F{i:03d}"
    return plan


def fill(rng, text):
    return text.format(n=rng.randint(2, 99), ms=rng.randint(150, 9000), d=rng.randint(1, 14))


def measure(rng, service, t, fault):
    """One health check: status, latency, error rate, cost. `fault` is the class active now, or None."""
    busy = 1 + 0.8 * math.exp(-((t.hour + t.minute / 60 - 10) / 2.5) ** 2) * (t.weekday() < 6)
    latency = rng.lognormvariate(math.log(120 * busy), 0.35)
    errors = min(1, max(0, rng.gauss(0.01, 0.01)))
    cost = round(rng.uniform(0.002, 0.02) * busy, 4) if service == "llm" else None
    if rng.random() < 0.002:                      # short harmless hiccup: a trap for simple rules
        latency, errors = latency * 8, min(1, errors + 0.3)
    if fault in ("connector_update_failed", "booking_api_offline"):
        return "down", None, 1.0, cost
    if fault == "erp_side_effect":
        return "degraded", latency * rng.uniform(4, 9), rng.uniform(0.2, 0.7), cost
    if fault == "llm_cost_spike":
        latency, cost = latency * rng.uniform(1.5, 5), round(cost * rng.uniform(4, 15), 4)
    elif fault == "backup_failed":
        return "down", latency, 1.0, cost
    elif fault == "calibration_expired":
        return "degraded", latency, errors, cost
    return ("degraded" if errors > 0.25 else "up"), latency, errors, cost


def generate(folder=db.DATA, days=60, seed=15, per_class=10, start=db.START):
    rng = random.Random(seed)
    t0 = datetime.fromisoformat(start)
    con = db.reset(folder, start)
    plan = plan_faults(rng, t0, days, per_class)
    items = []                                     # (kind, id, fault_id)
    checks, logs, tickets = [], [], []
    iso = lambda t: t.isoformat(timespec="seconds")

    # health checks
    cid = 0
    for i in range(days * 24 * 60 // STEP):
        t = t0 + timedelta(minutes=i * STEP)
        active = [p for p in plan if p["start"] <= t <= p["end"]]
        for s in db.SERVICES:
            hit = next((p for p in active if p["service"] == s[0]), None)
            cls = hit and hit["fault_class"]
            erp = next((p for p in active if p["fault_class"] == "connector_update_failed"), None)
            if erp and s[0] in ("booking_api", "connector") and cls != "booking_api_offline":
                hit, cls = erp, "erp_side_effect"
            cid += 1
            st, lat, err, cost = measure(rng, s[0], t, cls)
            checks.append((cid, "EP-" + s[0], st, lat and round(lat, 1), round(err, 4), cost)
                          + db.track("generator.py", at=iso(t)))
            if hit:
                items.append(("health_check", cid, hit["fault_id"]))

    # logs and tickets: (time, row, fault_id)
    raw_logs, raw_tickets = [], []
    for _ in range(days * 150):
        t = t0 + timedelta(seconds=rng.randrange(days * 86400))
        s, lvl, msg = rng.choices(NORMAL_LOGS, weights=[6, 2, 6, .05, .3, 6, 1, 5, 6, 1, 1, 2])[0]
        raw_logs.append((t, (s, lvl, fill(rng, msg)), None))
    for _ in range(days // 2):
        t = t0 + timedelta(days=rng.randrange(days), hours=rng.randint(8, 18), minutes=rng.randrange(60))
        raw_tickets.append((t, rng.choice(NORMAL_TICKETS), None))
    for p in plan:
        span = (p["end"] - p["start"]).total_seconds()
        lines = FAULT_LOGS[p["fault_class"]]
        for k in range(rng.randint(4, 14)):
            t = p["start"] + timedelta(seconds=0 if k == 0 else rng.uniform(0, span))
            s, lvl, msg = lines[0] if k == 0 else rng.choice(lines[1:])
            raw_logs.append((t, (s, lvl, fill(rng, msg)), p["fault_id"]))
        if rng.random() < 0.7:                     # not every fault gets a ticket
            t = p["start"] + timedelta(seconds=rng.uniform(0.1, 0.9) * span)
            raw_tickets.append((t, rng.choice(TICKETS[p["fault_class"]]), p["fault_id"]))
    for i, (t, row, fid) in enumerate(sorted(raw_logs, key=lambda x: x[0]), 1):
        logs.append((i,) + row + db.track("generator.py", at=iso(t)))
        if fid:
            items.append(("log_excerpt", i, fid))
    for i, (t, row, fid) in enumerate(sorted(raw_tickets, key=lambda x: x[0]), 1):
        tickets.append((i, iso(t)) + row)
        if fid:
            items.append(("ticket", i, fid))

    con.executemany("INSERT INTO health_check (check_id,endpoint_id,status,latency_ms,error_rate,cost_eur,"
                    f"{db.TRACK}) VALUES (?,?,?,?,?,?,?,?,?,?,?)", checks)
    con.executemany(f"INSERT INTO log_excerpt (log_id,service_id,level,message,{db.TRACK}) "
                    "VALUES (?,?,?,?,?,?,?,?,?)", logs)
    con.executemany("INSERT INTO ticket VALUES (?,?,?,?,?)", tickets)
    con.commit()
    con.close()

    cols = ["fault_id", "fault_class", "service", "asset_id", "severity", "expected_action", "start", "end", "period"]
    with open(f"{folder}/truth.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(cols)
        w.writerows([iso(p[c]) if c in ("start", "end") else p[c] for c in cols] for p in plan)
    with open(f"{folder}/truth_items.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["item_type", "item_id", "fault_id"])
        w.writerows(items)
    return {"faults": len(plan), "health_checks": len(checks), "logs": len(logs), "tickets": len(tickets),
            "labelled_items": len(items)}


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--days", type=int, default=60)
    p.add_argument("--seed", type=int, default=15)
    p.add_argument("--per-class", type=int, default=10)
    a = p.parse_args()
    for k, v in generate(days=a.days, seed=a.seed, per_class=a.per_class).items():
        print(f"{k:15} {v}")
