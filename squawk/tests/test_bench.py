# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Chad Peters · PXD2
"""squawk bench against mock nodes. Run: python -m unittest -v"""
from __future__ import annotations

import unittest

from squawk import bench as B
from squawk.nodes import Fleet, Node
from tests.test_squawk import MockLemonade


class BenchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.a = MockLemonade(["Qwen3-1.7B-GGUF", "Whisper-Base"], "pi")
        cls.b = MockLemonade(["Qwen3-14B-GGUF"], "gpu")

    @classmethod
    def tearDownClass(cls):
        cls.a.close(); cls.b.close()

    def test_bench_report(self):
        f = Fleet([Node("pi5", self.a.url), Node("gpu", self.b.url), Node("gone", "http://127.0.0.1:9/api/v1")])
        f.refresh()
        rows = B.bench(f, {"pi5": 10.0}, repeats=1)
        self.assertEqual([(r["node"], r["model"]) for r in rows], [("pi5", "Qwen3-1.7B-GGUF"), ("gpu", "Qwen3-14B-GGUF")])
        pi = rows[0]
        self.assertEqual(pi["runs"], len(B.PROMPTS))
        self.assertAlmostEqual(pi["tokens_per_wh"], round(pi["tokens_per_second"] * 360, 1), places=0)
        self.assertIsNone(rows[1]["tokens_per_wh"])
        md = B.markdown(rows, {"when": "now", "repeats": 1})
        self.assertIn("| pi5 | Qwen3-1.7B-GGUF | 1.7 |", md)
        self.assertIn("Tokens per watt-hour", md)


if __name__ == "__main__":
    unittest.main()
