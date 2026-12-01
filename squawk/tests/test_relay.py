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


    def test_work_order_carries_goal_notes_machines_and_rules(self):
        import time as T
        from unittest import mock
        d = Path(tempfile.mkdtemp())
        (d / "Brain").mkdir()
        (d / "Brain" / "CUE - Training Map.md").write_text("Patrols use Guard_BP.")
        h = Hub({"nodes": [], "lookup": "off", "relay": {"name": "unit1", "agent": "Helper",
                 "outbox": str(d / "out"), "inbox": str(d / "in")},
                 "workshop": {"benches": [], "profiles": {}, "cue_dir": str(d / "Brain"), "out_dir": str(d / "W")},
                 "orders": {"dir": str(d / "W" / "Orders"), "machines": ["pc9: big GPU"], "rules": ["GPU only"]}})
        clean = "GOAL: Add night patrols to the training map\nSTEPS:\n- Edit Guard_BP\nDONE WHEN: guards patrol at night"
        with mock.patch.object(Hub, "_small_chat", lambda self, msgs, max_tokens=20: clean):
            r = h.ask("ask helper add uh night patrols to the training map so the guards walk after dark")
            self.assertTrue(r.get("relayed"))
            for _ in range(100):                           # the order is written in the background
                files = list((d / "out").glob("*.json"))
                if files:
                    break
                T.sleep(0.02)
        text = json.loads(files[0].read_text())["text"]
        for want in ("add uh night patrols", "GOAL: Add night patrols", "Training Map", "CUE - Training Map.md",
                     "pc9: big GPU", "GPU only", "Report back"):
            self.assertIn(want, text)
        self.assertEqual(len(list((d / "W" / "Orders").glob("*.md"))), 1)   # any AI can pick the order up


if __name__ == "__main__":
    unittest.main()
