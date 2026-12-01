# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Chad Peters · PXD2
"""Bridge for devices running the open-source xiaozhi-esp32 firmware (AiPi Lite and many other ESP32-S3 boards).

The device boots, asks the hub's OTA address where to connect, then opens a WebSocket and streams Opus audio.
Squawk answers with its own pipeline: Lemonade speech-to-text, jobs or chat on the best node, Lemonade
text-to-speech, streamed back as Opus. Nothing goes to any vendor cloud.

Point the device at:  http://<hub-host>:<port>/xiaozhi/ota/
"""
from __future__ import annotations

import array
import io
import json
import math
import struct
import threading
import time
import uuid
import wave

from . import opus
from .ws import BINARY, TEXT, Closed, WebSocket

UP_RATE, DOWN_RATE, FRAME_MS = 16000, 24000, 60


# ---------- OTA: tell the device where the WebSocket is ----------
def ota_response(host: str, body: bytes, token: str) -> dict:
    try:
        info = json.loads(body or b"{}")
    except json.JSONDecodeError:
        info = {}
    current = ((info.get("application") or {}).get("version")) or "0.0.0"
    return {
        "server_time": {"timestamp": int(time.time() * 1000), "timezone_offset": -time.timezone // 60},
        "firmware": {"version": current, "url": ""},          # same version: the device does not update
        "websocket": {"url": f"ws://{host}/xiaozhi/v1/", "token": token, "version": 1},
    }


# ---------- binary framing (protocol versions 1, 2, 3) ----------
def unpack_audio(data: bytes, version: int) -> bytes | None:
    if version == 2:
        if len(data) < 16:
            return None
        _v, typ, _r, _ts, size = struct.unpack(">HHIII", data[:16])
        return data[16:16 + size] if typ == 0 else None
    if version == 3:
        if len(data) < 4:
            return None
        typ, _r, size = struct.unpack(">BBH", data[:4])
        return data[4:4 + size] if typ == 0 else None
    return data


def pack_audio(payload: bytes, version: int, ts_ms: int = 0) -> bytes:
    if version == 2:
        return struct.pack(">HHIII", 2, 0, 0, ts_ms & 0xFFFFFFFF, len(payload)) + payload
    if version == 3:
        return struct.pack(">BBH", 0, 0, len(payload)) + payload
    return payload


# ---------- audio helpers ----------
def rms(pcm16: bytes) -> float:
    a = array.array("h")
    a.frombytes(pcm16[: len(pcm16) // 2 * 2])
    return math.sqrt(sum(x * x for x in a) / len(a)) if a else 0.0


def to_wav(pcm16: bytes, rate: int) -> bytes:
    buf = io.BytesIO()
    w = wave.open(buf, "wb")
    w.setnchannels(1)
    w.setsampwidth(2)
    w.setframerate(rate)
    w.writeframes(pcm16)
    w.close()
    return buf.getvalue()


def wav_to_pcm(wav_bytes: bytes, rate: int) -> bytes:
    """Any WAV Lemonade or a browser makes (16-bit PCM or 32-bit float, mono or stereo, including streamed files
    whose length field is 0xFFFFFFFF) to mono 16-bit PCM at `rate`. Kokoro on Lemonade sends 32-bit float."""
    if wav_bytes[:4] != b"RIFF" or wav_bytes[8:12] != b"WAVE":
        raise ValueError("not a WAV file")
    i, fmt, ch, src, bits, data = 12, None, 1, rate, 16, b""
    while i + 8 <= len(wav_bytes):
        cid, size = wav_bytes[i:i + 4], struct.unpack("<I", wav_bytes[i + 4:i + 8])[0]
        body = wav_bytes[i + 8:] if size == 0xFFFFFFFF else wav_bytes[i + 8:i + 8 + size]
        if cid == b"fmt ":
            fmt, ch, src = struct.unpack("<HHI", body[:8])
            bits = struct.unpack("<H", body[14:16])[0]
            if fmt == 0xFFFE and len(body) >= 26:          # WAVE_FORMAT_EXTENSIBLE: real format in the GUID
                fmt = struct.unpack("<H", body[24:26])[0]
        elif cid == b"data":
            data = body
            break
        i += 8 + size + (size & 1)
    if fmt == 1 and bits == 16:
        a = array.array("h")
        a.frombytes(data[: len(data) // 2 * 2])
    elif fmt == 3 and bits == 32:
        f = array.array("f")
        f.frombytes(data[: len(data) // 4 * 4])
        a = array.array("h", (max(-32768, min(32767, int(x * 32767))) for x in f))
    else:
        raise ValueError(f"unsupported WAV (format {fmt}, {bits}-bit)")
    if ch == 2:
        a = array.array("h", ((a[i] + a[i + 1]) // 2 for i in range(0, len(a) - 1, 2)))
    return opus.resample(a.tobytes(), src, rate)


def loud(pcm: bytes, peak: float = 0.95) -> bytes:
    """Raise quiet speech so its loudest sample reaches `peak` of full scale (never lowers, never clips)."""
    a = array.array("h")
    a.frombytes(pcm[: len(pcm) // 2 * 2])
    top = max((abs(x) for x in a), default=0)
    if top == 0:
        return pcm
    g = min(8.0, peak * 32767 / top)
    if g <= 1.0:
        return pcm
    return array.array("h", (max(-32768, min(32767, int(x * g))) for x in a)).tobytes()


def sentences(text: str, short: int = 40) -> list[str]:
    """Split for speaking; tiny pieces ride along with the next so the voice doesn't stutter."""
    import re as _re
    raw = [p.strip() for p in _re.split(r"(?<=[.!?])\s+", (text or "").strip()) if p.strip()]
    out = []
    for p in raw:
        if out and len(out[-1]) < short:
            out[-1] = f"{out[-1]} {p}"
        else:
            out.append(p)
    return out


def addressed_or_none(text: str, names):
    if not names:
        return text
    from .hub import addressed
    return addressed(text, names)


def ends_with_over(text: str, word: str = "over") -> tuple[bool, str]:
    """("..., over." -> True, "...") ; also "over and out"."""
    t = text.strip().rstrip(".!?, ")
    for w in (f"{word} and out", word):
        if t.lower() == w:
            return True, ""
        if t.lower().endswith(" " + w) or t.lower().endswith("," + w):
            return True, t[: -len(w)].rstrip(" ,.")
    return False, text.strip()


class Vad:
    """Energy endpointing for hands-free mode: speech starts above the noise floor, ends after a pause."""

    def __init__(self, frame_ms: int = FRAME_MS, end_silence_ms: int = 800, min_speech_ms: int = 300):
        self.noise, self.speaking, self.silence, self.speech = 200.0, False, 0, 0
        self.frame_ms, self.end, self.min = frame_ms, end_silence_ms, min_speech_ms

    def push(self, pcm: bytes) -> bool:
        """Feed one frame. Returns True when an utterance just ended."""
        e = rms(pcm)
        if not self.speaking:
            self.noise = 0.95 * self.noise + 0.05 * e
            if e > max(self.noise * 3, 300):
                self.speaking, self.speech, self.silence = True, self.frame_ms, 0
            return False
        self.speech += self.frame_ms
        self.silence = self.silence + self.frame_ms if e < max(self.noise * 2, 250) else 0
        if self.silence >= self.end:
            done = self.speech - self.silence >= self.min
            self.speaking, self.silence, self.speech = False, 0, 0
            return done
        return False


# ---------- one device session ----------
class Session:
    def __init__(self, hub, ws: WebSocket, device_id: str, tier: str = "medium", mode: str = "assist"):
        self.hub, self.ws, self.device = hub, ws, device_id or "xiaozhi"
        self.tier, self.mode = tier, mode
        self.version = 1
        self.session_id = uuid.uuid4().hex
        self.dec = opus.Decoder(UP_RATE)
        self.enc = opus.Encoder(DOWN_RATE, 1, FRAME_MS)
        self.listening, self.listen_mode = False, "manual"
        self.pcm = bytearray()
        self.vad = Vad()
        self.abort = threading.Event()
        self.busy = threading.Lock()
        self.last_addressed = time.monotonic()
        self.radio_text: list[str] = []
        self.radio_timer = None

    def send(self, obj: dict):
        self.ws.send_text(json.dumps({"session_id": self.session_id, **obj}))

    def run(self):
        try:
            while True:
                op, data = self.ws.recv()
                if op == TEXT:
                    self.on_json(json.loads(data or b"{}"))
                elif op == BINARY:
                    self.on_audio(data)
        except (Closed, json.JSONDecodeError):
            pass
        finally:
            self.abort.set()
            self.ws.close()

    def on_json(self, m: dict):
        t = m.get("type")
        if t == "hello":
            self.version = int(m.get("version", 1) or 1)
            self.send({"type": "hello", "transport": "websocket",
                       "audio_params": {"format": "opus", "sample_rate": DOWN_RATE, "channels": 1, "frame_duration": FRAME_MS}})
            news = self.hub.relay_news() if getattr(self.hub, "relay", None) else ""
            if news:                                          # answers that arrived while the handheld slept
                threading.Thread(target=self.say, args=(news,), daemon=True).start()
            vol = self.hub.xz.get("volume")
            if vol is not None and (m.get("features") or {}).get("mcp"):   # the firmware's own speaker volume, 0-100
                self.send({"type": "mcp", "payload": {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
                    "name": "self.audio_speaker.set_volume", "arguments": {"volume": max(0, min(100, int(vol)))}}}})
        elif t == "listen":
            st = m.get("state")
            if st == "start":
                self.listening, self.listen_mode = True, m.get("mode", "manual")
                self.pcm.clear()
                self.vad = Vad()
            elif st == "stop" and self.listening:
                self.listening = False
                self.finish()
        elif t == "abort":
            self.abort.set()

    def on_audio(self, data: bytes):
        if not self.listening:
            return
        pkt = unpack_audio(data, self.version)
        if not pkt:
            return
        try:
            pcm = self.dec.decode(pkt)
        except ValueError:
            return
        self.pcm += pcm
        if len(self.pcm) > UP_RATE * 2 * 30:             # cap one utterance at 30 s
            self.pcm = self.pcm[-UP_RATE * 2 * 30:]
        if self.listen_mode != "manual" and self.vad.push(pcm):
            self.finish()

    def finish(self):
        audio, self.pcm = bytes(self.pcm), bytearray()
        if len(audio) < UP_RATE * 2 * 0.3:              # under 0.3 s: ignore
            return
        threading.Thread(target=self.respond, args=(to_wav(audio, UP_RATE),), daemon=True).start()

    def respond(self, wav: bytes):
        persona = (self.hub.persona or {}) if self.mode == "persona" else {}
        if persona.get("over_word"):
            return self.respond_radio(wav, persona)
        if not self.busy.acquire(blocking=False):
            return
        try:
            self.abort.clear()
            try:
                wake = persona.get("wake_words")
                out, speech = self.hub.voice(wav, self.tier, self.mode, speak=False, client=self.device, wake=wake)
            except Exception as e:  # noqa: BLE001 - a dropped fleet must not kill the device session
                out, speech = {"transcript": "", "answer": "Squawk can't reach a model right now."}, None
                self.hub_error = str(e)
            if out.get("ignored"):                       # not addressed: stay quiet, and sleep after a while
                if time.monotonic() - self.last_addressed > float(persona.get("sleep_after", 45)):
                    self.ws.close()                      # the handheld goes back to waiting for its wake word
                return
            self.last_addressed = time.monotonic()
            self.reply(out, speech)
        except Closed:
            pass
        finally:
            self.busy.release()

    def reply(self, out: dict, speech: bytes | None = None):
        if out.get("transcript"):
            self.send({"type": "stt", "text": out["transcript"]})
        self.send({"type": "llm", "emotion": "neutral", "text": "🙂"})
        self.send({"type": "tts", "state": "start"})
        text = out.get("answer", "")
        if speech is not None:
            self.send({"type": "tts", "state": "sentence_start", "text": text})
            try:
                self.stream(wav_to_pcm(speech, DOWN_RATE))
            except (ValueError, RuntimeError) as e:       # bad audio must not leave the device waiting
                self.hub_error = f"voice: {e}"
        else:
            self.speak_pipelined(text)
        self.send({"type": "tts", "state": "stop"})

    def speak_pipelined(self, text: str):
        """Voice the next sentence while the current one plays: the first words come out sooner."""
        parts = sentences(text)
        if not parts:
            return
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=2) as ex:
            futs = [ex.submit(self.hub.speak, p) for p in parts[:2]]
            for i, part in enumerate(parts):
                if i + 2 < len(parts):
                    futs.append(ex.submit(self.hub.speak, parts[i + 2]))
                if self.abort.is_set():
                    return
                self.send({"type": "tts", "state": "sentence_start", "text": part})
                try:
                    audio = futs[i].result()
                    if audio:
                        self.stream(wav_to_pcm(audio, DOWN_RATE))
                except (ValueError, RuntimeError) as e:
                    self.hub_error = f"voice: {e}"

    # ---- radio style: call by name, talk until "over", hear the answer ending "Over.", back to the wake word
    def respond_radio(self, wav: bytes, persona: dict):
        try:
            heard = self.hub.transcribe(wav)["transcript"].strip()
        except Exception:  # noqa: BLE001
            return
        if not heard:
            return
        with self.busy:
            if not self.radio_text:                      # a new message must start with the name
                rest = addressed_or_none(heard, persona.get("wake_words"))
                if rest is None:
                    if time.monotonic() - self.last_addressed > float(persona.get("sleep_after", 45)):
                        self.ws.close()
                    return
                heard = rest
            self.last_addressed = time.monotonic()
            done, heard = ends_with_over(heard, persona["over_word"])
            if heard:
                self.radio_text.append(heard)
            if self.radio_timer:
                self.radio_timer.cancel()
            if done:
                threading.Thread(target=self.answer_radio, args=(persona,), daemon=True).start()
            else:                                        # forgot "over": answer after a quiet spell anyway
                self.radio_timer = threading.Timer(float(persona.get("over_timeout", 12)), self.answer_radio, (persona,))
                self.radio_timer.daemon = True
                self.radio_timer.start()

    def answer_radio(self, persona: dict):
        with self.busy:
            text, self.radio_text = " ".join(self.radio_text).strip(), []
            self.radio_timer = None
        try:
            out = self.hub.ask(text or "Yes?", self.tier, self.mode, client=self.device)
            ans = (out.get("answer") or "").rstrip()
            sign = persona.get("sign_off", "Over.")
            if sign and not ans.lower().rstrip(".!").endswith(sign.lower().rstrip(".!")):
                ans = f"{ans} {sign}".strip()
            out = {**out, "answer": ans, "transcript": text}
            self.reply(out)
            time.sleep(0.3)
            self.ws.close()                              # message done: back to listening for the wake word
        except Closed:
            pass
        except Exception as e:  # noqa: BLE001
            self.hub_error = str(e)

    def say(self, text: str):
        """Speak a line the device didn't ask for (relay replies)."""
        if not self.busy.acquire(blocking=False):
            return
        try:
            time.sleep(0.5)
            self.send({"type": "tts", "state": "start"})
            self.send({"type": "tts", "state": "sentence_start", "text": text})
            speech = self.hub.speak(text)
            if speech:
                try:
                    self.stream(wav_to_pcm(speech, DOWN_RATE))
                except (ValueError, RuntimeError):
                    pass
            self.send({"type": "tts", "state": "stop"})
        except Closed:
            pass
        finally:
            self.busy.release()

    def stream(self, pcm: bytes):
        pcm = loud(pcm, float(self.hub.xz.get("gain_peak", 0.95)))
        frames = self.enc.encode_frames(pcm)
        t0 = time.monotonic()
        for i, f in enumerate(frames):
            if self.abort.is_set():
                return
            self.ws.send_binary(pack_audio(f, self.version, i * FRAME_MS))
            ahead = (i + 1) * FRAME_MS / 1000 - (time.monotonic() - t0)
            if i >= 4 and ahead > 0.12:                     # keep about two frames buffered on the device
                time.sleep(ahead - 0.12)
