# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Chad Peters · PXD2
"""The handheld routes its own work (one model call), says only what it really can do, keeps a training log,
and shows it's working while it thinks."""
from __future__ import annotations

import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from squawk.hub import Hub
from squawk.nodes import Node


def hub_with(reply: str, **cfg):
    d = Path(tempfile.mkdtemp())
    (d / "persona.json").write_text(json.dumps({"name": "Rex", "prompt": "You are Rex.", "wake_words": ["rex"],
                                                "votes": 1}))
    h = Hub({"nodes": [], "lookup": "off", "persona_file": str(d / "persona.json"),
             "schedule": {"file": str(d / "s.json")},
             "workshop": {"benches": [], "profiles": {}, "out_dir": str(d / "W")}, "train_log": str(d / "train"),
             **cfg})
    n = Node("b", "http://127.0.0.1:9/api/v1"); n.alive = True; n.models = ["Qwen3-8B-GGUF"]
    h.fleet.nodes = [n]
    seen = {}

    def chat(self, model, msgs, max_tokens=1024, temperature=0.3):
        seen["system"] = msgs[0]["content"]
        return {"text": reply, "model": model, "seconds": 0.1, "completion_tokens": 5, "tokens_per_second": 50}
    return h, d, chat, seen


class RouterTests(unittest.TestCase):
    def test_workshop_route_and_truthful_abilities_in_prompt(self):
        h, d, chat, seen = hub_with("[[WORKSHOP]]")
        with mock.patch("squawk.lemonade.Lemonade.chat", chat):
            r = h.ask("Rex, the shop needs its prices online somehow", "medium", "persona", client="hh")
        self.assertEqual(r["routed"], "workshop")
        self.assertIn("On it.", r["answer"])
        self.assertIn("only claim these", seen["system"])
        self.assertIn("[[WORKSHOP]]", seen["system"])
        self.assertIn("Say workshop and a task", seen["system"])        # the real feature list went in

    def test_unknown_or_impossible_route_never_reaches_the_speaker(self):
        h, d, chat, seen = hub_with("[[LOOKUP]]")                      # lookup is off here
        with mock.patch("squawk.lemonade.Lemonade.chat", chat):
            r = h.ask("what's the weather", "medium", "persona")
        self.assertNotIn("[[", r["answer"])
        self.assertEqual(r["answer"], "I can't do that from here yet.")

    def test_schedule_route_and_training_log(self):
        h, d, chat, seen = hub_with("[[SCHEDULE]]")
        with mock.patch("squawk.lemonade.Lemonade.chat", chat):
            r = h.ask("could you plan my lessons later on", "medium", "persona", client="hh")
            self.assertIn("Say when and what", r["answer"])
            h.ask("no, I meant tomorrow", "medium", "persona", client="hh")
        rows = [json.loads(x) for x in next((d / "train").glob("*.jsonl")).read_text().splitlines()]
        self.assertEqual(rows[0]["route"], "schedule")
        self.assertEqual([r["correction"] for r in rows], [False, True])

    def test_help_is_the_real_list(self):
        h, d, chat, seen = hub_with("anything")
        for q in ("Rex, what can you do", "what are you able to do", "what else can you do for me"):
            self.assertEqual(h.ask(q, "medium", "persona")["node"], "help", q)


class PreRouteTests(unittest.TestCase):
    def test_work_products_go_to_the_workshop_and_questions_never_fire_jobs(self):
        from squawk.hub import KNOWLEDGE, WORK
        for t in ("write me a python script that renames my screenshots", "build a gui on base1",
                  "can you design a level for the training map"):
            self.assertTrue(WORK.match(t), t)
        for t in ("what is 7 times 8", "make me laugh", "plan the day"):
            self.assertFalse(WORK.match(t), t)
        self.assertTrue(KNOWLEDGE.match("explain what a GPU does"))
        self.assertFalse(KNOWLEDGE.match("how much space is left"))
        h, d, chat, seen = hub_with("should not be asked")
        r = h.ask("Rex, write me a python script that renames my screenshots", "medium", "persona")
        self.assertEqual(r["routed"], "workshop")


class HeadTests(unittest.TestCase):
    def test_head_text_from_a_job_and_cached(self):
        h, d, chat, seen = hub_with("x", head={"agent": "pi", "job": "pi_status", "title": "Pi"})
        calls = []

        class J:
            def catalog(self): return {"pi/pi_status": {"say": "Pi status", "agent": "pi", "confirm": False}}
            def execute(self, jid, confirmed=False):
                calls.append(jid); return {"output": "up 4 minutes\ntemp=33.0'C\n", "ran": True, "answer": "ok"}
        h.jobs = J()
        self.assertEqual(h.head_text(), "Pi\nup 4 minutes\ntemp=33.0'C")
        h.head_text()
        self.assertEqual(calls, ["pi/pi_status"])                      # cached


from squawk import opus as _opus


@unittest.skipUnless(_opus.available(), "libopus not installed")
class WorkingCueTests(unittest.TestCase):
    def test_face_spins_and_says_working_then_answer_follows_in_one_turn(self):
        from squawk import xiaozhi as X
        sent = []

        class WS:
            def send_text(self, s): sent.append(json.loads(s))
            def send_binary(self, b): pass
            def close(self): pass

        class Hub:
            persona = {"prompt": "x", "wake_words": ["rex"], "over_word": "over", "sign_off": "Over.",
                       "working_after": 0.4}
            xz = {}
            voice_name = "v"
            def transcribe(self, wav): return {"transcript": "rex, build the thing, over"}
            def ask(self, text, tier, mode, client=""): time.sleep(1.0); return {"answer": "Done."}
            def speak(self, text): return None

        sess = X.Session(Hub(), WS(), "dev", "small", "persona")
        with mock.patch.object(X, "_cue_audio", lambda hub, line: b"x"), \
                mock.patch.object(X, "wav_to_pcm", lambda w, r: b""), mock.patch.object(X.Session, "stream", lambda s, p: None):
            sess.respond_radio(b"", Hub.persona)
            for _ in range(60):
                if any(m.get("state") == "stop" for m in sent):
                    break
                time.sleep(0.05)
        faces = [m["emotion"] for m in sent if m.get("type") == "llm"]
        self.assertGreaterEqual(len(set(faces)), 3)                    # it spun
        said = [m["text"] for m in sent if m.get("state") == "sentence_start"]
        self.assertEqual(said[0], "Working.")
        self.assertIn("Done. Over.", said[-1])
        self.assertEqual(sum(1 for m in sent if m.get("state") == "start"), 1)   # one speech turn, not two


if __name__ == "__main__":
    unittest.main()
