"""H2. Name the fault, the service and the severity of each incident.

    python classify.py

For each incident, the model reads what is known 15 minutes after the first alert:
log templates, service status and staff tickets (English or French). A small text
model (TF-IDF and logistic regression) picks the fault class.
Service and severity then come from a fixed table, learned from the training days.
Below 50% confidence it answers "unsure", so that a person decides.
"""
import numpy as np
import pandas as pd
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import confusion_matrix, f1_score
from sklearn.pipeline import make_pipeline

import db
import detect

BEFORE, AFTER = pd.Timedelta(minutes=30), pd.Timedelta(minutes=15)
MIN_CONFIDENCE = 0.5
QUIET = "false_alarm"
QUIET_EXAMPLES = 60             # quiet moments added to the training set


def describe(group, start, data, templates, new_wording=False):
    """The text the model reads for one incident. Nothing later than start + AFTER.

    new_wording=True hides the text of every warning and error, as if the software
    used words the model has never seen. It shows how much the score depends on them.
    """
    checks, logs, tickets = data
    a, b = start - BEFORE, start + AFTER
    cut = lambda d: d.iloc[d["at"].searchsorted(a):d["at"].searchsorted(b, side="right")]
    c, l, t = cut(checks), cut(logs), cut(tickets)
    words = [f"status_{s}_{st}" for s, st in zip(c["service"], c["status"])
             if st != "up" and detect.group_of(s) == group]
    l = l[l["service"].map(detect.group_of) == group]
    words += [f"{lvl} " + ("UNSEEN" if new_wording and lvl != "INFO" else name)
              for lvl, name in zip(l["level"], templates.name(l))]
    words += list(t["body"])    # a ticket does not say which service it is about
    return f"group_{group} " + " . ".join(words)


def label(incidents, truth):
    """Right answer for each incident: the linked fault with the longest overlap, or a false alarm."""
    out = []
    for inc in incidents.itertuples():
        best, name = pd.Timedelta(0), QUIET
        for t in truth.itertuples():
            if detect.group_of(t.service) == inc.group:
                shared = min(inc.end, t.end) + detect.STEP - max(inc.start, t.start)
                if shared > best:
                    best, name = shared, t.fault_class
        out.append(name)
    return out


def quiet_moments(truth, data, end, n=QUIET_EXAMPLES):
    """Times with no fault nearby, so the model also learns what normal looks like."""
    rng = np.random.default_rng(detect.SEED)
    start = data[0]["at"].min()
    groups = sorted({detect.group_of(s) for s in data[0]["service"].unique()})
    out = []
    while len(out) < n:
        at = start + (end - start) * rng.random()
        if not ((truth["start"] - BEFORE < at) & (at < truth["end"] + BEFORE)).any():
            out.append((groups[len(out) % len(groups)], at))
    return out


class Classifier:
    def fit(self, incidents, truth, data, templates, end):
        self.templates = templates
        texts = [describe(i.group, i.start, data, templates) for i in incidents.itertuples()]
        names = label(incidents, truth)
        for group, at in quiet_moments(truth, data, end):
            texts.append(describe(group, at, data, templates))
            names.append(QUIET)
        self.model = make_pipeline(
            TfidfVectorizer(ngram_range=(1, 2), min_df=2, sublinear_tf=True),
            LogisticRegression(C=10, class_weight="balanced", max_iter=2000)).fit(texts, names)
        # fixed table: fault class -> service and severity
        self.table = {r.fault_class: (r.service, r.severity)
                      for r in truth.drop_duplicates("fault_class").itertuples()}
        # the simple reference: the most common fault of that service in training
        pairs = pd.DataFrame({"service": incidents["service"], "name": names[:len(incidents)]})
        self.usual = pairs.groupby("service")["name"].agg(lambda x: x.mode()[0]).to_dict()
        return self

    def predict(self, incidents, data, new_wording=False):
        out = incidents.copy()
        texts = [describe(i.group, i.start, data, self.templates, new_wording) for i in incidents.itertuples()]
        p = self.model.predict_proba(texts)
        out["guess"] = self.model.classes_[p.argmax(axis=1)]
        out["confidence"] = p.max(axis=1)
        out["fault_class"] = np.where(out["confidence"] >= MIN_CONFIDENCE, out["guess"], "unsure")
        out["affected_service"] = [self.table.get(c, (s, None))[0] for c, s in zip(out["fault_class"], out["service"])]
        out["severity"] = [self.table.get(c, (None, "low" if c == QUIET else None))[1] for c in out["fault_class"]]
        out["usual_fault"] = [self.usual.get(s, QUIET) for s in out["service"]]
        return out


def run(folder=db.DATA):
    h1 = detect.run(folder)
    truth, data, cut, det = detect.load_truth(folder), h1["data"], h1["cut"], h1["detector"]
    train = truth[truth["period"] == "train"].reset_index(drop=True)
    old = tuple(d[d["at"] < cut] for d in data)
    train_incidents = detect.group_alerts(det.alerts(old[0], old[1]))
    model = Classifier().fit(train_incidents, train, old, det.templates, cut)
    result = model.predict(h1["incidents"], data)
    result["answer"] = label(h1["incidents"], h1["truth"])
    hard = model.predict(h1["incidents"], data, new_wording=True)
    hard["answer"] = result["answer"]
    return h1 | dict(classifier=model, result=result, hard=hard)


def scores(result):
    y, sure = result["answer"], result["fault_class"] != "unsure"
    ok = result["guess"] == y
    names = sorted(set(y))
    return dict(incidents=len(y), right=int(ok.sum()), accuracy=ok.mean(), ci=detect.wilson(int(ok.sum()), len(y)),
                macro_f1=f1_score(y, result["guess"], labels=names, average="macro", zero_division=0),
                usual_right=int((result["usual_fault"] == y).sum()), usual=(result["usual_fault"] == y).mean(),
                unsure=int((~sure).sum()), sure_accuracy=ok[sure].mean())


def confusion(result):
    names = sorted(set(result["answer"]) | set(result["guess"]))
    return pd.DataFrame(confusion_matrix(result["answer"], result["guess"], labels=names), index=names, columns=names)


def save(result, folder=db.DATA):
    detect.save(result, folder)
    con = db.connect(f"{folder}/garage.db")
    with con:
        assets = dict(con.execute("SELECT service_id, asset_id FROM service").fetchall())
        con.executemany("UPDATE incident SET fault_class=?, affected_service=?, asset_id=?, severity=?, "
                        "origin='classify.py', version=version+1 WHERE incident_id=?",
                        [(r.fault_class, r.affected_service, assets[r.affected_service],
                          r.severity if isinstance(r.severity, str) else None, r.incident_id)
                         for r in result.itertuples()])
    con.close()


if __name__ == "__main__":
    r = run()
    s = scores(r["result"])
    print(f"Test incidents: {s['incidents']}, seen 15 minutes after the first alert")
    print(f"Usual fault of the service  accuracy {s['usual']:.2f}  ({s['usual_right']} right)")
    print(f"Text model                  accuracy {s['accuracy']:.2f} [{s['ci'][0]:.2f}-{s['ci'][1]:.2f}]  "
          f"({s['right']} right)   macro F1 {s['macro_f1']:.2f}")
    print(f"Unsure, sent to a person: {s['unsure']}   accuracy on the others: {s['sure_accuracy']:.2f}")
    h = scores(r["hard"])
    print(f"Same test, unknown wording  accuracy {h['accuracy']:.2f} [{h['ci'][0]:.2f}-{h['ci'][1]:.2f}]  "
          f"({h['right']} right), {h['unsure']} unsure")
    save(r["result"])
    print("Fault, service and severity saved in garage.db")
