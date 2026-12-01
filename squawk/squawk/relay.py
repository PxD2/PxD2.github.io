# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Chad Peters · PXD2
"""Relay: hand a spoken message to an agent that works through files (another assistant, a desktop app with an
MCP file queue, a script) and speak its reply when it comes back.

    "relay": {"name": "squawk", "agent": "assistant", "outbox": "C:/.../outbox/assistant",
              "inbox": "C:/.../inbox", "triggers": ["ask the assistant", "tell the assistant"]}

Out: <outbox>/<id>.json  {"msg_id", "from": name, "to": agent, "text", "time", "expects_reply": true}
Back: any <inbox>/*.json whose "to" is `name` (or whose "reply_to" is one of ours) is picked up, spoken, and moved to
<inbox>/done. Nothing is sent anywhere else: the files are the whole interface.
"""
from __future__ import annotations

import json
import os
import re
import time
import uuid
from pathlib import Path


class Relay:
    def __init__(self, cfg: dict):
        self.name = cfg.get("name", "squawk")
        self.agent = cfg.get("agent", "assistant")
        self.outbox = Path(cfg["outbox"])
        self.inbox = Path(cfg["inbox"])
        trig = cfg.get("triggers") or [f"ask {self.agent}", f"tell {self.agent}", f"message {self.agent}"]
        alts = "|".join(re.escape(t.lower()) for t in sorted(trig, key=len, reverse=True))
        self.pattern = re.compile(rf"^\W*(?:please\s+)?(?:{alts})\b[\s,:]*(?P<msg>.*)$", re.I | re.S)
        self.sent: set[str] = set()
        self.notify = cfg.get("notify")          # optional local command run after each send: [..., "{file}", "{text}"]

    def match(self, text: str) -> str | None:
        m = self.pattern.match(text or "")
        return m.group("msg").strip() if m else None

    def send(self, text: str, client: str = "") -> str:
        self.outbox.mkdir(parents=True, exist_ok=True)
        mid = f"{re.sub(r'[^a-z0-9]+', '', self.name.lower()) or 'squawk'}_{uuid.uuid4().hex[:12]}"
        body = {"msg_id": mid, "from": self.name, "to": self.agent, "text": text, "client": client,
                "time": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "expects_reply": True}
        tmp = self.outbox / (mid + ".tmp")
        tmp.write_text(json.dumps(body, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.outbox / (mid + ".json"))
        self.sent.add(mid)
        if self.notify:                           # e.g. wake the agent's app so it reads the message now
            import subprocess
            path = str(self.outbox / (mid + ".json"))
            cmd = [c.replace("{file}", path).replace("{id}", mid).replace("{text}", text) for c in self.notify]
            try:
                subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except OSError:
                pass
        return mid

    def replies(self) -> list[dict]:
        """Replies addressed to us, oldest first; each is moved to inbox/done once read."""
        out = []
        if not self.inbox.is_dir():
            return out
        for p in sorted(self.inbox.glob("*.json"), key=lambda p: p.stat().st_mtime):
            try:
                m = json.loads(p.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if str(m.get("to", "")).lower() != self.name.lower() and m.get("reply_to") not in self.sent:
                continue
            out.append(m)
            done = self.inbox / "done"
            done.mkdir(exist_ok=True)
            try:
                os.replace(p, done / p.name)
            except OSError:
                pass
        return out
