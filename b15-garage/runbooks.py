"""J5. Read, check and load the runbooks.

    python runbooks.py

Each runbook is one file in runbooks/. A person reads it, then changes `approved: no`
to `approved: yes` and writes a name in `approved_by`. Only then may rules.py use it to act.
"""
from pathlib import Path

import db

SECTIONS = ("When to use", "Check first", "Steps", "Stop and call a person", "Verify")
ACTIONS = ("rollback_connector", "queue_bookings", "escalate")


def read(path):
    """Header values as text, plus the body."""
    _, head, body = Path(path).read_text(encoding="utf-8").split("---", 2)
    r = {k.strip(): v.strip() for k, v in (line.split(":", 1) for line in head.strip().splitlines())}
    r["body"] = body.strip()
    r["ok"] = r.get("approved", "").lower() == "yes" and bool(r.get("approved_by"))
    return r


def read_all(folder=db.ROOT / "runbooks"):
    return [read(p) for p in sorted(Path(folder).glob("RB-*.md"))]


def problems(r):
    """What is missing in one runbook. An empty list means it is complete."""
    out = [f"section missing: {s}" for s in SECTIONS if f"## {s}" not in r["body"]]
    out += [f"header missing: {k}" for k in ("id", "version", "title", "action") if not r.get(k)]
    if r.get("action") not in ACTIONS:
        out.append(f"unknown action: {r.get('action')}")
    if r.get("approved", "").lower() == "yes" and not r.get("approved_by"):
        out.append("approved, but without a name")
    return out


def load(con, at=db.START):
    """Put the runbooks into the database. An unapproved one is only an assumption."""
    con.executemany(
        f"INSERT INTO runbook (runbook_id,runbook_version,title,body,approved,{db.TRACK}) VALUES (?,?,?,?,?,?,?,?,?,?)",
        [(r["id"], r["version"], r["title"], r["body"], int(r["ok"]))
         + db.track(f"runbooks/{r['id']}.md", r.get("approved_by") or "nobody yet",
                    "approved_fact" if r["ok"] else "assumption", at) for r in read_all()])


if __name__ == "__main__":
    rows = read_all()
    for r in rows:
        state = f"approved by {r['approved_by']}" if r["ok"] else "NOT approved"
        print(f"{r['id']} v{r['version']}  {r['title']:50} {state}   {'; '.join(problems(r)) or 'complete'}")
    print(f"\n{len(rows)} runbooks, {sum(r['ok'] for r in rows)} approved")
