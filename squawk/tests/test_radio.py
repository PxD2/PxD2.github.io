# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Chad Peters · PXD2
"""Squawk over LoRa: book matching, frame round trip, refusal on a different book, packet size."""
from __future__ import annotations

import copy
import unittest

from squawk import radio as R


class RadioTests(unittest.TestCase):
    def setUp(self):
        self.book = R.Book.load()

    def test_spoken_lines_become_a_few_bytes(self):
        frame, heard = R.encode_text("Battery at 40 percent", self.book)
        self.assertEqual(heard, "Battery at 40 percent.")
        self.assertEqual(len(frame), 14)                       # 11 header + id + mask + pct
        self.assertEqual(R.decode_frame(frame, self.book), heard)
        frame, heard = R.encode_text("we'll be there in twenty minutes", self.book)
        self.assertEqual(heard, "20 minutes out.")
        frame, heard = R.encode_text("copy that", self.book)
        self.assertEqual((heard, len(frame)), ("Copy that.", 13))

    def test_unknown_lines_are_not_guessed(self):
        with self.assertRaises(LookupError):
            R.encode_text("the quick brown fox jumps over the lazy dog", self.book)

    def test_a_different_book_is_refused(self):
        frame, _ = R.encode_text("on my way", self.book)
        other = copy.deepcopy(self.book.data)
        other["sentences"][3]["sentence"] = "Not coming."
        with self.assertRaises(ValueError):
            R.decode_frame(frame, R.Book(other))

    def test_many_messages_fit_one_packet(self):
        recs = [(1, {}), (6, {"pct": 88}), (10, {"n": 12}), (7, {})] * 10
        frame = R.pack(recs, self.book)
        self.assertLessEqual(len(frame), R.LORA_BYTES)
        self.assertEqual(R.unpack(frame, self.book), recs)


if __name__ == "__main__":
    unittest.main()
