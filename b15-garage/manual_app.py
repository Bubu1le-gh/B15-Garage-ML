"""J11. The page of system A: a person reads the facts, names the fault and chooses the actions. Timed."""
import time

import streamlit as st

import agent
import db
import manual

FINAL = db.ROOT / "cases" / "final.json"
ACTIONS = {"queue_bookings": "Keep the new bookings in a queue", "rollback_connector": "Go back to the previous connector version"}


@st.cache_data(show_spinner="Preparing the case...")
def facts(case_id, person):
    return manual.facts(next(c for c in manual.cases(FINAL) if c["id"] == case_id))


def main():
    st.set_page_config(page_title="B15, a person", layout="wide")
    st.html('<style>.block-container{padding-top:2.2rem;max-width:1250px}button[kind="primary"]:not([disabled]) p,button[kind="primaryFormSubmit"]:not([disabled]) p{color:#14202B!important;font-weight:700}</style>')
    if not FINAL.exists():
        st.error("The exam is not ready. Start this page with MANUEL.bat.")
        return
    person = st.session_state.get("person")
    if not person:
        st.title("You are the technician")
        st.write("Twelve cases, one after the other. Read the facts, open the procedures if you need them, then answer. **A clock runs.** "
                 "There is no help from the AI, and you do not see your score.")
        name = st.text_input("Your first name")
        if st.button("Start", type="primary") and name.strip():
            st.session_state.person = name.strip()
            st.rerun()
        return
    done = {r["case"] for r in manual.read_answers() if r["person"] == person}
    left = [c for c in manual.order(manual.cases(FINAL), person) if c["id"] not in done]
    if not left:
        st.title("Finished, thank you")
        st.success("Your answers are saved. Close this page and the black window, then start EXAMEN.bat.")
        return
    number, case = len(done) + 1, left[0]
    if st.session_state.get("shown") != case["id"]:
        st.title(f"Case {number}")
        st.write("Take a breath. The clock starts when you press the button.")
        if st.button("Show the case", type="primary"):
            facts(case["id"], person)                      # prepared before the clock starts
            st.session_state.shown, st.session_state.t0 = case["id"], time.time()
            st.rerun()
        return
    f = facts(case["id"], person)
    st.title(f"Case {number} of {len(done) + len(left)}")
    a, b = st.columns([3, 2])
    with a:
        st.subheader("Messages of the systems")
        st.dataframe(f["logs"], hide_index=True, width="stretch")
        st.subheader("Messages of the employees")
        if f["tickets"]:
            st.dataframe(f["tickets"], hide_index=True, width="stretch")
        else:
            st.write("None")
        st.subheader("Health checks")
        times = sorted({h["time"] for h in f["health"]})
        table = []
        for s in dict.fromkeys(h["service"] for h in f["health"]):
            table.append({"service": s} | {t: next((h["status"] for h in f["health"] if h["service"] == s and h["time"] == t), "") for t in times})
        st.dataframe(table, hide_index=True, width="stretch")
        st.caption("Cost of the language model in EUR per 5 minutes: " + ", ".join(f"{h['time']} {h['cost_eur']}" for h in f["health"] if h["cost_eur"] is not None))
    with b:
        st.subheader("Your answer")
        with st.form(f"answer_{case['id']}"):
            text = lambda k: agent.FAULTS.get(k, "Choose...")
            main_one = st.selectbox("What is wrong?", [""] + list(agent.FAULTS), format_func=text)
            second = st.selectbox("Is there a second problem?", [""] + [k for k in agent.FAULTS if k != "no_problem"],
                                  format_func=lambda k: agent.FAULTS.get(k, "No second problem"))
            names = list(dict.fromkeys(k for k in (main_one, second) if k)) if main_one else []
            actions = [k for k, v in ACTIONS.items() if st.checkbox(v)]
            st.caption("No box ticked means: call a person, no action.")
            if st.form_submit_button("Send my answer", type="primary"):
                if names:
                    manual.add_answer(person, case["id"], names, actions, time.time() - st.session_state.t0, time.strftime("%Y-%m-%d %H:%M"))
                    st.rerun()
                st.warning("Choose at least one answer. If nothing is broken, say so.")
        st.subheader("Procedures")
        for r in f["runbooks"]:
            with st.expander(f"{r['runbook_id']}: {r['title']}"):
                st.markdown(r["body"].replace("## ", "##### "))


main()
