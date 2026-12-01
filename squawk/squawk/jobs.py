# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Chad Peters · PXD2
"""Jobs on the hub side: find which agent job a spoken or typed request means, confirm when needed, run it.

Matching is two-step so it stays fast and predictable on small hardware:
1. Word match against each job's name and its "say" phrase (no model needed).
2. If that is unclear, a small model picks from the job list and must answer with one listed id or "none".
Jobs marked confirm need a spoken or typed "confirm" within 60 seconds.
"""
from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.request

from .lemonade import LemonadeError

CONFIRM_WINDOW = 60
WORD = re.compile(r"[a-z0-9]+")
STOP = {"the", "a", "an", "please", "can", "you", "run", "start", "do", "my", "on", "this", "that", "to", "of", "and",
        "squawk", "hey", "now", "for", "me", "is", "what", "whats"}


def words(s: str) -> set[str]:
    return {w for w in WORD.findall(s.lower()) if w not in STOP}



# "run the backup", "check disk space", "can you start the truth bench" -- not "how do I fix a tire"
COMMAND = re.compile(r"^\W*(?:(?:hey|ok|okay|please|can you|could you|would you|go|now)\W+)*"
                     r"(run|start|check|launch|kick off|execute|do the|do a)\b")

class Agent:
    def __init__(self, name: str, url: str, key: str = ""):
        self.name, self.url, self.key = name, url.rstrip("/"), key
        self.jobs: dict[str, dict] = {}
        self.alive = False

    def _call(self, path: str, body: dict | None = None, timeout: float = 5):
        req = urllib.request.Request(self.url + path, data=json.dumps(body).encode() if body is not None else None,
                                     headers={"X-Squawk-Key": self.key, "Content-Type": "application/json"},
                                     method="POST" if body is not None else "GET")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            try:
                return {**json.loads(e.read()), "http": e.code}
            except Exception:  # noqa: BLE001
                raise LemonadeError(f"agent {self.name}: HTTP {e.code}") from e
        except Exception as e:  # noqa: BLE001
            raise LemonadeError(f"agent {self.name}: {e}") from e

    def refresh(self):
        try:
            self.jobs = self._call("/jobs")["jobs"]
            self.alive = True
        except LemonadeError:
            self.alive = False

    def run(self, job: str, confirmed: bool) -> dict:
        timeout = 900  # the agent enforces each job's own limit
        return self._call("/run", {"job": job, "confirmed": confirmed}, timeout=timeout)


class Jobs:
    def __init__(self, agents: list[Agent]):
        self.agents = agents
        self.pending: dict[str, tuple[str, float]] = {}   # client -> (job id, expires)

    def refresh(self):
        for a in self.agents:
            a.refresh()

    def catalog(self) -> dict[str, dict]:
        """job id 'agent/job' -> {say, confirm, agent}"""
        out = {}
        for a in self.agents:
            if a.alive:
                for n, j in a.jobs.items():
                    out[f"{a.name}/{n}"] = {**j, "agent": a.name, "job": n}
        return out

    def match_words(self, text: str) -> str | None:
        t = words(text)
        if not t:
            return None
        best, best_score, tie = None, 0.0, False
        for jid, j in self.catalog().items():
            target = words(j["job"].replace("_", " ").replace("-", " ") + " " + j["say"])
            agent_named = j["agent"].lower() in text.lower()
            hit = len(t & target)
            if not hit:
                continue
            score = hit / len(target) + (0.5 if agent_named else 0)
            if score > best_score + 1e-9:
                best, best_score, tie = jid, score, False
            elif abs(score - best_score) < 1e-9:
                tie = True
        return best if best_score >= 0.5 and not tie else None

    def match_model(self, text: str, chat) -> str | None:
        """chat(messages) -> str. Asks a small model to pick a listed job id or none."""
        cat = self.catalog()
        if not cat:
            return None
        listing = "\n".join(f"{jid}: {j['say']}" for jid, j in cat.items())
        sys = ("Pick the one job the user is asking to run from this list, or none.\n" + listing +
               "\nReply with only the job id exactly as listed, or the word none.")
        try:
            ans = chat([{"role": "system", "content": sys}, {"role": "user", "content": text}]).strip().split()[0].strip(".`'\"")
        except (LemonadeError, IndexError):
            return None
        return ans if ans in cat else None

    # ---- the conversation step
    def handle(self, text: str, client: str, chat) -> dict | None:
        """Returns a reply dict if the text was about a job, else None (normal chat)."""
        low = text.lower().strip()
        now = time.time()
        pend = self.pending.get(client)
        if pend and pend[1] < now:
            self.pending.pop(client, None)
            pend = None
        if pend and re.search(r"\b(confirm|confirmed|affirmative)\b", low):
            self.pending.pop(client, None)
            return self.execute(pend[0], confirmed=True)
        if pend and re.search(r"\b(cancel|abort|no|negative|stop)\b", low):
            self.pending.pop(client, None)
            return {"answer": "Cancelled.", "job": pend[0], "ran": False}
        if not self.catalog():
            return None
        jid = self.match_words(text)
        if not jid and COMMAND.match(low):        # only command-shaped asks pay for the model check
            jid = self.match_model(text, chat)
        if not jid:
            return None
        j = self.catalog()[jid]
        if j["confirm"]:
            self.pending[client] = (jid, now + CONFIRM_WINDOW)
            return {"answer": f"{j['say']} on {j['agent']}. Say confirm to run it, or cancel.", "job": jid, "ran": False,
                    "needs_confirm": True}
        return self.execute(jid, confirmed=False)

    def execute(self, jid: str, confirmed: bool) -> dict:
        cat = self.catalog()
        if jid not in cat:
            return {"answer": "That job is not available right now.", "job": jid, "ran": False}
        j = cat[jid]
        agent = next(a for a in self.agents if a.name == j["agent"])
        try:
            r = agent.run(j["job"], confirmed)
        except LemonadeError as e:
            agent.alive = False
            return {"answer": f"{agent.name} did not answer.", "job": jid, "ran": False, "error": str(e)}
        if r.get("confirm"):
            return {"answer": "That job needs confirmation.", "job": jid, "ran": False, "needs_confirm": True}
        out = (r.get("output") or "").strip().splitlines()
        tail = out[-1][:160] if out else ""
        said = f"{j['say']} on {agent.name}: {'done' if r.get('ok') else 'failed'}." + (f" {tail}" if tail else "")
        return {"answer": said, "job": jid, "ran": True, "ok": bool(r.get("ok")), "output": r.get("output", ""),
                "seconds": r.get("seconds")}
