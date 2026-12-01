# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Chad Peters · PXD2
"""The handheld's local library: index notes, find the right section, feed it to a persona."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from squawk import library as LB
from squawk.hub import Hub
from squawk.nodes import Node


class LibraryTests(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        os.makedirs(os.path.join(self.d, "notes", ".obsidian"))
        Path(self.d, "notes", "Garden.md").write_text("# Watering\nWater the squash at dawn, two gallons per hill.\n"
                                                      "# Seeds\nSave seeds from the biggest fruit.")
        Path(self.d, "notes", "Radio.md").write_text("# Restart the node\nUnplug the relay, count to ten, plug it back.")
        Path(self.d, "notes", ".obsidian", "x.md").write_text("restart restart restart")
        self.index = Path(self.d, "lib.json")

    def test_build_and_search(self):
        lib = LB.Library()
        r = lib.build([os.path.join(self.d, "notes")])
        self.assertEqual(r["files"], 2)                       # .obsidian skipped
        lib.save(self.index)
        hits = LB.Library.load(self.index).search("how do I restart the relay node")
        self.assertEqual(hits[0]["title"], "Radio > Restart the node")
        self.assertIn("two gallons", LB.context(lib, "when should I water squash"))
        self.assertEqual(LB.context(lib, "quantum chromodynamics"), "")

    def test_persona_reads_its_library(self):
        lib = LB.Library()
        lib.build([os.path.join(self.d, "notes")])
        lib.save(self.index)
        pf = Path(self.d, "persona.json")
        pf.write_text(json.dumps({"name": "T", "prompt": "You are T.", "library": str(self.index)}))
        h = Hub({"nodes": [], "persona_file": str(pf), "lookup": "off"})
        n = Node("b", "http://127.0.0.1:9/api/v1"); n.alive = True; n.models = ["Qwen3-4B-GGUF"]
        h.fleet.nodes = [n]
        seen = []

        def chat(self, model, msgs, max_tokens=1024, temperature=0.3):
            seen.append(msgs[0]["content"])
            return {"text": "Dawn.", "model": model, "seconds": 0.1, "completion_tokens": 2, "tokens_per_second": 30}
        with mock.patch("squawk.lemonade.Lemonade.chat", chat):
            h.ask("when do we water the squash", tier="small", mode="persona")
        self.assertIn("two gallons per hill", seen[0])


if __name__ == "__main__":
    unittest.main()
