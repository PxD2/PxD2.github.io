# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Chad Peters · PXD2
"""A small RFC 6455 WebSocket server endpoint on top of http.server, standard library only."""
from __future__ import annotations

import base64
import hashlib
import struct
import threading

GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
TEXT, BINARY, CLOSE, PING, PONG, CONT = 0x1, 0x2, 0x8, 0x9, 0xA, 0x0
MAX_MESSAGE = 4 * 1024 * 1024


class Closed(Exception):
    pass


def accept_key(key: str) -> str:
    return base64.b64encode(hashlib.sha1((key + GUID).encode()).digest()).decode()


class WebSocket:
    def __init__(self, rfile, wfile):
        self.rfile, self.wfile = rfile, wfile
        self.lock = threading.Lock()
        self.closed = False

    @classmethod
    def upgrade(cls, handler) -> "WebSocket":
        """Answer the HTTP upgrade inside a BaseHTTPRequestHandler and return the socket wrapper."""
        key = handler.headers.get("Sec-WebSocket-Key", "")
        if handler.headers.get("Upgrade", "").lower() != "websocket" or not key:
            raise ValueError("not a websocket upgrade")
        handler.protocol_version = "HTTP/1.1"    # devices (xiaozhi-esp32 and others) expect "HTTP/1.1 101"
        handler.send_response(101, "Switching Protocols")
        handler.send_header("Upgrade", "websocket")
        handler.send_header("Connection", "Upgrade")
        handler.send_header("Sec-WebSocket-Accept", accept_key(key))
        handler.end_headers()
        handler.wfile.flush()
        handler.close_connection = True
        return cls(handler.rfile, handler.wfile)

    def _read(self, n: int) -> bytes:
        b = self.rfile.read(n)
        if len(b) < n:
            raise Closed()
        return b

    def recv(self) -> tuple[int, bytes]:
        """Next complete message: (TEXT or BINARY, payload). Answers pings; raises Closed on close."""
        op_first, parts = None, []
        while True:
            b1, b2 = self._read(2)
            fin, op = b1 & 0x80, b1 & 0x0F
            masked, n = b2 & 0x80, b2 & 0x7F
            if n == 126:
                n = struct.unpack(">H", self._read(2))[0]
            elif n == 127:
                n = struct.unpack(">Q", self._read(8))[0]
            if n > MAX_MESSAGE:
                raise Closed()
            mask = self._read(4) if masked else b""
            data = self._read(n)
            if masked:
                data = bytes(c ^ mask[i % 4] for i, c in enumerate(data))
            if op == CLOSE:
                self.close()
                raise Closed()
            if op == PING:
                self._send(PONG, data)
                continue
            if op == PONG:
                continue
            if op != CONT:
                op_first, parts = op, [data]
            else:
                parts.append(data)
            if fin:
                return op_first, b"".join(parts)

    def _send(self, op: int, data: bytes):
        n = len(data)
        head = bytes([0x80 | op])
        if n < 126:
            head += bytes([n])
        elif n < 65536:
            head += bytes([126]) + struct.pack(">H", n)
        else:
            head += bytes([127]) + struct.pack(">Q", n)
        with self.lock:
            if self.closed and op != CLOSE:
                raise Closed()
            try:
                self.wfile.write(head + data)
                self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError) as e:
                self.closed = True
                raise Closed() from e

    def send_text(self, s: str):
        self._send(TEXT, s.encode())

    def send_binary(self, b: bytes):
        self._send(BINARY, b)

    def close(self):
        if not self.closed:
            try:
                self._send(CLOSE, b"")
            except Closed:
                pass
            self.closed = True
