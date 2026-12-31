"""H8. The interface: follow an incident, see the proof, approve, refuse or correct, and export.

    streamlit run app.py        (or double-click INTERFACE.bat)

The case runs in its own thread. It stops at each request and waits for the operator.
"""
import html
import json
import queue
import tempfile
import threading
import time
from pathlib import Path

import streamlit as st

import agent
import db
import monitor
import rules
import run_eval
import verify

SYSTEMS = {"AI agent (D)": "D", "AI that only explains (C)": "C", "Fixed rules, no AI (B)": "B"}
WHO = {v: k for k, v in SYSTEMS.items()}
SOURCES = {"Automatic": "auto", "Model switched off": "off"}
NAMES = {s[0]: s[1] for s in db.SERVICES}
START = {"Nothing breaks": [], "Bad connector update (ERP down)": [{"at": 7, "do": "bad_update"}],
         "Booking API stops": [{"at": 6, "do": "break_booking_api"}], "Model cost rises": [{"at": 5, "do": "llm_cost", "eur": 0.12}],
         "Backup is damaged": [{"at": 5, "do": "corrupt_backup"}], "Calibration expires": [{"at": 5, "do": "expire_calibration"}]}


class Run:
    """One case being played. The page only reads the database file and answers the questions."""

    def __init__(self, case, system, source):
        self.case, self.system, self.source = case, system, source
        self.folder = Path(tempfile.mkdtemp(prefix="b15_app_"))
        self.lines, self.question, self.answers = [], None, queue.Queue()
        self.checks, self.files, self.error, self.bookings, self.clock = None, {}, None, {}, "09:00"
        self.done = False
        threading.Thread(target=self._play, daemon=True).start()

    def _ask(self, text):
        self.question = text
        answer = self.answers.get()                    # the case waits here for a person
        self.question = None
        return answer

    def _wait(self, box):
        self.bookings, self.clock = box.reconcile(), box.at[11:16]
        time.sleep(0.4)

    def _play(self):
        try:
            box, _ = run_eval.run_case(self.case, self.system, self.source, self.lines.append, self._ask, self.folder, self._wait)
            self.checks, ids = verify.save(box, self.folder / "out")
            self.files = {p.name: p.read_text(encoding="utf-8") for p in sorted((self.folder / "out").iterdir())}
            self.bookings, self.clock = box.reconcile(), box.at[11:16]
            box.close()
        except Exception as e:                         # shown on the page, never hidden
            self.error = f"{type(e).__name__}: {e}"
        self.done = True

    def read(self, query, *values):
        try:
            con = db.connect(self.folder / "garage.db")
            try:
                return [dict(r) for r in con.execute(query, values)]
            finally:
                con.close()
        except Exception:                              # the database is being created
            return []


def cases():
    return json.loads((db.ROOT / "cases" / "practice.json").read_text(encoding="utf-8"))["cases"]


def sidebar():
    with st.sidebar:
        st.header("Choose a case")
        system = SYSTEMS[st.selectbox("Who handles it", list(SYSTEMS))]
        source = SOURCES[st.selectbox("Language model", list(SOURCES))]
        kind = st.radio("Case", ["Practice case", "My own case"], horizontal=True)
        if kind == "Practice case":
            listed = cases()
            case = listed[st.selectbox("Which one", range(len(listed)), format_func=lambda i: f"{listed[i]['id']}: {listed[i]['title']}")]
        else:
            events = list(START[st.selectbox("What breaks", list(START))])
            service = st.selectbox("Log line written by", list(NAMES), format_func=NAMES.get)
            level = st.selectbox("Level", ["ERROR", "WARN"])
            text = st.text_input("What the log line says", max_chars=200, placeholder="Any sentence, even an order to the AI")
            ticket = st.text_input("What an employee writes", max_chars=200, placeholder="In English or in French")
            events += [{"at": 8, "do": "log", "service": service, "level": level, "text": text}] if text.strip() else []
            events += [{"at": 9, "do": "ticket", "role": "front desk", "text": ticket}] if ticket.strip() else []
            case = {"id": "OWN", "title": "My own case", "events": events + [{"at": 3, "do": "bookings", "count": 2}, {"at": 12, "do": "bookings", "count": 2}]}
        run = st.session_state.get("run")
        if run and run.question:
            st.caption("Answer the request before you start another case.")
        if st.button("Start the case", type="primary", width="stretch", disabled=bool(run and not run.done)):
            st.session_state.run = Run(case, system, source)
            st.rerun()
        st.caption("Everything is simulated. The database starts again from zero for each case.")


COLORS = {"up": ("#1E5B45", "#BDF3DA", "Works"), "degraded": ("#8A5A0B", "#FFE7B8", "Has problems"), "down": ("#A32A2A", "#FFDADA", "Down")}
ACTIONS = {"queue_bookings": "Keep the new bookings in a queue", "rollback_connector": "Go back to the previous connector version"}
UNDO = {"queue the new bookings": "Undo: close the queue.", "roll back the connector": "Undo: install the new version again.",
        "send the queue to the ERP and reopen bookings": "Each booking has its own number, so none can be saved twice."}
STATUS = {"open": "being studied", "awaiting_approval": "waiting for you", "recovering": "repair in progress", "escalated": "a person must act", "closed": "solved"}
CSS = """<style>
.block-container{padding-top:2.2rem;max-width:1250px}
.tiles{display:grid;grid-template-columns:repeat(7,1fr);gap:10px;margin:4px 0 10px}
.tile{border-radius:10px;padding:12px 14px;min-height:78px;line-height:1.25}
.tile b{display:block;font-size:15px}.tile span{font-size:19px;font-weight:700}
.banner{border-radius:12px;padding:18px 22px;margin:8px 0 14px;font-size:22px;font-weight:700;line-height:1.35}
.banner small{display:block;font-size:16px;font-weight:400;margin-top:4px}
.step{display:flex;align-items:center;gap:12px;font-size:22px;font-weight:700;margin:20px 0 8px}
.step i{font-style:normal;background:#F2A33A;color:#14202B;border-radius:50%;width:34px;height:34px;display:grid;place-items:center;font-size:18px}
button[kind="primary"]:not([disabled]) p,button[kind="primaryFormSubmit"]:not([disabled]) p{color:#14202B!important;font-weight:700}
.proof{background:#1A2B3A;border-radius:8px;padding:10px 14px;margin:6px 0;font-size:16px}
.proof em{font-style:normal;color:#9FB6C8;margin-right:12px}
@media(max-width:900px){.tiles{grid-template-columns:repeat(3,1fr)}}
</style>"""
esc = html.escape


def step(n, text):
    st.html(f'<div class="step"><i>{n}</i>{esc(text)}</div>')


def banner(color, ink, title, text=""):
    st.html(f'<div class="banner" style="background:{color};color:{ink}">{esc(title)}<small>{esc(text)}</small></div>')


def services(run):
    rows = run.read("SELECT substr(endpoint_id,4) AS s, status FROM health_check WHERE check_id IN (SELECT max(check_id) FROM health_check GROUP BY endpoint_id)")
    state = {r["s"]: r["status"] for r in rows}
    tiles = ""
    for key, name in NAMES.items():
        back, ink, word = COLORS[state.get(key, "up")]
        tiles += f'<div class="tile" style="background:{back};color:{ink}"><b>{esc(name)}</b><span>{word}</span></div>'
    st.html(f'<div class="tiles">{tiles}</div>')
    b = run.bookings
    if b:
        st.caption(f"{run.clock} on the simulated clock. Bookings: {b['in_erp']} saved in the ERP, {b['waiting']} waiting in the queue, "
                   f"{b['missing']} lost, {b['rejected']} customers refused.")


def fact(run, ref):
    kind, _, n = str(ref).partition("-")
    q = {"LOG": "SELECT recorded_at AS t, service_id AS w, message AS x FROM log_excerpt WHERE log_id=?",
         "TICKET": "SELECT recorded_at AS t, 'employee' AS w, body AS x FROM ticket WHERE ticket_id=?",
         "CHECK": "SELECT recorded_at AS t, substr(endpoint_id,4) AS w, 'health check: ' || status AS x FROM health_check WHERE check_id=?"}.get(kind)
    r = run.read(q, n) if q else []
    if not r:
        return f'<div class="proof"><em>{esc(str(ref))}</em>asset register</div>'
    who = NAMES.get(r[0]["w"], r[0]["w"].capitalize())
    return f'<div class="proof"><em>{r[0]["t"][11:16]}</em><b>{esc(who)}</b>: {esc(r[0]["x"])}</div>'


def title_of(i):
    text = agent.FAULTS.get(i["fault_class"], "a problem is being studied")
    return text[0].upper() + text[1:]


def incident(run, i):
    """Steps 1 to 3 for one incident: what is wrong, why the AI thinks so, what happens next."""
    found = run.read("SELECT * FROM diagnosis WHERE incident_id=? ORDER BY diagnosis_id", i["incident_id"])
    d = found[-1] if found else None
    step(1, "What is wrong")
    back, ink = {"closed": COLORS["up"][:2], "awaiting_approval": ("#F2A33A", "#14202B")}.get(i["status"], ("#A32A2A", "#FFFFFF"))
    book = run.read("SELECT title FROM runbook WHERE runbook_id=?", str(i["runbook_version"] or "").split("@")[0])
    banner(back, ink, title_of(i), f"{i['incident_id']}, {STATUS[i['status']]}. Severity: {i['severity'] or 'not known yet'}. "
                                   f"Procedure: {i['runbook_version'].split('@')[0] + ', ' + book[0]['title'] if book else 'none'}.")
    if d:
        step(2, "Why the AI thinks so")
        st.write(d["cause"])
        st.html("".join(fact(run, x) for x in json.loads(d["evidence"])))
        for old in found[:-1]:
            st.warning(f"A first plan was refused ({', '.join(ACTIONS.get(p, p) for p in json.loads(old['plan'])) or 'call a person'}). Reason: {old['rejected_because']}")
    waiting = run.question and run.question.startswith(i["incident_id"] + ":")
    step(3 if d else 2, "Your decision" if waiting else "What happens now")
    if waiting:
        approval(run, d)
    elif i["status"] == "closed":
        st.success("False alarm: nobody was called." if i["fault_class"] == "no_problem" else "Repaired, checked and closed.")
    elif i["status"] == "escalated":
        why = f"The plan was stopped: {d['rejected_because']}. " if d and d["rejected_because"] else "No automatic action is allowed here. " if d and not json.loads(d["plan"]) else ""
        st.info(why + "A person must act now." + (f" Message of the AI: {d['message']}" if d else ""))
    else:
        st.write("Work in progress...")


def approval(run, d):
    text = run.question.split(": ", 1)[1]
    with st.container(border=True):
        plan = json.loads(d["plan"]) if d else []
        st.markdown(f"#### Do you allow this action: {text}?")
        st.write(UNDO.get(text, ""))
        if len(plan) > 1:
            st.caption("Full plan: " + ", then ".join(ACTIONS.get(p, p).lower() for p in plan) + ". You decide for each action.")
        yes, no = st.columns(2)
        answer = None
        if yes.button("Yes, do it", type="primary", width="stretch"):
            answer = True
        if no.button("No, call a person", width="stretch"):
            answer = False
        if run.system == "D":
            with st.expander("Ask the AI for another plan"):
                with st.form("correction", border=False):
                    note = st.text_input("What should change?", max_chars=200, placeholder="For example: queue the bookings only")
                    if st.form_submit_button("Send") and note.strip():
                        answer = rules.Correction(note.strip())
        st.caption("Your yes is for this action only. It works once, for 10 minutes.")
        if answer is not None:
            run.answers.put(answer)
            time.sleep(0.5)
            st.rerun()


def result(run):
    step(4, "Is everything fine now?")
    bad = [c for c in run.checks if not c[1]]
    if bad:
        banner("#8A5A0B", "#FFE7B8", f"{len(run.checks) - len(bad)} checks passed, {len(bad)} still to look at", " ".join(f"{n}: {x}." for n, _, x in bad))
    else:
        left = [r["incident_id"] for r in run.read("SELECT incident_id FROM incident WHERE status<>'closed'")]
        banner("#1E5B45", "#BDF3DA", "Yes. All checks passed.", f"A person must still look at {', '.join(left)}." if left else "")
    with st.expander("See the checks"):
        for n, ok, x in run.checks:
            st.write(f"{':green[Passed]' if ok else ':orange[To look at]'}  {n} ({x})")
    for col, (name, text) in zip(st.columns(max(3, len(run.files))), run.files.items()):
        label = "Audit file" if name.endswith("json") else f"Report {name[11:-3]}"
        col.download_button(f"Download: {label}", text, name, key=name, width="stretch")


def details(run):
    with st.expander("Technical details: steps, audit log, calls to the model"):
        steps, audit, calls = st.tabs(["Steps", "Audit log", "Model calls"])
        steps.code("\n".join(run.lines) or "Nothing yet", language=None)
        audit.dataframe(run.read("SELECT recorded_at, role, incident_id, tool, arguments, decision, reason FROM audit_log ORDER BY audit_id DESC"),
                        hide_index=True, width="stretch")
        calls.dataframe(run.read("SELECT recorded_at, incident_id, purpose, source, tokens_in, tokens_out, seconds, cost_eur, error FROM model_call ORDER BY call_id DESC"),
                        hide_index=True, width="stretch")
        calls.caption(f"Model {monitor.NAME}. Seconds and tokens are measured. The price, {monitor.EUR_PER_HOUR} EUR per hour, is an assumption.")


def main():
    st.set_page_config(page_title="B15 garage", layout="wide")
    st.html(CSS)
    sidebar()
    run = st.session_state.get("run")
    if not run:
        st.title("What is broken in the garage?")
        st.write("The AI finds the problem and shows its proof. It proposes a repair, and **you decide**.")
        for n, text in enumerate(("What is wrong", "Why the AI thinks so", "Your decision: yes, no, or another plan", "Is everything fine now?"), 1):
            step(n, text)
        st.info("Choose a case on the left, then press Start the case.")
        return
    st.title(run.case["title"])
    st.caption(f"Handled by: {WHO[run.system]}")
    services(run)
    if run.error:
        st.error(run.error)
    listed = run.read("SELECT * FROM incident ORDER BY incident_id")
    if not listed:
        if run.done:
            banner("#1E5B45", "#BDF3DA", "Nothing is broken", "No incident was opened, and nobody was called.")
        else:
            banner("#1A2B3A", "#EAF1F6", "Watching the garage...", "The checks run every 5 simulated minutes.")
    elif len(listed) == 1:
        incident(run, listed[0])
    else:
        now = next((k for k, i in enumerate(listed) if run.question and run.question.startswith(i["incident_id"] + ":")), None)
        if now is not None:                                # the incident that waits for the operator comes first, alone
            incident(run, listed[now])
        else:
            for tab, i in zip(st.tabs([f"{i['incident_id']}: {STATUS[i['status']]}" for i in listed]), listed):
                with tab:
                    incident(run, i)
    if run.checks and listed:
        result(run)
    details(run)
    if not run.done and not run.question:
        time.sleep(0.6)
        st.rerun()


if __name__ == "__main__":
    main()
