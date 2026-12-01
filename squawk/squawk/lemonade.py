# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Chad Peters · PXD2
"""Small stdlib-only client for Lemonade (AMD's open-source local AI server, OpenAI-compatible).

Works with any OpenAI-style server that exposes /models, /chat/completions,
/audio/transcriptions and /audio/speech under one base URL.
"""
from __future__ import annotations

import json
import re
import time
import urllib.request
import uuid

DEFAULT_TIMEOUT = 120


class LemonadeError(RuntimeError):
    pass


def _req(url: str, data: bytes | None = None, headers: dict | None = None, timeout: float = DEFAULT_TIMEOUT):
    req = urllib.request.Request(url, data=data, headers=headers or {}, method="POST" if data is not None else "GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read(), r.headers.get("Content-Type", "")
    except Exception as e:  # noqa: BLE001 - surface any network error the same way
        raise LemonadeError(f"{url}: {e}") from e


THINK = re.compile(r"<think>.*?</think>\s*|^.*?</think>\s*|<think>.*\Z", re.S)


class Lemonade:
    """One Lemonade server. base looks like http://host:13305/api/v1"""

    def __init__(self, base: str, api_key: str = ""):
        self.base = base.rstrip("/")
        self.headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}

    # ---- discovery
    def models(self, timeout: float = 3) -> list[str]:
        body, _ = _req(self.base + "/models", headers=self.headers, timeout=timeout)
        return [m["id"] for m in json.loads(body).get("data", [])]

    # ---- text
    def chat(self, model: str, messages: list[dict], max_tokens: int = 400, temperature: float = 0.3) -> dict:
        """Returns {"text", "model", "seconds", "completion_tokens", "tokens_per_second"}."""
        payload = json.dumps({"model": model, "messages": messages, "max_tokens": max_tokens,
                              "temperature": temperature, "stream": False}).encode()
        t0 = time.perf_counter()
        body, _ = _req(self.base + "/chat/completions", payload, {**self.headers, "Content-Type": "application/json"})
        dt = time.perf_counter() - t0
        j = json.loads(body)
        text = (j.get("choices") or [{}])[0].get("message", {}).get("content", "") or ""
        text = THINK.sub("", text)          # reasoning models: keep the answer, not the scratch work
        usage = j.get("usage") or {}
        toks = int(usage.get("completion_tokens") or max(1, len(text.split())))
        return {"text": text.strip(), "model": model, "seconds": round(dt, 3), "completion_tokens": toks,
                "tokens_per_second": round(toks / dt, 2) if dt > 0 else 0.0}

    # ---- speech
    def transcribe(self, wav: bytes, model: str = "Whisper-Base", prompt: str = "") -> str:
        """prompt: words to expect (names, places, jargon); it steers the recognizer toward them."""
        boundary = uuid.uuid4().hex
        parts = [
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"model\"\r\n\r\n{model}\r\n".encode(),
        ] + ([f"--{boundary}\r\nContent-Disposition: form-data; name=\"prompt\"\r\n\r\n{prompt}\r\n".encode()]
             if prompt else []) + [
            (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"squawk.wav\"\r\n"
             "Content-Type: audio/wav\r\n\r\n").encode() + wav + b"\r\n",
            f"--{boundary}--\r\n".encode(),
        ]
        body, _ = _req(self.base + "/audio/transcriptions", b"".join(parts),
                       {**self.headers, "Content-Type": f"multipart/form-data; boundary={boundary}"})
        try:
            return json.loads(body).get("text", "").strip()
        except json.JSONDecodeError:
            return body.decode(errors="replace").strip()

    def speak(self, text: str, model: str = "kokoro-v1", voice: str = "am_michael", fmt: str = "wav",
              speed: float = 1.15) -> bytes:
        payload = json.dumps({"model": model, "input": text, "voice": voice, "response_format": fmt,
                              "speed": speed}).encode()
        body, _ = _req(self.base + "/audio/speech", payload, {**self.headers, "Content-Type": "application/json"})
        return body
