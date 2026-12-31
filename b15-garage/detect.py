"""H1. Find anomalies in health checks and logs, and group them into incidents.

    python detect.py

1. Drain3 turns each log line into a template ("login failed user=<*> ...").
2. Every 5 minutes, each service gets a short list of numbers: latency, errors,
   cost, and how unusual its latest log lines are.
3. One Isolation Forest per service gives an anomaly score. It never sees the answers.
4. An alert starts when a fixed rule sees two bad checks in a row, or when the score is
   high. The score limit is set on the training days, with the training answers.
5. Alerts on linked services, close in time, become one incident.

Reads garage.db. Writes the incidents and alert numbers back into it.
"""
import logging
import math
import re
from bisect import bisect_left, bisect_right
from collections import Counter

import numpy as np
import pandas as pd
from drain3 import TemplateMiner
from drain3.masking import MaskingInstruction
from drain3.template_miner_config import TemplateMinerConfig
from sklearn.ensemble import IsolationForest

import db

logging.getLogger("drain3").setLevel(logging.ERROR)
STEP = pd.Timedelta(minutes=5)
GAP = pd.Timedelta(minutes=45)      # alerts further apart than this are two incidents
HOLD = 6                            # a log line counts for 6 checks (30 minutes)
SEED = 15
FEATURES = ["status", "latency", "error_rate", "cost", "rarity", "errors", "warnings"]
QUANTILES = (0.85, 0.9, 0.93, 0.95, 0.97, 0.98, 0.985, 0.99, 0.9925, 0.995, 0.9965, 0.998, 0.999)
# Services that fail together: the connector feeds the ERP, the ERP feeds the bookings.
GROUP = {"erp": "erp", "connector": "erp", "booking_api": "erp"}


def group_of(service):
    return GROUP.get(service, service)


# --- reading -----------------------------------------------------------------
def load(folder=db.DATA):
    con = db.connect(f"{folder}/garage.db")
    checks = pd.read_sql("SELECT check_id, substr(endpoint_id,4) AS service, status, latency_ms, error_rate, "
                         "cost_eur, recorded_at AS at FROM health_check ORDER BY check_id", con)
    logs = pd.read_sql("SELECT log_id, service_id AS service, level, message, recorded_at AS at "
                       "FROM log_excerpt ORDER BY log_id", con)
    tickets = pd.read_sql("SELECT ticket_id, language, body, recorded_at AS at FROM ticket ORDER BY ticket_id", con)
    con.close()
    for d in (checks, logs, tickets):
        d["at"] = pd.to_datetime(d["at"])
    return checks, logs, tickets


def load_truth(folder=db.DATA):
    """The answers. Only for training and scoring, never for detection."""
    return pd.read_csv(f"{folder}/truth.csv", parse_dates=["start", "end"])


def split_date(checks, test_share=0.3):
    days = round((checks["at"].max() - checks["at"].min()) / pd.Timedelta(days=1))
    return checks["at"].min() + pd.Timedelta(days=round(days * (1 - test_share)))


# --- log templates -----------------------------------------------------------
class Templates:
    """Drain3, fitted on the training days only."""

    def __init__(self):
        cfg = TemplateMinerConfig()
        cfg.drain_sim_th = 0.75      # stricter than the default 0.4, which merged two login errors
        cfg.masking_instructions = [MaskingInstruction(r"\d+(\.\d+)*", "NUM")]
        self.miner = TemplateMiner(config=cfg)
        self.count, self.total = Counter(), 0

    def fit(self, logs):
        for service, msg in zip(logs["service"], logs["message"]):
            self.miner.add_log_message(f"{service} {msg}")
        for name in self.name(logs):
            self.count[name] += 1
            self.total += 1
        return self

    def name(self, logs):
        cache = {}
        out = []
        for service, msg in zip(logs["service"], logs["message"]):
            key = (service, re.sub(r"\d+", "0", msg))
            if key not in cache:
                hit = self.miner.match(f"{service} {msg}")
                cache[key] = hit.get_template() if hit else "UNSEEN"
            out.append(cache[key])
        return out

    def rarity(self, name):
        """0 for a very common line, higher for a rare one, highest for a line never seen before."""
        return -math.log((self.count.get(name, 0) + 0.5) / (self.total + 0.5))


# --- features ----------------------------------------------------------------
def features(checks, logs, templates):
    """One row per service and per check, using only what is known at that time."""
    f = checks[["check_id", "service", "at"]].copy()
    f["status"] = checks["status"].map({"up": 0, "degraded": 1, "down": 2})
    f["latency"] = np.log1p(checks["latency_ms"].fillna(30000))     # no answer counts as 30 seconds
    f["error_rate"] = checks["error_rate"]
    f["cost"] = checks["cost_eur"].fillna(0)
    g = logs[["service", "level", "at"]].copy()
    g["slot"] = g["at"].dt.ceil(STEP)                               # a line is seen at the next check
    g["rarity"] = [templates.rarity(n) for n in templates.name(logs)]
    g["errors"] = (g["level"] == "ERROR").astype(int)
    g["warnings"] = (g["level"] == "WARN").astype(int)
    g = g.groupby(["service", "slot"], as_index=False).agg(
        rarity=("rarity", "max"), errors=("errors", "sum"), warnings=("warnings", "sum"))
    f = f.merge(g, how="left", left_on=["service", "at"], right_on=["service", "slot"]).drop(columns="slot")
    f = f.fillna({"rarity": 0, "errors": 0, "warnings": 0})
    by = f.groupby("service", sort=False)
    for c in ("status", "latency", "error_rate", "cost"):           # must last two checks: drops short hiccups
        f[c] = np.minimum(f[c], by[c].shift(1).fillna(f[c]))
    f["rarity"] = by["rarity"].rolling(HOLD, min_periods=1).max().reset_index(level=0, drop=True)
    for c in ("errors", "warnings"):
        f[c] = by[c].rolling(HOLD, min_periods=1).sum().reset_index(level=0, drop=True)
    return f


# --- detector ----------------------------------------------------------------
class Detector:
    def fit(self, checks, logs, truth):
        self.templates = Templates().fit(logs)
        f = features(checks, logs, self.templates)
        self.models = {}
        for service, part in f.groupby("service"):
            cols = [c for c in FEATURES if part[c].nunique() > 1]    # a constant column teaches nothing
            forest = IsolationForest(n_estimators=100, max_samples=1024, random_state=SEED, n_jobs=-1)
            self.models[service] = (cols, forest.fit(part[cols].to_numpy()))
        f["score"] = self._score(f)
        self.cut, self.quantile = {}, {}
        groups = f["service"].map(group_of)
        for g in sorted(groups.unique()):
            part, answers = f[groups == g], truth[truth["service"].map(group_of) == g]
            levels = {s: p["score"].quantile(list(QUANTILES)).to_dict() for s, p in part.groupby("service")}

            def f1(choice):
                cut = {s: levels[s][q] for s, q in choice.items()}
                return evaluate(group_alerts(self._alerts(part, cut)), answers)["f1"]
            # best shared level first, then adjust one service at a time
            choice = max(({s: q for s in levels} for q in reversed(QUANTILES)), key=f1)
            if len(levels) > 1:
                for s in levels:
                    choice = max((choice | {s: q} for q in reversed(QUANTILES)), key=f1)
            self.quantile.update(choice)
            self.cut.update({s: levels[s][q] for s, q in choice.items()})
        self.train_f1 = evaluate(group_alerts(self._alerts(f, self.cut)), truth)["f1"]
        return self

    def _score(self, f):
        out = pd.Series(0.0, index=f.index)
        for service, part in f.groupby("service"):
            cols, forest = self.models[service]
            out[part.index] = -forest.score_samples(part[cols].to_numpy())
        return out

    @staticmethod
    def _alerts(f, cut):
        """Clear outages come from the fixed rule. The forest adds what the rule cannot see."""
        return f[(f["status"] > 0) | (f["score"] > f["service"].map(cut))]

    def alerts(self, checks, logs):
        f = features(checks, logs, self.templates)
        f["score"] = self._score(f)
        return self._alerts(f, self.cut)


def threshold_alerts(checks):
    """The simple reference: alert after two bad checks in a row. Jean's rules.py (J4) will replace it."""
    bad = checks["status"] != "up"
    return checks[bad & bad.groupby(checks["service"]).shift(1, fill_value=False)]


def group_alerts(alerts):
    """Join alerts on linked services, less than GAP apart, into one incident."""
    out = []
    if len(alerts):
        a = alerts.assign(group=alerts["service"].map(group_of)).sort_values(["group", "at", "check_id"])
        new = (a["group"] != a["group"].shift()) | (a["at"] - a["at"].shift() > GAP)
        for _, part in a.groupby(new.cumsum()):
            out.append(dict(group=part["group"].iloc[0], service=part["service"].iloc[0], start=part["at"].iloc[0],
                            end=part["at"].iloc[-1], alerts=len(part), check_ids=part["check_id"].tolist()))
    cols = ["group", "service", "start", "end", "alerts", "check_ids"]
    d = pd.DataFrame(out, columns=cols).sort_values("start", ignore_index=True)
    d.insert(0, "incident_id", [f"INC-{i:04d}" for i in range(1, len(d) + 1)])
    return d


# --- scoring -----------------------------------------------------------------
def match(incidents, truth):
    """Pair each incident with at most one fault: linked service, and overlapping times."""
    pairs, used = {}, set()
    faults = [(j, group_of(s), a, b + STEP) for j, s, a, b in
              zip(truth.index, truth["service"], truth["start"], truth["end"])]
    for i, g, start, end in zip(incidents.index, incidents["group"], incidents["start"], incidents["end"]):
        for j, fg, a, b in faults:
            if j not in used and fg == g and start <= b and end >= a:
                pairs[i] = j
                used.add(j)
                break
    return pairs


def wilson(k, n, z=1.96):
    """95% interval for a share, reasonable for small samples."""
    if n == 0:
        return (0.0, 1.0)
    p, d = k / n, 1 + z * z / n
    mid, half = (p + z * z / (2 * n)) / d, z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return (max(0.0, mid - half), min(1.0, mid + half))


def evaluate(incidents, truth):
    pairs = match(incidents, truth)
    tp, n, m = len(pairs), len(incidents), len(truth)
    delays = [max(0.0, (incidents.loc[i, "start"] - truth.loc[j, "start"]).total_seconds() / 60) for i, j in pairs.items()]
    p, r = tp / n if n else 0.0, tp / m if m else 0.0
    return dict(incidents=n, faults=m, found=tp, precision=p, recall=r, f1=2 * p * r / (p + r) if p + r else 0.0,
                precision_ci=wilson(tp, n), recall_ci=wilson(tp, m),
                median_delay_min=float(np.median(delays)) if delays else None)


def save(incidents, folder=db.DATA):
    """Write incidents and alert numbers into garage.db (old ones are replaced)."""
    con = db.connect(f"{folder}/garage.db")
    with con:
        con.execute("DELETE FROM incident_alert")
        con.execute("DELETE FROM incident")
        con.execute("UPDATE health_check SET alert_id=NULL WHERE alert_id IS NOT NULL")
        assets = dict(con.execute("SELECT service_id, asset_id FROM service").fetchall())
        for inc in incidents.itertuples():
            ids = [f"AL-{c}" for c in inc.check_ids]
            con.execute("INSERT INTO incident (incident_id,affected_service,asset_id,alert_id,handled_by,"
                        f"{db.TRACK}) VALUES (?,?,?,?,?,?,?,?,?,?)",
                        (inc.incident_id, inc.service, assets[inc.service], ids[0], "C_assistant")
                        + db.track("detect.py", at=inc.start.isoformat()))
            con.executemany("UPDATE health_check SET alert_id=? WHERE check_id=?", zip(ids, inc.check_ids))
            con.executemany("INSERT INTO incident_alert VALUES (?,?)", [(inc.incident_id, a) for a in ids])
    con.close()


def run(folder=db.DATA):
    """Fit on the training days, detect on the test days."""
    checks, logs, tickets = load(folder)
    truth, cut = load_truth(folder), split_date(checks)
    old = lambda d: d[d["at"] < cut]
    new = lambda d: d[d["at"] >= cut]
    det = Detector().fit(old(checks), old(logs), truth[truth["period"] == "train"].reset_index(drop=True))
    test_truth = truth[truth["period"] == "test"].reset_index(drop=True)
    incidents = group_alerts(det.alerts(new(checks), new(logs)))
    return dict(detector=det, incidents=incidents, truth=test_truth, cut=cut,
                forest=evaluate(incidents, test_truth),
                thresholds=evaluate(group_alerts(threshold_alerts(new(checks))), test_truth),
                data=(checks, logs, tickets))


def show(name, r):
    a, b = r["precision_ci"], r["recall_ci"]
    print(f"{name:22} precision {r['precision']:.2f} [{a[0]:.2f}-{a[1]:.2f}]   recall {r['recall']:.2f} "
          f"[{b[0]:.2f}-{b[1]:.2f}]   F1 {r['f1']:.2f}   {r['found']} of {r['faults']} faults, "
          f"{r['incidents']} incidents, median delay {r['median_delay_min']:.0f} min")


if __name__ == "__main__":
    r = run()
    print(f"Test days start on {r['cut'].date()}. Brackets: 95% interval.")
    print("Log templates learned:", len(r["detector"].templates.count))
    show("Status thresholds", r["thresholds"])
    show("Rules + Isol. Forest", r["forest"])
    save(r["incidents"])
    print("Incidents saved in garage.db")
