# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Chad Peters · PXD2
"""Squawk tests against a fleet of mock Lemonade servers. Run: python -m unittest -v"""
from __future__ import annotations

import io
import json
import threading
import unittest
import urllib.error
import urllib.request
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from squawk.hub import Hub, make_handler
from squawk.nodes import Fleet, Node, model_size_b


def tiny_wav(ms: int = 500, rate: int = 16000) -> bytes:
    buf = io.BytesIO()
    w = wave.open(buf, "wb")
    w.setnchannels(1); w.setsampwidth(2); w.setframerate(rate)
    w.writeframes(b"\x00\x00" * int(rate * ms / 1000))
    w.close()
    return buf.getvalue()


class MockLemonade:
    """A fake Lemonade server with chosen models. Records every request."""

    def __init__(self, models: list[str], label: str):
        self.models, self.label, self.calls, self.down = models, label, [], False
        mock = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _j(self, o, code=200):
                b = json.dumps(o).encode()
                self.send_response(code); self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)

            def do_GET(self):
                if mock.down:
                    return self._j({"error": "down"}, 503)
                if self.path == "/api/v1/models":
                    return self._j({"data": [{"id": m} for m in mock.models]})
                self._j({}, 404)

            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                mock.calls.append((self.path, body))
                if mock.down:
                    return self._j({"error": "down"}, 503)
                if self.path == "/api/v1/chat/completions":
                    j = json.loads(body)
                    sys_prompt = j["messages"][0]["content"]
                    text = f"{mock.label}:{j['model']}"
                    return self._j({"choices": [{"message": {"content": text}}], "usage": {"completion_tokens": 12}})
                if self.path == "/api/v1/audio/transcriptions":
                    assert b"squawk.wav" in body and b"RIFF" in body
                    return self._j({"text": "what is the battery level"})
                if self.path == "/api/v1/audio/speech":
                    w = tiny_wav(100, 24000)
                    self.send_response(200); self.send_header("Content-Type", "audio/wav")
                    self.send_header("Content-Length", str(len(w))); self.end_headers(); self.wfile.write(w)
                    return
                self._j({}, 404)

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}/api/v1"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


class SquawkTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.edge = MockLemonade(["Qwen3-1.7B-GGUF", "Whisper-Base", "kokoro-v1"], "edge")     # a Pi-class node
        cls.mid = MockLemonade(["Qwen3-8B-GGUF"], "mid")                                      # a workstation
        cls.big = MockLemonade(["Qwen3-32B-GGUF", "Qwen3-14B-GGUF"], "big")                   # a GPU server

    @classmethod
    def tearDownClass(cls):
        for m in (cls.edge, cls.mid, cls.big):
            m.close()

    def setUp(self):
        for m in (self.edge, self.mid, self.big):
            m.down = False
            m.calls.clear()
        self.hub = Hub({"nodes": [{"name": "edge", "url": self.edge.url}, {"name": "mid", "url": self.mid.url},
                                  {"name": "big", "url": self.big.url}]})
        self.hub.fleet.refresh()

    # ---- routing
    def test_model_size(self):
        self.assertEqual(model_size_b("Qwen3-14B-GGUF"), 14)
        self.assertEqual(model_size_b("Llama-3.2-1B-Instruct"), 1)
        self.assertEqual(model_size_b("Gemma-3-4b-it-GGUF"), 4)
        self.assertEqual(model_size_b("kokoro-v1"), 0)

    def test_tiers_route_to_the_right_machine(self):
        self.assertEqual(self.hub.ask("hi", "small")["node"], "edge")
        self.assertEqual(self.hub.ask("hi", "medium")["node"], "mid")
        r = self.hub.ask("hi", "large")
        self.assertEqual((r["node"], r["model"]), ("big", "Qwen3-32B-GGUF"))

    def test_failover_when_a_node_drops(self):
        self.big.down = True
        r = self.hub.ask("hi", "large")           # big is still marked alive until a call fails
        self.assertNotEqual(r["node"], "big")
        self.assertFalse(next(n for n in self.hub.fleet.nodes if n.name == "big").alive)

    def test_all_down_is_a_clean_error(self):
        for m in (self.edge, self.mid, self.big):
            m.down = True
        self.hub.fleet.refresh()
        from squawk.lemonade import LemonadeError
        with self.assertRaises(LemonadeError):
            self.hub.ask("hi")

    def test_voice_and_speed_reach_lemonade(self):
        self.hub.speak("hello", "am_adam", 1.3)
        sent = json.loads([c for c in self.edge.calls if c[0].endswith("/audio/speech")][-1][1])
        self.assertEqual((sent["voice"], sent["speed"]), ("am_adam", 1.3))
        self.hub.speak("hello", "not-a-voice", 9)
        sent = json.loads([c for c in self.edge.calls if c[0].endswith("/audio/speech")][-1][1])
        self.assertEqual((sent["voice"], sent["speed"]), ("am_michael", 1.6))

    def test_consensus_vote(self):
        from squawk.hub import pick_consensus
        a = ["The tallest mountain in Arizona is Mount Graham, at about 10,720 feet.",
             "The tallest mountain in Arizona is Humphreys Peak, at 12,633 feet, in the San Francisco Peaks.",
             "Humphreys Peak in the San Francisco Peaks is the tallest mountain in Arizona, at 12,633 feet."]
        text, agree = pick_consensus(a, "What is the tallest mountain in Arizona?")
        self.assertIn("Humphreys", text)
        self.assertGreaterEqual(agree, 0.5)
        text, agree = pick_consensus(["It is Graham.", "It is Lemmon.", "It is Humphreys."])
        self.assertLess(agree, 0.5)

    def test_votes_spread_over_two_bases(self):
        from squawk.nodes import Fleet, Node
        a = Node("base1", "http://a/api/v1"); a.alive = True; a.models = ["Qwen3-8B-GGUF", "Whisper-Base"]
        b = Node("base2", "http://b/api/v1"); b.alive = True; b.models = ["Qwen3-8B-GGUF", "Qwen3-4B-Instruct-2507-GGUF"]
        c = Node("pi", "http://c/api/v1"); c.alive = True; c.models = ["Qwen3-0.6B-GGUF"]
        slots = Fleet([a, b, c]).spread("medium", 3)
        self.assertEqual(sorted({n.name for n, _ in slots}), ["base1", "base2"])   # the Pi's tiny model is not mixed in
        self.assertTrue(all(m == "Qwen3-8B-GGUF" for _, m in slots))

    def test_short_answers_agree(self):
        from squawk.hub import pick_consensus
        _, agree = pick_consensus(["The chemical symbol for gold is Au.", "Gold's symbol is Au.", "Au."],
                                  "What is the chemical symbol for gold?")
        self.assertEqual(agree, 1.0)
        _, agree = pick_consensus(["The square root of 144 is 12.", "It is 12.", "12"], "What is the square root of 144?")
        self.assertEqual(agree, 1.0)
        self.assertEqual(pick_consensus(["Phoenix."]), ("Phoenix.", 1.0))
        _, agree = pick_consensus(["The tallest mountain in Arizona is Mount Lemmon, located in the Santa Catalina Mountains.",
                                   "The tallest mountain in Arizona is Mount Graham, located in the Pinaleno Mountains.",
                                   "The tallest mountain in Arizona is Humphreys Peak, part of the San Francisco Peaks."],
                                  "What is the tallest mountain in Arizona?")
        self.assertLess(agree, 0.5)

    def test_reasoning_is_stripped(self):
        from squawk.lemonade import THINK
        self.assertEqual(THINK.sub("", "<think>hmm, Humphreys Peak</think>\nHumphreys Peak.").strip(), "Humphreys Peak.")
        self.assertEqual(THINK.sub("", "scratch work</think> Phoenix.").strip(), "Phoenix.")
        self.assertEqual(THINK.sub("", "Phoenix.").strip(), "Phoenix.")
        self.assertEqual(THINK.sub("", "<think>still thinking when tokens ran out").strip(), "")

    def test_short_mode_prompt(self):
        self.hub.ask("what time is it", "small", "node")
        sent = json.loads(self.edge.calls[-1][1])
        self.assertIn("under 25 words", sent["messages"][0]["content"])

    # ---- voice over HTTP, the way the browser and the ESP32 call it
    def _serve(self, key=""):
        self.hub.key = key
        srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(self.hub))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        return f"http://127.0.0.1:{srv.server_address[1]}"

    def test_voice_json_for_browser(self):
        base = self._serve()
        req = urllib.request.Request(base + "/api/voice?tier=small&mode=assist", data=tiny_wav(), headers={"Content-Type": "audio/wav"})
        j = json.loads(urllib.request.urlopen(req, timeout=10).read())
        self.assertEqual(j["transcript"], "what is the battery level")
        self.assertTrue(j["answer"].startswith("edge:"))
        self.assertTrue(j["audio_b64"])

    def test_voice_raw_wav_for_small_nodes(self):
        base = self._serve()
        req = urllib.request.Request(base + "/api/voice?tier=small&format=wav", data=tiny_wav())
        with urllib.request.urlopen(req, timeout=10) as r:
            self.assertEqual(r.headers["Content-Type"], "audio/wav")
            self.assertEqual(r.headers["X-Squawk-Transcript"], "what is the battery level")
            self.assertTrue(r.read().startswith(b"RIFF"))

    def test_hub_key_locks_the_api_but_not_the_page(self):
        base = self._serve(key="s3cret")
        self.assertEqual(urllib.request.urlopen(base + "/", timeout=5).status, 200)
        with self.assertRaises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(base + "/api/nodes", timeout=5)
        self.assertEqual(e.exception.code, 401)
        ok = urllib.request.Request(base + "/api/nodes", headers={"X-Squawk-Key": "s3cret"})
        self.assertEqual(len(json.loads(urllib.request.urlopen(ok, timeout=5).read())["nodes"]), 3)

    def test_power_panel_tokens_per_watt_hour(self):
        self.hub.ask("hi", "small")
        self.hub.stats.watts = 100.0
        s = self.hub.stats.summary()
        self.assertGreater(s["tokens_per_second"], 0)
        self.assertAlmostEqual(s["tokens_per_wh"], round(s["tokens_per_second"] * 36, 1), places=1)

    def test_scan_finds_servers(self):
        f = Fleet()
        port = int(self.mid.url.split(":")[2].split("/")[0])
        found = f.scan(["127.0.0.1"], port=port)
        self.assertEqual(len(found), 1)
        self.assertIn("Qwen3-8B-GGUF", found[0].models)


class PersonaTests(unittest.TestCase):
    def test_persona_names_the_handheld(self):
        import tempfile, os
        from unittest import mock
        from squawk.hub import Hub
        from squawk.nodes import Node
        d = tempfile.mkdtemp()
        path = os.path.join(d, "persona.json")
        with open(path, "w") as f:
            json.dump({"name": "Testbot", "prompt": "You are Testbot, a tutor for Sam."}, f)
        h = Hub({"nodes": [], "persona_file": path, "lookup": "off"})
        self.assertEqual(h.xz["mode"], "persona")
        n = Node("b", "http://127.0.0.1:9/api/v1"); n.alive = True; n.models = ["Qwen3-4B-GGUF"]
        h.fleet.nodes = [n]
        seen = []

        def chat(self, model, msgs, max_tokens=1024, temperature=0.3):
            seen.append(msgs[0]["content"])
            return {"text": "Hi Sam.", "model": model, "seconds": 0.1, "completion_tokens": 3, "tokens_per_second": 30}
        with mock.patch("squawk.lemonade.Lemonade.chat", chat):
            h.ask("hello", tier="small", mode="persona")
        self.assertTrue(seen[0].startswith("You are Testbot"))
        self.assertIn("trusted adult", seen[0])
        self.assertEqual(Hub({"nodes": [], "persona_file": os.path.join(d, "none.json")}).xz["mode"], "assist")


class WakeTests(unittest.TestCase):
    def test_answers_only_when_addressed(self):
        from squawk.hub import addressed
        w = ["k9", "rex", "k9 rex"]
        self.assertEqual(addressed("K9, what time is it?", w), "what time is it")
        self.assertEqual(addressed("Hey K-9 check the GPU", w), "check the gpu")
        self.assertEqual(addressed("K9-Rex tell me a joke", w), "tell me a joke")
        self.assertEqual(addressed("hey Rex", w), "")
        self.assertIsNone(addressed("what time is it", w))
        self.assertIsNone(addressed("let me think about it", w))
        self.assertEqual(addressed("Are six, run a report", ["r6"]), "run a report")
        self.assertEqual(addressed("what's the GPU at, Rex?", w), "whats the gpu at")

if __name__ == "__main__":
    unittest.main()
