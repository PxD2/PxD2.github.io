# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Chad Peters · PXD2
"""Jobs, the Pi agent and Squawk Tags. Run: python -m unittest -v"""
from __future__ import annotations

import json
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

from squawk import agent as A
from squawk import ble as B
from squawk.hub import Hub, make_handler
from tests.test_squawk import MockLemonade

PY = sys.executable


class JobTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        jobs = {"key": "agent-key", "jobs": {
            "uptime": {"say": "system uptime", "cmd": [PY, "-c", "print('up 3 hours')"]},
            "reboot": {"say": "reboot this machine", "cmd": [PY, "-c", "print('rebooting')"], "confirm": True},
            "slow": {"say": "slow job", "cmd": [PY, "-c", "import time; time.sleep(5)"], "timeout": 1},
        }}
        p = Path(cls.tmp.name) / "jobs.json"
        p.write_text(json.dumps(jobs))
        cls.state = A.load_jobs(p)
        cls.agent_srv = ThreadingHTTPServer(("127.0.0.1", 0), A.make_handler(cls.state))
        threading.Thread(target=cls.agent_srv.serve_forever, daemon=True).start()
        cls.agent_url = f"http://127.0.0.1:{cls.agent_srv.server_address[1]}"
        cls.lem = MockLemonade(["Qwen3-1.7B-GGUF"], "edge")

    @classmethod
    def tearDownClass(cls):
        cls.agent_srv.shutdown(); cls.agent_srv.server_close(); cls.lem.close(); cls.tmp.cleanup()

    def setUp(self):
        self.hub = Hub({"nodes": [{"name": "edge", "url": self.lem.url}],
                        "agents": [{"name": "pi5", "url": self.agent_url, "key": "agent-key"}]})
        self.hub.fleet.refresh(); self.hub.jobs.refresh()

    # ---- agent safety
    def test_agent_rejects_shell_strings(self):
        p = Path(self.tmp.name) / "bad.json"
        p.write_text(json.dumps({"jobs": {"x": {"cmd": "rm -rf /"}}}))
        with self.assertRaises(ValueError):
            A.load_jobs(p)

    def test_agent_needs_key(self):
        with self.assertRaises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(self.agent_url + "/jobs", timeout=5)
        self.assertEqual(e.exception.code, 401)

    def test_agent_timeout(self):
        r = A.run_job(self.state["jobs"]["slow"])
        self.assertFalse(r["ok"]); self.assertIn("timed out", r["output"])

    # ---- talking to jobs
    def test_spoken_job_runs_on_the_pi(self):
        r = self.hub.ask("what's the system uptime on pi5", "small")
        self.assertTrue(r["ran"]); self.assertIn("up 3 hours", r["answer"]); self.assertEqual(r["node"], "jobs")

    def test_confirm_flow(self):
        r = self.hub.ask("reboot this machine", "small", client="handheld-1")
        self.assertTrue(r.get("needs_confirm")); self.assertFalse(r["ran"])
        other = self.hub.ask("confirm", "small", client="someone-else")      # a different device cannot confirm it
        self.assertNotEqual(other.get("job"), "pi5/reboot")
        r = self.hub.ask("confirm", "small", client="handheld-1")
        self.assertTrue(r["ran"]); self.assertIn("rebooting", r["output"])

    def test_cancel(self):
        self.hub.ask("reboot this machine", "small", client="c")
        self.assertFalse(self.hub.ask("cancel", "small", client="c")["ran"])
        self.assertNotIn("c", self.hub.jobs.pending)

    def test_plain_questions_still_chat(self):
        r = self.hub.ask("tell me a joke about horses", "small")
        self.assertEqual(r["node"], "edge")

    def test_how_to_questions_skip_the_job_model(self):
        from squawk.jobs import COMMAND
        for t in ("how do i fix a flat bike tire", "what should i do today", "do you like horses"):
            self.assertIsNone(COMMAND.match(t), t)
        for t in ("check disk space", "can you run the backup", "please start the truth bench", "do a bluetooth scan"):
            self.assertIsNotNone(COMMAND.match(t), t)

    # ---- buttons and tags over HTTP
    def _serve(self):
        srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(self.hub))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close); self.addCleanup(srv.shutdown)
        return f"http://127.0.0.1:{srv.server_address[1]}"

    def _job(self, base, job):
        req = urllib.request.Request(base + "/api/job", data=json.dumps({"job": job}).encode(), headers={"Content-Type": "application/json"})
        return json.loads(urllib.request.urlopen(req, timeout=10).read())

    def test_button_runs_safe_job_but_not_confirm_job(self):
        base = self._serve()
        self.assertTrue(self._job(base, "pi5/uptime")["ran"])
        with self.assertRaises(urllib.error.HTTPError) as e:
            self._job(base, "pi5/reboot")
        self.assertEqual(e.exception.code, 409)

    # ---- Squawk Tag wire format
    def test_tag_encode_decode_and_signing(self):
        mac = "aa:bb:cc:dd:ee:01"
        p = B.decode(mac, B.encode(7, 2))
        self.assertEqual((p.counter, p.code, p.signed), (7, 2, False))
        signed = B.encode(7, 2, key="k", address=mac)
        self.assertTrue(B.decode(mac, signed, key="k").signed)
        self.assertIsNone(B.decode(mac, signed, key="wrong"))
        self.assertIsNone(B.decode(mac, B.encode(7, 2), key="k"))          # unsigned press to a keyed tag
        self.assertIsNone(B.decode(mac, b"XX\x01\x07\x02"))

    def test_counter_wraps_and_blocks_replays(self):
        self.assertTrue(B.newer(0, 255)); self.assertTrue(B.newer(5, 4))
        self.assertFalse(B.newer(4, 4)); self.assertFalse(B.newer(3, 4))

    def test_relay_end_to_end(self):
        sent = []
        relay = B.Relay({"tags": {"AA:BB:CC:DD:EE:01": {"name": "bench", "key": "k", "codes": {"1": "pi5/uptime"}}}},
                        post=lambda job: sent.append(job) or {"ran": True})
        mac = "AA:BB:CC:DD:EE:01"
        self.assertEqual(relay.heard(mac, B.encode(1, 1, "k", mac))["job"], "pi5/uptime")
        self.assertIsNone(relay.heard(mac, B.encode(1, 1, "k", mac)))       # same press again: ignored
        self.assertIsNone(relay.heard("11:22:33:44:55:66", B.encode(2, 1)))  # unknown tag: ignored
        self.assertEqual(relay.heard(mac, B.encode(2, 9, "k", mac))["error"], "no job for this code")
        self.assertEqual(sent, ["pi5/uptime"])


if __name__ == "__main__":
    unittest.main()
