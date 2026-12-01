# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Chad Peters · PXD2
"""The Lemonade Stand: pool the Lemonade boxes you already own with no network setup.

Every machine that should help runs the joiner (double-click "Join Lemonade Stand", or
`python -m squawk.stand join --code ABCD-2345`). It announces its Lemonade server on the local
network a few times a minute. The Squawk hub listens, checks the announcement carries the stand
code, and adds the machine to its fleet. No IP addresses to type, no port forwarding, no accounts.

Safety:
  * Announcements are signed with the stand code (HMAC-SHA256) and time-stamped, so strangers on
    the same Wi-Fi can't add a box, and an old announcement can't be replayed later.
  * The hub never trusts an address written inside an announcement: it uses the address the packet
    actually came from, and only joins private network addresses.
  * Nothing here opens anything to the internet. Announcements are LAN broadcast only.
"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import ipaddress
import json
import secrets
import socket
import sys
import threading
import time
import urllib.request

PORT = 8651                 # UDP, LAN broadcast only
EVERY = 5                   # seconds between announcements
FRESH = 90                  # announcements older (or newer) than this many seconds are ignored
_ALPHA = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"   # no 0/O or 1/I to misread


def new_code() -> str:
    raw = "".join(secrets.choice(_ALPHA) for _ in range(8))
    return raw[:4] + "-" + raw[4:]


def norm(code: str) -> str:
    return "".join(ch for ch in str(code).upper() if ch.isalnum())


def _sig(code: str, body: dict) -> str:
    msg = json.dumps({k: body[k] for k in sorted(body) if k != "sig"}, separators=(",", ":"), sort_keys=True)
    return hmac.new(norm(code).encode(), msg.encode(), hashlib.sha256).hexdigest()


def make_beacon(code: str, name: str, port: int = 13305, path: str = "/api/v1", now: float | None = None,
                gpu: dict | None = None) -> bytes:
    body = {"stand": 1, "name": name[:40], "port": int(port), "path": path, "ts": int(now or time.time()),
            "nonce": secrets.token_hex(6)}
    if gpu:
        body["gpu"] = gpu
    body["sig"] = _sig(code, body)
    return json.dumps(body).encode()


def read_beacon(code: str, data: bytes, sender_ip: str, now: float | None = None) -> dict | None:
    """Return {"name", "url"} for a valid announcement from a private address, else None."""
    try:
        body = json.loads(data.decode())
        if body.get("stand") != 1 or not isinstance(body.get("sig"), str):
            return None
        if not hmac.compare_digest(body["sig"], _sig(code, body)):
            return None
        if abs((now or time.time()) - int(body["ts"])) > FRESH:
            return None
        ip = ipaddress.ip_address(sender_ip)
        if not (ip.is_private or ip.is_loopback) or ip.is_link_local:
            return None
        port = int(body.get("port", 13305))
        path = str(body.get("path", "/api/v1"))
        if not (0 < port < 65536) or not path.startswith("/") or any(c in path for c in " ?#@\\"):
            return None
        name = "".join(c for c in str(body.get("name", "")) if c.isalnum() or c in " -_.")[:40] or sender_ip
        host = f"[{ip}]" if ip.version == 6 else str(ip)
        out = {"name": name, "url": f"http://{host}:{port}{path}"}
        g = body.get("gpu")
        if isinstance(g, dict):
            out["gpu"] = {"vendor": str(g.get("vendor", ""))[:10], "name": "".join(c for c in str(g.get("name", "")) if c.isprintable())[:48],
                          "vram_total_mb": int(g.get("vram_total_mb", 0)), "vram_used_mb": int(g.get("vram_used_mb", 0)),
                          "vram_free_mb": int(g.get("vram_free_mb", 0)), "util": max(0, min(100, int(g.get("util", 0)))),
                          "count": int(g.get("count", 1))}
        return out
    except (ValueError, KeyError, TypeError, UnicodeDecodeError, json.JSONDecodeError):
        return None


class Listener:
    """Runs inside the hub: hears announcements and adds the machines to the fleet."""

    def __init__(self, hub, code: str, port: int = PORT):
        self.hub, self.code, self.port = hub, code, port
        self.members: dict[str, dict] = {}
        self.sock = None

    def start(self):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(("", self.port))
        self.sock = s
        threading.Thread(target=self._loop, daemon=True).start()
        return self

    def _loop(self):
        while True:
            try:
                data, (ip, _) = self.sock.recvfrom(2048)
            except OSError:
                return
            self.heard(data, ip)

    def heard(self, data: bytes, ip: str):
        b = read_beacon(self.code, data, ip)
        if not b:
            return None
        first = b["url"] not in self.members
        self.members[b["url"]] = {**b, "seen": time.time()}
        node = next((n for n in self.hub.fleet.nodes if n.url == b["url"]), None)
        if first or node is None or not node.alive:
            node = self.hub.fleet.add(b["name"], b["url"])
            threading.Thread(target=self.hub.fleet.check, args=(node,), daemon=True).start()
        if b.get("gpu"):
            node.gpu, node.gpu_seen = b["gpu"], time.time()
        return b

    def summary(self) -> dict:
        now = time.time()
        return {"code": self.code, "port": self.port,
                "members": [{"name": m["name"], "url": m["url"], "seconds_ago": round(now - m["seen"]), "gpu": m.get("gpu")}
                            for m in self.members.values()]}


def _lan_ip() -> str | None:
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))           # no packet is sent; this only picks the LAN interface
        ip = s.getsockname()[0]
        s.close()
        return ip
    except OSError:
        return None


def _reachable(url: str) -> bool:
    try:
        with urllib.request.urlopen(url.rstrip("/") + "/health", timeout=3) as r:
            return r.status == 200
    except Exception:
        return False


def join(code: str, name: str | None = None, port: int = 13305, path: str = "/api/v1", once: bool = False):
    name = name or socket.gethostname()
    ip = _lan_ip()
    local = f"http://127.0.0.1:{port}{path}"
    print(f"Lemonade Stand: '{name}' joining with code {code}")
    if not _reachable(local):
        print(f"  ! Lemonade isn't answering on this machine at {local}. Start Lemonade Server first.")
    elif ip and not _reachable(f"http://{ip}:{port}{path}"):
        print("  ! Lemonade only listens to this computer. Restart it so the network can reach it:\n"
              f"      lemonade-server serve --host 0.0.0.0 --port {port}\n"
              "    (and allow it through the firewall when Windows asks).")
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    print("  Announcing on the local network. Leave this window open; close it to leave the stand.")
    from . import gpu as G
    g0 = G.summary(G.read())
    print(f"  GPU: {g0['name']} ({g0['vram_total_mb'] // 1024} GB, {g0['vendor']})" if g0 else
          "  GPU: none reported (no nvidia-smi / amd-smi / rocm-smi); the hub routes by speed only")
    while True:
        s.sendto(make_beacon(code, name, port, path, gpu=G.summary(G.read())), ("255.255.255.255", PORT))
        if once:
            return
        time.sleep(EVERY)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="squawk.stand", description="The Lemonade Stand: pool your Lemonade boxes.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    j = sub.add_parser("join", help="announce this machine's Lemonade server to the hub")
    j.add_argument("--code", help="the stand code shown on the Squawk page")
    j.add_argument("--name", help="how this machine shows up (default: its computer name)")
    j.add_argument("--port", type=int, default=13305)
    j.add_argument("--path", default="/api/v1")
    sub.add_parser("code", help="print a new stand code")
    a = ap.parse_args(argv)
    if a.cmd == "code":
        print(new_code())
        return 0
    code = a.code or input("Stand code (shown on the Squawk page): ").strip()
    if len(norm(code)) < 8:
        print("That doesn't look like a stand code (it has 8 letters and numbers, like ABCD-2345).")
        return 2
    try:
        join(code, a.name, a.port, a.path)
    except KeyboardInterrupt:
        print("\nLeft the stand.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
