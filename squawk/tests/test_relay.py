# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Chad Peters · PXD2
"""Relay: spoken message out as a file, the agent's reply file back, spoken once."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from squawk.hub import Hub


class RelayTests(unittest.TestCase):
    def test_round_trip(self):
        d = Path(tempfile.mkdtemp())
        h = Hub({"nodes": [], "lookup": "off", "relay": {"name": "unit1", "agent": "Helper",
                                                          "outbox": str(d / "out"), "inbox": str(d / "in"),
                                                          "triggers": ["ask helper", "tell helper"]}})
        r = h.ask("Ask Helper, what should we build tomorrow?")
        self.assertTrue(r.get("relayed"))
        files = list((d / "out").glob("*.json"))
        self.assertEqual(len(files), 1)
        m = json.loads(files[0].read_text())
        self.assertEqual((m["from"], m["to"], m["text"]), ("unit1", "Helper", "what should we build tomorrow?"))
        self.assertEqual(h.ask("any new messages?")["answer"], "No new messages.")
        (d / "in").mkdir()
        (d / "in" / "x.json").write_text(json.dumps({"to": "unit1", "reply_to": m["msg_id"], "text": "The relay page."}))
        (d / "in" / "y.json").write_text(json.dumps({"to": "someone-else", "text": "not ours"}))
        self.assertEqual(h.ask("check messages")["answer"], "Helper says: The relay page.")
        self.assertTrue((d / "in" / "y.json").exists())          # other agents' mail is left alone
        self.assertEqual(h.ask("any new messages?")["answer"], "No new messages.")


    def test_yes_sends_the_offered_question(self):
        from unittest import mock
        from squawk.nodes import Node
        d = Path(tempfile.mkdtemp())
        h = Hub({"nodes": [], "lookup": "off", "votes": 1, "relay": {"name": "unit1", "agent": "Helper",
                 "outbox": str(d / "out"), "inbox": str(d / "in")}})
        n = Node("b", "http://127.0.0.1:9/api/v1"); n.alive = True; n.models = ["Qwen3-8B-GGUF"]
        h.fleet.nodes = [n]

        def chat(self, model, msgs, max_tokens=1024, temperature=0.3):
            return {"text": "That needs real code. Want me to ask Helper?", "model": model, "seconds": 0.1,
                    "completion_tokens": 9, "tokens_per_second": 50}
        with mock.patch("squawk.lemonade.Lemonade.chat", chat):
            h.ask("write me a game server in rust")
        r = h.ask("yes please")
        self.assertTrue(r.get("relayed"))
        m = json.loads(next((d / "out").glob("*.json")).read_text())
        self.assertEqual(m["text"], "write me a game server in rust")


if __name__ == "__main__":
    unittest.main()
