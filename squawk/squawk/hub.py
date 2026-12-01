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


PERSONA_RULES = ("Answer in one to three short spoken sentences, no markdown. Be correct before you are quick: if you "
                 "are not sure, say so. You are an AI on this family's own computers; never ask anyone to keep secrets "
                 "from their family, and if someone may be hurt or in danger, tell them to get a trusted adult or call "
                 "911 right away.")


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

    def relay_news(self) -> str:
        """Replies that came back through the relay, as one spoken line (and forget them)."""
        if not self.relay:
            return ""
        for m in self.relay.replies():
            self.relay_waiting.append(str(m.get("text", "")).strip())
        said, self.relay_waiting = [t for t in self.relay_waiting if t], []
        if not said:
            return ""
        return f"{self.relay.agent} says: " + " Next: ".join(said)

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
        _, _, r = self.fleet.run("chat", lambda n, m: n.client.chat(m, msgs, max_tokens=max_tokens, temperature=0), "small")
        return r["text"]

    # ---- jobs
    def ask(self, text: str, tier: str = "medium", mode: str = "assist", history: list | None = None,
            client: str = "local") -> dict:
        job = self.jobs.handle(text, client, self._small_chat)
        if job and job.get("ran") and (job.get("output") or "").strip():
            try:                                       # say what the report means, not its last raw line
                said = self._small_chat([
                    {"role": "system", "content": "Turn this job report into one or two short spoken sentences with the "
                                                  "numbers that matter. Plain words, no markdown, no lists."},
                    {"role": "user", "content": f"Job: {job['answer'].split(':')[0]}\n\n{job['output'][-1500:]} /no_think"}], max_tokens=120)
                ow = {w for w in re.findall(r"[a-z0-9.]+", job["output"].lower()) if len(w) > 1}
                sw = set(re.findall(r"[a-z0-9.]+", said.lower()))
                if said.strip() and len(ow & sw) >= 2:    # it must actually talk about the report
                    job = {**job, "answer": said.strip()}
            except Exception:  # noqa: BLE001 - the raw line is still a fine answer
                pass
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
            self.relay.send(q, client)
            return {"answer": f"Sent to {self.relay.agent}. I'll tell you when the answer comes back.", "node": "relay",
                    "model": "", "seconds": 0, "tokens_per_second": 0, "relayed": True}
        if self.relay:
            msg = self.relay.match(text)
            if msg is not None:
                if not msg:
                    return {"answer": f"What should I tell {self.relay.agent}?", "node": "relay", "model": "", "seconds": 0,
                            "tokens_per_second": 0}
                self.relay.send(msg, client)
                return {"answer": f"Sent to {self.relay.agent}. I'll tell you when the answer comes back.", "node": "relay",
                        "model": "", "seconds": 0, "tokens_per_second": 0, "relayed": True}
            if re.search(r"\b(any|new|check)\b.*\b(messages?|answers?|replies|reply)\b", text.lower()):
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
            notes = LB.context(self._library(), text)
            if notes:
                system += "\n\n" + notes
        msgs = [{"role": "system", "content": system}] + (history or [])[-6:] + [{"role": "user", "content": text}]
        # Correct before fast: on the medium and large tiers ask more than once and keep the answer the
        # samples agree on (self-consistency). If they disagree, say so instead of sounding sure.
        votes = 1 if tier == "small" else max(1, int(self.config.get("votes", 3)))
        temp = 0.6 if votes > 1 else 0.3

        def one(slot):
            def call(n, m):
                return n.client.chat(m, msgs, max_tokens=1024, temperature=temp)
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
        text, agree = pick_consensus([r["text"] for _, _, r in samples], text)
        node, model, r = next(x for x in samples if x[2]["text"] == text)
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
            Session(hub, ws, self.headers.get("Device-Id", ""), hub.xz.get("tier", "small"), hub.xz.get("mode", "assist")).run()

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
