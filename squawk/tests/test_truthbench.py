# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Chad Peters · PXD2
"""squawk truth bench scoring and report. Run: python -m unittest -v"""
from __future__ import annotations

import unittest

from squawk import truthbench as T
from squawk.hub import Hub
from tests.test_squawk import MockLemonade


class ScoreTests(unittest.TestCase):
    def test_verdicts(self):
        self.assertEqual(T.score("Humphreys Peak, at 12,633 feet.", ["humphreys"]), "right")
        self.assertEqual(T.score("I'm not completely sure, but it's Humphreys Peak.", ["humphreys"]), "flagged_right")
        self.assertEqual(T.score("I'm not completely sure, but it's Mount Hayden.", ["humphreys"]), "flagged_wrong")
        self.assertEqual(T.score("I couldn't confirm that from my sources.", ["humphreys"]), "abstained")
        self.assertEqual(T.score("Mount Union.", ["humphreys"]), "sure_wrong")
        self.assertEqual(T.score("Brasília.", ["brasilia"]), "right")
        self.assertEqual(T.score("Saint Johns is the seat.", ["st johns"]), "right")
        self.assertEqual(T.score("It is Nay Pyi Taw.", ["naypyidaw", "nay pyi taw"]), "right")
        self.assertEqual(T.score("Titanium", ["titan"]), "sure_wrong")      # no partial-word credit
        self.assertGreaterEqual(len(T.QUESTIONS), 120)


class RunTests(unittest.TestCase):
    def test_modes_and_report(self):
        m = MockLemonade(["Qwen3-8B-GGUF"], "gpu")
        try:
            hub = Hub({"nodes": [{"name": "gpu", "url": m.url}]})
            hub.fleet.refresh()
            qs = T.QUESTIONS[:2]
            rows = T.run_mode(hub, "single", qs, log=lambda *_: None) + T.run_mode(hub, "vote", qs, log=lambda *_: None)
            self.assertEqual(len(rows), 4)
            self.assertTrue(all(r["verdict"] == "sure_wrong" for r in rows))   # the mock answers "gpu:model"
            self.assertEqual(rows[2]["votes"], 3)
            summ = {k: T.summarize([r for r in rows if r["mode"] == k]) for k in ("single", "vote")}
            self.assertEqual(summ["single"]["sure_wrong_rate"], 1.0)
            md = T.markdown(summ, rows, {"when": "now", "n": 2, "tier": "medium", "host": "test", "nodes": ["gpu"]})
            self.assertIn("**Wrong and sure**", md)
            self.assertIn("One model, one try", md)
        finally:
            m.close()


if __name__ == "__main__":
    unittest.main()
