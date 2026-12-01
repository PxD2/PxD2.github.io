# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Chad Peters · PXD2
"""Squawk over LoRa: say it, send a few bytes, hear it on the far side.

    python -m squawk.radio pack "battery at 40 percent"        # show the frame, no radio needed
    python -m squawk.radio send "on my way" [--port COM5]       # over a Meshtastic node on USB
    python -m squawk.radio listen [--port COM5] [--speak]       # print (and speak through Squawk) what arrives

LoRa packets are tiny (Meshtastic carries about 237 bytes of payload) and slow, so Squawk doesn't send words. Both
ends hold the same *book*: numbered sentences, each with the phrasings that mean it and optional number slots
(`pct` 0-100, `n` 0-65535). A spoken line becomes an id plus its numbers, a few bytes on air; the receiver looks the
id up in its copy of the book and says the full sentence. A frame names the book by CRC-32 and is refused if the
books differ, so a mismatch can never be read as the wrong sentence.

Wire format (WRB1, compatible with the open encyc-lex spec):
    "WRB1" | width u8 | book_crc32 u32 | count u16 | count x (id[width] | slot_mask u8 | pct u8? | n u16?)

Books are plain JSON: {"name": ..., "sentences": [{"id": 1, "sentence": "Battery at {pct} percent.",
"keys": ["battery", "battery level"], "slots": ["pct"]}, ...]}. A small general book ships with Squawk
(squawk/books/basic.json); point "radio": {"book": "..."} in the config at your own.

The radio is any Meshtastic node on USB serial (pip install meshtastic). Frames go on the private-app port, so
other Meshtastic apps ignore them.
"""
from __future__ import annotations

import argparse
import json
import math
import re
import struct
import zlib
from pathlib import Path

MAGIC = b"WRB1"
LORA_BYTES = 237
PRIVATE_APP = 256
HERE = Path(__file__).resolve().parent
DEFAULT_BOOK = HERE / "books" / "basic.json"
_NUM_WORDS = {"zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
              "nine": 9, "ten": 10, "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60,
              "seventy": 70, "eighty": 80, "ninety": 90, "hundred": 100}


def norm(s: str) -> str:
    s = s.lower().replace("'", "").replace("’", "")
    return " ".join(re.sub(r"[^a-z0-9\s]+", " ", s).split())


class Book:
    def __init__(self, data: dict):
        self.data = data
        self.name = data.get("name", "book")
        self.by_id = {int(e["id"]): e for e in data["sentences"]}
        raw = json.dumps(data, sort_keys=True, separators=(",", ":")).encode()
        self.crc32 = zlib.crc32(raw) & 0xFFFFFFFF
        self.width = 1 if max(self.by_id, default=0) <= 0xFF else 2 if max(self.by_id) <= 0xFFFF else 4
        self.keys: list[tuple[str, int]] = []
        for e in data["sentences"]:
            for k in list(e.get("keys", [])) + [re.sub(r"\{\w+\}", "", e["sentence"])]:
                k = norm(k)
                if k:
                    self.keys.append((k, int(e["id"])))
        self.keys.sort(key=lambda kv: -len(kv[0]))          # longest phrasing wins

    @classmethod
    def load(cls, path: str | Path | None = None) -> "Book":
        return cls(json.loads(Path(path or DEFAULT_BOOK).read_text(encoding="utf-8")))

    def expand(self, sid: int, slots: dict) -> str:
        out = self.by_id[sid]["sentence"]
        for k in ("pct", "n"):
            out = out.replace("{" + k + "}", str(slots.get(k, 0)))
        return out

    def match(self, text: str) -> tuple[int, dict] | None:
        """Best sentence for a spoken line, with any numbers it carried."""
        t = norm(text)
        sid = next((i for k, i in self.keys if k == t), None)
        if sid is None:
            sid = next((i for k, i in self.keys if f" {k} " in f" {t} "), None)
        if sid is None:
            words = set(t.split())
            best = max(((len(words & set(k.split())) / max(1, len(set(k.split()))), i) for k, i in self.keys),
                       default=(0, None))
            sid = best[1] if best[0] >= 0.6 else None
        if sid is None:
            return None
        nums = [int(x) for x in re.findall(r"\b\d+\b", t)] + [_NUM_WORDS[w] for w in t.split() if w in _NUM_WORDS]
        allowed, slots = self.by_id[sid].get("slots") or [], {}
        if nums:
            if "pct" in allowed:
                slots["pct"] = max(0, min(100, nums[0]))
            elif "n" in allowed:
                slots["n"] = max(0, min(65535, nums[0]))
        return sid, slots


def pack(records: list[tuple[int, dict]], book: Book) -> bytes:
    body = b""
    for sid, slots in records:
        if sid not in book.by_id:
            raise ValueError(f"id {sid} is not in book {book.name}")
        allowed, mask, extra = book.by_id[sid].get("slots") or [], 0, b""
        if "pct" in allowed and "pct" in slots:
            mask |= 1
            extra += bytes([max(0, min(100, int(slots["pct"])))])
        if "n" in allowed and "n" in slots:
            mask |= 2
            extra += struct.pack(">H", max(0, min(65535, int(slots["n"]))))
        body += sid.to_bytes(book.width, "big") + bytes([mask]) + extra
    return MAGIC + bytes([book.width]) + struct.pack(">IH", book.crc32, len(records)) + body


def unpack(frame: bytes, book: Book) -> list[tuple[int, dict]]:
    if frame[:4] != MAGIC or len(frame) < 11:
        raise ValueError("not a Squawk radio frame")
    width = frame[4]
    crc, n = struct.unpack(">IH", frame[5:11])
    if crc != book.crc32:
        raise ValueError("different book on the other end (CRC mismatch); refusing to guess")
    i, out = 11, []
    for _ in range(n):
        sid = int.from_bytes(frame[i:i + width], "big")
        mask = frame[i + width]
        i += width + 1
        slots = {}
        if mask & 1:
            slots["pct"] = frame[i]
            i += 1
        if mask & 2:
            slots["n"] = struct.unpack(">H", frame[i:i + 2])[0]
            i += 2
        out.append((sid, slots))
    return out


def encode_text(text: str, book: Book) -> tuple[bytes, str]:
    """Spoken line -> (frame, what the far side will hear). Raises LookupError if the book has no match."""
    m = book.match(text)
    if not m:
        raise LookupError(f"\"{text}\" isn't in the {book.name} book")
    frame = pack([m], book)
    return frame, book.expand(*m)


def decode_frame(frame: bytes, book: Book) -> str:
    return " ".join(book.expand(sid, slots) for sid, slots in unpack(frame, book))


class MeshLink:
    """A Meshtastic node on USB serial. Needs `pip install meshtastic`."""

    def __init__(self, port: str | None = None, on_text=None, book: Book | None = None):
        try:
            import meshtastic.serial_interface  # noqa: F401
            from pubsub import pub
        except ImportError as e:
            raise RuntimeError("Install the Meshtastic library first: pip install meshtastic") from e
        import meshtastic.serial_interface
        self.book, self.on_text = book or Book.load(), on_text
        self.iface = meshtastic.serial_interface.SerialInterface(devPath=port)
        pub.subscribe(self._rx, "meshtastic.receive")

    def _rx(self, packet, interface=None):
        d = (packet or {}).get("decoded") or {}
        port = d.get("portnum")
        if port not in ("PRIVATE_APP", PRIVATE_APP) or not d.get("payload"):
            return
        try:
            text = decode_frame(bytes(d["payload"]), self.book)
        except ValueError as e:
            text = f"(unreadable frame: {e})"
        if self.on_text:
            self.on_text(text, packet.get("fromId"))

    def send(self, frame: bytes) -> None:
        if len(frame) > LORA_BYTES:
            raise ValueError(f"frame is {len(frame)} bytes; one LoRa packet holds {LORA_BYTES}")
        self.iface.sendData(frame, portNum=PRIVATE_APP)

    def close(self):
        self.iface.close()


def _speak(text: str, hub_url: str) -> None:
    """Say it out loud on this computer, in the Squawk hub's voice (Kokoro on Lemonade)."""
    import base64
    import subprocess
    import sys
    import tempfile
    import urllib.request
    try:
        j = json.loads(urllib.request.urlopen(urllib.request.Request(
            hub_url.rstrip("/") + "/api/speak", data=json.dumps({"text": text}).encode(),
            headers={"Content-Type": "application/json"}), timeout=60).read())
        wav = base64.b64decode(j.get("audio_b64") or "")
    except (OSError, ValueError):
        return
    if not wav:
        return
    if sys.platform == "win32":
        import winsound
        winsound.PlaySound(wav, winsound.SND_MEMORY)
        return
    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as f:
        f.write(wav)
    for player in (["afplay", f.name], ["aplay", "-q", f.name], ["paplay", f.name]):
        try:
            subprocess.run(player, check=True, timeout=120)
            return
        except (OSError, subprocess.SubprocessError):
            continue


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="squawk.radio", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("action", choices=["pack", "send", "listen", "book"])
    ap.add_argument("text", nargs="?")
    ap.add_argument("--book", help="book JSON (default: the basic book that ships with Squawk)")
    ap.add_argument("--port", help="Meshtastic node serial port (found automatically)")
    ap.add_argument("--speak", action="store_true", help="listen: also say each message through Squawk")
    ap.add_argument("--hub", default="http://127.0.0.1:8650")
    a = ap.parse_args(argv)
    book = Book.load(a.book)
    if a.action == "book":
        print(f"{book.name}: {len(book.by_id)} sentences, crc32 {book.crc32:08x}, {book.width}-byte ids")
        for sid, e in sorted(book.by_id.items()):
            print(f"  {sid:>4}  {e['sentence']}")
        return 0
    if a.action in ("pack", "send"):
        if not a.text:
            ap.error("give the words to send")
        try:
            frame, heard = encode_text(a.text, book)
        except LookupError as e:
            print(e)
            return 1
        print(f"{len(frame)} bytes on air ({len(heard.encode())} as text, {math.ceil(len(frame) / LORA_BYTES)} packet): "
              f"{frame.hex()}\nfar side hears: {heard}")
        if a.action == "send":
            link = MeshLink(a.port, book=book)
            link.send(frame)
            link.close()
            print("sent")
        return 0
    import time

    def got(text, who):
        print(f"[{who}] {text}", flush=True)
        if a.speak:
            _speak(text, a.hub)
    link = MeshLink(a.port, on_text=got, book=book)
    print("listening for Squawk radio frames; Ctrl+C to stop")
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        link.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
