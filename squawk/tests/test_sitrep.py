# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Chad Peters · PXD2
"""Sit rep: shared feed and presence across processes, the page data, and the spoken line."""
from __future__ import annotations

import os
import tempfile
import time
import unittest
from pathlib import Path

from squawk import sitrep as SR


class SitrepTests(unittest.TestCase):
    def setUp(self):
        self.old = os.environ.get("SQUAWK_STATE")
        os.environ["SQUAWK_STATE"] = tempfile.mkdtemp()

    def tearDown(self):
        os.environ["SQUAWK_STATE"] = self.old or ""

    def test_feed_and_presence_are_shared(self):
        SR.event("link", "USB link up on COM9")
        SR.event("answer", "Phoenix.", heard="capital of Arizona", ms=230)
        ev = SR.recent(5)
        self.assertEqual([e["kind"] for e in ev], ["link", "answer"])
        self.assertEqual(ev[1]["ms"], 230)
        SR.presence("usb", {"label": "USB link", "state": "connected", "port": "COM9"})
        SR.presence("work:workshop-1", {"label": "Workshop", "running": [{"task": "plan", "kind": "write", "t": time.time()}]})
        self.assertEqual(set(SR.read_presence()), {"usb", "work:workshop-1"})

    def test_build_and_spoken(self):
        from squawk.hub import Hub
        from squawk.nodes import Node
        h = Hub({"nodes": [], "lookup": "off", "schedule": {"file": str(Path(os.environ["SQUAWK_STATE"]) / "s.json")}})
        n = Node("pc1", "http://127.0.0.1:9/api/v1"); n.alive = True; n.models = ["Qwen3-8B-GGUF"]
        n.gpu = {"vram_total_mb": 16000, "vram_free_mb": 4096, "util": 12}
        h.fleet.nodes = [n]
        SR.presence("usb", {"label": "USB link", "state": "connected", "port": "COM9"})
        SR.presence("work:workshop-1", {"label": "Workshop", "running": [{"task": "draft the brief", "kind": "write", "t": time.time()}]})
        d = SR.build(h)
        names = [x["name"] for x in d["links"]]
        self.assertIn("USB link", names)
        self.assertIn("Models: pc1", names)
        self.assertTrue(any("draft the brief" in x["detail"] for x in d["work"]))
        self.assertIn("Linked over USB.", d["summary"])
        self.assertIn("4.0 gigabytes free", d["summary"])
        self.assertIn("Working on 1", d["summary"])
        r = h.ask("sit rep", "small")                        # spoken
        self.assertEqual(r["node"], "sitrep")
        self.assertTrue(any(e["kind"] == "answer" and e["heard"] == "sit rep" for e in SR.recent(5)))

    def test_stale_link_shows_down(self):
        SR.presence("usb", {"label": "USB link", "state": "connected"})
        p = Path(os.environ["SQUAWK_STATE"]) / ".squawk_presence.json"
        import json
        d = json.loads(p.read_text()); d["usb"]["t"] -= 600; p.write_text(json.dumps(d))
        from squawk.hub import Hub
        h = Hub({"nodes": [], "lookup": "off", "schedule": False})
        self.assertEqual(next(x for x in SR.build(h)["links"] if x["name"] == "USB link")["state"], "down")


if __name__ == "__main__":
    unittest.main()
