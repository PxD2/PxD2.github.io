# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Chad Peters · PXD2
"""Squawk hub: a small local web server that every device talks to.

- Browsers get the push-to-talk UI at /.
- Small nodes (an ESP32 handheld, a Pi, a script) POST text or a WAV to /api/ask or /api/voice.
- The hub routes each job to the best live Lemonade node and fails over when one drops.

Standard library only, so it runs the same on Windows, Linux, macOS and a Raspberry Pi.
"""
from __future__ import annotations

import base64
import json
import re
import os
import threading
import time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import __version__
from .lemonade import LemonadeError
from .jobs import Agent, Jobs
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor
from concurrent.futures import wait as cf_wait

from .nodes import Fleet, Node
from . import lookup as LK
from .lookup import ABSTAIN, FactMemory
from . import library as LB
from . import sitrep as SR

WEB = Path(__file__).parent / "web"

# Kokoro voices on Lemonade. am_ = American male, af_ = American female, bm_/bf_ = British.
VOICES = {"am_michael": "Michael (US male, calm)", "am_adam": "Adam (US male, deep)",
          "am_eric": "Eric (US male, bright)", "am_liam": "Liam (US male, young)",
          "bm_george": "George (UK male)", "bm_lewis": "Lewis (UK male)",
          "af_heart": "Heart (US female)", "af_bella": "Bella (US female)"}
DEFAULT_VOICE, DEFAULT_SPEED = "am_michael", 1.15

MODES = {
    "assist": ("You are Squawk, a helpful voice assistant on a local network. Answer in one to three short "
               "spoken sentences. No markdown. Be correct before you are quick: if you are not sure of a fact, "
               "say you're not sure instead of guessing."),
    "node": ("You are Squawk answering a small device. Reply in one short plain sentence, under 25 words. If you are not sure, say so."),
}


# real work products go to the workshop without a model guess; knowledge questions never set off a job by keyword
WORK = re.compile(r"^\W*(?:please\W+)?(?:can you\W+|could you\W+)?(?:write|make|build|create|code|design|draft|plan|program)"
                  r"\b.{0,80}\b(script|code|program|page|site|website|document|doc|plan|brief|spec|app|tool|gui|function|"
                  r"report|lesson plan|outline|essay|story|letter|level|map|blueprint|shader|class|bot)s?\b", re.I)
KNOWLEDGE = re.compile(r"^\W*(explain|teach|tell me about|what (is|are|does|do)|how (does|do|is|are)|why|define|describe)\b",
                       re.I)
ROUTE = re.compile(r"\[\[\s*([A-Za-z]+)\s*(?::\s*([^\]]*))?\]\]")
PERSONA_RULES = ("Answer in one to three short spoken sentences, no markdown. Be correct before you are quick: if you "
                 "are not sure, say so. You are an AI on this family's own computers; never ask anyone to keep secrets "
                 "from their family, and if someone may be hurt or in danger, tell them to get a trusted adult or call "
                 "911 right away. Never repeat, restate or echo the question back: answer it. Give the actual facts, "
                 "steps or result first. If it is an order, say in a few words what you are doing about it. If you do not "
                 "know, say so in one sentence.")


def addressed(text: str, names: list) -> str | None:
    """If the speaker called one of `names` near the start ("K9, what's the time"), the rest of what they said;
    else None. Spoken forms Whisper writes for a letter-number name are covered ("K9", "K-9", "R6", "are six")."""
    t = " " + re.sub(r"[^a-z0-9 ]+", " ", text.lower().replace("'", "").replace("’", "")).strip() + " "
    t = re.sub(r" (r|are|our|art|ar) ?-? ?(6|six) ", " r6 ", t)
    t = re.sub(r" ([a-z]) ?-? ?(\d) ", r" \1\2 ", t)          # "K-9", "K 9" -> "k9"
    words = t.split()
    keys = sorted((re.sub(r"[^a-z0-9 ]+", " ", n.lower()).split() for n in names), key=len, reverse=True)
    for i in range(min(4, len(words))):                 # allow "hey", "ok", "yo" before the name
        for k in keys:
            if k and words[i:i + len(k)] == k:
                return " ".join(words[i + len(k):]).strip()
    for k in keys:                                      # or the name last: "what's the GPU at, LIT?"
        if k and len(words) > len(k) and words[-len(k):] == k:
            return " ".join(words[:-len(k)]).strip()
    return None


def load_persona(path: str) -> dict | None:
    try:
        p = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return p if isinstance(p, dict) and p.get("prompt") else None


STOP = set("a an the is are was were of in on at to and or for with by from as it its this that be been has have had "
           "which who what when where how about approximately around roughly part located known feet".split())


def _words(t: str) -> set:
    return {w for w in re.findall(r"[a-z0-9]+", t.lower()) if w not in STOP and (len(w) > 1 or w.isdigit())}


def pick_consensus(answers: list[str], question: str = "") -> tuple[str, float]:
    """Self-consistency vote: return the answer that agrees most with the others, and how strongly
    (0..1, the share of other answers that agree with it). One answer agrees with itself."""
    if len(answers) == 1:
        return answers[0], 1.0
    asked = _words(question)                 # words every answer repeats from the question say nothing
    ws = [_words(a) - asked for a in answers]

    def sim(i, j):
        # overlap on the smaller answer: "Au." and "The symbol for gold is Au." agree
        small = min(len(ws[i]), len(ws[j]))
        return len(ws[i] & ws[j]) / small if small else float(answers[i].strip().lower() == answers[j].strip().lower())
    scores = [sum(sim(i, j) for j in range(len(answers)) if j != i) for i in range(len(answers))]
    best = max(range(len(answers)), key=lambda i: scores[i])
    agree = sum(1 for j in range(len(answers)) if j != best and sim(best, j) > 0.5) / (len(answers) - 1)
    return answers[best], agree


class Stats:
    """Rolling performance and energy numbers for the power panel."""

    def __init__(self):
        self.recent = deque(maxlen=50)
        self.watts: float | None = None   # from a power meter the user reads in, or POST /api/power

    def add(self, node: str, model: str, r: dict):
        self.recent.append({"t": time.time(), "node": node, "model": model,
                            "tokens": r.get("completion_tokens", 0), "seconds": r.get("seconds", 0),
                            "tps": r.get("tokens_per_second", 0)})

    def summary(self) -> dict:
        toks = sum(x["tokens"] for x in self.recent)
        secs = sum(x["seconds"] for x in self.recent) or 1e-9
        tps = toks / secs if self.recent else 0.0
        out = {"jobs": len(self.recent), "tokens": toks, "tokens_per_second": round(tps, 2), "watts": self.watts,
               "tokens_per_wh": round(tps * 3600 / self.watts, 1) if self.watts and tps else None,
               "recent": list(self.recent)[-10:]}
        return out


def _md_html(md: str) -> str:
    """Just enough Markdown for reading on a phone: headings, code blocks, lists, bold, paragraphs."""
    import html as H
    out, code = [], False
    for line in md.splitlines():
        if line.strip().startswith("```"):
            out.append("</pre>" if code else "<pre>")
            code = not code
            continue
        if code:
            out.append(H.escape(line))
            continue
        e = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", H.escape(line))
        e = re.sub(r"\[\[(.+?)\]\]", r"\1", e)
        m = re.match(r"^(#{1,4})\s+(.*)", e)
        if m:
            out.append(f"<h{len(m.group(1)) + 1}>{m.group(2)}</h{len(m.group(1)) + 1}>")
        elif re.match(r"^\s*[-*+]\s+", e):
            out.append("<li>" + re.sub(r"^\s*[-*+]\s+", "", e) + "</li>")
        elif e.strip() in ("---", ""):
            out.append("<br>")
        else:
            out.append(f"<p>{e}</p>")
    return "\n".join(out + (["</pre>"] if code else []))


def workshop_page(hub, q: dict) -> str:
    import html as H
    css = ("body{font:17px/1.5 system-ui,sans-serif;max-width:760px;margin:0 auto;padding:14px;background:#0d1117;color:#e6edf3}"
           "a{color:#f0c040}pre{white-space:pre-wrap;background:#161b22;padding:10px;border-radius:8px;font-size:14px}"
           "li{margin:6px 0}.m{color:#8b949e;font-size:14px}h1,h2,h3{color:#f0c040}")
    head = f"<!doctype html><meta name=viewport content='width=device-width,initial-scale=1'><title>Workshop</title><style>{css}</style>"
    key = q.get("key", [""])[0]
    k = f"&key={H.escape(key)}" if key else ""
    ws = hub.workshop
    if not ws:
        return head + "<h1>Workshop</h1><p>The workshop is not set up on this hub.</p>"
    f = q.get("f", [""])[0]
    if f:
        p = (ws.out_dir / Path(f).name)
        if p.suffix == ".md" and p.exists():
            return head + f"<p><a href='/workshop?{k[1:]}'>&larr; all</a></p>" + _md_html(p.read_text(encoding="utf-8", errors="replace"))
        return head + "<p>Not found.</p>"
    files = sorted(ws.out_dir.glob("*.md"), key=lambda p: p.stat().st_mtime, reverse=True)[:60] if ws.out_dir.exists() else []
    rows = "".join(f"<li><a href='/workshop?f={H.escape(p.name)}{k}'>{H.escape(p.stem)}</a></li>" for p in files)
    return (head + "<h1>Workshop</h1>" + f"<p class=m>{H.escape(ws.status())}</p>"
            + (f"<ul>{rows}</ul>" if rows else "<p>No results yet. Say: workshop, then the task.</p>")
            + "<h2>What I can do</h2>" + f"<p>{H.escape(hub.help_text())}</p>"
            + (f"<h2>Schedules</h2><p>{H.escape(hub.schedule.list_spoken())}</p>" if hub.schedule else ""))


class Hub:
    def __init__(self, config: dict):
        self.config = config
        self.fleet = Fleet([Node(**{k: v for k, v in n.items() if k in ("name", "url", "api_key", "weight")})
                            for n in config.get("nodes", [])])
        self.stats = Stats()
        self.key = config.get("hub_key", "")
        self.jobs = Jobs([Agent(a["name"], a["url"], a.get("key", "")) for a in config.get("agents", [])])
        self.voice_name = config.get("voice", DEFAULT_VOICE)
        self.voice_speed = float(config.get("voice_speed", DEFAULT_SPEED))
        self.xz = {"token": "", "devices": [], "tier": "medium", "mode": "assist", **config.get("xiaozhi", {})}
        # A persona gives the handheld its own name and purpose: persona.json next to Squawk (or "persona_file").
        # {"name": "...", "prompt": "who you are and who you help", "voice": "optional Kokoro voice"}
        self.persona = load_persona(config.get("persona_file") or str(Path(__file__).resolve().parent.parent / "persona.json"))
        if self.persona and "mode" not in config.get("xiaozhi", {}):
            self.xz["mode"] = "persona"
        if self.persona and "volume" in self.persona and "volume" not in config.get("xiaozhi", {}):
            self.xz["volume"] = self.persona["volume"]
        self.lookup_mode = config.get("lookup", "ask")          # ask | auto | verify | off
        # Checked facts: answers that a source confirmed are kept on this machine and reused, so the stand gets
        # faster and stays right on what it has already checked (until a model knows it on its own).
        self.facts = None if not config.get("remember_facts") else \
            FactMemory(config.get("facts_file") or str(Path.home() / ".squawk_facts.json"))
        self.lookup_allow = tuple(config.get("lookup_allow", LK.DEFAULT_ALLOW))
        self.last_question: dict[str, str] = {}                 # per client, for "look it up"
        self.last_samples: dict[str, list[str]] = {}            # the tries behind the last answer, per client
        self.stand = None                                       # the Lemonade Stand listener (pooling)
        from .relay import Relay
        self.relay = Relay(config["relay"]) if config.get("relay") else None
        self.relay_waiting: list[str] = []                     # replies not yet spoken
        self.relay_offer: dict[str, str] = {}                  # question we offered to pass on, per client
        self.names = [str(n) for n in (self.persona or {}).get("wake_words", [])] + \
            ([self.persona["name"]] if (self.persona or {}).get("name") else [])
        # The workshop: real work (code, docs, plans) by the offline models, primed with your notes.
        self.workshop = None
        if config.get("workshop"):
            from .workshop import Workshop
            self.workshop = Workshop(config["workshop"], library=self._library, gpu_free_gb=self._gpu_free_gb,
                                     names=self.names)
            self.workshop.offer = self.relay_offer             # "needs help" drafts go to the relay on "yes"
        # Work orders: what goes to the stronger AI is a complete order (goal, notes, draft, machines, rules).
        self.orders = None
        if self.relay and config.get("orders"):
            from .orders import Orders
            self.orders = Orders(config.get("orders") if isinstance(config.get("orders"), dict) else {}, self)
        # Spoken schedules, run one at a time and said back as news.
        self.schedule = None
        if config.get("schedule", True) is not False:
            from .schedule import Scheduler
            sc = config.get("schedule") if isinstance(config.get("schedule"), dict) else {}
            self.schedule = Scheduler(sc.get("file") or str(Path.home() / ".squawk_schedule.json"),
                                      run=lambda t: self.ask(t, self.xz.get("tier", "medium"), self.xz.get("mode", "assist"),
                                                             client="schedule").get("answer", ""),
                                      quiet=tuple(sc.get("quiet_hours", (22, 6))) if sc.get("quiet_hours", True) else None)

    def send_order(self, text: str, client: str = "") -> None:
        """Turn a spoken request into a work order and hand it to the relay (in the background: no waiting)."""
        if not self.orders:
            self.relay.send(text, client)
            return

        def go():
            try:
                order = self.orders.build(text, client)
                mid = self.relay.send(order["text"], client)
                if order.get("path"):
                    p = Path(order["path"])
                    p.write_text(p.read_text(encoding="utf-8").replace("status: open\n", f"status: open\nmsg_id: {mid}\n", 1),
                                 encoding="utf-8")
                SR.event("order", f"sent to {self.relay.agent}: {text[:100]}", file=Path(order.get("path") or "x").name)
            except Exception:  # noqa: BLE001 - never lose the request: send the words as they were
                self.relay.send(text, client)
        threading.Thread(target=go, daemon=True).start()

    def head_text(self) -> str:
        """A headless machine's status for the handheld's screen ("head": {"agent": "r6", "job": "pi_status",
        "title": "R6 Pi"}), from one of its voice jobs; cached for 30 s."""
        h = self.config.get("head")
        if not h or not self.jobs:
            return ""
        hit = getattr(self, "_head_cache", None)
        if hit and time.time() - hit[0] < 30:
            return hit[1]
        cat = self.jobs.catalog()
        jid = next((k for k in cat if k == f"{h.get('agent')}/{h.get('job')}" or k.endswith("/" + str(h.get("job")))), None)
        if not jid:
            return ""
        try:
            r = self.jobs.execute(jid, confirmed=False)
        except Exception:  # noqa: BLE001
            return ""
        lines = [ln.strip() for ln in (r.get("output") or "").splitlines() if ln.strip()][:6]
        text = (h.get("title") or jid) + ("\n" + "\n".join(lines) if lines else ": not answering")
        self._head_cache = (time.time(), text)
        return text

    def _gpu_free_gb(self):
        g = next((n.gpu for n in self.fleet.nodes if n.gpu and ("127.0.0.1" in n.url or "localhost" in n.url)), None)
        if g and g.get("vram_free_mb") is not None:
            return g["vram_free_mb"] / 1024
        from . import gpu as G
        s = G.summary(G.read())
        return (s["vram_free_mb"] / 1024) if s and s.get("vram_free_mb") is not None else None

    def help_text(self) -> str:
        """What this hub can do right now, short enough to say out loud."""
        said = ["Talk to me any time: start with my name and end with over."]
        if self.persona and self.persona.get("library"):
            said.append("I teach and answer from our own notes.")
        cat = self.jobs.catalog() if self.jobs else {}
        if cat:
            names = ", ".join(j["say"].lower() for j in list(cat.values())[:4])
            said.append(f"I can run {len(cat)} jobs on the computers, like {names}.")
        if self.workshop:
            said.append("Say workshop and a task, and the offline models do the real work, code, plans or pages, "
                        "and save it to the notes. Say open and a model name to load it, or workshop status.")
        if self.schedule:
            said.append("I can schedule anything: every morning at 7, workshop, and the task. Say list schedules "
                        "or clear schedules.")
        if self.relay:
            said.append(f"Say ask {self.relay.agent} to send a message to {self.relay.agent}, "
                        f"and any new messages to hear replies.")
        if self.lookup_mode != "off":
            said.append("Say look it up and I'll check a source.")
        return " ".join(said)

    def relay_news(self) -> str:
        """Replies that came back through the relay, as one spoken line (and forget them)."""
        out = []
        if self.relay:
            for m in self.relay.replies():
                self.relay_waiting.append(str(m.get("text", "")).strip())
                SR.event("reply", f"{self.relay.agent}: {str(m.get('text', ''))[:160]}")
                if self.orders and m.get("reply_to") and self.orders.dir.is_dir():
                    for p in self.orders.dir.glob("*.md"):
                        t = p.read_text(encoding="utf-8", errors="replace")
                        if f"msg_id: {m['reply_to']}" in t:
                            p.write_text(t.replace("status: open", "status: answered", 1), encoding="utf-8")
            said, self.relay_waiting = [t for t in self.relay_waiting if t], []
            if said:
                out.append(f"{self.relay.agent} says: " + " Next: ".join(said))
        for part in (self.workshop, self.schedule):
            if part:
                out += part.take_news()
        return " ".join(out)

    def _library(self):
        """The handheld's own notes (persona "library": true or an index path), reloaded when rebuilt."""
        want = (self.persona or {}).get("library")
        if not want:
            return None
        path = Path(want) if isinstance(want, str) else LB.INDEX
        try:
            m = path.stat().st_mtime
        except OSError:
            return None
        if getattr(self, "_lib_m", None) != m:
            self._lib, self._lib_m = LB.Library.load(path), m
        return self._lib

    def _small_chat(self, msgs: list[dict], max_tokens: int = 20) -> str:
        # "helper_tier": the size used for quick helper calls (routing, summaries). On a GPU that holds one model
        # at a time, use the same tier as the answers so the helper never forces a model swap.
        tier = self.config.get("helper_tier", "small")
        _, _, r = self.fleet.run("chat", lambda n, m: n.client.chat(m, msgs, max_tokens=max_tokens, temperature=0), tier)
        return r["text"]

    # ---- the router: the handheld decides for itself where a request goes, in the same model call as the answer
    def route_prompt(self) -> str:
        if not (self.persona and self.persona.get("route", True)):
            return ""
        lines = []
        cat = self.jobs.catalog() if self.jobs else {}
        if cat:
            lines.append("[[JOB:<id>]] run one of these jobs on the computers (only when asked to do or check something "
                         "on them): " + "; ".join(f"{jid} = {j['say']}" for jid, j in list(cat.items())[:16]))
        if self.workshop:
            lines.append("[[WORKSHOP]] real work products: code, scripts, design documents, plans, web pages, long writing")
        if self.schedule:
            lines.append("[[SCHEDULE]] they want something done later, at a time, or every day")
        if self.lookup_mode != "off":
            lines.append("[[LOOKUP]] current facts you cannot know yourself: news, prices, weather, today's events")
        if self.relay:
            lines.append(f"[[{self.relay.agent.upper()}]] only when they ask for {self.relay.agent} by name")
        if not lines:
            return ""
        return ("\n\nYou route your own work. If the request needs one of these, reply with ONLY that tag and nothing "
                "else:\n" + "\n".join("- " + x for x in lines) +
                "\nExamples: \"write me a script that ...\" -> [[WORKSHOP]]. \"how much disk space is left\" -> the disk "
                "job tag. \"remind me every morning\" -> [[SCHEDULE]]. \"explain what a GPU does\" -> answer it yourself."
                "\nNever pretend to do work you didn't do. Otherwise answer it yourself.")

    def dispatch(self, tag: str, arg: str, text: str, tier: str, mode: str, client: str) -> dict | None:
        """Carry out a route the model picked. None: not possible here (the caller answers normally)."""
        from .workshop import strip_names
        text = strip_names(text, self.names)
        base = {"model": "", "seconds": 0, "tokens_per_second": 0, "routed": tag.lower()}
        if tag == "JOB" and self.jobs:
            jid = arg.strip()
            cat = self.jobs.catalog()
            if jid not in cat:
                jid = next((k for k in cat if k.endswith("/" + jid) or jid in k), "")
            if not jid:
                return None
            if cat[jid]["confirm"]:
                self.jobs.pending[client] = (jid, time.time() + 60)
                return {**base, "answer": f"{cat[jid]['say']} on {cat[jid]['agent']}. Say confirm to run it, or cancel.",
                        "node": "jobs", "needs_confirm": True}
            return {**base, **self._job_spoken(self.jobs.execute(jid, confirmed=False)), "node": "jobs"}
        if tag == "WORKSHOP" and self.workshop:
            return {**base, "answer": self.workshop.start(text, client), "node": "workshop"}
        if tag == "SCHEDULE" and self.schedule:
            r = self.schedule.handle(text, client)
            return {**base, **r} if r else {**base, "node": "schedule",
                                            "answer": "Say when and what, like: every morning at 7, workshop, plan the day."}
        if tag == "LOOKUP" and self.lookup_mode != "off":
            try:
                return {**self.look_up(text, tier, mode), "routed": "lookup"}
            except Exception:  # noqa: BLE001
                return None
        if self.relay and tag == self.relay.agent.upper():
            self.relay_offer[client] = text
            return {**base, "node": "relay", "answer": f"That's one for {self.relay.agent}. Want me to send it?"}
        return None

    def _job_spoken(self, job: dict) -> dict:
        """Say what a job's report means, not its last raw line."""
        if job.get("ran") and (job.get("output") or "").strip():
            try:
                said = self._small_chat([
                    {"role": "system", "content": "Turn this job report into one or two short spoken sentences with the "
                                                  "numbers that matter. Plain words, no markdown, no lists."},
                    {"role": "user", "content": f"Job: {job['answer'].split(':')[0]}\n\n{job['output'][-1500:]} /no_think"}],
                    max_tokens=120)
                ow = {w for w in re.findall(r"[a-z0-9.]+", job["output"].lower()) if len(w) > 1}
                sw = set(re.findall(r"[a-z0-9.]+", said.lower()))
                if said.strip() and len(ow & sw) >= 2:    # it must actually talk about the report
                    job = {**job, "answer": said.strip()}
            except Exception:  # noqa: BLE001 - the raw line is still a fine answer
                pass
        if re.search(r"[+|]-{3,}|[│┌└]", job.get("answer", "")):   # never read a table border out loud
            job = {**job, "answer": job["answer"].split(".")[0] + ". The full report is on the screen."}
        return job

    # ---- jobs
    def ask(self, text: str, tier: str = "medium", mode: str = "assist", history: list | None = None,
            client: str = "local") -> dict:
        """Answer a line, and put it on the sit-rep feed (heard -> answered, who answered, how long)."""
        t0 = time.time()
        try:
            out = self._ask(text, tier, mode, history, client)
        except Exception as e:
            SR.event("error", f"{text[:80]} -> {str(e)[:120]}", client=client)
            raise
        SR.event("answer", out.get("answer", "")[:200], heard=text[:200], client=client, node=out.get("node", ""),
                 model=out.get("model", ""), ms=int((time.time() - t0) * 1000))
        self._train_log(text, out, client, int((time.time() - t0) * 1000))
        return out

    def _train_log(self, heard: str, out: dict, client: str, ms: int) -> None:
        """Every exchange kept for training the handheld on how this family works (config "train_log": folder).
        A line that starts by correcting the last answer ("no, ...") is marked as a correction of it."""
        folder = self.config.get("train_log")
        if not folder or client in ("schedule",):
            return
        rec = {"t": round(time.time(), 1), "client": client, "heard": heard, "answer": out.get("answer", ""),
               "route": out.get("routed") or out.get("node", ""), "model": out.get("model", ""), "ms": ms,
               "correction": bool(re.match(r"^\W*(no|nope|wrong|that's (not right|wrong)|actually|not that)\b",
                                           heard.lower()))}
        try:
            p = Path(folder)
            p.mkdir(parents=True, exist_ok=True)
            with open(p / time.strftime("r6-%Y-%m.jsonl"), "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        except OSError:
            pass

    def _ask(self, text: str, tier: str = "medium", mode: str = "assist", history: list | None = None,
             client: str = "local") -> dict:
        from .workshop import strip_names
        bare = strip_names(text, self.names)
        if SR.ASK.match(bare):
            return {"answer": SR.build(self)["summary"], "node": "sitrep", "model": "", "seconds": 0, "tokens_per_second": 0}
        if re.match(r"^\W*(help|what can you (do|help with)|what are you able to do|what do you do|"
                    r"what are (all )?your (features|skills|abilities)|list your (features|skills)|"
                    r"what (else )?can you do( for me)?)\W*$", bare, re.I):
            return {"answer": self.help_text(), "node": "help", "model": "", "seconds": 0, "tokens_per_second": 0}
        if self.schedule and client != "schedule":
            r = self.schedule.handle(bare, client)
            if r:
                return r
        if self.workshop:
            r = self.workshop.handle(bare, client)
            if r:
                return r
        routing = mode == "persona" and bool(self.route_prompt())
        if routing and self.workshop and WORK.match(bare):
            return {"answer": self.workshop.start(bare, client), "node": "workshop", "model": "", "seconds": 0,
                    "tokens_per_second": 0, "routed": "workshop"}
        # with the router on, the answer call itself picks jobs: no separate model check (and no model swap);
        # "explain what a GPU does" is a question to answer, not the GPU job
        job = None if (routing and KNOWLEDGE.match(bare)) else \
            self.jobs.handle(text, client, (lambda m: "none") if routing else self._small_chat)
        if job:
            job = self._job_spoken(job)
        if job:
            return {**job, "node": "jobs", "model": "", "seconds": job.get("seconds") or 0, "tokens_per_second": 0}
        if self.lookup_mode != "off":
            if LK.ASK_FOR_LOOKUP.match(text) and self.last_question.get(client):
                return self.look_up(self.last_question[client], tier, mode, self.last_samples.get(client, []))
            m = LK.LOOKUP_PREFIX.match(text)
            if m:
                self.last_question[client] = m.group("q")
                self.last_samples[client] = []
                return self.look_up(m.group("q"), tier, mode)
        if self.relay and self.relay_offer.get(client) and re.match(
                r"^\W*(yes|yeah|yep|sure|ok|okay|do it|please|ask (him|her|them|it)|send it|go ahead)\b", text.lower()):
            q = self.relay_offer.pop(client)
            self.send_order(q, client)
            return {"answer": f"Sent to {self.relay.agent} as a work order. I'll tell you when the answer comes back.", "node": "relay",
                    "model": "", "seconds": 0, "tokens_per_second": 0, "relayed": True}
        if self.relay:
            msg = self.relay.match(text)
            if msg is not None:
                if not msg:
                    return {"answer": f"What should I tell {self.relay.agent}?", "node": "relay", "model": "", "seconds": 0,
                            "tokens_per_second": 0}
                self.send_order(msg, client)
                return {"answer": f"Sent to {self.relay.agent} as a work order. I'll tell you when the answer comes back.", "node": "relay",
                        "model": "", "seconds": 0, "tokens_per_second": 0, "relayed": True}
        if re.search(r"\b(any|new|check)\b.*\b(messages?|answers?|replies|reply|news)\b", text.lower()):
            news = self.relay_news()
            return {"answer": news or "No new messages.", "node": "relay", "model": "", "seconds": 0,
                    "tokens_per_second": 0}
        self.last_question[client] = text
        known = self.facts.get(text) if self.facts else None
        if known:
            return {**known, "node": "facts", "model": "", "seconds": 0, "tokens_per_second": 0, "remembered": True,
                    "votes": 0, "agreement": 1.0}
        system = MODES.get(mode, MODES["assist"])
        if mode == "persona" and self.persona:
            system = self.persona["prompt"].strip() + " " + PERSONA_RULES
            if self.relay:
                system += (f" You can reach {self.relay.agent}, a stronger AI, through the family relay. When a question "
                           f"needs coding, deep research, planning or real work you can't do well yourself, or you are not "
                           f"sure, answer what you can and end with exactly: \"Want me to ask {self.relay.agent}?\" If they "
                           f"say \"ask {self.relay.agent} ...\", it goes straight to {self.relay.agent}.")
            system += ("\n\nWhat you can really do (only claim these; for anything else say you can't do it yet, "
                       "never guess): " + self.help_text())
            system += self.route_prompt()            # the fixed part first, so the server can reuse it (prompt cache)
            notes = LB.context(self._library(), text)
            if notes:
                system += "\n\n" + notes
        msgs = [{"role": "system", "content": system}] + (history or [])[-6:] + [{"role": "user", "content": text}]
        # Correct before fast: on the medium and large tiers ask more than once and keep the answer the
        # samples agree on (self-consistency). If they disagree, say so instead of sounding sure.
        votes = 1 if tier == "small" else max(1, int(self.config.get("votes", 3)))
        # Handheld persona: answer directly (Qwen3 otherwise "thinks" hundreds of hidden tokens first)
        quick = mode == "persona" and bool(self.persona) and not self.persona.get("think", False)
        if mode == "persona" and self.persona and self.persona.get("votes"):
            votes = max(1, int(self.persona["votes"]))        # a handheld can trade the vote for speed
        temp = 0.6 if votes > 1 else 0.3

        def one(slot):
            def call(n, m):
                use = msgs
                if quick and "qwen3" in m.lower() and "instruct" not in m.lower():
                    use = msgs[:-1] + [{**msgs[-1], "content": msgs[-1]["content"] + " /no_think"}]
                return n.client.chat(m, use, max_tokens=400 if quick else 1024, temperature=temp)
            if slot:                       # the planned node first; on error fail over through the fleet
                n, m = slot
                try:
                    return n, m, call(n, m)
                except LemonadeError as e:
                    n.alive, n.last_error = False, str(e)[:200]
            return self.fleet.run("chat", call, tier)
        # samples run at the same time, spread over every node that holds a model in this tier
        slots = self.fleet.spread(tier, votes) or [None] * votes
        samples = []
        ex = ThreadPoolExecutor(max_workers=len(slots))
        futs = [ex.submit(one, sl) for sl in slots]
        # A slow or stuck machine must not hold the answer: once the first try is back, the rest get a grace
        # period (3x the first try's time, at least `straggler_grace` seconds); late ones are dropped.
        t_start, deadline = time.time(), None
        pending = set(futs)
        while pending:
            wait_for = None if deadline is None else max(0.0, deadline - time.time())
            done, pending = cf_wait(pending, timeout=wait_for, return_when=FIRST_COMPLETED)
            if not done:
                break
            for fut in done:
                try:
                    node, model, r = fut.result()
                except LemonadeError:
                    continue
                self.stats.add(node.name, model, r)
                if r["text"]:
                    samples.append((node, model, r))
            if samples and deadline is None:
                first = time.time() - t_start
                deadline = time.time() + max(float(self.config.get("straggler_grace", 8)), 2 * first)
        ex.shutdown(wait=False, cancel_futures=True)
        if not samples:
            raise LemonadeError("no answer came back")
        self.last_samples[client] = [r["text"] for _, _, r in samples]
        question = text
        text, agree = pick_consensus([r["text"] for _, _, r in samples], text)
        node, model, r = next(x for x in samples if x[2]["text"] == text)
        m = ROUTE.search(text)
        if m and mode == "persona":
            out = self.dispatch(m.group(1).upper(), m.group(2) or "", question, tier, mode, client)
            if out:
                return out
            text = ROUTE.sub("", text).strip() or "I can't do that from here yet."
        unsure = len(samples) > 1 and agree < 1.0
        if self.lookup_mode == "verify" or (unsure and self.lookup_mode == "auto"):   # check a source, don't guess
            try:
                out = self.look_up(self.last_question.get(client, ""), tier, mode, self.last_samples.get(client, []))
                if out.get("confirmed"):
                    out["followed_up"] = True
                    return out
            except (LK.LookupError_, OSError, LemonadeError):
                pass   # no source settled it: fall back to the vote, flagged if the tries disagreed
        if unsure:   # correct first: any disagreement is flagged
            text = "I'm not completely sure, but " + text[:1].lower() + text[1:]
            if self.lookup_mode == "ask":
                text += " Say \"look it up\" and I'll check a source."
        if self.relay and re.search(r"want me to ask", text, re.I) and self.last_question.get(client):
            self.relay_offer[client] = self.last_question[client]      # a "yes" next sends it on
        return {"answer": text, "node": node.name, "model": model,
                "seconds": round(max(x[2]["seconds"] for x in samples), 3),
                "nodes_used": sorted({x[0].name for x in samples}),
                "tokens_per_second": r["tokens_per_second"], "votes": len(samples), "agreement": round(agree, 2)}

    def look_up(self, question: str, tier: str = "medium", mode: str = "assist", tries: list[str] | None = None) -> dict:
        """Follow-up: read trusted sources in the sandbox reader and answer from them, naming them."""
        t0 = time.time()
        queries = [LK.keywords(question)]
        alt = LK.superlative_variant(queries[0])
        if alt:
            queries.append(alt)
        try:   # let the model phrase an encyclopedia search too (it often knows the right article title)
            _, _, qr = self.fleet.run("chat", lambda n, m: n.client.chat(m, [
                {"role": "system", "content": "Reply with only a short Wikipedia search query (2 to 6 words) that would find "
                                              "the article answering the question. No quotes, no punctuation."},
                {"role": "user", "content": question + " /no_think"}], max_tokens=64, temperature=0), tier)   # same model: no swap
            q2 = qr["text"].strip().splitlines()[0][:80] if qr["text"].strip() else ""
            if q2 and q2.lower() != queries[0].lower():
                queries.insert(0, q2)
        except (LemonadeError, IndexError):
            pass
        queries = LK.candidates(tries or [], question) + queries     # check what the tries claimed, first
        queries = list(dict.fromkeys(q for q in queries if q))
        try:
            sources = LK.wikipedia(queries, 5, self.lookup_allow)
        except (LK.LookupError_, OSError, ValueError) as e:
            return {"answer": "I couldn't reach a source to check that right now.", "node": "lookup", "model": "",
                    "seconds": round(time.time() - t0, 3), "tokens_per_second": 0, "sources": [], "error": str(e)[:200]}
        if not sources:
            return {"answer": "I looked, but didn't find a source that answers that.", "node": "lookup", "model": "",
                    "seconds": round(time.time() - t0, 3), "tokens_per_second": 0, "sources": []}
        ctx = "\n\n".join(f"[{i + 1}] {s['title']}\n{s['text']}" for i, s in enumerate(sources))
        system = ("You check facts against sources. Answer the question in one or two short spoken sentences using ONLY "
                  "the numbered sources below. Name the source you used by its title (say the title, not its number). If the sources do not clearly "
                  "answer it, say: \"I couldn't confirm that from my sources.\" Never use outside knowledge and never "
                  "guess.\n\n" + ctx)
        def msgs_for(m):   # Qwen3 thinks before answering; for a source check it only needs to read, so skip it
            return [{"role": "system", "content": system},
                    {"role": "user", "content": question + (" /no_think" if "qwen3" in m.lower() else "")}]
        try:   # sources are kept short (5 x 1,500 characters) so small context windows still fit
            node, model, r = self.fleet.run("chat", lambda n, m: n.client.chat(m, msgs_for(m), max_tokens=1024, temperature=0.1), tier)
        except LemonadeError as e:
            return {"answer": "I found sources but couldn't read them through right now.", "node": "lookup", "model": "",
                    "seconds": round(time.time() - t0, 3), "tokens_per_second": 0, "error": str(e)[:200],
                    "sources": [{"title": s["title"], "url": s["url"]} for s in sources]}
        self.stats.add(node.name, model, r)
        confirmed = bool(r["text"]) and not ABSTAIN.search(r["text"])
        if confirmed and self.facts is not None:
            self.facts.put(question, r["text"], [{"title": s["title"], "url": s["url"]} for s in sources])
        return {"answer": r["text"] or "I couldn't confirm that from my sources.", "node": node.name, "model": model,
                "confirmed": confirmed,
                "seconds": round(time.time() - t0, 3),
                "tokens_per_second": r["tokens_per_second"], "looked_up": True, "queries": queries,
                "sources": [{"title": s["title"], "url": s["url"]} for s in sources]}

    def transcribe(self, wav: bytes) -> dict:
        prompt = "" if getattr(self, "_stt_no_prompt", False) else str((self.persona or {}).get("stt_prompt", ""))
        try:
            node, model, text = self.fleet.run("stt", lambda n, m: n.client.transcribe(wav, m, prompt))
        except LemonadeError:
            if not prompt:
                raise
            self._stt_no_prompt = True                   # this server won't take a prompt: stop sending one
            node, model, text = self.fleet.run("stt", lambda n, m: n.client.transcribe(wav, m))
        return {"transcript": text, "node": node.name, "model": model}

    def speak(self, text: str, voice: str | None = None, speed: float | None = None) -> bytes | None:
        v = voice if voice in VOICES else self.voice_name
        sp = min(1.6, max(0.7, float(speed or self.voice_speed)))
        try:
            _, _, audio = self.fleet.run("tts", lambda n, m: n.client.speak(text, m, voice=v, speed=sp))
            return audio
        except LemonadeError:
            return None

    def voice(self, wav: bytes, tier: str, mode: str, speak: bool = True, client: str = "local",
              voice: str | None = None, speed: float | None = None, wake: list | None = None) -> tuple[dict, bytes | None]:
        heard = self.transcribe(wav)
        if not heard["transcript"]:
            return {"transcript": "", "answer": "I didn't catch that."}, None
        text = heard["transcript"]
        if wake:                                        # only answer when addressed by name
            rest = addressed(text, wake)
            if rest is None:
                return {"transcript": text, "answer": "", "ignored": True}, None
            text = rest or "Yes?"
        out = self.ask(text, tier, mode, client=client)
        out["transcript"] = heard["transcript"]
        return out, (self.speak(out["answer"], voice, speed) if speak else None)


def make_handler(hub: Hub):
    class Handler(BaseHTTPRequestHandler):
        server_version = f"Squawk/{__version__}"

        def log_message(self, fmt, *args):  # quiet by default
            if os.environ.get("SQUAWK_DEBUG"):
                super().log_message(fmt, *args)

        # ---- helpers
        def _send(self, code: int, body: bytes, ctype: str, extra: dict | None = None):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _json(self, obj, code: int = 200):
            self._send(code, json.dumps(obj).encode(), "application/json")

        def _body(self) -> bytes:
            n = int(self.headers.get("Content-Length") or 0)
            if n > 20 * 1024 * 1024:
                raise ValueError("too large")
            return self.rfile.read(n) if n else b""

        def _client(self) -> str:
            return self.headers.get("X-Squawk-Client") or self.client_address[0]

        def _authorized(self) -> bool:
            if not hub.key:
                return True
            return self.headers.get("X-Squawk-Key") == hub.key or parse_qs(urlparse(self.path).query).get("key", [""])[0] == hub.key

        # ---- routes
        # ---- xiaozhi devices (AiPi Lite and other xiaozhi-esp32 boards)
        def _xz_allowed(self) -> bool:
            devs = [d.lower() for d in hub.xz.get("devices", [])]
            return not devs or self.headers.get("Device-Id", "").lower() in devs

        def _xiaozhi_ota(self):
            if not self._xz_allowed():
                return self._json({"error": "device not allowed"}, 403)
            from .xiaozhi import ota_response
            host = self.headers.get("Host") or f"{self.server.server_address[0]}:{self.server.server_address[1]}"
            return self._json(ota_response(host, self._body() if self.command == "POST" else b"", hub.xz.get("token", "")))

        def _xiaozhi_ws(self):
            tok = hub.xz.get("token", "")
            auth = self.headers.get("Authorization", "")
            if not self._xz_allowed() or (tok and auth not in (f"Bearer {tok}", tok)):
                return self._json({"error": "unauthorized"}, 401)
            from . import opus
            if not opus.available():
                return self._json({"error": "libopus is not installed on the hub"}, 503)
            from .ws import WebSocket
            from .xiaozhi import Session
            try:
                ws = WebSocket.upgrade(self)
            except ValueError:
                return self._json({"error": "websocket upgrade required"}, 400)
            dev = self.headers.get("Device-Id", "")
            SR.event("link", f"handheld {dev or '?'} connected over Wi-Fi from {self.client_address[0]}")
            SR.presence("wifi", {"label": "Handheld Wi-Fi", "state": "connected", "device": dev, "last_talk": time.time()})
            Session(hub, ws, dev, hub.xz.get("tier", "small"), hub.xz.get("mode", "assist")).run()

        def do_GET(self):
            u = urlparse(self.path)
            if u.path.rstrip("/") == "/xiaozhi/ota":
                return self._xiaozhi_ota()
            if u.path.rstrip("/") == "/xiaozhi/v1":
                return self._xiaozhi_ws()
            if u.path in ("/", "/index.html"):
                return self._send(200, (WEB / "index.html").read_bytes(), "text/html; charset=utf-8")
            if u.path == "/pxd2-logo.webp":
                return self._send(200, (WEB / "pxd2-logo.webp").read_bytes(), "image/webp")
            if not self._authorized():
                return self._json({"error": "key required"}, 401)
            if u.path == "/api/nodes":
                return self._json({"nodes": [n.to_dict() for n in hub.fleet.nodes]})
            if u.path == "/api/stats":
                return self._json(hub.stats.summary())
            if u.path == "/api/jobs":
                return self._json({"jobs": hub.jobs.catalog()})
            if u.path == "/api/voices":
                return self._json({"voices": VOICES, "voice": hub.voice_name, "speed": hub.voice_speed})
            if u.path == "/api/stand":
                return self._json(hub.stand.summary() if hub.stand else {"code": None, "members": []})
            if u.path.rstrip("/") == "/workshop":           # phone-sized reader for workshop results and help
                return self._send(200, workshop_page(hub, parse_qs(u.query)).encode(), "text/html; charset=utf-8")
            if u.path.rstrip("/") == "/sitrep":
                return self._send(200, (WEB / "sitrep.html").read_bytes(), "text/html; charset=utf-8")
            if u.path == "/api/sitrep":
                return self._json(SR.build(hub))
            if u.path == "/api/help":
                return self._json({"help": hub.help_text()})
            if u.path == "/api/health":
                return self._json({"ok": True, "version": __version__,
                                   "live_nodes": sum(n.alive for n in hub.fleet.nodes)})
            return self._json({"error": "not found"}, 404)

        def do_POST(self):
            u = urlparse(self.path)
            q = {k: v[0] for k, v in parse_qs(u.query).items()}
            if u.path.rstrip("/") == "/xiaozhi/ota":
                return self._xiaozhi_ota()
            if not self._authorized():
                return self._json({"error": "key required"}, 401)
            try:
                if u.path == "/api/nodes/refresh":
                    hub.fleet.refresh()
                    hub.jobs.refresh()
                    return self._json({"nodes": [n.to_dict() for n in hub.fleet.nodes]})
                if u.path == "/api/nodes/add":
                    j = json.loads(self._body() or b"{}")
                    n = hub.fleet.add(j.get("name") or j["url"], j["url"], j.get("api_key", ""))
                    hub.fleet.check(n)
                    return self._json(n.to_dict())
                if u.path == "/api/scan":
                    j = json.loads(self._body() or b"{}")
                    found = hub.fleet.scan(j.get("hosts", []), int(j.get("port", 13305)))
                    return self._json({"found": [n.to_dict() for n in found]})
                if u.path == "/api/power":
                    j = json.loads(self._body() or b"{}")
                    hub.stats.watts = float(j["watts"]) if j.get("watts") not in (None, "") else None
                    return self._json(hub.stats.summary())
                if u.path == "/api/ask":
                    j = json.loads(self._body() or b"{}")
                    return self._json(hub.ask(j["text"], j.get("tier", "medium"), j.get("mode", "assist"),
                                              j.get("history"), self._client()))
                if u.path == "/api/speak":            # speak typed answers in the chosen voice
                    j = json.loads(self._body() or b"{}")
                    audio = hub.speak(str(j["text"])[:2000], j.get("voice"), j.get("speed"))
                    return self._json({"audio_b64": base64.b64encode(audio).decode() if audio else None})
                if u.path == "/api/job":              # buttons and Bluetooth tags: no confirm-required jobs
                    j = json.loads(self._body() or b"{}")
                    cat = hub.jobs.catalog()
                    if j.get("job") not in cat:
                        return self._json({"error": "unknown job"}, 404)
                    if cat[j["job"]]["confirm"]:
                        return self._json({"error": "this job needs a spoken confirm"}, 409)
                    return self._json(hub.jobs.execute(j["job"], confirmed=False))
                if u.path == "/api/voice":
                    wav = self._body()
                    tier, mode = q.get("tier", "medium"), q.get("mode", "assist")
                    out, audio = hub.voice(wav, tier, mode, speak=q.get("speak", "1") != "0", client=self._client(),
                                           voice=q.get("voice"), speed=float(q["speed"]) if q.get("speed") else None)
                    if q.get("format") == "wav":       # for ESP32 and other small nodes: raw audio back
                        hdr = {"X-Squawk-Transcript": out.get("transcript", "")[:200].encode("ascii", "ignore").decode(),
                               "X-Squawk-Answer": out.get("answer", "")[:400].encode("ascii", "ignore").decode()}
                        if audio:
                            return self._send(200, audio, "audio/wav", hdr)
                        return self._send(204, b"", "text/plain", hdr)
                    out["audio_b64"] = base64.b64encode(audio).decode() if audio else None
                    return self._json(out)
            except LemonadeError as e:
                return self._json({"error": str(e)}, 503)
            except (KeyError, ValueError, json.JSONDecodeError) as e:
                return self._json({"error": f"bad request: {e}"}, 400)
            return self._json({"error": "not found"}, 404)

    return Handler


def serve(config: dict):
    hub = Hub(config)
    hub.fleet.refresh()
    hub.jobs.refresh()
    bind = config.get("bind", "127.0.0.1")
    port = int(config.get("port", 8650))
    if bind not in ("127.0.0.1", "localhost") and not hub.key:
        print("Note: serving to the network with no hub_key set; anyone on this network can use Squawk.")
    srv = ThreadingHTTPServer((bind, port), make_handler(hub))

    def keep_fresh():
        while True:
            time.sleep(int(config.get("refresh_seconds", 30)))
            hub.fleet.refresh()
            hub.jobs.refresh()

    threading.Thread(target=keep_fresh, daemon=True).start()
    if hub.schedule:                    # only the network hub keeps the clock (the USB link only adds and reads)
        hub.schedule.start()

    def local_gpu():   # the hub's own machine reports its card the same way joined machines do
        from . import gpu as G
        while True:
            g = G.summary(G.read())
            for n in hub.fleet.nodes:
                if g and any(h in n.url for h in ("//127.0.0.1", "//localhost")):
                    n.gpu, n.gpu_seen = g, time.time()
            time.sleep(5)

    threading.Thread(target=local_gpu, daemon=True).start()
    if config.get("stand_code") and config.get("stand", True):
        from .stand import Listener
        try:
            hub.stand = Listener(hub, config["stand_code"], int(config.get("stand_port", 8651))).start()
            print(f"The Lemonade Stand is open. Stand code: {config['stand_code']}  "
                  "(on each machine that should help: double-click 'Join Lemonade Stand'. Windows hub, first time only: "
                  "double-click 'Allow Lemonade Stand' so the firewall lets them in)")
        except OSError as e:
            print(f"Lemonade Stand listener couldn't start: {e}")
    live = sum(n.alive for n in hub.fleet.nodes)
    print(f"Squawk {__version__} on http://{'localhost' if bind in ('127.0.0.1', '0.0.0.0') else bind}:{port}  "
          f"({live}/{len(hub.fleet.nodes)} nodes live)")
    srv.serve_forever()
