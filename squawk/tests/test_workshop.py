# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Chad Peters · PXD2
"""Workshop (offline models doing real work) and spoken schedules. Run: python -m unittest -v"""
from __future__ import annotations

import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path

from squawk import schedule as S
from squawk import workshop as W


class FakeBench(W.Bench):
    def __init__(self, name, models, loaded=(), reply="# Plan\nThe map gets three patrol routes. Each has a guard."):
        super().__init__({"name": name, "url": "http://x", "kind": "ollama", "local_gpu": True})
        self._m, self._l, self.reply, self.asked = models, set(loaded), reply, []

    def models(self):
        if self._m is None:
            raise OSError("down")
        return dict(self._m)

    def loaded(self):
        return set(self._l)

    def chat(self, model, messages, max_tokens=3000, think=True, timeout=900):
        self.asked.append((model, messages))
        return self.reply

    def warm(self, model):
        self._l.add(model)


def make(tmp, benches, free=12.0, lib=None):
    cue = Path(tmp) / "Brain"
    cue.mkdir()
    (cue / "CUE - Training Map 1.2.3.md").write_text("Patrols use the NavMesh and the Guard_BP blueprint.")
    (cue / "CUE - Web Shop.md").write_text("Pages are plain HTML with the dark theme.")
    ws = W.Workshop({"profiles": {"code": [["pc2", "coder:7b"], ["pc1", "coder:7b"]],
                                  "write": [["pc2", "writer:14b"], ["pc1", "small:8b"]]},
                     "cue_dir": str(cue), "out_dir": str(Path(tmp) / "Workshop"),
                     "projects": {"Web Shop": {"aliases": ["website"]}}},
                    library=lambda: lib, gpu_free_gb=lambda: free, names=["k9"])
    ws.benches = benches
    return ws


def wait(ws, n=1):
    for _ in range(100):
        if len(ws.done) >= n or ws.news and not ws.running:
            return
        time.sleep(0.02)


class WorkshopTests(unittest.TestCase):
    def test_names_are_stripped(self):
        self.assertEqual(W.strip_names("K9, workshop: x", ["k9"]), "workshop: x")
        self.assertEqual(W.strip_names("k9lit hello", ["k9"]), "k9lit hello")

    def test_task_runs_with_project_notes_and_saves_a_note(self):
        with tempfile.TemporaryDirectory() as tmp:
            b1 = FakeBench("pc1", {"small:8b": 5, "coder:7b": 4.7})
            ws = make(tmp, [FakeBench("pc2", None), b1])            # pc2 is off: pc1 takes it
            r = ws.handle("K9, workshop: plan patrol routes for the training map")
            self.assertIn("Training Map", r["answer"])
            wait(ws)
            model, msgs = b1.asked[0]
            self.assertEqual(model, "small:8b")
            self.assertIn("Guard_BP", msgs[0]["content"])           # the project primer went in
            notes = list((Path(tmp) / "Workshop").glob("*.md"))
            self.assertEqual(len(notes), 1)
            self.assertIn("three patrol routes", notes[0].read_text())
            news = ws.take_news()
            self.assertTrue(news[0].startswith("Workshop done on Training Map: The map gets three patrol routes."))
            self.assertEqual(ws.take_news(), [])

    def test_code_goes_to_the_coder_and_aliases_pick_the_project(self):
        with tempfile.TemporaryDirectory() as tmp:
            b1 = FakeBench("pc1", {"coder:7b": 4.7}, reply="```html\n<p>hi</p>\n```")
            ws = make(tmp, [b1])
            ws.handle("work on the website: make a pricing section in HTML")
            wait(ws)
            self.assertEqual(b1.asked[0][0], "coder:7b")
            self.assertEqual(ws.done[0]["project"], "Web Shop")
            self.assertIn("the code is written", ws.take_news()[0])

    def test_gpu_only_model_that_does_not_fit_is_skipped(self):
        with tempfile.TemporaryDirectory() as tmp:
            b1 = FakeBench("pc1", {"small:8b": 5, "writer:14b": 9})
            b2 = FakeBench("pc2", {"writer:14b": 9})
            ws = make(tmp, [b2, b1], free=1.5)                     # local card nearly full
            b2.local_gpu = False                                   # the other base reports nothing: allowed
            self.assertEqual([(b.name, m) for b, m in ws.candidates("write")], [("pc2", "writer:14b")])
            b2._m = None
            self.assertEqual(ws.candidates("write"), [])            # 8B doesn't fit 1.5 GB either: no CPU spill
            b1._l.add("small:8b")                                  # already on the card: fine
            self.assertEqual([m for _, m in ws.candidates("write")], ["small:8b"])

    def test_open_refuses_to_spill_and_opens_when_room(self):
        with tempfile.TemporaryDirectory() as tmp:
            b1 = FakeBench("pc1", {"writer:14b": 9, "coder:7b": 4.7})
            ws = make(tmp, [b1], free=2)
            self.assertIn("won't push it onto the CPU", ws.handle("open the writer")["answer"])
            ws.gpu_free_gb = lambda: 10
            self.assertEqual(ws.handle("open the coder")["answer"], "Opening coder:7b on pc1.")
            self.assertIsNone(ws.handle("open the door"))           # not a model: normal chat

    def test_needs_help_offers_the_draft_to_the_relay(self):
        with tempfile.TemporaryDirectory() as tmp:
            b1 = FakeBench("pc1", {"small:8b": 5}, reply="Draft here.\nNEEDS HELP: needs the live sales numbers")
            ws = make(tmp, [b1])
            ws.offer = {}
            ws.handle("workshop: write the sales report", client="hh")
            wait(ws)
            said = ws.take_news()[0]
            self.assertIn("needs the live sales numbers", said)
            self.assertIn("Want me to ask Claude?", said)
            self.assertIn("local draft is in the vault", ws.offer["hh"])

    def test_status_list_and_summary(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make(tmp, [FakeBench("pc1", {"small:8b": 5}, loaded=["small:8b"]), FakeBench("pc2", None)])
            self.assertEqual(ws.handle("workshop status")["answer"], "The workshop is idle.")
            self.assertEqual(ws.handle("what models are open")["answer"],
                             "pc1 has 1 models, open now: small:8b. pc2 is not answering.")
        self.assertEqual(W._summary("# T\n- **One** thing. Two!\n```x```\nThree."), "One thing. Two!")


class ScheduleTests(unittest.TestCase):
    NOW = datetime(2026, 11, 30, 21, 0)

    def test_parse(self):
        p = S.parse("every morning at 7 workshop: plan the day", self.NOW)
        self.assertEqual((datetime.fromtimestamp(p["first"]).hour, p["every"], p["what"]), (7, 86400, "workshop: plan the day"))
        p = S.parse("in 20 minutes check disk space", self.NOW)
        self.assertEqual(p["first"] - self.NOW.timestamp(), 1200)
        p = S.parse("at 3:30 pm run the backup", self.NOW)
        d = datetime.fromtimestamp(p["first"])
        self.assertEqual((d.day, d.hour, d.minute), (1, 15, 30))         # 3:30 PM already passed today: tomorrow
        self.assertEqual(datetime.fromtimestamp(S.parse("every evening at 6 read the news", self.NOW)["first"]).hour, 18)
        self.assertIsNone(S.parse("what time is it", self.NOW))

    def test_confirm_quiet_hours_and_one_at_a_time(self):
        with tempfile.TemporaryDirectory() as tmp:
            ran = []
            sc = S.Scheduler(Path(tmp) / "s.json", run=lambda t: ran.append(t) or "done", quiet=(22, 6))
            self.assertIsNone(sc.handle("every morning I feel tired"))   # not an action: just talk
            r = sc.handle("in 5 minutes check disk space", "hh")
            self.assertTrue(r["needs_confirm"])
            self.assertEqual(sc.items, [])
            self.assertEqual(sc.handle("confirm", "hh")["answer"][:10], "Scheduled.")
            sc.items[0]["next"] = time.time() - 1
            sc.items.append({"what": "run the backup", "next": time.time() - 5, "every": 0, "client": "hh"})
            sc._save()
            night = datetime(2026, 11, 30, 23, 0).timestamp()
            self.assertEqual(sc.due(night), [])                        # quiet hours: nothing starts
            day = datetime(2030, 1, 1, 9, 0).timestamp()
            self.assertEqual(sc.tick(day), 2)
            self.assertEqual(ran, ["run the backup", "check disk space"])  # in order, one after the other
            self.assertEqual(len(sc.take_news()), 2)
            self.assertEqual(sc.items, [])

    def test_reminders(self):
        with tempfile.TemporaryDirectory() as tmp:
            ran = []
            sc = S.Scheduler(Path(tmp) / "s.json", run=lambda t: ran.append(t) or "x", quiet=None)
            r = sc.handle("remind me every morning to practice typing", "hh")
            self.assertTrue(r["needs_confirm"])
            sc.handle("confirm", "hh")
            self.assertEqual(sc.items[0]["what"], "reminder: practice typing")
            sc.items[0]["next"] = 0
            sc._save()
            sc.tick()
            self.assertEqual(ran, [])                                   # said, not run
            self.assertEqual(sc.take_news(), ["Reminder: practice typing"])
            self.assertEqual(len(sc.items), 1)                          # every day: still there

    def test_another_hub_sees_new_items_and_news(self):
        with tempfile.TemporaryDirectory() as tmp:
            a = S.Scheduler(Path(tmp) / "s.json", run=lambda t: "ok", quiet=None)
            b = S.Scheduler(Path(tmp) / "s.json", run=lambda t: "ok", quiet=None)
            a.handle("in 1 minute check the gpu", "x")
            a.handle("confirm", "x")
            time.sleep(0.01)
            self.assertIn("check the gpu", b.handle("list schedules")["answer"])
            b.items[0]["next"] = 0
            b._save()
            b.tick()
            self.assertEqual(a.take_news(), ["Scheduled check the gpu: ok"])   # the USB hub reads the clock hub's news
            self.assertEqual(a.handle("clear schedules")["answer"], "Cleared 0 schedules.")


class HubWiringTests(unittest.TestCase):
    def test_help_and_workshop_through_ask(self):
        from squawk.hub import Hub
        with tempfile.TemporaryDirectory() as tmp:
            hub = Hub({"nodes": [], "schedule": {"file": str(Path(tmp) / "s.json")},
                       "workshop": {"benches": [], "profiles": {}, "out_dir": str(Path(tmp) / "W")}})
            self.assertIn("workshop", hub.ask("help", "small")["answer"].lower())
            self.assertEqual(hub.ask("workshop status", "small")["node"], "workshop")
            self.assertEqual(hub.ask("in 10 minutes check disk space", "small", client="c")["node"], "schedule")


if __name__ == "__main__":
    unittest.main()
