"""H6. The language model, and the guard that watches it.

Three ways to get an answer:
  live      a small model on this machine, through Ollama (free, no account)
  replay    the answers saved during an earlier live run, so the demo works without the model
  off       no model: the program goes on with the fixed rules
`auto` takes live when Ollama answers, else replay.

Every call is written in the model_call table: tokens and seconds are measured. The price per hour
is our assumption. The guard stops the agent when it loops, fails twice, or costs too much.
"""
import hashlib
import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path

import db

NAME = os.environ.get("B15_MODEL", "qwen3:4b-instruct")
URL = os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434")
ANSWERS = db.ROOT / "recordings" / "answers.json"
EUR_PER_HOUR = float(os.environ.get("B15_EUR_PER_HOUR", 0.50))      # assumption: renting a small machine with a graphics card
TIMEOUT = float(os.environ.get("B15_TIMEOUT", 60))                  # seconds per call; more on a computer without a graphics card

MAX_CALLS = 10               # per incident
MAX_FAILURES = 2             # in a row
MAX_REPEATS = 2              # same tool, same argument
MAX_REFUSALS = 1             # calls refused by the gateway: the agent never needs a forbidden tool
MAX_COST = 0.02              # EUR per incident


class ModelDown(Exception):
    """No usable answer: the caller must go on without the model."""


class Stop(Exception):
    """The guard stops the agent. A person takes over."""


class Model:
    def __init__(self, con, source="auto", clock=lambda: "", name=NAME, answers=ANSWERS):
        self.con, self.clock, self.name, self.path = con, clock, name, Path(answers)
        self.asked = []                                    # everything the model was given to read
        self.saved = json.loads(self.path.read_text(encoding="utf-8")) if self.path.exists() else {}
        self.source = ("live" if self._alive() else "replay") if source == "auto" else source

    def _alive(self):
        try:
            with urllib.request.urlopen(URL + "/api/tags", timeout=2) as r:
                names = [m["name"] for m in json.load(r)["models"]]
            return any(n == self.name or n == self.name + ":latest" for n in names)
        except (OSError, ValueError, KeyError):
            return False

    def ask(self, purpose, messages, schema, incident_id=None):
        """One question. The answer is a dict that follows `schema`, or ModelDown."""
        self.asked += [m["content"] for m in messages]
        for attempt in range(2 if self.source == "live" else 1):       # a live model gets a second chance
            try:
                return self._ask(purpose, messages, schema, incident_id, attempt)
            except ModelDown as e:
                last = e
        raise last

    def _ask(self, purpose, messages, schema, incident_id, attempt):
        key = hashlib.sha256(json.dumps([self.name, messages, schema], sort_keys=True).encode()).hexdigest()[:24]
        t0, t_in, t_out, answer, error = time.perf_counter(), None, None, None, None
        try:
            if self.source == "off":
                raise ModelDown("the model is off")
            if self.source == "replay":
                if key not in self.saved:
                    raise ModelDown("no saved answer for this question")
                raw = self.saved[key]
            else:
                raw = self._ollama(messages, schema, attempt)
            answer, t_in, t_out = json.loads(raw["content"]), raw["tokens_in"], raw["tokens_out"]
            missing = [k for k in schema["required"] if not isinstance(answer, dict) or k not in answer]
            if missing:
                raise ValueError(f"missing in the answer: {missing}")
            if self.source == "live":
                self.saved[key] = raw
                self.path.parent.mkdir(exist_ok=True)
                self.path.write_text(json.dumps(self.saved, indent=1, ensure_ascii=False), encoding="utf-8")
        except (OSError, ValueError, KeyError, TypeError, ModelDown) as e:
            error = f"{type(e).__name__}: {e}"[:200]
        seconds = raw["seconds"] if self.source == "replay" and not error else time.perf_counter() - t0
        self.con.execute(
            "INSERT INTO model_call (recorded_at,incident_id,purpose,model,source,tokens_in,tokens_out,seconds,cost_eur,error) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            (self.clock(), incident_id, purpose, self.name, self.source, t_in, t_out, round(seconds, 3),
             round(seconds * EUR_PER_HOUR / 3600, 6), error))
        self.con.commit()
        if error:
            raise ModelDown(error)
        return answer

    def _ollama(self, messages, schema, attempt=0, timeout=None):
        body = json.dumps({"model": self.name, "messages": messages, "format": schema, "stream": False,
                           "options": {"temperature": 0, "seed": 15 + attempt, "num_ctx": 8192, "num_predict": 400}}).encode()
        t0 = time.perf_counter()
        req = urllib.request.Request(URL + "/api/chat", body, {"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout or TIMEOUT) as r:
            d = json.load(r)
        return {"content": d["message"]["content"], "tokens_in": d.get("prompt_eval_count"),
                "tokens_out": d.get("eval_count"), "seconds": round(time.perf_counter() - t0, 3)}


    def warm_up(self):
        """Load the model once before the clock starts: the first call can take minutes. Returns the seconds."""
        schema = {"type": "object", "required": ["ok"], "properties": {"ok": {"type": "boolean"}}}
        return self._ollama([{"role": "user", "content": "Answer ok."}], schema, timeout=600)["seconds"]


class Guard:
    """One guard per incident. Each check raises Stop with the reason."""

    def __init__(self, con, incident_id):
        self.con, self.incident_id = con, incident_id
        self.seen, self.refusals = {}, 0

    def before_model(self):
        rows = self.con.execute("SELECT cost_eur, error FROM model_call WHERE incident_id=? ORDER BY call_id",
                                (self.incident_id,)).fetchall()
        if len(rows) >= MAX_CALLS:
            raise Stop(f"{len(rows)} model calls, limit {MAX_CALLS}")
        if sum(r["cost_eur"] or 0 for r in rows) > MAX_COST:
            raise Stop(f"model cost above {MAX_COST} EUR")
        if len(rows) >= MAX_FAILURES and all(r["error"] for r in rows[-MAX_FAILURES:]):
            raise ModelDown(f"{MAX_FAILURES} failures in a row")

    def before_tool(self, tool, argument):
        """True if this call is new. Too many repeats means the agent is going round in circles."""
        n = self.seen[(tool, argument)] = self.seen.get((tool, argument), 0) + 1
        if n > MAX_REPEATS:
            raise Stop(f"loop: {tool}({argument}) asked {n} times")
        return n == 1

    def refused(self, reason):
        self.refusals += 1
        if self.refusals >= MAX_REFUSALS:
            raise Stop(f"{self.refusals} calls refused by the gateway, last one: {reason}")


def summary(con):
    """Totals of the model calls, for the report."""
    r = con.execute("SELECT count(*) AS calls, count(error) AS errors, sum(tokens_in) AS tokens_in, "
                    "sum(tokens_out) AS tokens_out, round(sum(seconds),1) AS seconds, "
                    "round(avg(seconds),2) AS seconds_per_call, round(sum(cost_eur),6) AS cost_eur FROM model_call").fetchone()
    return dict(r)
