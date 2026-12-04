# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Chad Peters · PXD2
"""Suga stand check: always finishes, never leaks addresses, catches tampered reports."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from squawk import suga as S
from tests.test_squawk import MockLemonade


def cfg(nodes):
    d = tempfile.mkdtemp(); p = Path(d) / "squawk.json"
    p.write_text(json.dumps({"nodes": nodes})); return p


class SugaTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.a = MockLemonade(["Qwen3-4B-GGUF"], "canberra titan gold 1969 mercury ottawa hemingway franc")
        cls.b = MockLemonade(["Qwen3-8B-GGUF"], "canberra titan gold 1969 mercury ottawa hemingway franc")

    @classmethod
    def tearDownClass(cls):
        cls.a.close(); cls.b.close()

    def run_quiet(self, nodes, only=None):
        return S.run(cfg(nodes), only or [n for n, _ in S.CHECKS if n != "tests"], log=lambda *a, **k: None)

    def test_two_machine_stand_passes_and_is_sealed(self):
        rep = self.run_quiet([{"name": "a", "url": self.a.url.replace("127.0.0.1", "localhost")},
                              {"name": "b", "url": self.b.url}])
        self.assertEqual(S.problems(rep), [])
        st = {c["name"]: c["status"] for c in rep["checks"]}
        for k in ("system", "install", "lemonade", "speed", "pool", "suga_vote"):
            self.assertEqual(st[k], "pass", (k, rep["checks"]))
        self.assertNotIn("127.0.0.1", json.dumps(rep)); self.assertNotIn(str(self.b.url), json.dumps(rep))
        pool = next(c for c in rep["checks"] if c["name"] == "pool")["data"]
        self.assertEqual(sum(pool["jobs_per_machine"].values()), pool["jobs"])
        for k in ("fastest_alone_tokens_per_s", "pooled_tokens_per_s", "gain_pct", "note"):
            self.assertIn(k, pool)

    def test_slow_machine_stands_down(self):
        from squawk.nodes import Node
        fast = Node(name="fast", url=self.a.url); slow = Node(name="slow", url=self.b.url)
        for n in (fast, slow):
            n.refresh() if hasattr(n, "refresh") else None
        r = S._pull_run([fast, slow], {"fast": 1000.0, "slow": 1.0}, 4, "Say OK.", 16)
        self.assertEqual(r["jobs_done"], 4)
        self.assertEqual(r["jobs_per_machine"]["slow"], 0); self.assertIn("slow", r["stood_down"])

    def test_no_lemonade_still_finishes_with_reasons(self):
        rep = self.run_quiet([{"name": "x", "url": "http://127.0.0.1:9/api/v1"}])
        st = {c["name"]: c for c in rep["checks"]}
        self.assertEqual(st["lemonade"]["status"], "fail"); self.assertIn("13305", st["lemonade"]["why"])
        for k in ("speed", "pool", "suga_vote"):
            self.assertEqual(st[k]["status"], "skip"); self.assertTrue(st[k]["why"])
        self.assertEqual(S.problems(rep), [])

    def test_one_machine_skips_pool(self):
        rep = self.run_quiet([{"name": "a", "url": self.a.url}])
        self.assertEqual({c["name"]: c["status"] for c in rep["checks"]}["pool"], "skip")

    def test_broken_config_is_not_fatal(self):
        p = cfg([]); p.write_text("{not json")
        rep = S.run(p, ["lemonade"], log=lambda *a, **k: None)
        self.assertEqual(S.problems(rep), [])

    def test_tampering_is_caught(self):
        rep = self.run_quiet([{"name": "a", "url": self.a.url}], ["system", "lemonade"])
        bad = json.loads(json.dumps(rep)); bad["checks"][0]["data"]["cores"] = 999   # edited after it was made
        self.assertTrue(any("seal" in x for x in S.problems(bad)))
        cut = {k: v for k, v in rep.items() if k != "totals"}
        self.assertTrue(S.problems(cut))
        self.assertEqual(S.problems("nope"), ["not a JSON object"])

    def test_cli_writes_report_and_verify_accepts_it(self):
        out = tempfile.mkdtemp()
        code = S.main(["--config", str(cfg([{"name": "a", "url": self.a.url}])), "--out", out, "--no-browser",
                       "--only", "system", "install", "lemonade", "speed"])
        self.assertEqual(code, 0)
        f = next(Path(out).glob("*.json"))
        self.assertEqual(S.main(["verify", str(f)]), 0)
        j = json.loads(f.read_text()); j["pitcher"] = "9.9"; f.write_text(json.dumps(j))
        self.assertEqual(S.main(["verify", str(f)]), 1)
        self.assertTrue(S.send_link(json.loads(next(Path(out).glob("*.json")).read_text())).startswith(S.ISSUES))


if __name__ == "__main__":
    unittest.main()
