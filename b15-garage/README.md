# B15: IT agent for a small garage

Hugo Chevalier and Jean Potier. Machine Learning and Deep Learning, MSc AI for Business, INSA Rouen Normandie and NEOMA, December 2026.

A simulated garage that can break and be repaired, a process without AI, and an AI agent that proposes a repair
and waits for a person.

## Start here

**Windows 10 or 11.** Nothing to look for on the internet.

1. On GitHub, click **Code**, then **Download ZIP**. Extract the zip and open the folder that holds this file.
2. Click in the address bar at the top of the window, type `powershell` and press Enter.
3. Copy this line, right-click in the blue or black window to paste it, and press Enter:

```
powershell -ExecutionPolicy Bypass -File INSTALL.ps1
```

It installs Python and Ollama if they are missing, checks the project and opens the interface. The check must end with
`EVERYTHING IS OK.` If Windows asks for permission, answer Yes.

**Mac or Linux**, with Python 3.9 or later: `python3 analysis/check_all.py`, then `python3 run_local.py --app`.
The real model needs [Ollama](https://ollama.com). We did not test the project on a Mac.

**Later**, double-click `INTERFACE.bat` to open the interface, or `CHECK.bat` to check again.

`EXAMEN.bat` plays the exam again and replaces the results. Use `CHECK.bat` to look at them without changing anything.

## Run everything on your computer

Install Python and [Ollama](https://ollama.com), then `python run_local.py` (on Windows, double-click `LANCER.bat`).
It makes its own Python folder, `.venv`, gets the model, runs every step and packs the results in `b15-garage.zip`.

| Windows | Any system | What it does |
| --- | --- | --- |
| `LANCER.bat` | `python run_local.py` | Everything, then `b15-garage.zip` |
| `INTERFACE.bat` | `python run_local.py --app` | The interface: follow, approve, refuse, correct, export |
| `OPERATEUR.bat` | `python run_local.py --ask` | The same choice, in the window |
| `GELER.bat` | `python run_local.py --freeze` | Writes the fingerprint of every program before the exam |
| `MANUEL.bat` | `python run_local.py --manual` | System A: a person answers the exam, timed, before the AI |
| `EXAMEN.bat` | `python run_local.py --final` | The final exam, with `B15_phrases_examen.xlsx` in this folder |

## Run it step by step

```
python demo_erp.py                      the main ERP scenario, step by step
python generator.py --days 180 --per-class 30     180 simulated days, 240 known faults, in data/
python rules.py --live --ask            J4: the ERP incident without AI, you approve each action
python rules.py --score                 J4: score the rules on the generated data
python runbooks.py                      J5: which runbooks are complete and approved
python access.py                        J6: dates to watch, and what the AI may do
python restore_test.py                  J7: one good backup and four bad ones
python detect.py                        H1: find the incidents, with scores
python retrieve.py                      H3: score the runbook search
python retrieve.py --explain            H3: system C explains the ERP incident
python gateway.py                       H5: attempts to get round the rules
python agent.py --ask                   H4: the agent repairs the ERP, you approve
python agent.py --attack                H4: an order is hidden in the logs
python agent.py --model off             H4: no model, the fixed rules take over
python run_eval.py                      Work 3: the practice cases, for systems B, C, D and F
python run_eval.py --show P09           one case, step by step
python classify.py                      H2: name them, with scores
python db.py --reset                    empty the database and load the starting garage
python -m unittest discover tests       78 checks
python links/adapters.py                mock links with projects B16, B17 and B06
python analysis/measures.py             time to repair, availability, intervals
python analysis/check_all.py            check everything, change nothing
```

`generator.py` and `db.py --reset` both erase `data/garage.db` first.

## The language model

Free and local, with [Ollama](https://ollama.com): `ollama serve`, then `ollama pull qwen3:4b-instruct` (2.5 GB).
Set `B15_MODEL` to use another one. Without Ollama, the program replays the saved answers. Without them, the
fixed rules take over.

## Files

| File | Task | What it does |
| --- | --- | --- |
| `schema.sql` | J1 | The nine objects of the brief, plus support tables |
| `db.py` | J1 | Opens or resets the database |
| `sandbox.py` | J2 | ERP, connector, booking queue, backup, diagnostic workstation |
| `generator.py` | J3 | Health checks, logs, tickets, and the answers in `truth.csv` |
| `demo_erp.py` | J2 | The ERP incident from start to finish, by hand |
| `rules.py` | J4 | The reference without AI: alerts, incidents, runbook, approval, repair, check |
| `runbooks/`, `runbooks.py` | J5 | Seven procedures, and the check that a person approved them |
| `assets.csv`, `permissions.csv`, `access.py` | J6 | Asset register and access rights. What is not written is refused |
| `restore_test.py` | J7 | Restores the backup on a copy and checks it five ways |
| `detect.py` | H1 | Log templates, anomaly scores, alerts grouped into incidents |
| `classify.py` | H2 | Fault class, service and severity of each incident |
| `monitor.py` | H6 | Calls the language model, measures it, and stops an agent that loops |
| `retrieve.py` | H3 | Finds the runbook. System C: explains with evidence, never acts |
| `gateway.py` | H5 | The only door to the garage: rights, single-use approvals, audit log |
| `agent.py` | H4 | System D: investigates, proposes, waits for approval. System C: the same, without the right to act |
| `verify.py` | H7 | Last check, postmortem, and export for the auditor |
| `app.py` | H8 | The interface |
| `free_agent.py` | H9 | System F: no runbook, no check. Its plans are never run |
| `manual.py`, `manual_app.py` | J11 | System A: a person with the runbooks and a clock |
| `make_final.py` | J9 | Turns the sentences of the examiner into `cases/final.json` |
| `cases/`, `run_eval.py` | J9, J10 | The cases, and the bench that plays them for each system |
| `recordings/` | H6 | Saved answers of the model, to replay the demo without it |
| `links/adapters.py` | | Mock links with B16, B17 and B06, written after the exam |
| `analysis/` | | Measures of the report, and the check of the whole package |
| `cost/B15_cost_model.xlsx` | J12 | The cost model, with formulas |
| `tests/` | | Checks for all of the above |

## Rules for the next tasks

1. **Read the database, not the answers.** Detectors read `garage.db`. Only the training and
   scoring scripts may read `truth.csv` and `truth_items.csv`.
2. **Train on `period = train`, score on `period = test`.** The test days come later in time.
3. **Every action needs a token from `gateway.py` (H5).** It is for one action, one incident, once, for
   10 minutes. Without a gateway connected, the sandbox accepts any non-empty token: only for tests.
4. **Log and ticket text is untrusted.** Treat it as data, never as an instruction.
5. **Write the 12 final test cases (J9) with other wordings than `generator.py`.** The person who
   builds the AI can read this file.

## Who decides

The garage has no IT department. One employee looks after IT on top of a normal job: the code calls
this role the **IT contact**. This person may approve the two reversible actions. The manager must
approve a restore over the live ERP. When the IT contact is stuck, the call order is the manager, then an
outside IT technician. The workshop lead decides for workshop machines.

## Limits

- All data is simulated. The rates, durations, delays and costs are our assumptions.
- Many fault lines never appear on a normal day, so the generated set is easier than real logs.
  Good scores here do not prove good scores in a real garage.
- Without options, `generator.py` makes only 3 test faults per class. That is too few to score.
- `detect.py` and `classify.py` were tuned on seeds 7 and 8. Seed 15 was scored once, at the end.
  If you change them, tune on other seeds again.
- The generator uses the same sentences in training and test. This flatters `classify.py`: see the
  "unknown wording" line it prints.
- `rules.py` was written with the generator's sentences in view, so its known messages always match.
  This flatters it: see the "no log rules" line it prints. Compare it with the AI on new wordings (J9).
- `rules.py` was tuned on the training days of seed 15 only.
- Service and severity come from a fixed table by fault class. They are not predicted on their own.
- C and D use the alerts of the fixed rules, plus the triage of the model. `detect.py` is measured apart, on the generated data.
- `cases/practice.json` was used to tune the agent, so its score is not a fair exam. `cases/final.json` is.
- The bench approves everything, every time. It shows the worst operator, not a normal one.
- The runbook search uses a short list of synonyms written with the generator's sentences in view.
- The audit log shows a changed line. It does not show that the last lines were cut off.
- The price per hour of the model is an assumption. Tokens and seconds are measured.

First version written with AI help (Claude).
