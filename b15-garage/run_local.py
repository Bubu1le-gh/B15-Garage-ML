"""Run the whole project on your own computer (Windows, Mac or Linux). No Colab, no account.

    python run_local.py             install, run everything, and make b15-garage.zip
    python run_local.py --quick     only the model, the agent and the bench
    python run_local.py --ask       you are the operator: approve or refuse each action
    python run_local.py --app       the interface, in your browser
    python run_local.py --freeze    freeze the code before the final exam
    python run_local.py --manual    system A: a person answers the exam, timed, before the AI
    python run_local.py --final     the final exam, with B15_phrases_examen.xlsx in this folder

You need Python 3.9 or later, and Ollama (https://ollama.com). Without Ollama, the fixed rules take over.
"""
import hashlib
import os
import shutil
import subprocess
import sys
import time
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
MODEL = os.environ.get("B15_MODEL", "qwen3:4b-instruct")
VENV = ROOT / ".venv"
PY = VENV / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
ENV = os.environ | {"PYTHONUTF8": "1", "PYTHONWARNINGS": "ignore::FutureWarning", "B15_TIMEOUT": os.environ.get("B15_TIMEOUT", "300"),
                    # assumption: electricity of a home computer, not a rented machine
                    "B15_EUR_PER_HOUR": os.environ.get("B15_EUR_PER_HOUR", "0.05")}
FULL = [("demo_erp", ["demo_erp.py"]), ("data", ["generator.py", "--days", "180", "--per-class", "30"]),
        ("rules_live", ["rules.py", "--live"]), ("rules_score", ["rules.py", "--score"]), ("runbooks", ["runbooks.py"]),
        ("access", ["access.py"]), ("restore_test", ["restore_test.py"]), ("h1_detection", ["detect.py"]),
        ("h2_classification", ["classify.py"]), ("h3_search", ["retrieve.py"])]
MODEL_STEPS = [("h3_explain", ["retrieve.py", "--explain"]), ("h5_gateway", ["gateway.py"]), ("h4_agent", ["agent.py"]),
               ("h4_attack", ["agent.py", "--attack"]), ("h4_model_off", ["agent.py", "--model", "off"]), ("h7_postmortem", ["verify.py"]),
               ("practice", ["run_eval.py"]), ("practice_P09", ["run_eval.py", "--show", "P09"]),
               ("practice_P11", ["run_eval.py", "--show", "P11"]), ("tests", ["-m", "unittest", "discover", "tests"])]


def install():
    if not PY.exists():
        print("Preparing Python (first time only)...")
        subprocess.run([sys.executable, "-m", "venv", str(VENV)], check=True)
    if subprocess.run([str(PY), "-c", "import sklearn, pandas, drain3, jsonpickle, cachetools, openpyxl, streamlit"], capture_output=True).returncode:
        print("Installing the libraries (first time only)...")
        pip = [str(PY), "-m", "pip", "install", "-q", "--disable-pip-version-check"]
        subprocess.run(pip + ["numpy", "pandas", "scikit-learn", "jsonpickle", "cachetools", "openpyxl", "streamlit"], check=True)
        subprocess.run(pip + ["--no-deps", "drain3==0.9.11"], check=True)


def ollama_answers():
    try:
        urllib.request.urlopen("http://127.0.0.1:11434/api/tags", timeout=2).close()
        return True
    except OSError:
        return False


def start_model():
    exe = shutil.which("ollama") or shutil.which("ollama", path=str(Path(os.environ.get("LOCALAPPDATA", ".")) / "Programs" / "Ollama"))
    if not exe and not ollama_answers():
        print("Ollama is not installed: the fixed rules will take over. Get it at https://ollama.com")
        return "Ollama is not installed"
    if not ollama_answers():
        subprocess.Popen([exe, "serve"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(20):
            time.sleep(1)
            if ollama_answers():
                break
    if exe:
        print(f"Getting the model {MODEL} (2.5 GB the first time)...")
        subprocess.run([exe, "pull", MODEL])
    code = ("import db, monitor; con = db.reset(); m = monitor.Model(con, 'auto'); "
            "print('The model answers:', m.source); print('Loaded in', m.warm_up(), 'seconds') if m.source == 'live' else None; con.close()")
    out = subprocess.run([str(PY), "-c", code], cwd=ROOT, env=ENV, capture_output=True, text=True, encoding="utf-8")
    place = subprocess.run([exe, "ps"], capture_output=True, text=True, encoding="utf-8").stdout if exe else ""
    print(out.stdout or out.stderr[-500:], place)
    return out.stdout + place


def run(name, args):
    print(f"\n=== {name} " + "=" * (60 - len(name)))
    p = subprocess.Popen([str(PY), *args], cwd=ROOT, env=ENV, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8")
    lines = []
    for line in p.stdout:
        print(line, end="")
        lines.append(line)
    (ROOT / "results" / f"{name}.txt").write_text("".join(lines), encoding="utf-8")
    return p.wait()


def fingerprint():
    """One line per file that decides something. The sentences of the exam are not in it."""
    files = sorted([*ROOT.glob("*.py"), *ROOT.glob("*.sql"), *ROOT.glob("*.csv"), *ROOT.glob("runbooks/*.md")])
    return "\n".join(f"{hashlib.sha256(f.read_bytes()).hexdigest()}  {f.relative_to(ROOT).as_posix()}" for f in files)


def freeze():
    path = ROOT / "results" / "freeze.txt"
    if path.exists():
        print("The code is already frozen:", path.read_text(encoding="utf-8").splitlines()[0])
        return
    path.write_text(f"Code frozen on {time.strftime('%Y-%m-%d %H:%M')}\n{fingerprint()}\n", encoding="utf-8")
    print("Code frozen. Do not change any program now.")


def prepare_exam():
    """The sentences become 12 cases. Stops if the code is not frozen or the Excel file is not ready."""
    frozen = ROOT / "results" / "freeze.txt"
    if not frozen.exists():
        sys.exit("Freeze the code first: GELER.bat")
    same = frozen.read_text(encoding="utf-8").split("\n", 1)[1].strip() == fingerprint()
    print("The code has not changed since the freeze." if same else "WARNING: the code has changed since the freeze. Say it in the report.")
    if not (ROOT / "cases" / "final.json").exists():
        sheet = ROOT / "B15_phrases_examen.xlsx"
        if not sheet.exists():
            sys.exit("Put B15_phrases_examen.xlsx in this folder.")
        if run("final_cases", ["make_final.py", sheet.name]):
            sys.exit("The Excel file is not complete.")
    return same


def manual():
    """System A, before the AI plays."""
    prepare_exam()
    if (ROOT / "results" / "final.txt").exists():
        print("WARNING: the AI has already played the exam. Say it in the report.")
    subprocess.run([str(PY), "-m", "streamlit", "run", "manual_app.py"], cwd=ROOT, env=ENV)


def final():
    """The exam: every system plays the 12 cases once."""
    same = prepare_exam()
    if not (ROOT / "results" / "manual_runs.csv").exists() and "--no-person" not in sys.argv:
        sys.exit("System A comes first: MANUEL.bat. The person must answer before seeing the results of the AI.")
    start_model()
    run("final", ["run_eval.py", "--cases", "cases/final.json"])
    run("final_person", ["manual.py"])
    (ROOT / "results" / "final_conditions.txt").write_text(
        f"Exam played on {time.strftime('%Y-%m-%d %H:%M')}. Code unchanged since the freeze: {same}\n", encoding="utf-8")
    print("Send this file:", pack())


def pack():
    target = ROOT.parent / "b15-garage.zip"
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as z:
        for f in sorted(ROOT.rglob("*")):
            if f.is_file() and not {".venv", "data", "__pycache__", ".git"} & set(f.relative_to(ROOT).parts) and f.suffix != ".xlsx":
                z.write(f, Path("b15-garage") / f.relative_to(ROOT))
    return target


def main():
    if sys.version_info < (3, 9):
        sys.exit("Python 3.9 or later is needed.")
    (ROOT / "results").mkdir(exist_ok=True)
    if "--freeze" in sys.argv:
        return freeze()
    install()
    if "--manual" in sys.argv:
        return manual()
    if "--final" in sys.argv:
        return final()
    model = start_model()
    if "--app" in sys.argv:
        subprocess.run([str(PY), "-m", "streamlit", "run", "app.py"], cwd=ROOT, env=ENV)
        return
    if "--ask" in sys.argv:
        subprocess.run([str(PY), "agent.py", "--ask"], cwd=ROOT, env=ENV)
        return
    (ROOT / "results" / "environment.txt").write_text(
        f"{time.strftime('%Y-%m-%d %H:%M')}, {sys.platform}, Python {sys.version.split()[0]}\n{model}\n"
        f"Price per hour: {ENV['B15_EUR_PER_HOUR']} EUR (assumption)\n", encoding="utf-8")
    steps = ([] if "--quick" in sys.argv else FULL) + MODEL_STEPS
    failed = [name for name, args in steps if run(name, args)]
    print("\n" + "=" * 66)
    print("Everything ran." if not failed else f"Steps with an error: {', '.join(failed)}")
    print("Send this file:", pack())


if __name__ == "__main__":
    main()
