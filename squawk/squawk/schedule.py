# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Chad Peters · PXD2
"""Spoken schedules: "every morning at 7, workshop: plan today's lessons", "in 20 minutes check disk space".

A schedule is a line said back to the hub at its time, exactly as if it had been spoken then, so it can run a
job, a workshop task, a look-up or a question. Every new schedule is read back and kept only after "confirm".
Due items run one at a time, in order, never side by side, and none start in the quiet hours (22:00-06:00
by default): they wait for the morning. Answers are kept as news for the handheld to read out.
"""
from __future__ import annotations

import json
import re
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

from . import sitrep as SR

NUM = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
       "eleven": 11, "twelve": 12, "fifteen": 15, "twenty": 20, "thirty": 30, "forty five": 45, "an": 1, "a": 1,
       "half an": 0.5}
TIME = r"(?P<h>\d{1,2})(?::(?P<m>\d{2}))?\s*(?P<ap>a\.?m\.?|p\.?m\.?)?"
IN = re.compile(r"^\W*(?:schedule\W+)?in\s+(?P<n>\d+|" + "|".join(sorted(NUM, key=len, reverse=True)) +
                r")\s+(?P<u>minutes?|mins?|hours?)\W*(?:to\s+)?(?P<task>.+)$", re.I)
EVERY = re.compile(r"^\W*(?:schedule\W+)?(?:every\s*day|daily|each day|every (?P<part>morning|evening|night|afternoon))"
                   r"(?:\s+at\s+" + TIME + r")?\W*(?:to\s+)?(?P<task>.+)$", re.I)
AT = re.compile(r"^\W*(?:schedule\W+)?(?P<tm>tomorrow\s+)?(?:at\s+)" + TIME + r"\W*(?:tomorrow\W*)?(?:to\s+)?(?P<task>.+)$",
                re.I)
LIST = re.compile(r"\b(what|list|read|show)\b.*\bschedules?\b|\bschedules?\b.*\b(list|today)\b", re.I)
CLEAR = re.compile(r"\b(cancel|clear|delete|remove|stop)\b.*\b(all\s+)?schedules?\b(?:\s+(?:number\s+)?(?P<n>\d+))?", re.I)
# what a schedule can do: only lines that ask for an action are schedules ("every morning I'm tired" is not)
ACTION = re.compile(r"^\W*(?:please\W+)?(workshop|work on|offline|run|start|check|do|ask|tell|message|remind|read|"
                    r"look|give|make|write|send|plan|draft|build|open|say|teach|quiz|review|summarize|list)\b", re.I)
REMIND = re.compile(r"^\W*(?:please\W+)?(?:can you\W+)?remind (?:me|us|him|her|them|[a-z]+)\W+(?P<rest>.+)$", re.I)
PART = {"morning": 7, "afternoon": 13, "evening": 18, "night": 20}


def _hour(h: int, ap: str | None) -> int:
    ap = (ap or "").lower().replace(".", "")
    if ap == "pm" and h < 12:
        return h + 12
    if ap == "am" and h == 12:
        return 0
    return h


def parse(text: str, now: datetime | None = None) -> dict | None:
    """'every morning at 7 workshop: x' -> {"what", "first" (epoch), "every" (seconds or 0)}; None if not a schedule."""
    now = now or datetime.now()
    m = IN.match(text)
    if m:
        n = m.group("n").lower()
        k = float(n) if n.isdigit() else NUM[n]
        secs = k * (3600 if m.group("u").lower().startswith("h") else 60)
        return {"what": m.group("task").strip(), "first": (now + timedelta(seconds=secs)).timestamp(), "every": 0}
    m = EVERY.match(text)
    if m:
        if m.group("h"):
            h, mi = _hour(int(m.group("h")), m.group("ap")), int(m.group("m") or 0)
            if m.group("part") in ("evening", "night", "afternoon") and h < 12:
                h += 12
        else:
            h, mi = PART.get((m.group("part") or "morning").lower(), 7), 0
        first = now.replace(hour=h % 24, minute=mi, second=0, microsecond=0)
        if first <= now:
            first += timedelta(days=1)
        return {"what": m.group("task").strip(), "first": first.timestamp(), "every": 86400}
    m = AT.match(text)
    if m:
        h, mi = _hour(int(m.group("h")), m.group("ap")), int(m.group("m") or 0)
        if h > 23 or mi > 59:
            return None
        first = now.replace(hour=h, minute=mi, second=0, microsecond=0)
        if m.group("tm") or "tomorrow" in text.lower() or first <= now:
            first += timedelta(days=1)
        return {"what": m.group("task").strip(), "first": first.timestamp(), "every": 0}
    return None


def spoken_time(ts: float) -> str:
    d = datetime.fromtimestamp(ts)
    day = "today" if d.date() == datetime.now().date() else ("tomorrow" if d.date() == (datetime.now() + timedelta(days=1)).date()
                                                             else d.strftime("%A"))
    return d.strftime("%I:%M %p").lstrip("0").replace(":00 ", " ") + " " + day


class Scheduler:
    def __init__(self, path: str | Path, run, quiet: tuple[int, int] = (22, 6)):
        """run(text) -> spoken answer string."""
        self.path = Path(path)
        self.run = run
        self.quiet = tuple(quiet) if quiet else None
        self.news_path = self.path.with_name(self.path.stem + "_news.json")   # shared by every hub on this computer
        self._mtime = None
        self.items: list[dict] = self._load()
        self.pending: dict[str, tuple[dict, float]] = {}
        self._lock = threading.Lock()
        self._stop = threading.Event()

    def _load(self) -> list[dict]:
        try:
            self._mtime = self.path.stat().st_mtime
            return json.loads(self.path.read_text(encoding="utf-8")).get("items", [])
        except (OSError, ValueError):
            return []

    def _fresh(self) -> None:
        """Another hub on this computer (the USB link, say) may have added one: re-read when the file changed."""
        try:
            m = self.path.stat().st_mtime
        except OSError:
            return
        if m != self._mtime:
            self.items = self._load()

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"items": self.items}, indent=1), encoding="utf-8")
        tmp.replace(self.path)
        self._mtime = self.path.stat().st_mtime

    @property
    def news(self) -> list[str]:
        try:
            return json.loads(self.news_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []

    @news.setter
    def news(self, v: list[str]) -> None:
        self.news_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.news_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(v), encoding="utf-8")
        tmp.replace(self.news_path)

    def _in_quiet(self, ts: float) -> bool:
        if not self.quiet:
            return False
        h = datetime.fromtimestamp(ts).hour
        a, b = self.quiet
        return (a <= h or h < b) if a > b else (a <= h < b)

    def _after_quiet(self, ts: float) -> float:
        d = datetime.fromtimestamp(ts)
        while self._in_quiet(d.timestamp()):
            d = (d + timedelta(hours=1)).replace(minute=0, second=0, microsecond=0)
        return d.timestamp()

    # ---- spoken lines
    def handle(self, text: str, client: str = "local") -> dict | None:
        low = text.lower()
        pend = self.pending.get(client)
        if pend and pend[1] < time.time():
            self.pending.pop(client, None)
            pend = None
        if pend and re.search(r"\b(confirm|confirmed|affirmative|keep it)\b", low):
            self.pending.pop(client, None)
            with self._lock:
                self._fresh()
                self.items.append(pend[0])
                self._save()
            SR.event("schedule", f"added: {self.describe(pend[0])}")
            return self._reply(f"Scheduled. {self.describe(pend[0])}.")
        if pend and re.search(r"\b(cancel|abort|no|negative)\b", low):
            self.pending.pop(client, None)
            return self._reply("Not scheduled.")
        if LIST.search(text):
            self._fresh()
            return self._reply(self.list_spoken())
        m = CLEAR.search(text)
        if m:
            with self._lock:
                self._fresh()
                if m.group("n") and 0 < int(m.group("n")) <= len(self.items):
                    gone = self.items.pop(int(m.group("n")) - 1)
                    said = f"Removed: {gone['what']}."
                else:
                    said, self.items = f"Cleared {len(self.items)} schedules.", []
                self._save()
            return self._reply(said)
        rm = REMIND.match(text)
        if rm:                                           # "remind me every morning to practice typing"
            s = parse(rm.group("rest"))
            if s and len(s["what"]) >= 3:
                s["what"] = "reminder: " + re.sub(r"^(to|that|about)\s+", "", s["what"], flags=re.I)
        else:
            s = parse(text)
        if not s or len(s["what"]) < 3 or not (ACTION.match(s["what"]) or s["what"].startswith("reminder: ")):
            return None
        item = {"what": s["what"], "next": s["first"], "every": s["every"], "client": client, "made": time.time()}
        note = ""
        if self._in_quiet(item["next"]):
            item["next"] = self._after_quiet(item["next"])
            note = " That's in quiet hours, so it will wait until then."
        self.pending[client] = (item, time.time() + 60)
        return self._reply(f"{self.describe(item)}.{note} Say confirm to keep it, or cancel.", needs_confirm=True)

    @staticmethod
    def _reply(text: str, **kw) -> dict:
        return {"answer": text, "node": "schedule", "model": "", "seconds": 0, "tokens_per_second": 0, **kw}

    def describe(self, it: dict) -> str:
        when = ("every day at " + datetime.fromtimestamp(it["next"]).strftime("%I:%M %p").lstrip("0")
                if it["every"] == 86400 else "at " + spoken_time(it["next"]))
        return f"{it['what']}, {when}"

    def list_spoken(self) -> str:
        if not self.items:
            return "Nothing is scheduled."
        return " ".join(f"{i}: {self.describe(it)}." for i, it in enumerate(self.items, 1))

    # ---- the clock
    def due(self, now: float | None = None) -> list[dict]:
        now = now or time.time()
        return sorted((it for it in self.items if it["next"] <= now and not self._in_quiet(now)), key=lambda x: x["next"])

    def tick(self, now: float | None = None) -> int:
        """Run what is due, one at a time; returns how many ran."""
        now = now or time.time()
        with self._lock:
            self._fresh()
        ran = 0
        for it in self.due(now):
            try:
                if it["what"].startswith("reminder: "):  # a reminder is said, not run
                    self.news = self.news + [f"Reminder: {it['what'][10:]}"]
                    SR.event("schedule", f"reminder: {it['what'][10:]}")
                    said = None
                else:
                    said = self.run(it["what"]) or "done."
            except Exception as e:  # noqa: BLE001 - a failed run is reported, never silent
                said = f"failed: {str(e)[:100]}"
            if said is not None:
                self.news = self.news + [f"Scheduled {it['what'][:60]}: {said}"]
                SR.event("schedule", f"ran: {it['what'][:80]}: {said[:120]}")
            ran += 1
            with self._lock:
                if it["every"]:
                    nxt = it["next"]
                    while nxt <= time.time():
                        nxt += it["every"]
                    it["next"] = self._after_quiet(nxt) if self._in_quiet(nxt) else nxt
                elif it in self.items:
                    self.items.remove(it)
                self._save()
        return ran

    def start(self, every: float = 20.0) -> None:
        def loop():
            while not self._stop.wait(every):
                self.tick()
        threading.Thread(target=loop, daemon=True, name="squawk-schedule").start()

    def stop(self) -> None:
        self._stop.set()

    def take_news(self) -> list[str]:
        out = self.news
        if out:
            self.news = []
        return out
