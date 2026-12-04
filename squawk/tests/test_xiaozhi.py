# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Chad Peters · PXD2
"""A simulated xiaozhi device (like an AiPi Lite) against the Squawk hub. Run: python -m unittest -v"""
from __future__ import annotations

import base64
import json
import time
import math
import os
import socket
import struct
import threading
import unittest
import urllib.request
from http.server import ThreadingHTTPServer

from squawk import opus, xiaozhi
from squawk.hub import Hub, make_handler
from tests.test_squawk import MockLemonade


def tone(ms: int, rate: int = 16000, amp: int = 8000, hz: int = 440) -> bytes:
    n = rate * ms // 1000
    return b"".join(struct.pack("<h", int(amp * math.sin(2 * math.pi * hz * i / rate))) for i in range(n))


class Device:
    """Minimal WebSocket client speaking the xiaozhi protocol."""

    def __init__(self, port: int, token: str = "dev-token", device_id: str = "aa:bb:cc:dd:ee:ff", version: int = 1):
        self.version = version
        self.s = socket.create_connection(("127.0.0.1", port), timeout=10)
        key = base64.b64encode(os.urandom(16)).decode()
        req = (f"GET /xiaozhi/v1/ HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
               f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\nAuthorization: Bearer {token}\r\n"
               f"Protocol-Version: {version}\r\nDevice-Id: {device_id}\r\nClient-Id: test\r\n\r\n")
        self.s.sendall(req.encode())
        self.f = self.s.makefile("rb")
        self.status = self.f.readline().decode()
        while self.f.readline() not in (b"\r\n", b""):
            pass

    def _send(self, op: int, data: bytes):
        mask = os.urandom(4)
        n = len(data)
        head = bytes([0x80 | op]) + (bytes([0x80 | n]) if n < 126 else bytes([0x80 | 126]) + struct.pack(">H", n))
        self.s.sendall(head + mask + bytes(c ^ mask[i % 4] for i, c in enumerate(data)))

    def send_json(self, o):
        self._send(1, json.dumps(o).encode())

    def send_audio(self, pkt: bytes):
        self._send(2, xiaozhi.pack_audio(pkt, self.version))

    def recv(self):
        b1, b2 = self.f.read(2)
        n = b2 & 0x7F
        if n == 126:
            n = struct.unpack(">H", self.f.read(2))[0]
        elif n == 127:
            n = struct.unpack(">Q", self.f.read(8))[0]
        data = self.f.read(n)
        return (b1 & 0x0F), data

    def until_tts_stop(self):
        msgs, frames = [], []
        while True:
            op, d = self.recv()
            if op == 1:
                m = json.loads(d)
                msgs.append(m)
                if m.get("type") == "tts" and m.get("state") == "stop":
                    return msgs, frames
            elif op == 2:
                frames.append(xiaozhi.unpack_audio(d, self.version))

    def close(self):
        self.s.close()


@unittest.skipUnless(opus.available(), "libopus not installed")
class XiaozhiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.lem = MockLemonade(["Qwen3-1.7B-GGUF", "Whisper-Base", "kokoro-v1"], "edge")
        cls.hub = Hub({"nodes": [{"name": "edge", "url": cls.lem.url}], "xiaozhi": {"token": "dev-token"}})
        cls.hub.fleet.refresh()
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(cls.hub))
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.port = cls.srv.server_address[1]

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown(); cls.srv.server_close(); cls.lem.close()

    def talk(self, dev: Device, mode: str, audio: bytes):
        dev.send_json({"type": "hello", "version": dev.version, "transport": "websocket",
                       "audio_params": {"format": "opus", "sample_rate": 16000, "channels": 1, "frame_duration": 60}})
        op, d = dev.recv()
        hello = json.loads(d)
        self.assertEqual((hello["type"], hello["audio_params"]["sample_rate"]), ("hello", 24000))
        dev.send_json({"type": "listen", "state": "start", "mode": mode})
        enc = opus.Encoder(16000, 1, 60)
        for pkt in enc.encode_frames(audio):
            dev.send_audio(pkt)
        if mode == "manual":
            dev.send_json({"type": "listen", "state": "stop"})
        return dev.until_tts_stop()

    def check_reply(self, msgs, frames):
        types = [(m["type"], m.get("state")) for m in msgs]
        self.assertIn(("stt", None), types)
        self.assertIn(("tts", "sentence_start"), types)
        stt = next(m for m in msgs if m["type"] == "stt")
        self.assertEqual(stt["text"], "what is the battery level")
        said = next(m for m in msgs if m.get("state") == "sentence_start")["text"]
        self.assertTrue(said.startswith("edge:"))
        self.assertTrue(frames)
        dec = opus.Decoder(24000)
        self.assertEqual(len(dec.decode(frames[0])), 24000 * 60 // 1000 * 2)   # one 60 ms frame at 24 kHz

    def test_ota_points_device_at_hub(self):
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}/xiaozhi/ota/",
                                     data=json.dumps({"application": {"version": "2.0.4"}}).encode(),
                                     headers={"Device-Id": "aa:bb:cc:dd:ee:ff"})
        j = json.loads(urllib.request.urlopen(req, timeout=5).read())
        self.assertEqual(j["websocket"]["url"], f"ws://127.0.0.1:{self.port}/xiaozhi/v1/")
        self.assertEqual(j["firmware"]["version"], "2.0.4")      # same version: no firmware download
        self.assertNotIn("activation", j)

    def test_push_to_talk(self):
        dev = Device(self.port)
        self.assertTrue(dev.status.startswith("HTTP/1.1 101"), dev.status)   # devices reject HTTP/1.0
        try:
            self.check_reply(*self.talk(dev, "manual", tone(900)))
        finally:
            dev.close()

    def test_hands_free_vad(self):
        dev = Device(self.port)
        try:
            self.check_reply(*self.talk(dev, "auto", tone(240, amp=50) + tone(900) + tone(1200, amp=0)))
        finally:
            dev.close()

    def test_binary_protocol_v3(self):
        dev = Device(self.port, version=3)
        try:
            self.check_reply(*self.talk(dev, "manual", tone(900)))
        finally:
            dev.close()

    def test_wrong_token_refused(self):
        dev = Device(self.port, token="nope")
        try:
            self.assertIn("401", dev.status)
        finally:
            dev.close()

    def test_framing_round_trip(self):
        for v in (1, 2, 3):
            self.assertEqual(xiaozhi.unpack_audio(xiaozhi.pack_audio(b"abc", v, 120), v), b"abc")


class FloatWavTests(unittest.TestCase):
    def test_kokoro_float_wav_with_streamed_length(self):
        import array as _a
        from squawk.xiaozhi import wav_to_pcm
        f = _a.array("f", [0.0, 0.5, -0.5, 1.0] * 600)            # 2,400 samples at 24 kHz
        data = f.tobytes()
        fmt = struct.pack("<HHIIHH", 3, 1, 24000, 96000, 4, 32)
        wav = b"RIFF" + struct.pack("<I", 0xFFFFFFFF) + b"WAVE" + b"fmt " + struct.pack("<I", 16) + fmt \
            + b"data" + struct.pack("<I", 0xFFFFFFFF) + data
        pcm = wav_to_pcm(wav, 24000)
        self.assertEqual(len(pcm), 2400 * 2)
        self.assertEqual(struct.unpack("<4h", pcm[:8]), (0, 16383, -16383, 32767))


class LoudTests(unittest.TestCase):
    def test_quiet_speech_is_raised_not_clipped(self):
        from squawk.xiaozhi import loud
        q = struct.pack("<4h", 0, 5000, -10000, 2500)
        out = struct.unpack("<4h", loud(q, 0.95))
        self.assertEqual(max(abs(x) for x in out), int(10000 * (0.95 * 32767 / 10000)))
        full = struct.pack("<2h", 32000, -32000)
        self.assertEqual(loud(full), full)                      # already loud: untouched


@unittest.skipUnless(opus.available(), "libopus not installed")
class RadioStyleTests(unittest.TestCase):
    def test_name_then_over_then_answer_ending_over_then_close(self):
        from squawk.xiaozhi import Session
        sent, closed = [], []

        class WS:
            def send_text(self, s): sent.append(json.loads(s))
            def send_binary(self, b): pass
            def close(self): closed.append(1)

        class Hub:
            persona = {"prompt": "x", "wake_words": ["k9"], "over_word": "over", "sign_off": "Over.", "over_timeout": 5}
            xz = {}
            heard = iter(["what time is it", "K9, check the disk", "and the GPU, over"])
            def transcribe(self, wav): return {"transcript": next(self.heard)}
            def ask(self, text, tier, mode, client=""): self.asked = text; return {"answer": "Both look fine."}
            def speak(self, text): return None

        h = Hub()
        sess = Session(h, WS(), "dev", "small", "persona")
        sess.respond_radio(b"", h.persona)                 # not addressed: ignored
        self.assertEqual(sess.radio_text, [])
        sess.respond_radio(b"", h.persona)                 # "K9, ..." starts a message, no answer yet
        self.assertEqual(sess.radio_text, ["check the disk"])
        sess.respond_radio(b"", h.persona)                 # "..., over" -> answer
        for _ in range(50):
            if closed:
                break
            time.sleep(0.05)
        self.assertEqual(h.asked, "check the disk and the GPU")
        said = [m["text"] for m in sent if m.get("state") == "sentence_start"]
        self.assertEqual(said, ["Both look fine. Over."])
        self.assertEqual(closed, [1])                       # back to waiting for the wake word


    def test_long_message_is_not_cut_while_still_talking(self):
        from squawk.xiaozhi import Session
        sent, closed = [], []

        class WS:
            def send_text(self, s): sent.append(json.loads(s))
            def send_binary(self, b): pass
            def close(self): closed.append(1)

        class Hub:
            persona = {"prompt": "x", "wake_words": ["k9"], "over_word": "over", "sign_off": "Over.", "over_timeout": 0.2}
            xz = {}
            heard = iter(["K9, I need a plan for the map", "with three patrol routes, over"])
            asked = None
            def transcribe(self, wav): return {"transcript": next(self.heard)}
            def ask(self, text, tier, mode, client=""): self.asked = text; return {"answer": "Got it."}
            def speak(self, text): return None

        h = Hub()
        sess = Session(h, WS(), "dev", "small", "persona")
        sess.respond_radio(b"", h.persona)                 # first piece, then a long pause while still talking
        sess.vad.speaking = True
        sess.radio_hold = True                             # what on_audio does when speech starts again
        time.sleep(0.4)                                    # the quiet-spell clock runs out mid-sentence
        self.assertIsNone(h.asked)                         # ...and must not answer half a message
        sess.vad.speaking = False
        sess.respond_radio(b"", h.persona)                 # the rest, ending in "over"
        for _ in range(50):
            if closed:
                break
            time.sleep(0.05)
        self.assertEqual(h.asked.lower(), "i need a plan for the map with three patrol routes")


if __name__ == "__main__":
    unittest.main()
