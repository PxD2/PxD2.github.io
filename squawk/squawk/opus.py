# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Chad Peters · PXD2
"""Minimal Opus encode/decode through the system libopus (ctypes, no Python packages).

libopus ships with Raspberry Pi OS and most Linux distributions (package libopus0). On Windows or macOS,
put opus.dll / libopus.dylib next to Python or on the library path. Only devices that speak Opus (the
xiaozhi bridge) need this; the rest of Squawk does not.
"""
from __future__ import annotations

import array
import ctypes
import ctypes.util

OPUS_APPLICATION_VOIP = 2048
OPUS_OK = 0

_lib = None


def lib():
    global _lib
    if _lib is None:
        import os
        here = os.path.dirname(os.path.abspath(__file__))
        names = [ctypes.util.find_library("opus"), ctypes.util.find_library("libopus"),
                 os.path.join(here, "libopus-0.x64.dll"), os.path.join(here, "opus.dll"), "libopus.so.0"]
        for name in [n for n in names if n]:
            try:
                _lib = ctypes.CDLL(name)
                break
            except OSError:
                continue
        if _lib is None:
            raise RuntimeError("libopus not found. Install it (Linux: libopus0; Windows: put opus.dll in the "
                               "squawk folder) to use Opus devices.")
        _lib.opus_decoder_create.restype = ctypes.c_void_p
        _lib.opus_decoder_create.argtypes = [ctypes.c_int32, ctypes.c_int, ctypes.POINTER(ctypes.c_int)]
        _lib.opus_decode.restype = ctypes.c_int
        _lib.opus_decode.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int32,
                                     ctypes.POINTER(ctypes.c_int16), ctypes.c_int, ctypes.c_int]
        _lib.opus_decoder_destroy.argtypes = [ctypes.c_void_p]
        _lib.opus_encoder_create.restype = ctypes.c_void_p
        _lib.opus_encoder_create.argtypes = [ctypes.c_int32, ctypes.c_int, ctypes.c_int, ctypes.POINTER(ctypes.c_int)]
        _lib.opus_encode.restype = ctypes.c_int32
        _lib.opus_encode.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_int16), ctypes.c_int,
                                     ctypes.c_char_p, ctypes.c_int32]
        _lib.opus_encoder_destroy.argtypes = [ctypes.c_void_p]
    return _lib


def available() -> bool:
    try:
        lib()
        return True
    except RuntimeError:
        return False


class Decoder:
    def __init__(self, rate: int = 16000, channels: int = 1):
        err = ctypes.c_int()
        self.rate, self.channels = rate, channels
        self.h = lib().opus_decoder_create(rate, channels, ctypes.byref(err))
        if err.value != OPUS_OK or not self.h:
            raise RuntimeError(f"opus_decoder_create failed ({err.value})")
        self.max_frame = rate * 120 // 1000            # 120 ms is Opus's largest frame
        self.buf = (ctypes.c_int16 * (self.max_frame * channels))()

    def decode(self, packet: bytes) -> bytes:
        n = lib().opus_decode(self.h, packet, len(packet), self.buf, self.max_frame, 0)
        if n < 0:
            raise ValueError(f"opus_decode error {n}")
        return bytes(memoryview(self.buf).cast("B")[: n * 2 * self.channels])

    def __del__(self):
        if getattr(self, "h", None):
            lib().opus_decoder_destroy(self.h)
            self.h = None


class Encoder:
    def __init__(self, rate: int = 24000, channels: int = 1, frame_ms: int = 60):
        err = ctypes.c_int()
        self.rate, self.channels = rate, channels
        self.frame = rate * frame_ms // 1000
        self.h = lib().opus_encoder_create(rate, channels, OPUS_APPLICATION_VOIP, ctypes.byref(err))
        if err.value != OPUS_OK or not self.h:
            raise RuntimeError(f"opus_encoder_create failed ({err.value})")
        self.out = ctypes.create_string_buffer(4000)

    def encode_frames(self, pcm16: bytes) -> list[bytes]:
        """Split 16-bit PCM into frames (zero-padding the last one) and encode each."""
        step = self.frame * 2 * self.channels
        frames = []
        for i in range(0, len(pcm16), step):
            chunk = pcm16[i:i + step]
            if len(chunk) < step:
                chunk += b"\x00" * (step - len(chunk))
            samples = (ctypes.c_int16 * (self.frame * self.channels)).from_buffer_copy(chunk)
            n = lib().opus_encode(self.h, samples, self.frame, self.out, len(self.out))
            if n < 0:
                raise ValueError(f"opus_encode error {n}")
            frames.append(self.out.raw[:n])
        return frames

    def __del__(self):
        if getattr(self, "h", None):
            lib().opus_encoder_destroy(self.h)
            self.h = None


def resample(pcm16: bytes, src: int, dst: int) -> bytes:
    """Linear-interpolation resample of mono 16-bit PCM. Good enough for speech."""
    if src == dst or not pcm16:
        return pcm16
    a = array.array("h")
    a.frombytes(pcm16)
    n_out = int(len(a) * dst / src)
    out = array.array("h", [0]) * n_out
    ratio = src / dst
    last = len(a) - 1
    for i in range(n_out):
        x = i * ratio
        j = int(x)
        f = x - j
        s0 = a[j] if j <= last else a[last]
        s1 = a[j + 1] if j + 1 <= last else s0
        out[i] = int(s0 + (s1 - s0) * f)
    return out.tobytes()
