# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Chad Peters · PXD2
"""The Lemonade Stand (zero-config pooling) and the look-it-up sandbox reader."""
from __future__ import annotations

import json
import time
import unittest
from unittest import mock

from squawk import lookup as LK
from squawk import stand as ST
from squawk.hub import Hub
from squawk.nodes import Node
from tests.test_squawk import MockLemonade

CODE = "ABCD-2345"


class StandTests(unittest.TestCase):
    def test_codes_are_readable(self):
        c = ST.new_code()
        self.assertRegex(c, r"^[A-HJ-NP-Z2-9]{4}-[A-HJ-NP-Z2-9]{4}$")
        self.assertEqual(ST.norm("abcd 2345"), "ABCD2345")

    def test_signed_beacon_is_read_with_the_senders_address(self):
        b = ST.make_beacon(CODE, "base2")
        out = ST.read_beacon("abcd2345", b, "192.168.1.20")          # code typed loosely still matches
        self.assertEqual(out, {"name": "base2", "url": "http://192.168.1.20:13305/api/v1"})

    def test_wrong_code_stale_or_tampered_beacons_are_ignored(self):
        b = ST.make_beacon(CODE, "base2")
        self.assertIsNone(ST.read_beacon("WXYZ-9999", b, "192.168.1.20"))
        old = ST.make_beacon(CODE, "base2", now=time.time() - 600)
        self.assertIsNone(ST.read_beacon(CODE, old, "192.168.1.20"))
        j = json.loads(b); j["port"] = 22                              # changed after signing
        self.assertIsNone(ST.read_beacon(CODE, json.dumps(j).encode(), "192.168.1.20"))
        self.assertIsNone(ST.read_beacon(CODE, b"not json", "192.168.1.20"))

    def test_only_private_senders_join(self):
        b = ST.make_beacon(CODE, "x")
        self.assertIsNone(ST.read_beacon(CODE, b, "8.8.8.8"))
        self.assertIsNone(ST.read_beacon(CODE, b, "169.254.1.1"))
        self.assertIsNotNone(ST.read_beacon(CODE, b, "10.0.0.5"))

    def test_bad_paths_are_refused_even_when_signed(self):
        for path in ("api/v1", "/api v1", "/x?y=1", "/a@b"):
            self.assertIsNone(ST.read_beacon(CODE, ST.make_beacon(CODE, "x", path=path), "10.0.0.5"), path)

    def test_listener_adds_a_new_box_to_the_fleet(self):
        lem = MockLemonade(["Qwen3-8B-GGUF"], "joined")
        try:
            hub = Hub({"nodes": []})
            port = int(lem.url.split(":")[2].split("/")[0])
            lis = ST.Listener(hub, CODE)
            got = lis.heard(ST.make_beacon(CODE, "base2", port=port), "127.0.0.1")
            self.assertIsNotNone(got)
            self.assertEqual([n.name for n in hub.fleet.nodes], ["base2"])
            hub.fleet.refresh()
            self.assertTrue(hub.fleet.nodes[0].alive)
            lis.heard(ST.make_beacon(CODE, "base2", port=port), "127.0.0.1")   # repeats don't duplicate
            self.assertEqual(len(hub.fleet.nodes), 1)
            self.assertEqual(lis.summary()["members"][0]["name"], "base2")
        finally:
            lem.close()


def _chat_returning(texts):
    it = iter(texts)

    def chat(self, model, msgs, max_tokens=1024, temperature=0.3):
        return {"text": next(it), "model": model, "seconds": 0.1, "completion_tokens": 5, "tokens_per_second": 50}
    return chat


SOURCES = [{"title": "Humphreys Peak", "url": "https://en.wikipedia.org/wiki/Humphreys_Peak",
            "text": "Humphreys Peak is the highest natural point in the U.S. state of Arizona, at 12,633 feet."}]


class StragglerTests(unittest.TestCase):
    def test_a_stuck_machine_does_not_hold_the_answer(self):
        h = Hub({"nodes": [], "straggler_grace": 0.3})
        a = Node("base1", "http://127.0.0.1:9/api/v1"); a.alive = True; a.models = ["Qwen3-8B-GGUF"]
        b = Node("base2", "http://127.0.0.2:9/api/v1"); b.alive = True; b.models = ["Qwen3-8B-GGUF"]
        h.fleet.nodes = [a, b]

        def chat(self, model, msgs, max_tokens=1024, temperature=0.3):
            if "127.0.0.2" in self.base:
                time.sleep(3)                  # base2 hangs
            return {"text": "Canberra.", "model": model, "seconds": 0.05, "completion_tokens": 3, "tokens_per_second": 60}
        t0 = time.time()
        with mock.patch("squawk.lemonade.Lemonade.chat", chat):
            out = h.ask("What is the capital of Australia?")
        self.assertLess(time.time() - t0, 2.0)
        self.assertEqual(out["answer"], "Canberra.")
        self.assertEqual(out["nodes_used"], ["base1"])


class LookupTests(unittest.TestCase):
    def test_reader_only_opens_allowlisted_https(self):
        self.assertEqual(LK.check_url("https://en.wikipedia.org/w/api.php?x=1"), "en.wikipedia.org")
        for bad in ("http://en.wikipedia.org/", "https://evil.example/", "https://en.wikipedia.org.evil.example/",
                    "https://user:pw@en.wikipedia.org/", "https://en.wikipedia.org:8443/", "file:///etc/passwd"):
            with self.assertRaises(LK.LookupError_, msg=bad):
                LK.check_url(bad)

    def test_redirects_off_the_allowlist_are_blocked(self):
        g = LK._Guard(LK.DEFAULT_ALLOW)
        with self.assertRaises(LK.LookupError_):
            g.redirect_request(None, None, 302, "", {}, "https://evil.example/x")

    def test_text_of_drops_scripts(self):
        self.assertEqual(LK.text_of("<p>Hi <b>there</b></p><script>steal()</script>&amp; bye"), "Hi there & bye")

    def test_candidates_are_the_names_the_tries_proposed(self):
        tries = ["I'm not completely sure, but the tallest mountain in Arizona is Mount Humphreys, part of the San Francisco Peaks.",
                 "The tallest mountain in Arizona is Mount Graham, in the Pinaleno Mountains.",
                 "Humphreys Peak is the tallest."]
        self.assertEqual(LK.candidates(tries, "What is the tallest mountain in Arizona?"),
                         ["Mount Humphreys", "Mount Graham", "Humphreys Peak"])

    def test_superlative_variant(self):
        self.assertEqual(LK.superlative_variant("tallest mountain Arizona"), "highest point Arizona")
        self.assertEqual(LK.superlative_variant("capital Australia"), "")

    def test_keywords_make_a_search(self):
        self.assertEqual(LK.keywords("What is the tallest mountain in Arizona?"), "tallest mountain Arizona")
        self.assertEqual(LK.keywords("Who wrote Pride and Prejudice?"), "wrote Pride Prejudice")

    def test_lookup_phrases(self):
        for t in ("look it up", "Look that up.", "check that", "show me the results", "search it"):
            self.assertTrue(LK.ASK_FOR_LOOKUP.match(t), t)
        self.assertFalse(LK.ASK_FOR_LOOKUP.match("look at this mountain"))
        self.assertEqual(LK.LOOKUP_PREFIX.match("look up the tallest mountain in Arizona").group("q"),
                         "the tallest mountain in Arizona")

    def _hub(self, mode):
        h = Hub({"nodes": [], "lookup": mode})
        n = Node("base1", "http://127.0.0.1:9/api/v1"); n.alive = True; n.models = ["Qwen3-8B-GGUF"]
        h.fleet.nodes = [n]
        return h

    def test_disagreement_offers_a_lookup_then_follows_up_with_a_source(self):
        h = self._hub("ask")
        with mock.patch("squawk.lemonade.Lemonade.chat", _chat_returning(
                ["Mount Graham, in the Pinalenos.", "Humphreys Peak, 12,633 feet.", "Mount Lemmon near Tucson.",
                 "highest point Arizona", "Humphreys Peak is the tallest, at 12,633 feet (source: Humphreys Peak)."])), \
             mock.patch("squawk.lookup.wikipedia", return_value=SOURCES) as wp:
            first = h.ask("What is the tallest mountain in Arizona?")
            self.assertIn("not completely sure", first["answer"])
            self.assertIn("look it up", first["answer"])
            self.assertFalse(wp.called)
            second = h.ask("look it up")
        wp.assert_called_once()
        q = wp.call_args[0][0]
        self.assertEqual(sorted(q[:3]), ["Humphreys Peak", "Mount Graham", "Mount Lemmon"])   # tries run in parallel
        self.assertEqual(q[3:], ["highest point Arizona", "tallest mountain Arizona"])     # model query, keywords, variant (deduped)
        self.assertTrue(second["looked_up"])
        self.assertIn("Humphreys", second["answer"])
        self.assertEqual(second["sources"][0]["url"], "https://en.wikipedia.org/wiki/Humphreys_Peak")

    def test_auto_mode_follows_up_on_its_own(self):
        h = self._hub("auto")
        with mock.patch("squawk.lemonade.Lemonade.chat", _chat_returning(
                ["Mount Graham.", "Humphreys Peak.", "Mount Lemmon.", "highest point Arizona", "Humphreys Peak (source: Humphreys Peak)."])), \
             mock.patch("squawk.lookup.wikipedia", return_value=SOURCES):
            out = h.ask("What is the tallest mountain in Arizona?")
        self.assertTrue(out.get("followed_up"))
        self.assertIn("Humphreys", out["answer"])

    def test_agreement_needs_no_lookup_and_off_means_off(self):
        h = self._hub("off")
        with mock.patch("squawk.lemonade.Lemonade.chat", _chat_returning(["Canberra."] * 3)), \
             mock.patch("squawk.lookup.wikipedia") as wp:
            out = h.ask("What is the capital of Australia?")
        self.assertEqual(out["answer"], "Canberra.")
        wp.assert_not_called()

    def test_unreachable_source_is_said_plainly(self):
        h = self._hub("ask")
        with mock.patch("squawk.lookup.wikipedia", side_effect=OSError("offline")):
            out = h.ask("look up the tallest mountain in Arizona")
        self.assertIn("couldn't reach a source", out["answer"])

    def test_verify_checks_even_a_unanimous_answer_and_remembers_it(self):
        import tempfile, os
        from squawk.lookup import FactMemory
        h = self._hub("verify")
        path = os.path.join(tempfile.mkdtemp(), "facts.json")
        h.facts = FactMemory(path)
        with mock.patch("squawk.lemonade.Lemonade.chat", _chat_returning(
                ["Mount Hayden."] * 3 + ["highest point Arizona", "Humphreys Peak (source: Humphreys Peak)."])), \
             mock.patch("squawk.lookup.wikipedia", return_value=SOURCES):
            out = h.ask("What is the tallest mountain in Arizona?")
        self.assertTrue(out["confirmed"])            # a shared mistake is caught by the source
        self.assertIn("Humphreys", out["answer"])
        again = FactMemory(path).get("what is the TALLEST mountain in Arizona")   # saved to disk, key ignores case
        self.assertIn("Humphreys", again["answer"])
        with mock.patch("squawk.lemonade.Lemonade.chat", side_effect=AssertionError("no model needed")):
            out2 = h.ask("What is the tallest mountain in Arizona?")
        self.assertTrue(out2["remembered"])
        self.assertEqual(out2["sources"][0]["title"], "Humphreys Peak")

    def test_verify_falls_back_to_the_vote_when_no_source_settles_it(self):
        h = self._hub("verify")
        with mock.patch("squawk.lemonade.Lemonade.chat", _chat_returning(
                ["Canberra."] * 3 + ["capital Australia", "I couldn't confirm that from my sources."])), \
             mock.patch("squawk.lookup.wikipedia", return_value=SOURCES):
            out = h.ask("What is the capital of Australia?")
        self.assertEqual(out["answer"], "Canberra.")


if __name__ == "__main__":
    unittest.main()
