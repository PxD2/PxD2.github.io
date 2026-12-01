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


if __name__ == "__main__":
    unittest.main()
